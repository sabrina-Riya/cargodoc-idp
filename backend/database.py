"""SQLite storage. One short-lived connection per operation."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

REVIEW_STATUSES = {"pending", "needs_review", "approved", "rejected"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  id TEXT PRIMARY KEY, doc_type TEXT NOT NULL CHECK (doc_type IN ('invoice','packing_list')),
  filename TEXT NOT NULL, sha256 TEXT NOT NULL, page_count INTEGER NOT NULL,
  extraction TEXT NOT NULL, review_status TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reconciliations (
  id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL REFERENCES documents(id),
  packing_id TEXT NOT NULL REFERENCES documents(id), result TEXT NOT NULL,
  review_status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check(status: str) -> None:
    if status not in REVIEW_STATUSES:
        raise ValueError(f"Unknown review status: {status}")


class Database:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = str(path or os.getenv("CARGODOC_DB") or "cargodoc.db")
        with self._connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:  # commit or roll back
                yield connection
        finally:
            connection.close()

    def save_document(self, doc_type: str, filename: str, sha256: str, page_count: int,
                      extraction: dict[str, Any], review_status: str = "pending") -> str:
        _check(review_status)
        new_id, now = str(uuid.uuid4()), _now()
        with self._connect() as db:
            db.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?)",
                       (new_id, doc_type, filename, sha256, page_count,
                        json.dumps(extraction), review_status, now, now))
        return new_id

    def get_document(self, document_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
        if row is None:
            return None
        return {**dict(row), "extraction": json.loads(row["extraction"])}

    def list_documents(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT id, doc_type, filename, review_status, created_at FROM documents "
                "ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
        return [dict(r) for r in rows]

    def save_reconciliation(self, invoice_id: str, packing_id: str,
                            result: dict[str, Any], review_status: str = "pending") -> str:
        _check(review_status)
        new_id, now = str(uuid.uuid4()), _now()
        with self._connect() as db:
            db.execute("INSERT INTO reconciliations VALUES (?,?,?,?,?,?,?)",
                       (new_id, invoice_id, packing_id, json.dumps(result),
                        review_status, now, now))
        return new_id

    def get_reconciliations(self, document_id: str) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM reconciliations WHERE invoice_id=? OR packing_id=? "
                "ORDER BY created_at DESC", (document_id, document_id)).fetchall()
        return [{**dict(r), "result": json.loads(r["result"])} for r in rows]

    def update_review_status(self, record_id: str, status: str,
                             table: str = "documents") -> bool:
        _check(status)
        if table not in ("documents", "reconciliations"):
            raise ValueError("Unknown table")
        with self._connect() as db:
            cursor = db.execute(
                f"UPDATE {table} SET review_status=?, updated_at=? WHERE id=?",
                (status, _now(), record_id))
        return cursor.rowcount == 1