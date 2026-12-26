"""--ocr: a text layer for scanned PDFs."""
import shutil

import pymupdf
import pytest

from conv.backends import ConversionError, Options, text
from conv.cli import main
from conv.engine import plan
from conv.router import Router
from conv.system import find

from test_options import Tool

real = pytest.mark.skipif(not (find("ocrmypdf") and find("tesseract")), reason="needs ocrmypdf and tesseract")
PICS = Tool("pics", [("png", "pdf", 1), ("pdf", "txt", 1)])
OCR = Tool("ocr", [], takes=("ocr",))


def route(tmp_path, name, target, tools=(PICS, OCR), **opts):
    f = tmp_path / name
    f.write_bytes(b"x")
    return [(e.src, e.dst, e.backend.name) for e in plan(Router(list(tools)), f, target, Options(ocr=True, **opts))]


def test_ocr_is_the_last_step(tmp_path):
    assert route(tmp_path, "a.pdf", "pdf") == [("pdf", "pdf", "ocr")]
    assert route(tmp_path, "a.png", "PDF") == [("png", "pdf", "pics"), ("pdf", "pdf", "ocr")]


def test_ocr_refusals(tmp_path):
    with pytest.raises(ConversionError, match="needs -t pdf"):
        route(tmp_path, "a.pdf", "txt")
    with pytest.raises(ConversionError, match="needs ocrmypdf and Tesseract"):
        route(tmp_path, "a.pdf", "pdf", tools=[PICS])
    with pytest.raises(ConversionError, match="--quality does nothing"):
        route(tmp_path, "a.png", "pdf", quality=50)
    f = tmp_path / "a.pdf"
    with pytest.raises(ConversionError, match="already a .pdf"):
        plan(Router([PICS, OCR]), f, "pdf", Options())


def test_ocrmypdf_command_and_errors(tmp_path, monkeypatch):
    src, dst, seen = tmp_path / "a.pdf", tmp_path / "b.pdf", {}
    src.write_bytes(b"x")
    monkeypatch.setattr(text, "find", lambda n: f"/opt/{n}/{n}")

    def run(cmd, opts, env=None):
        seen.update(cmd=[str(c) for c in cmd], env=env)
        shutil.copy(src, dst)
    monkeypatch.setattr(text, "run", run)
    text.OcrMyPdf().convert(src, dst, Options(extra={"lang": "eng+fil", "threads": 3}))
    cmd = seen["cmd"]
    assert cmd[-2:] == [str(src), str(dst)] and "--skip-text" in cmd
    assert cmd[cmd.index("-l") + 1] == "eng+fil" and cmd[cmd.index("--jobs") + 1] == "3"
    assert "tesseract" in seen["env"]["PATH"]

    def locked(*a, **k):
        e = ConversionError("ocrmypdf failed: EncryptedPdfError")
        e.returncode = 8
        raise e
    monkeypatch.setattr(text, "run", locked)
    with pytest.raises(ConversionError, match="password-protected"):
        text.OcrMyPdf().convert(src, dst, Options())


@real
def test_scan_becomes_searchable(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CONV_NO_UPDATE_CHECK", "1")
    with pymupdf.open() as d:
        d.new_page(width=400, height=200).insert_text((40, 100), "Scanned words", fontsize=28)
        d[0].get_pixmap(dpi=200).save(tmp_path / "p.png")
    src = tmp_path / "scan.pdf"
    with pymupdf.open() as d:
        d.new_page().insert_image((50, 50, 450, 250), filename=tmp_path / "p.png")
        d.new_page().insert_text((72, 72), "typed page")
        d.save(src)
    before = src.read_bytes()
    assert main([str(src), "-t", "pdf", "--ocr"]) == 1                       # never over the original
    assert src.read_bytes() == before
    assert main([str(src), "-t", "pdf", "--ocr", "-o", str(tmp_path / "out")]) == 0
    with pymupdf.open(tmp_path / "out/scan.pdf") as d:
        assert "Scanned words" in d[0].get_text() and d[1].get_text().strip() == "typed page"
    assert main([str(src), "-t", "pdf", "--ocr", "--lang", "xxx", "-o", str(tmp_path / "o2")]) == 1
    assert "no language data for --lang xxx" in capsys.readouterr().err
