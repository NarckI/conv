import pytest
from pdf2doc.convert import ConversionError, convert


def test_rejects_non_pdf(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("hi")
    with pytest.raises(ConversionError):
        convert(f, "docx")


def test_rejects_bad_format(tmp_path):
    f = tmp_path / "a.pdf"
    f.write_bytes(b"%PDF-1.4")
    with pytest.raises(ConversionError):
        convert(f, "rtf")
