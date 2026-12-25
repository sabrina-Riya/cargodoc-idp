import pytest

from backend.database import Database


def test_persistence_and_review(tmp_path):
    path = tmp_path / "x.db"
    doc_id = Database(path).save_document("invoice", "a.pdf", "hash", 1, {"n": None})
    db = Database(path)  # reopen
    assert db.get_document(doc_id)["extraction"] == {"n": None}
    assert db.update_review_status(doc_id, "approved")
    assert db.get_document(doc_id)["review_status"] == "approved"
    assert not db.update_review_status("nope", "approved")
    with pytest.raises(ValueError):
        db.update_review_status(doc_id, "done")