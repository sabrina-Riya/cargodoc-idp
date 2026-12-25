# CargoDoc AI: Project Guide (Batches 1 and 2)

## Architecture
    PDF -> pdf_loader.load_pdf      -> list[PageContent]
        -> ocr_engine.process_pages -> list[PageContent] (scanned pages filled)
        -> extractor (Gemini)       -> InvoiceExtraction | PackingListExtraction
        -> validator.validate_invoice -> ValidationReport
`schemas.py` defines the contracts shared by all stages.

## Integration
```python
from backend.pdf_loader import load_pdf
from backend.ocr_engine import OCREngine

engine = OCREngine()  # create once per process
pages = engine.process_pages(load_pdf("invoice.pdf"))
for page in pages:
    print(page.page_number, page.text, page.warnings)
```
The extractor takes `pages` and returns an extraction model:
```python
from backend.validator import validate_invoice
report = validate_invoice(extraction)  # extraction: InvoiceExtraction
print(report.status, report.needs_review)
```

## Extractor rules
- Unknown values are None. Never guess.
- Pass amounts as clean strings ("1234.50"), with separators and symbols removed.
- `field_confidence` keys are field names, values 0 to 1.
- Carry page warnings through to the reviewer; the validator does not see them.

## Policies
- Coordinates: PDF points, top-left origin, rotation applied.
- Rounding: half-up to the currency's decimals (listed exceptions, otherwise 2).
- One minor unit off: uncertain. More: fail.
- Confidence below 0.80 turns a pass into uncertain. No confidence given is not penalised.
- Missing freight or discount counts as not stated. Missing tax is uncertain.

## Known limits
- Scan detection is heuristic. A scan with a long (possibly poor) hidden text layer is
  treated as digital; so is a text page that also holds a smaller scanned table.
- Reading order is row-based: multiple columns are interleaved, heavy skew may split rows.
- Packing list totals and weights are not validated.
- OCR defaults to English.
- Uploads need size limits and sandboxing before this is exposed publicly.

## Security and licensing
- GEMINI_API_KEY is read from the environment or .env, and is never stored in SQLite.
- PyMuPDF is AGPL or commercially licensed. Check this before distributing the product.

## Setup and test (Python 3.10 to 3.12 recommended)
    python -m venv .venv
    source .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python -m pytest -q
    RUN_PADDLE=1 python -m pytest tests/test_ocr.py -q   # downloads models on first run
PowerShell: `$env:RUN_PADDLE="1"; python -m pytest tests/test_ocr.py -q`

## Batch 2
- extractor.py: page text (not images) -> Gemini -> checked ExtractionResult. Unconfirmed
  values get confidence 0.5. Grounding shows a value is printed, not that it is in the right field.
- reconciler.py: exact code, then exact description. Fuzzy candidates always go to review.
  Rules live in MatchingConfig.
- database.py: `documents` and `reconciliations` tables; `update_review_status` (no endpoint yet).
- main.py: health, two uploads, reconcile, list, get (includes reconciliations).

## Run (PowerShell)
    Copy-Item .env.example .env
    notepad .env
    uvicorn backend.main:app --reload
    curl.exe -F "file=@C:\docs\invoice.pdf" http://127.0.0.1:8000/api/extract/invoice

## Before any deployment
No authentication or rate limiting yet. Keep the server on 127.0.0.1. Document text is sent
to Google, and extracted data is stored unencrypted. Check data terms before using real shipments.