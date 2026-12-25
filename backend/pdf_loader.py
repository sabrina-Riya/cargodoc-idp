"""Load a PDF into PageContent objects, rendering likely scanned pages."""
from __future__ import annotations

import math
from pathlib import Path

import pymupdf

from backend.schemas import PageContent, TextBlock

MIN_CHARS = 20
SCAN_COVERAGE = 0.8
SCAN_MAX_CHARS = 200
MAX_PIXELS = 25_000_000


class PDFLoadError(Exception):
    """The file cannot be processed."""


def is_likely_scanned(text: str, image_coverage: float, has_drawings: bool) -> bool:
    chars = sum(c.isalnum() for c in text)
    if text and text.count("\ufffd") / len(text) > 0.1:
        return True  # broken font encoding
    if chars < MIN_CHARS and (image_coverage > 0 or has_drawings):
        return True
    return image_coverage >= SCAN_COVERAGE and chars < SCAN_MAX_CHARS


def _digital_blocks(page: pymupdf.Page) -> list[TextBlock]:
    blocks = []
    for block in page.get_text("dict", sort=True)["blocks"]:
        for line in block.get("lines", []):
            text = "".join(span["text"] for span in line["spans"]).strip()
            if text:
                # Match the rotated coordinates of the rendered page
                rect = pymupdf.Rect(line["bbox"]) * page.rotation_matrix
                blocks.append(TextBlock(text=text, bbox=tuple(rect), source="digital"))
    return blocks


def _image_coverage(page: pymupdf.Page) -> float:
    area = abs(page.rect)
    covered = 0.0
    for info in page.get_image_info():
        rect = pymupdf.Rect(info["bbox"]) * page.rotation_matrix
        covered += abs(rect & page.rect)
    return min(covered / area, 1.0) if area else 0.0


def _load_page(page: pymupdf.Page, dpi: int) -> PageContent:
    blocks = _digital_blocks(page)
    text = "\n".join(b.text for b in blocks)
    coverage = _image_coverage(page)
    # get_drawings() is only needed when there is little text and no image
    drawings = not coverage and len(text) < MIN_CHARS * 2 and bool(page.get_drawings())
    result = PageContent(
        page_number=page.number + 1, width=page.rect.width, height=page.rect.height,
        is_scanned=is_likely_scanned(text, coverage, drawings), text_blocks=blocks,
    )
    if result.is_scanned:
        area = page.rect.width * page.rect.height
        scale = min(dpi / 72, math.sqrt(MAX_PIXELS / area))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False,
                              colorspace=pymupdf.csRGB)
        result.image_png = pix.tobytes("png")
        result.image_scale = scale
    return result


def load_pdf(path: str | Path, dpi: int = 200, max_pages: int = 50) -> list[PageContent]:
    path = Path(path)
    if not 72 <= dpi <= 600:
        raise ValueError("dpi must be between 72 and 600")
    if not path.is_file():
        raise PDFLoadError(f"File not found: {path.name}")
    try:
        with pymupdf.open(path) as doc:
            if not doc.is_pdf:
                raise PDFLoadError("File is not a PDF")
            if doc.needs_pass:
                raise PDFLoadError("PDF is password protected")
            if not 0 < doc.page_count <= max_pages:
                raise PDFLoadError(f"PDF must have 1 to {max_pages} pages")
            return [_load_page(page, dpi) for page in doc]
    except PDFLoadError:
        raise
    except Exception as exc:
        raise PDFLoadError(f"Could not read PDF: {exc}") from exc