"""PaddleOCR 3.x wrapper. Only pages marked is_scanned are processed."""
from __future__ import annotations

from statistics import median
from typing import Callable, Iterable, Optional, Sequence

import numpy as np
import pymupdf

from backend.schemas import PageContent, TextBlock

# (text, confidence, polygon of pixel points)
RawLine = tuple[str, float, Sequence[Sequence[float]]]
Recognizer = Callable[[np.ndarray], Iterable[RawLine]]
LOW_CONFIDENCE = 0.7


class OCRError(Exception):
    """OCR cannot run."""


def sort_reading_order(blocks: list[TextBlock]) -> list[TextBlock]:
    """Group boxes into visual rows (top to bottom), then sort each left to right."""
    if not blocks:
        return []
    tolerance = 0.5 * median(b.bbox[3] - b.bbox[1] for b in blocks)

    def center(b: TextBlock) -> float:
        return (b.bbox[1] + b.bbox[3]) / 2

    rows: list[list[TextBlock]] = []
    for block in sorted(blocks, key=center):
        # Compare with the row's first box so a skewed chain cannot merge rows
        if rows and center(block) - center(rows[-1][0]) <= tolerance:
            rows[-1].append(block)
        else:
            rows.append([block])
    return [b for row in rows for b in sorted(row, key=lambda b: b.bbox[0])]


def _paddle_recognizer(lang: str) -> Recognizer:
    try:
        from paddleocr import PaddleOCR
        model = PaddleOCR(
            lang=lang,
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,  # keeps boxes aligned with our image
            use_textline_orientation=True,
            enable_mkldnn=False,  # avoids CPU errors in some Paddle releases
        )
    except Exception as exc:
        raise OCRError(f"Could not initialise PaddleOCR: {exc}") from exc

    def recognize(image: np.ndarray) -> list[RawLine]:
        lines: list[RawLine] = []
        for res in model.predict(image):
            lines.extend(zip(res["rec_texts"], res["rec_scores"], res["rec_polys"]))
        return lines

    return recognize


def _decode_png(data: bytes) -> np.ndarray:
    pix = pymupdf.Pixmap(data)
    if pix.n != 3:
        raise ValueError("expected an RGB image")
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return rgb[:, :, ::-1].copy()  # PaddleOCR expects BGR


class OCREngine:
    def __init__(self, recognizer: Optional[Recognizer] = None, lang: str = "en") -> None:
        self._recognizer = recognizer
        self._lang = lang

    def process_page(self, page: PageContent) -> PageContent:
        """Return a new page; the input is not modified."""
        if not page.is_scanned or page.ocr_applied:
            return page
        result = page.model_copy(deep=True)
        if not page.image_png or not page.image_scale:
            result.warnings.append("OCR skipped: page image is missing")
            return result
        if self._recognizer is None:
            self._recognizer = _paddle_recognizer(self._lang)  # slow, so load once
        try:
            blocks = []
            for text, score, poly in self._recognizer(_decode_png(page.image_png)):
                if not str(text).strip():
                    continue
                points = np.asarray(poly, dtype=float) / page.image_scale
                (x0, y0), (x1, y1) = points.min(axis=0), points.max(axis=0)
                blocks.append(TextBlock(
                    text=str(text), source="ocr", confidence=float(score),
                    bbox=(float(x0), float(y0), float(x1), float(y1))))
        except Exception as exc:
            result.warnings.append(f"OCR failed: {exc}")
            return result
        result.ocr_applied = True
        if not blocks:
            result.warnings.append("OCR found no text; review this page")
            return result
        # OCR replaces any sparse digital text to avoid duplicates
        result.text_blocks = sort_reading_order(blocks)
        low = sum(b.confidence < LOW_CONFIDENCE for b in blocks)
        if low:
            result.warnings.append(f"{low} low-confidence OCR line(s)")
        return result

    def process_pages(self, pages: list[PageContent]) -> list[PageContent]:
        return [self.process_page(page) for page in pages]