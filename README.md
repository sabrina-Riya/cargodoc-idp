# CargoDoc AI

Extracts data from commercial invoices and packing lists, checks the arithmetic, compares the
two documents, and lets a person correct and approve the result.

## Problem
Logistics staff compare invoices with packing lists by hand. A short shipment, a wrong product
code or an incorrect total is easy to miss and costly to find later.

## Objectives
- Turn PDF documents, digital or scanned, into structured data.
- Never invent missing values; show uncertainty to the reviewer.
- Check arithmetic and matching with deterministic code, not a language model.
- Keep the original extraction and every human correction.
- Measure quality against manually verified ground truth.

## Architecture
```mermaid
flowchart LR
  U[Reviewer] --> UI[Streamlit dashboard]
  UI -->|HTTP| API[FastAPI]
  API --> L[PDF loader<br/>PyMuPDF]
  L -->|scanned pages| O[PaddleOCR]
  L --> E[Extractor]
  O --> E
  E <-->|page text| G[Gemini API]
  E --> V[Validator]
  V --> DB[(SQLite documents)]
  API --> R[Reconciler]
  API --> H[Review] --> RDB[(SQLite reviews)]
  R --> DB
```

## Technology
Python 3.10 to 3.12, FastAPI, Pydantic v2, PyMuPDF, PaddleOCR, Google Gemini, SQLite,
Streamlit, pandas, pytest, Docker.

## Processing stages and data flow
1. **Upload.** `.pdf` extension, `%PDF-` header and a 10 MB limit are checked. The file is
   written to a temporary folder under a fixed name and then removed.
2. **Load.** PyMuPDF reads text blocks with positions and flags pages that look scanned.
3. **OCR.** If any page is scanned, PaddleOCR fills in its text. OCR runs one request at a time.
4. **Extract.** Page text (not images) goes to Gemini. The reply is checked against the schema
   and the page text; unconfirmed values get confidence 0.5.
5. **Validate** (invoices). Line totals, subtotal and total are checked with `Decimal`. Results
   are `pass`, `fail` or `uncertain`.
6. **Reconcile.** Unique exact product code, then unique exact description. Split rows are
   added together. Similar names are only suggested for human review.
7. **Review.** Corrections are saved as new revisions. Reconciliation uses the latest one.
8. **Export.** The dashboard builds JSON and CSV from the saved data.

## API
Interactive documentation: http://127.0.0.1:8000/docs

| Method and path | Input | Returns |
|---|---|---|
| `GET /api/health` | | status, whether the Gemini key is set |
| `POST /api/extract/invoice` | multipart `file` | 201, stored document with `document_id` |
| `POST /api/extract/packing-list` | multipart `file` | 201, stored document with `document_id` |
| `POST /api/reconcile` | `{"invoice_id", "packing_list_id"}` | 201, `status`, `lines`, `reference_issues`, `warnings`, `document_revisions` |
| `GET /api/documents` | `limit`, `offset` | document list |
| `GET /api/documents/{id}` | | original extraction and saved reconciliations |
| `GET /api/documents/{id}/review` | | latest data, validation, uncertain fields, review log |
| `PUT /api/documents/{id}/review` | `data`, `source_rows`, `status` (`reviewed` or `approved`), `base_revision`, `reviewer`, `note` | the new revision |
| `GET /api/history` | `limit`, `offset` | documents with review status and processing time |

Errors: 404 unknown document, 409 outdated revision, 413 too large, 415 not a PDF,
422 invalid data or unreadable PDF, 500 database, 502 extraction, 503 configuration or OCR.

## Installation
```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pip install "streamlit[pdf]" requests pandas httpx
```

## Configuration
Put secrets in `.env` (never commit it).

| Variable | Purpose | Default |
|---|---|---|
| `GEMINI_API_KEY` | Extraction | required |
| `CARGODOC_DB` | Main database | `cargodoc.db` |
| `CARGODOC_REVIEW_DB` | Review revisions | `cargodoc_reviews.db` |
| `CARGODOC_API_URL` | Where the dashboard finds the API (set in the shell) | `http://127.0.0.1:8000` |

