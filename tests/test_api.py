"""Real PDF, database and routes; only Gemini is replaced."""
import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.database import Database
from backend.main import app, get_client, get_db
from tests.fakes import FakeClient, value


def pdf(text):
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 50), text)
    return doc.tobytes()


def reply(header, quantity):
    return {"header": [header], "line_items": [{"fields": [
        value("description", "Product B", "p1b1"), value("quantity", quantity, "p1b1")]}]}


@pytest.fixture
def api(tmp_path):
    db = Database(tmp_path / "test.db")
    fake = FakeClient(reply(value("invoice_number", "INV-1"), "50"),
                      reply(value("invoice_reference", "INV-1"), "45"))
    app.dependency_overrides = {get_db: lambda: db, get_client: lambda: fake}
    yield TestClient(app)
    app.dependency_overrides = {}


def upload(api, kind, content, name="a.pdf"):
    return api.post(f"/api/extract/{kind}", files={"file": (name, content)})


def test_full_flow(api):
    a = upload(api, "invoice", pdf("Invoice INV-1 Product B 50"))
    b = upload(api, "packing-list", pdf("Packing list INV-1 Product B 45"))
    assert a.status_code == b.status_code == 201, (a.text, b.text)
    result = api.post("/api/reconcile", json={
        "invoice_id": a.json()["id"], "packing_list_id": b.json()["id"]})
    assert result.json()["status"] == "mismatch"
    saved = api.get(f"/api/documents/{a.json()['id']}").json()
    assert saved["reconciliations"][0]["id"] == result.json()["id"]
    assert len(api.get("/api/documents").json()) == 2


@pytest.mark.parametrize("content,name,code", [
    (b"hello", "a.txt", 415), (b"hello", "a.pdf", 415), (b"%PDF-broken", "a.pdf", 422),
    (b"%PDF-" + b"0" * (10 * 1024 * 1024), "a.pdf", 413)])
def test_bad_uploads(api, content, name, code):
    assert upload(api, "invoice", content, name).status_code == code


def test_unknown_document(api):
    assert api.get("/api/documents/nope").status_code == 404