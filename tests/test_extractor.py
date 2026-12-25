import pytest
from google.genai import types

from backend.extractor import ConfigError, ExtractionError, create_client, extract_invoice
from backend.schemas import PageContent, TextBlock
from tests.fakes import FakeClient, value

PAGES = [PageContent(page_number=1, width=600, height=800, is_scanned=False, text_blocks=[
    TextBlock(text="Invoice INV-1 total 1,500.00", bbox=(0, 0, 9, 9), source="digital")])]


def test_grounding_and_missing_values():
    client = FakeClient({"header": [value("invoice_number", "INV-1"),
                                    value("total_amount", "1500.00"),
                                    value("subtotal", "999"),
                                    value("tax_amount", "abc")], "line_items": []})
    result = extract_invoice(PAGES, client=client)
    assert result.data.buyer_name is None and result.data.tax_amount is None
    assert result.data.field_confidence["total_amount"] == 0.95
    assert result.data.field_confidence["subtotal"] == 0.5
    assert result.data.field_sources["invoice_number"] == "p1b1"
    assert "[p1b1 0 0] Invoice INV-1" in client.calls[0]["contents"]


@pytest.mark.parametrize("client", [
    FakeClient("not json"),
    FakeClient(TimeoutError()),
    FakeClient({"header": [], "line_items": []}, finish=types.FinishReason.MAX_TOKENS),
])
def test_failures(client):
    with pytest.raises(ExtractionError):
        extract_invoice(PAGES, client=client)


def test_missing_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ConfigError):
        create_client()