## Run
Two terminals, from the project root:
```bash
uvicorn backend.main:app --reload
streamlit run frontend/app.py --server.address 127.0.0.1
```
Local Dashboard: `http://localhost:8501` | Live Deployment: [https://onrender.com](https://onrender.com)

## Docker
```bash
docker build -t cargodoc .
docker run --init --rm --env-file .env -v cargodoc-data:/data --memory 4g \
  -p 127.0.0.1:8501:8501 -p 127.0.0.1:8000:8000 cargodoc
```
(PowerShell: put the command on one line.) In `.env`, write values without quotes, because
`--env-file` keeps them.

- **Models:** PaddleOCR downloads models on first use, so the first scanned document needs
  internet access and takes longer. The `cargodoc-data` volume keeps them.
- **Memory:** 4 GB above is a cautious starting point, not a measurement. Run `docker stats`
  while processing your largest scanned PDF and set the limit from that. Each extra API worker
  loads its own OCR models.
- **Disk:** PaddlePaddle makes the image large.
- **CPU:** this is a CPU image. On Apple Silicon, add `--platform linux/amd64` to both commands
  if PaddlePaddle fails to install; emulation is slow.
- The image has no authentication. Do not expose its ports to a network.

## Tests
```bash
python -m pytest -v
```
PowerShell, for the real OCR test (downloads models): `$env:RUN_PADDLE="1"; python -m pytest tests/test_ocr.py -v`

## Evaluation
```bash
python -m backend.evaluate          # options: --samples --truth --out --delay
```
This calls Gemini once per document. It writes `evaluation/results/report.json` and
`documents.csv`, and does not touch your history.

```
sample_docs/invoice_001.pdf
sample_docs/packing_001.pdf
evaluation/ground_truth/invoice_001.json
evaluation/ground_truth/packing_001.json
evaluation/ground_truth/pairs.json
```
Ground-truth format (an illustration of the layout; type your own values from each document):
```json
{"doc_type": "invoice", "scanned": false, "expected_validation": "pass",
 "fields": {"invoice_number": "INV-001", "currency": "USD", "incoterms": null},
 "line_items": [{"description": "Product A", "quantity": "100", "unit_price": "2.50",
                 "line_total": "250.00"}]}
```
`pairs.json`:
```json
[{"invoice": "invoice_001", "packing_list": "packing_001", "expected_status": "mismatch",
  "expected_issues": [{"type": "quantity_mismatch", "description": "Product B"}]}]
```
- Field names are those in `backend/schemas.py`. Only listed fields are scored; use `null` for
  a value the document does not show.
- Include `invoice_number` and the packing list's `invoice_reference`, or the pair cannot be
  matched by reference.
- Statuses: `matched`, `mismatch`, `needs_review`. Issue types are those in
  `backend/reconciler.py`. `low_confidence` is not scored.
- `expected_validation` is `pass`, `fail` or `uncertain`. A missing tax amount is `uncertain`.
- Write expected answers from the documents, before looking at the system's output.

| Metric | Definition |
|---|---|
| Field accuracy | correct listed header fields / listed header fields |
| Accuracy on present values | the same, ignoring fields expected to be `null` |
| Row precision, recall, F1 | a row counts only if every listed cell is correct |
| Cell accuracy | correct line cells / listed line cells |
| Product and quantity accuracy | rows with correct description and quantity |
| Reconciliation status accuracy | pairs with the expected overall status |
| Issue precision and recall | matched on issue type and product description |
| Anomaly detection rate | invoices expected to `fail` that did |
| False alarm rate | invoices expected to `pass` that failed |
| Latency | time per successful upload request: mean, median, p95, max |
| Failure rate | documents with no result / documents attempted |

Reconciliation and arithmetic are reported twice: with **ground-truth input** (tests the rules
alone) and **end to end** (includes extraction errors). Failed documents count as wrong in the
end-to-end figures. Text comparison ignores case and extra spaces. The first OCR document
includes model loading. A metric with nothing to measure is `null`.

Aim for 10 to 20 pairs, mixing digital and scanned, including correct shipments and deliberate
errors. Results on synthetic documents say little about real-world accuracy, so state the mix.

## Results
Not yet measured. Fill in from `report.json`, with the date and dataset.

| Metric | Result |
|---|---|
| Dataset (pairs, digital, scanned, source) | |
| Field accuracy | |
| Line-item F1 | |
| Reconciliation status accuracy (end to end) | |
| Anomaly detection / false alarm rate | |
| Median / p95 latency | |
| Failure rate | |

## Screenshots
To be added from the running application, using synthetic documents only. Save them in
`docs/screenshots/`: upload view, review view with highlights, reconciliation, history.

## Live Demo & Screenshots

**Live Application:** [https://onrender.com](https://onrender.com) *(Free tier may take ~30s to wake on first load)*

### reconciliation.png
![reconciliation.png](screenshots/reconciliation.png.png)

### review
![review](screenshots/review)

### upload.png
![upload.png](screenshots/upload.png.png)

## Security
- No authentication, authorisation or rate limiting. Run on your own machine only.
- A web page open in your browser could send uploads to the local API and use your Gemini quota.
- The 10 MB limit is checked after the request is received, and the API layer sets no page limit.
- Document text is sent to Google. Extracted data is stored unencrypted.
- PyMuPDF is AGPL or commercially licensed. Check this before choosing a licence.

## Limitations
- Scan detection is heuristic; a poor hidden text layer is treated as digital.
- Reading order is row-based, so multi-column layouts can interleave. OCR defaults to English.
- A value found on the page may still be in the wrong field.
- Packing list totals and weights are not validated.
- Original PDFs are not kept, and reviewer names are not verified.
- One-process SQLite design; not intended for concurrent production use.
- Dependency versions should be pinned for reproducible builds.

## Future work
Authentication and roles, a background job queue, page limits, original-file storage with
retention rules, source highlighting on the PDF, more languages, PostgreSQL, CI.


