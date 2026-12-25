import pytest
from pydantic import ValidationError

from backend.schemas import InvoiceExtraction, PackingListExtraction
from backend.validator import Status, validate_invoice


def invoice(**overrides):
    data = {"currency": "USD", "subtotal": "0.30", "tax_amount": "0.03",
            "total_amount": "0.33",
            "line_items": [{"quantity": "3", "unit_price": "0.10", "line_total": "0.30"}]}
    return InvoiceExtraction(**{**data, **overrides})


def test_valid():
    assert validate_invoice(invoice()).status is Status.PASS


@pytest.mark.parametrize("total,status", [("0.34", Status.UNCERTAIN), ("9.00", Status.FAIL)])
def test_total_differences(total, status):
    assert validate_invoice(invoice(total_amount=total)).status is status


def test_wrong_line_and_subtotal():
    item = {"quantity": "2", "unit_price": "5", "line_total": "11"}
    report = validate_invoice(invoice(line_items=[item]))
    assert [c.status for c in report.checks][:2] == [Status.FAIL, Status.FAIL]


@pytest.mark.parametrize("field", ["subtotal", "tax_amount", "total_amount"])
def test_missing_header_value(field):
    report = validate_invoice(invoice(**{field: None}))
    assert report.status is Status.UNCERTAIN and report.needs_review


def test_empty_invoice_is_not_passed():
    assert validate_invoice(InvoiceExtraction()).status is Status.UNCERTAIN


def test_low_confidence():
    report = validate_invoice(invoice(field_confidence={"total_amount": 0.4}))
    assert report.status is Status.UNCERTAIN


def test_half_up_and_zero_decimal_currency():
    item = {"quantity": "1", "unit_price": "2.5", "line_total": "3"}
    report = validate_invoice(invoice(currency="JPY", line_items=[item], subtotal="3",
                                      tax_amount="0", total_amount="3"))
    assert report.status is Status.PASS


def test_freight_and_discount():
    report = validate_invoice(invoice(freight_amount="1", discount_amount="0.10",
                                      total_amount="1.23"))
    assert report.status is Status.PASS


@pytest.mark.parametrize("bad", [{"total_amount": "abc"}, {"currency": "$"},
                                 {"field_confidence": {"nope": 0.5}}])
def test_invalid_input(bad):
    with pytest.raises(ValidationError):
        invoice(**bad)


def test_packing_list_keeps_nulls():
    packing = PackingListExtraction()
    assert packing.total_gross_weight_kg is None and packing.line_items == []