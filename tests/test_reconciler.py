"""Illustrative test data, not a real shipment."""
import pytest

from backend.reconciler import MatchingConfig, reconcile
from backend.schemas import InvoiceExtraction, PackingListExtraction


def row(name, qty, **extra):
    return {"description": name, "quantity": qty, **extra}


def run(invoice, packing, reference="INV-1", config=None):
    return reconcile(InvoiceExtraction(invoice_number="INV-1", line_items=invoice),
                     PackingListExtraction(invoice_reference=reference, line_items=packing),
                     config)


def kinds(result):
    return {i.type for line in result.lines for i in line.issues}


def test_example_shipment():
    result = run([row("Product A", 100), row("Product B", 50)],
                 [row("Product A", 100), row("Product B", 45)])
    assert result.status == "mismatch"
    assert [line.status for line in result.lines] == ["matched", "mismatch"]
    assert kinds(result) == {"quantity_mismatch"}


def test_missing_and_unexpected():
    result = run([row("Steel pipe", 1)], [row("Rubber seal", 1)])
    assert kinds(result) == {"missing_product", "unexpected_product"}


@pytest.mark.parametrize("left,right,kind", [
    (row("Bolt", 1, product_code="A1"), row("Bolt", 1, product_code="A2"),
     "product_code_mismatch"),
    (row("Bolt", 1, unit="pcs"), row("Bolt", 1, unit="ctn"), "unit_mismatch"),
    (row("Bolt", 1, unit="pcs"), row("Bolt", 1), "unit_unverified"),
    (row("Bolt", 1), row("Bolt", None), "quantity_missing"),
    (row("Stainless steel bolt", 1), row("Stainless steel bolts", 1), "ambiguous_match"),
])
def test_line_issues(left, right, kind):
    result = run([left], [right])
    assert kind in kinds(result) and result.status != "matched"


def test_variants_are_not_fuzzy_matched():
    assert kinds(run([row("Bolt M8", 1)], [row("Bolt M10", 1)])) == {
        "missing_product", "unexpected_product"}


def test_code_match_split_rows_and_unit_alias():
    result = run([row("Hex bolt", 10, product_code="HB-1", unit="pieces")],
                 [row("Hex bolt", 4, product_code="hb1", unit="PCS"),
                  row("Hex bolt", 6, product_code="hb1", unit="pcs")])
    assert result.status == "matched" and result.lines[0].packing_lines == [1, 2]


def test_configured_alias():
    config = MatchingConfig(word_aliases={"ss": "stainless"})
    assert run([row("SS bolt", 1)], [row("Stainless bolt", 1)],
               config=config).status == "matched"


@pytest.mark.parametrize("reference,status", [("INV-9", "mismatch"), (None, "needs_review")])
def test_references(reference, status):
    assert run([row("A", 1)], [row("A", 1)], reference).status == status


def test_empty_documents_are_not_matched():
    assert run([], []).status == "needs_review"