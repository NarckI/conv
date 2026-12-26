"""The calibre backend. Most tests use a fake ebook-convert that is as strict as the documented command line
(https://manual.calibre-ebook.com/generated/en/ebook-convert.html); the last ones need the real one."""
import os
import sys
import zipfile

import pytest

from conv.backends import text
from conv.backends import ConversionError, Options
from conv.cli import main
from conv.router import Router
from conv.system import find

posix = pytest.mark.skipif(os.name == "nt", reason="the fake is a script")
real = pytest.mark.skipif(not find("ebook-convert"), reason="needs calibre")

# From the "What formats does calibre support conversion to/from?" answer of calibre's FAQ
READS = set("azw azw3 azw4 cbz cbr cb7 cbc chm djvu docx epub fb2 fbz html htmlz kepub lit lrf md markdown mobi odt pdf prc "
            "pdb pml rb rtf snb tcr textile txt txtz".split())
WRITES = set("azw3 epub docx fb2 htmlz kepub oeb lit lrf mobi pdb pmlz rb pdf rtf snb tcr txt txtz zip".split())

FAKE = f"""#!{sys.executable}
import os, sys
args = sys.argv[1:]
if len(args) < 2 or args[0].startswith("-") or args[1].startswith("-"):
    sys.exit("You must specify the input AND output files")
if len(args) > 2:
    sys.exit("options conv does not use: " + " ".join(args[2:]))
src, dst = args
ext = lambda p: os.path.splitext(p)[1][1:].lower()      # calibre ignores case too
if not os.access(src, os.R_OK):
    sys.exit("Cannot read from " + src)
if ext(src) not in {sorted(READS)}:
    sys.exit("ValueError: No plugin to handle input format: " + ext(src))
if ext(dst) not in {sorted(WRITES)}:
    sys.exit("ValueError: No plugin to handle output format: " + ext(dst))
data = open(src).read()
if data == "bad":
    print("InputFormatPlugin running")
    print("Traceback", file=sys.stderr)
    sys.exit("ValueError: this book is damaged")
if data != "nothing":
    open(dst, "w").write(ext(src) + " to " + ext(dst) + ": " + data)
print("Output saved to", dst)
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    exe = tmp_path / "bin" / "ebook-convert"
    exe.parent.mkdir()
    exe.write_text(FAKE)
    exe.chmod(0o755)
    monkeypatch.setattr(text, "find", lambda name: str(exe) if name == "ebook-convert" else find(name))
    monkeypatch.setattr("conv.backends.base.find", lambda name: str(exe) if name == "ebook-convert" else find(name))
    return exe


def test_only_offers_what_calibre_documents():
    assert set(text.CALIBRE_IN) <= READS and set(text.CALIBRE_OUT) <= WRITES


@posix
def test_every_conversion_it_offers_is_a_valid_command(fake, tmp_path):
    calibre = text.Calibre()
    for i, e in enumerate(calibre.edges()):
        src, out = tmp_path / f"-my book.{e.src}", tmp_path / str(i)
        src.write_text("text")
        out.mkdir()
        assert calibre.convert(src, out / f"-my book.{e.dst}", Options()) == [out / f"-my book.{e.dst}"]
        assert (out / f"-my book.{e.dst}").read_text() == f"{e.src} to {e.dst}: text"


@posix
def test_through_the_command_line(fake, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for name in ("Büch [1] 50%.epub", ".hidden.epub", "UPPER.EPUB"):
        (tmp_path / name).write_text("text")
        assert main([name, "-t", "mobi"]) == 0, capsys.readouterr()
        made = tmp_path / (name.rsplit(".", 1)[0] + ".mobi")
        assert made.read_text() == "epub to mobi: text"


@posix
def test_failures_are_reported(fake, tmp_path):
    src = tmp_path / "a.epub"
    for content, message in (("bad", "ebook-convert failed.*this book is damaged"), ("nothing", "no output produced")):
        src.write_text(content)
        with pytest.raises(ConversionError, match=message):
            text.Calibre().convert(src, tmp_path / "a.mobi", Options())
        assert not (tmp_path / "a.mobi").exists()


def test_markdown_becomes_an_ebook_through_html():
    r = Router([text.Calibre(), text.MarkdownLib()], everything=True)
    assert [(e.dst, e.backend.name) for e in r.route("md", "azw3")] == [("html", "python-markdown"), ("azw3", "calibre")]


@real
def test_real_ebooks(tmp_path):
    src = tmp_path / "book.html"
    src.write_text("<html><head><title>Book</title></head><body><h1>One</h1><p>Hello caf\u00e9 reader.</p></body></html>", "utf-8")
    calibre = text.Calibre()
    epub = calibre.convert(src, tmp_path / "book.epub", Options())[0]
    assert zipfile.ZipFile(epub).read("mimetype") == b"application/epub+zip"
    for ext in text.CALIBRE_OUT:
        if ext == "epub":
            continue
        made = calibre.convert(epub, tmp_path / f"from-epub.{ext}", Options())[0]
        back = calibre.convert(made, tmp_path / f"back-{ext}.txt", Options())[0] if ext != "txt" else made
        assert "Hello caf\u00e9 reader." in back.read_text("utf-8"), ext
