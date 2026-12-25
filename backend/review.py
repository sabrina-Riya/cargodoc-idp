"""Human review: versioned corrections and approval.

The original extraction is never overwritten. Each save adds a revision to a
separate SQLite file, so database.py and its tables are unchanged.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from contextlib import closing
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ValidationError

from backend.schemas import InvoiceExtraction, PackingListExtraction
from backend.validator import MIN_CONFIDENCE, validate_invoice

SCHEMAS = {"invoice": InvoiceExtraction, "packing_list": PackingListExtraction}
META = ("field_confidence", "field_sources")


def _connect() -> sqlite3.Connection:
    connection = sqlite3.connect(os.getenv("CARGODOC_REVIEW_DB", "cargodoc_reviews.db"))
    connection.row_factory = sqlite3.Row
    connection.execute(
        "CREATE TABLE IF NOT EXISTS reviews (document_id TEXT, revision INTEGER, "
        "data TEXT NOT NULL, status TEXT NOT NULL, reviewer TEXT, note TEXT, "
        "created_at TEXT NOT NULL, PRIMARY KEY (document_id, revision))")
    return connection


def _revisions(document_id: str) -> list[sqlite3.Row]:
    with closing(_connect()) as connection:
        return connection.execute(
            "SELECT * FROM reviews WHERE document_id = ? ORDER BY revision",
            (document_id,)).fetchall()


def apply_review(document_id: str, extraction: dict) -> tuple[dict, int]:
    """Return (extraction with the latest reviewed data, revision number)."""
    rows = _revisions(document_id)
    if not rows:
        return extraction, 0
    latest = rows[-1]
    current = {**extraction, "data": json.loads(latest["data"])}
    if latest["status"] == "approved":  # a person has resolved the warnings
        current["warnings"] = []
    return current, latest["revision"]


def _fields(model) -> list[str]:
    return [name for name in model.model_fields if name not in (*META, "line_items")]


def _line_model(schema):
    return schema.model_fields["line_items"].annotation.__args__[0]


def _blank_to_none(record: dict) -> dict:
    return {k: None if isinstance(v, str) and not v.strip() else v
            for k, v in record.items() if k not in META}


def _carry_metadata(new, old) -> None:
    """Keep confidence and source only for values the reviewer did not change.

    Rows added by the reviewer are never passed here, so they have no metadata.
    """
    for attribute in META:
        setattr(new, attribute, {
            name: value for name, value in getattr(old, attribute).items()
            if getattr(new, name, None) == getattr(old, name, None)})


def _uncertain(record: dict) -> list[str]:
    return [name for name, score in (record.get("field_confidence") or {}).items()
            if score < MIN_CONFIDENCE]


class ReviewRequest(BaseModel):
    data: dict
    source_rows: list[Optional[int]]  # previous row index of each line; null if new
    status: Literal["reviewed", "approved"]
    base_revision: int
    reviewer: str = ""
    note: str = ""


def create_review_router(get_db) -> APIRouter:
    router = APIRouter(prefix="/api")

    def load(document_id: str, db) -> dict:
        document = db.get_document(document_id)
        if document is None:
            raise HTTPException(404, "Document not found")
        return document

    def view(document_id: str, document: dict) -> dict:
        doc_type = document["doc_type"]
        schema = SCHEMAS[doc_type]
        current, revision = apply_review(document_id, document["extraction"])
        data = current["data"]
        history = [{k: row[k] for k in ("revision", "status", "reviewer", "note", "created_at")}
                   for row in _revisions(document_id)]
        validation = None
        if doc_type == "invoice":
            report = validate_invoice(schema.model_validate(data))
            validation = {**report.model_dump(mode="json"), "status": report.status.value}
        return {
            "document_id": document_id,
            "doc_type": doc_type,
            "revision": revision,
            "review_status": history[-1]["status"] if history else document["review_status"],
            "data": data,
            "warnings": document["extraction"].get("warnings", []),
            "processing_seconds": document["extraction"].get("processing_seconds"),
            "validation": validation,
            "header_fields": _fields(schema),
            "line_fields": _fields(_line_model(schema)),
            "uncertain": {"header": _uncertain(data),
                          "lines": [_uncertain(line) for line in data.get("line_items", [])]},
            "history": history,
        }

    @router.get("/documents/{document_id}/review")
    def get_review(document_id: str, db=Depends(get_db)) -> dict:
        return view(document_id, load(document_id, db))

    @router.put("/documents/{document_id}/review")
    def save_review(document_id: str, body: ReviewRequest, db=Depends(get_db)) -> dict:
        document = load(document_id, db)
        schema = SCHEMAS[document["doc_type"]]
        current, revision = apply_review(document_id, document["extraction"])
        if body.base_revision != revision:
            raise HTTPException(409, "This document changed since you opened it. Reload it.")
        lines = body.data.get("line_items", [])
        if not isinstance(lines, list) or not all(isinstance(x, dict) for x in lines):
            raise HTTPException(422, "line_items must be a list of objects")
        if len(lines) != len(body.source_rows):
            raise HTTPException(422, "source_rows must have one entry per line item")
        try:
            new = schema.model_validate({**_blank_to_none(body.data),
                                         "line_items": [_blank_to_none(x) for x in lines]})
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise HTTPException(422, problems) from exc
        old = schema.model_validate(current["data"])
        _carry_metadata(new, old)
        for line, source in zip(new.line_items, body.source_rows):
            if source is not None and 0 <= source < len(old.line_items):
                _carry_metadata(line, old.line_items[source])
        if body.status == "approved":  # a person has verified every value
            for record in (new, *new.line_items):
                record.field_confidence = {}
        try:
            with closing(_connect()) as connection, connection:
                connection.execute(
                    "INSERT INTO reviews VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (document_id, revision + 1, new.model_dump_json(), body.status,
                     body.reviewer.strip(), body.note.strip(),
                     dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")))
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "Another save happened first. Reload it.") from exc
        db.update_review_status(
            document_id, "approved" if body.status == "approved" else "needs_review")
        return view(document_id, load(document_id, db))

    @router.get("/history")
    def history(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                db=Depends(get_db)) -> list[dict]:
        records = []
        for row in db.list_documents(limit, offset):
            document_id = row["id"]
            document = db.get_document(document_id)
            revisions = _revisions(document_id)
            summary = {k: v for k, v in row.items() if k not in ("extraction", "id")}
            summary.update(
                document_id=document_id,
                review_status=revisions[-1]["status"] if revisions else document["review_status"],
                revision=revisions[-1]["revision"] if revisions else 0,
                processing_seconds=document["extraction"].get("processing_seconds"))
            records.append(summary)
        return records

    return router
