"""Review endpoints and their effect on reconciliation, with the real modules."""
import pytest
from fastapi.testclient import TestClient

from backend.database import Database
from backend.main import app, get_db


def extraction(data, warnings=()):
    return {"data": data, "warnings": list(warnings), "processing_seconds": 1.0}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("CARGODOC_REVIEW_DB", str(tmp_path / "reviews.db"))
    db = Database(tmp_path / "main.db")
    invoice = db.save_document("invoice", "i.pdf", "h1", 1, extraction(
        {"invoice_number": "INV-1",
         "line_items": [{"description": "Product B", "quantity": "50",
                         "field_confidence": {"description": 0.5}}]}))
    packing = db.save_document("packing_list", "p.pdf", "h2", 1, extraction(
        {"invoice_reference": "INV-1",
         "line_items": [{"description": "Product B", "quantity": "45",
                         "field_confidence": {"quantity": 0.5, "description": 0.5}}]},
        ["check page 1"]), "needs_review")
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app), db, invoice, packing
    app.dependency_overrides.clear()


def body(quantity, revision=0, status="approved"):
    return {"data": {"invoice_reference": "INV-1",
                     "line_items": [{"description": "Product B", "quantity": quantity}]},
            "source_rows": [0], "status": status, "base_revision": revision}


def reconcile(client, invoice, packing):
    response = client.post("/api/reconcile", json={"invoice_id": invoice,
                                                   "packing_list_id": packing})
    assert response.status_code == 201
    return response.json()


def test_correction_changes_reconciliation_and_keeps_original(setup):
    client, db, invoice, packing = setup
    assert reconcile(client, invoice, packing)["status"] == "mismatch"
    url = f"/api/documents/{packing}/review"
    assert client.put(url, json=body("50")).status_code == 200
    saved = client.get(url).json()
    assert saved["data"]["line_items"][0]["quantity"] == "50"
    assert (saved["revision"], saved["review_status"]) == (1, "approved")
    assert db.get_document(packing)["extraction"]["data"]["line_items"][0]["quantity"] == "45"
    # the invoice row is still low confidence until a person approves it too
    assert reconcile(client, invoice, packing)["status"] == "needs_review"
    client.put(f"/api/documents/{invoice}/review", json={
        "data": {"invoice_number": "INV-1",
                 "line_items": [{"description": "Product B", "quantity": "50"}]},
        "source_rows": [0], "status": "approved", "base_revision": 0})
    result = reconcile(client, invoice, packing)
    assert result["status"] == "matched"
    assert result["document_revisions"] == {"invoice": 1, "packing_list": 1}


def test_reviewed_keeps_warnings_and_unchanged_confidence(setup):
    client, db, invoice, packing = setup
    url = f"/api/documents/{packing}/review"
    saved = client.put(url, json=body("50", status="reviewed")).json()
    assert saved["review_status"] == "reviewed"
    assert saved["uncertain"]["lines"] == [["description"]]  # edited quantity is cleared
    assert db.get_document(packing)["review_status"] == "needs_review"
    assert "Packing list has extraction warnings" in reconcile(client, invoice, packing)["warnings"]
    history = {r["document_id"]: r for r in client.get("/api/history").json()}
    assert history[packing]["review_status"] == "reviewed"
    assert history[packing]["filename"] == "p.pdf"


def test_rejects_stale_invalid_and_unknown(setup):
    client, _, _, packing = setup
    url = f"/api/documents/{packing}/review"
    assert client.put(url, json=body("-1")).status_code == 422
    assert client.put(url, json=body("50", revision=3)).status_code == 409
    assert client.put("/api/documents/nope/review", json=body("50")).status_code == 404
