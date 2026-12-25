# CargoDoc AI: Project Guide

Setup, API, Docker and evaluation are in `README.md`. This file covers design, checks before
publishing, and how to present the project.

## Architecture
    PDF -> pdf_loader.load_pdf          -> list[PageContent]
        -> ocr_engine.process_pages     -> scanned pages filled
        -> extractor (Gemini)           -> InvoiceExtraction | PackingListExtraction
        -> validator.validate_invoice   -> ValidationReport (invoices)
        -> database                     -> documents
    review.py       -> revisions of corrected data
    reconciler.py   -> compares the latest invoice and packing list
    frontend/app.py -> HTTP only; no extraction, matching or validation logic

## Files
| File | Role |
|---|---|
| `backend/schemas.py` | Shared Pydantic contracts; unknown fields rejected |
| `backend/pdf_loader.py` | PDF text, positions, scan detection |
| `backend/ocr_engine.py` | PaddleOCR for scanned pages |
| `backend/extractor.py` | Gemini extraction with grounding checks |
| `backend/validator.py` | Decimal arithmetic checks |
| `backend/reconciler.py` | Matching rules (`MatchingConfig`) |
| `backend/database.py` | `documents` and `reconciliations` tables |
| `backend/review.py` | Review, approval and history endpoints |
| `backend/main.py` | API wiring and upload checks |
| `backend/evaluate.py` | Metrics against ground truth |
| `frontend/app.py` | Dashboard |
| `tests/` | Automated tests |

## Policies
- Coordinates: PDF points, top-left origin, rotation applied.
- Unknown values are None. Never guess. Amounts are clean strings ("1234.50").
- Rounding: half-up to the currency's decimals (listed exceptions, otherwise 2).
- One minor unit off: uncertain. More: fail.
- Confidence below 0.80 turns a pass into uncertain. No confidence given is not penalised.
- Missing freight or discount counts as not stated. Missing tax is uncertain.
- Extractor page warnings must reach the reviewer; the validator does not see them.

## Review rules
- The original extraction is never changed; each save is a revision in the review database.
- A changed value loses its confidence score and source block.
- Approval means a person checked the whole document: it clears confidence flags and
  extraction warnings for later reconciliations. "Reviewed" keeps them.
- The main database has no "reviewed" status, so it stores `needs_review`.
- A save based on an old revision is rejected with 409.

## Manual checklist before publishing
Application
- [ ] `python -m pytest -v` passes on your machine.
- [ ] OCR test passes with `RUN_PADDLE=1`.
- [ ] Digital and scanned invoice and packing list extract with your real Gemini key.
- [ ] Both PDFs preview; extracted values agree with them.
- [ ] A short quantity, a missing product, an extra product and a wrong total are all flagged.
- [ ] Correct a value, save, restart the backend: the correction is still there.
- [ ] Approve both documents and reconcile again.
- [ ] Open a document from History and re-attach its PDF.
- [ ] JSON and both kinds of CSV open correctly.
- [ ] A non-PDF, a file over 10 MB, a damaged PDF, a missing API key and a stopped
      backend each show a readable message.
- [ ] A narrow browser window is still usable.

Docker
- [ ] Image builds; container reports healthy.
- [ ] A scanned PDF processes; note peak memory from `docker stats`.
- [ ] Data and models survive a container restart.

Evaluation
- [ ] Ground truth written from the documents by hand.
- [ ] Every `dataset_errors` entry resolved; results copied into README with date and dataset.

Repository
- [ ] `git status` shows no `.env`, database or real document before `git add .`.
- [ ] `git ls-files .env "*.db"` prints nothing. If it prints a file, run `git rm --cached <file>`.
- [ ] If a key was ever committed, revoke it; removing the file leaves it in history.
- [ ] Only synthetic or openly licensed documents in `sample_docs/`.
- [ ] Screenshots show no real data.
- [ ] `requirements.txt` includes `streamlit[pdf]`, `requests`, `pandas`, `httpx`; pin versions.
- [ ] A licence is chosen with PyMuPDF's terms in mind.
- [ ] A fresh clone installs and runs by following README.

## Presenting it in an interview
**Thirty seconds:** "CargoDoc reads invoices and packing lists, checks the arithmetic, finds
shipment discrepancies and puts a person in control of the result."

**Demo (about three minutes):** upload a pair with one short quantity; show the highlight;
open the PDF beside the values; correct a deliberate extraction error if one occurred; approve;
reconcile again; export. Have screenshots ready in case the API is unavailable.

**Decisions to explain**
| Question | Answer |
|---|---|
| Why not let the model compare the documents? | Rules are repeatable, testable and explainable |
| How do you limit hallucination? | Schema checks, grounding against page text, confidence, human review |
| Why `Decimal`? | Binary floating point misrounds money |
| Why is fuzzy matching never automatic? | M8 and M10 bolts look alike and are different goods |
| Why revisions? | Audit trail, and extraction errors stay measurable |
| Why two evaluation modes? | They separate rule errors from extraction errors |
| What would you change for production? | Authentication, job queue, PostgreSQL, file retention, monitoring |

Quote only numbers from your own report, with the dataset size. Say what is untested.
Be ready to open `reconciler.py` and walk through one match, and say honestly how you used
AI assistance and what you verified yourself.
