"""Unit tests use a test double; the real model test is opt-in (RUN_PADDLE=1)."""
import os

import pymupdf
import pytest

from backend.ocr_engine import OCREngine
from backend.schemas import PageContent


def png(width=200, height=200):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), False)
    pix.clear_with(255)
    return pix.tobytes("png")


def page(**overrides):
    values = dict(page_number=1, width=100, height=100, is_scanned=True,
                  image_png=png(), image_scale=2.0)
    return PageContent(**{**values, **overrides})


def box(x, y):
    return [[x, y], [x + 40, y], [x + 40, y + 20], [x, y + 20]]


def test_order_scaling_and_confidence():
    lines = [("right", 0.99, box(100, 12)), ("below", 0.5, box(0, 60)),
             ("left", 0.9, box(0, 16))]
    original = page()
    result = OCREngine(lambda image: lines).process_page(original)
    assert [b.text for b in result.text_blocks] == ["left", "right", "below"]
    assert result.text_blocks[0].bbox == (0, 8, 20, 18)
    assert result.text_blocks[2].confidence == 0.5
    assert any("low-confidence" in w for w in result.warnings)
    assert original.text_blocks == [] and not original.ocr_applied


def test_digital_page_skips_ocr():
    def fail(image):
        raise AssertionError("OCR must not run")
    digital = page(is_scanned=False)
    assert OCREngine(fail).process_page(digital) is digital


@pytest.mark.parametrize("overrides", [{"image_png": None}, {"image_png": b"broken"}])
def test_bad_image_is_flagged(overrides):
    result = OCREngine(lambda image: []).process_page(page(**overrides))
    assert result.warnings and not result.ocr_applied


def test_empty_result_is_flagged():
    result = OCREngine(lambda image: []).process_page(page())
    assert "no text" in result.warnings[0]


@pytest.mark.skipif(os.getenv("RUN_PADDLE") != "1", reason="set RUN_PADDLE=1")
def test_real_paddleocr():
    doc = pymupdf.open()
    source = doc.new_page(width=400, height=200)
    source.insert_text((40, 100), "INVOICE 12345", fontsize=32)
    pix = source.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
    result = OCREngine().process_page(
        page(width=400, height=200, image_png=pix.tobytes("png")))
    assert "12345" in result.text, result.warnings