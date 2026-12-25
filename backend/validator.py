"""Deterministic invoice arithmetic using Decimal."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from enum import Enum
from typing import Optional

from pydantic import BaseModel

from backend.schemas import InvoiceExtraction

MIN_CONFIDENCE = 0.80
CURRENCY_DECIMALS = {"JPY": 0, "KRW": 0, "VND": 0, "BHD": 3, "KWD": 3, "OMR": 3, "JOD": 3}


class Status(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    UNCERTAIN = "uncertain"


class CheckResult(BaseModel):
    name: str
    status: Status
    message: str
    expected: Optional[Decimal] = None
    actual: Optional[Decimal] = None


class ValidationReport(BaseModel):
    checks: list[CheckResult]

    @property
    def status(self) -> Status:
        found = {c.status for c in self.checks}
        for status in (Status.FAIL, Status.UNCERTAIN):
            if status in found:
                return status
        return Status.PASS if found else Status.UNCERTAIN

    @property
    def needs_review(self) -> bool:
        return self.status is not Status.PASS


def _compare(name: str, expected: Decimal, actual: Decimal, unit: Decimal,
             low_fields: list[str]) -> CheckResult:
    expected = expected.quantize(unit, ROUND_HALF_UP)
    actual = actual.quantize(unit, ROUND_HALF_UP)
    difference = abs(expected - actual)
    if difference > unit:
        status, message = Status.FAIL, f"Mismatch of {difference}"
    elif difference:
        status, message = Status.UNCERTAIN, "Off by one minor unit; possible rounding"
    else:
        status, message = Status.PASS, "Amounts match"
    if status is Status.PASS and low_fields:
        status = Status.UNCERTAIN
        message = f"Amounts match, but low confidence in: {', '.join(low_fields)}"
    return CheckResult(name=name, status=status, message=message,
                       expected=expected, actual=actual)


def _missing(name: str, fields: list[str]) -> CheckResult:
    return CheckResult(name=name, status=Status.UNCERTAIN,
                       message=f"Cannot verify; missing: {', '.join(fields)}")


def _low(record, names: list[str], prefix: str = "") -> list[str]:
    return [prefix + n for n in names
            if record.field_confidence.get(n, 1.0) < MIN_CONFIDENCE]


def validate_invoice(invoice: InvoiceExtraction) -> ValidationReport:
    unit = Decimal(1).scaleb(-CURRENCY_DECIMALS.get(invoice.currency or "", 2))
    checks: list[CheckResult] = []

    for number, item in enumerate(invoice.line_items, 1):
        name, fields = f"line_{number}", ["quantity", "unit_price", "line_total"]
        missing = [f for f in fields if getattr(item, f) is None]
        checks.append(_missing(name, missing) if missing else _compare(
            name, item.quantity * item.unit_price, item.line_total, unit,
            _low(item, fields)))

    totals = [item.line_total for item in invoice.line_items]
    missing = [f"line_{i}.line_total" for i, v in enumerate(totals, 1) if v is None]
    if not totals:
        missing.append("line_items")
    if invoice.subtotal is None:
        missing.append("subtotal")
    if missing:
        checks.append(_missing("subtotal", missing))
    else:
        low = _low(invoice, ["subtotal"])
        for i, item in enumerate(invoice.line_items, 1):
            low += _low(item, ["line_total"], f"line_{i}.")
        checks.append(_compare(
            "subtotal", sum((v.quantize(unit, ROUND_HALF_UP) for v in totals), Decimal(0)),
            invoice.subtotal, unit, low))

    required = ["subtotal", "tax_amount", "total_amount"]
    missing = [f for f in required if getattr(invoice, f) is None]
    if missing:
        checks.append(_missing("total", missing))
    else:
        # Absent freight/discount means none was stated on the document
        expected = (invoice.subtotal + invoice.tax_amount
                    + (invoice.freight_amount or 0) - (invoice.discount_amount or 0))
        checks.append(_compare(
            "total", expected, invoice.total_amount, unit,
            _low(invoice, required + ["freight_amount", "discount_amount"])))

    return ValidationReport(checks=checks)