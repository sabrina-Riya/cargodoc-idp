import pymupdf
import pytest

from backend.pdf_loader import PDFLoadError, load_pdf

TEXT = "Commercial Invoice INV-1001 for ocean freight cargo"


def save(tmp_path, doc, **kwargs):
    path = tmp_path / "test.pdf"
    doc.save(path, **kwargs)
    return path


def image_page(doc):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), False)
    pix.clear_with(128)
    page = doc.new_page()
    page.insert_image(page.rect, pixmap=pix)


def test_mixed_document(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), TEXT)
    image_page(doc)
    doc.new_page()  # blank
    digital, scanned, blank = load_pdf(save(tmp_path, doc), dpi=100)
    assert not digital.is_scanned and digital.text == TEXT
    assert digital.image_png is None
    assert scanned.is_scanned and scanned.image_png.startswith(b"\x89PNG")
    assert scanned.image_scale == pytest.approx(100 / 72)
    assert not blank.is_scanned and blank.text_blocks == []


@pytest.mark.parametrize("content", [None, b"not a pdf"])
def test_missing_or_corrupt(tmp_path, content):
    path = tmp_path / "bad.pdf"
    if content:
        path.write_bytes(content)
    with pytest.raises(PDFLoadError):
        load_pdf(path)


def test_encrypted(tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    path = save(tmp_path, doc, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                user_pw="secret", owner_pw="owner")
    with pytest.raises(PDFLoadError, match="password"):
        load_pdf(path)


def test_invalid_dpi(tmp_path):
    with pytest.raises(ValueError):
        load_pdf(tmp_path / "x.pdf", dpi=10)