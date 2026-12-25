"""Invoice vs packing list. Only exact code or description matches are accepted."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Literal, Optional

from pydantic import BaseModel

from backend.schemas import InvoiceExtraction, PackingListExtraction

UNIT_ALIASES = {
    "pc": ("pc", "pcs", "piece", "pieces", "ea", "each"),
    "kg": ("kg", "kgs", "kilogram", "kilograms"),
    "ctn": ("ctn", "ctns", "carton", "cartons"),
    "set": ("set", "sets"), "box": ("box", "boxes"),
    "m": ("m", "mtr", "meter", "meters", "metre", "metres"),
}


@dataclass
class MatchingConfig:
    fuzzy_threshold: float = 0.75  # candidates above this go to human review
    quantity_tolerance: Decimal = Decimal(0)
    min_confidence: float = 0.80
    word_aliases: dict[str, str] = field(default_factory=dict)  # {"ss": "stainless"}
    unit_aliases: dict[str, tuple[str, ...]] = field(default_factory=lambda: dict(UNIT_ALIASES))


class Issue(BaseModel):
    type: str
    message: str


class LineResult(BaseModel):
    status: Literal["matched", "mismatch", "needs_review", "missing", "unexpected"]
    invoice_lines: list[int] = []
    packing_lines: list[int] = []
    description: Optional[str] = None
    invoice_quantity: Optional[Decimal] = None
    packing_quantity: Optional[Decimal] = None
    issues: list[Issue] = []


class ReconciliationResult(BaseModel):
    status: Literal["matched", "mismatch", "needs_review"]
    lines: list[LineResult]
    reference_issues: list[Issue]
    warnings: list[str]


@dataclass
class _Item:
    lines: list[int]
    code: str
    name: str
    description: Optional[str]
    unit: str
    quantity: Optional[Decimal]
    low: bool


def _words(text: Optional[str], aliases: dict[str, str]) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return " ".join(aliases.get(w, w) for w in re.findall(r"[^\W_]+(?:\.\d+)?", text))


def _code(text: Optional[str]) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text or "").casefold())


def _unit(text: Optional[str], config: MatchingConfig) -> str:
    unit = _code(text)
    return next((k for k, v in config.unit_aliases.items() if unit in v), unit)


def _items(rows, config: MatchingConfig) -> list[_Item]:
    """Normalise, then add up lines split across rows (same code, name and unit)."""
    merged: dict[tuple, _Item] = {}
    for number, row in enumerate(rows, 1):
        item = _Item(
            [number], _code(row.product_code), _words(row.description, config.word_aliases),
            row.description, _unit(row.unit, config), row.quantity,
            any(row.field_confidence.get(f, 1) < config.min_confidence
                for f in ("product_code", "description", "quantity", "unit")))
        key = (item.code, item.name, item.unit)
        if not (item.code or item.name):
            key += (number,)
        if key not in merged:
            merged[key] = item
            continue
        old = merged[key]
        old.lines.append(number)
        old.low |= item.low
        old.quantity = (None if None in (old.quantity, item.quantity)
                        else old.quantity + item.quantity)
    return list(merged.values())


def _similar(a: str, b: str, threshold: float) -> bool:
    # Sizes, models and variant letters must agree: "M8" != "M10", "A" != "B"
    def keys(s: str) -> list[str]:
        return sorted(w for w in s.split() if len(w) == 1 or any(c.isdigit() for c in w))

    if not a or not b or keys(a) != keys(b):
        return False
    ratio = SequenceMatcher(None, " ".join(sorted(a.split())),
                            " ".join(sorted(b.split()))).ratio()
    return ratio >= threshold or set(a.split()) <= set(b.split())


def _compare(inv: _Item, pack: _Item, config: MatchingConfig) -> LineResult:
    mismatches: list[Issue] = []
    reviews: list[Issue] = []
    if inv.code and pack.code and inv.code != pack.code:
        mismatches.append(Issue(type="product_code_mismatch",
                                message="Same description but different product codes"))
    elif inv.code and inv.code == pack.code and inv.name and pack.name \
            and inv.name != pack.name:
        if not _similar(inv.name, pack.name, config.fuzzy_threshold):
            reviews.append(Issue(type="description_conflict",
                                 message="Same code but descriptions differ"))
    units_ok = inv.unit == pack.unit
    if not units_ok:
        both = bool(inv.unit and pack.unit)
        (mismatches if both else reviews).append(Issue(
            type="unit_mismatch" if both else "unit_unverified",
            message=f"Invoice unit '{inv.unit or '?'}', packing unit '{pack.unit or '?'}'"))
    if inv.quantity is None or pack.quantity is None:
        reviews.append(Issue(type="quantity_missing", message="Quantity cannot be compared"))
    elif (units_ok or not (inv.unit and pack.unit)) and \
            abs(inv.quantity - pack.quantity) > config.quantity_tolerance:
        mismatches.append(Issue(
            type="quantity_mismatch",
            message=f"Invoiced {inv.quantity:f}, packed {pack.quantity:f}"))
    if inv.low or pack.low:
        reviews.append(Issue(type="low_confidence", message="Check the extracted values"))
    return LineResult(
        status="mismatch" if mismatches else "needs_review" if reviews else "matched",
        invoice_lines=inv.lines, packing_lines=pack.lines,
        description=inv.description or pack.description,
        invoice_quantity=inv.quantity, packing_quantity=pack.quantity,
        issues=mismatches + reviews)


def reconcile(invoice: InvoiceExtraction, packing: PackingListExtraction,
              config: Optional[MatchingConfig] = None) -> ReconciliationResult:
    config = config or MatchingConfig()
    left, right = _items(invoice.line_items, config), _items(packing.line_items, config)
    results: list[LineResult] = []

    for attr in ("code", "name"):  # exact matches, only when unique on both sides
        for inv in list(left):
            value = getattr(inv, attr)
            if not value:
                continue
            mine = [i for i in left if getattr(i, attr) == value]
            theirs = [p for p in right if getattr(p, attr) == value]
            if len(mine) == 1 and len(theirs) == 1:
                results.append(_compare(inv, theirs[0], config))
                left.remove(inv)
                right.remove(theirs[0])

    ambiguous: set[int] = set()
    for inv in left:
        candidates = [p for p in right
                      if (inv.code and inv.code == p.code)
                      or _similar(inv.name, p.name, config.fuzzy_threshold)]
        if candidates:
            ambiguous.update(id(p) for p in candidates)
        rows = [n for p in candidates for n in p.lines]
        unidentified = not (inv.code or inv.name)
        kind = ("ambiguous_match" if candidates else
                "unidentified_product" if unidentified else "missing_product")
        results.append(LineResult(
            status="needs_review" if candidates or unidentified else "missing",
            invoice_lines=inv.lines, description=inv.description,
            invoice_quantity=inv.quantity,
            issues=[Issue(type=kind, message=f"Possible packing lines: {rows}" if rows
                          else "No matching packing list line")]))
    for pack in right:
        unsure = id(pack) in ambiguous or not (pack.code or pack.name)
        results.append(LineResult(
            status="needs_review" if unsure else "unexpected",
            packing_lines=pack.lines, description=pack.description,
            packing_quantity=pack.quantity,
            issues=[Issue(type="ambiguous_match" if unsure else "unexpected_product",
                          message="Needs a human match" if unsure
                          else "Not found on the invoice")]))

    references: list[Issue] = []
    a, b = _code(invoice.invoice_number), _code(packing.invoice_reference)
    low = min(invoice.field_confidence.get("invoice_number", 1),
              packing.field_confidence.get("invoice_reference", 1)) < config.min_confidence
    if not a or not b or low:
        references.append(Issue(type="reference_unverified",
                                message="Invoice reference is missing or low confidence"))
    elif a != b:
        references.append(Issue(
            type="reference_mismatch",
            message=f"Invoice {invoice.invoice_number}, packing list refers to "
                    f"{packing.invoice_reference}"))

    warnings = []
    if not invoice.line_items or not packing.line_items:
        warnings.append("A document has no line items")
    bad = any(r.status in ("mismatch", "missing", "unexpected") for r in results) or \
        any(i.type == "reference_mismatch" for i in references)
    unsure = warnings or references or any(r.status != "matched" for r in results)
    return ReconciliationResult(
        status="mismatch" if bad else "needs_review" if unsure else "matched",
        lines=results, reference_issues=references, warnings=warnings)