"""FastAPI application wiring the pipeline together."""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.database import Database
from backend.extractor import (ConfigError, ExtractionError, create_client,
                               extract_invoice, extract_packing_list)
from backend.ocr_engine import OCREngine, OCRError
from backend.pdf_loader import PDFLoadError, load_pdf
from backend.reconciler import reconcile
from backend.review import apply_review, create_review_router
from backend.schemas import InvoiceExtraction, PackingListExtraction
from backend.validator import validate_invoice

load_dotenv()
logger = logging.getLogger("cargodoc")
MAX_BYTES = 10 * 1024 * 1024
ocr_lock = threading.Lock()  # PaddleOCR is not safe to share across threads
app = FastAPI(title="CargoDoc AI", version="0.2.0")


@lru_cache
def get_db() -> Database:
    return Database()


@lru_cache
def get_ocr() -> OCREngine:
    return OCREngine()


def get_client():
    return create_client()


def _error(status: int):
    async def handler(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=status, content={"detail": str(exc)})
    return handler


app.include_router(create_review_router(get_db))


for error, code in ((PDFLoadError, 422), (ExtractionError, 502),
                    (ConfigError, 503), (OCRError, 503)):
    app.add_exception_handler(error, _error(code))


@app.exception_handler(sqlite3.Error)
async def database_error(request: Request, exc: sqlite3.Error) -> JSONResponse:
    logger.error("Database error: %s", exc)
    return JSONResponse(status_code=500, content={"detail": "Database error"})


def _process(upload: UploadFile, doc_type: str, db, ocr, client) -> dict:
    started = time.perf_counter()
    name = Path((upload.filename or "").replace("\\", "/")).name
    if not name.lower().endswith(".pdf"):
        raise HTTPException(415, "Only .pdf files are accepted")
    data = upload.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "File is larger than 10 MB")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(415, "File content is not a PDF")
    # Windows can hold the PDF open briefly; do not fail the request over cleanup
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "upload.pdf"  # never use the client's filename on disk
        path.write_bytes(data)
        pages = load_pdf(path)
    if any(p.is_scanned for p in pages):
        with ocr_lock:
            pages = ocr.process_pages(pages)
    extract = extract_invoice if doc_type == "invoice" else extract_packing_list
    result = extract(pages, client=client)
    payload = result.model_dump(mode="json")
    review = bool(result.warnings)
    if doc_type == "invoice":
        report = validate_invoice(result.data)
        payload["validation"] = {**report.model_dump(mode="json"),
                                 "status": report.status.value}
        review = review or report.needs_review
    payload["processing_seconds"] = round(time.perf_counter() - started, 2)
    document_id = db.save_document(
        doc_type, name, hashlib.sha256(data).hexdigest(), len(pages), payload,
        "needs_review" if review else "pending")
    return {**db.get_document(document_id), "document_id": document_id}


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "gemini_key_configured": bool(os.getenv("GEMINI_API_KEY"))}


@app.post("/api/extract/invoice", status_code=201)
def upload_invoice(file: UploadFile = File(...), db=Depends(get_db),
                   ocr=Depends(get_ocr), client=Depends(get_client)) -> dict:
    return _process(file, "invoice", db, ocr, client)


@app.post("/api/extract/packing-list", status_code=201)
def upload_packing_list(file: UploadFile = File(...), db=Depends(get_db),
                        ocr=Depends(get_ocr), client=Depends(get_client)) -> dict:
    return _process(file, "packing_list", db, ocr, client)


class ReconcileRequest(BaseModel):
    invoice_id: str
    packing_list_id: str


def _load(db: Database, document_id: str, doc_type: str) -> dict:
    document = db.get_document(document_id)
    if document is None:
        raise HTTPException(404, f"Document not found: {document_id}")
    if document["doc_type"] != doc_type:
        raise HTTPException(422, f"Document {document_id} is not a {doc_type}")
    return document["extraction"]


def _load_current(db: Database, document_id: str, doc_type: str) -> tuple[dict, int]:
    """Latest human-reviewed version, or the original extraction if never reviewed."""
    return apply_review(document_id, _load(db, document_id, doc_type))


@app.post("/api/reconcile", status_code=201)
def reconcile_documents(body: ReconcileRequest, db=Depends(get_db)) -> dict:
    invoice, invoice_revision = _load_current(db, body.invoice_id, "invoice")
    packing, packing_revision = _load_current(db, body.packing_list_id, "packing_list")
    result = reconcile(InvoiceExtraction.model_validate(invoice["data"]),
                       PackingListExtraction.model_validate(packing["data"]))
    for label, document in (("Invoice", invoice), ("Packing list", packing)):
        if document["warnings"]:
            result.warnings.append(f"{label} has extraction warnings")
    if result.warnings and result.status == "matched":
        result.status = "needs_review"
    payload = result.model_dump(mode="json")
    payload["document_revisions"] = {"invoice": invoice_revision,
                                     "packing_list": packing_revision}
    record_id = db.save_reconciliation(
        body.invoice_id, body.packing_list_id, payload,
        "pending" if result.status == "matched" else "needs_review")
    return {"id": record_id, **payload}


@app.get("/api/documents")
def list_documents(limit: int = Query(50, ge=1, le=200),
                   offset: int = Query(0, ge=0), db=Depends(get_db)) -> list[dict]:
    return db.list_documents(limit, offset)


@app.get("/api/documents/{document_id}")
def get_document(document_id: str, db=Depends(get_db)) -> dict:
    document = db.get_document(document_id)
    if document is None:
        raise HTTPException(404, "Document not found")
    return {**document, "reconciliations": db.get_reconciliations(document_id)}
