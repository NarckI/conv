"""Tests: routing logic with fake backends, plus real conversions that skip when a tool is missing."""
import json
import shutil
import subprocess
import tarfile
import zipfile

import pytest

from conv.backends import ConversionError, Options
from conv.backends.base import Backend
from conv.cli import main
from conv.engine import convert
from conv.formats import canon, split_name
from conv.router import Router


# -- formats ---------------------------------------------------------------
def test_split_name_compound(tmp_path):
    assert split_name(tmp_path / "a.b.tar.gz") == ("a.b", "tar.gz")
    assert split_name(tmp_path / "Photo.JPEG") == ("Photo", "jpeg")
    assert canon("JPEG") == "jpg" and canon(".tgz") == "tar.gz"


# -- routing with fakes ----------------------------------------------------
class Fake(Backend):
    def __init__(self, name, pairs, multi=()):
        self.name, self.pairs, self.multi = name, pairs, set(multi)

    def available(self):
        return True

    def edges(self):
        return [e for s, d, c in self.pairs for e in self._e([s], [d], c, multi=(s, d) in self.multi)]

    def convert(self, src, dst, opts):
        dst.write_text(src.read_text() + f">{dst.suffix[1:]}")
        return [dst]


def test_route_prefers_cheapest_and_direct():
    r = Router([Fake("a", [("pdf", "docx", 1), ("docx", "odt", 2), ("pdf", "odt", 5)])])
    assert [e.dst for e in r.route("pdf", "odt")] == ["docx", "odt"]
    r = Router([Fake("a", [("pdf", "docx", 1), ("docx", "odt", 2), ("pdf", "odt", 3)])])
    assert [e.dst for e in r.route("pdf", "odt")] == ["odt"]  # tie broken by hop penalty


def test_route_never_passes_through_txt_or_multi_output():
    r = Router([Fake("a", [("pdf", "txt", 1), ("txt", "docx", 1), ("pdf", "png", 1), ("png", "jpg", 1)],
                     multi=[("pdf", "png")])])
    assert r.route("pdf", "docx") is None
    assert r.route("pdf", "jpg") is None


def test_route_blocks_nonsense_families():
    r = Router([Fake("a", [("png", "gif", 1), ("gif", "mp4", 1), ("mp4", "mp3", 1), ("png", "pdf", 1),
                           ("pdf", "md", 1)])])
    assert r.route("png", "mp3") is None   # image -> audio
    assert r.route("png", "md") is None    # image -> document via pdf gives an empty file
    assert r.route("mp4", "mp3")


def test_engine_chain_and_overwrite(tmp_path):
    r = Router([Fake("a", [("txt", "md", 1), ("md", "html", 1)])])
    src = tmp_path / "x.txt"
    src.write_text("hi")
    res = convert(r, src, "html")
    assert res.outputs == [tmp_path / "x.html"]
    assert (tmp_path / "x.html").read_text() == "hi>md>html"
    with pytest.raises(ConversionError, match="already exists"):
        convert(r, src, "html")
    convert(r, src, "html", overwrite=True)


def test_engine_errors(tmp_path):
    r = Router([Fake("a", [("txt", "md", 1)])])
    with pytest.raises(ConversionError, match="not found"):
        convert(r, tmp_path / "missing.txt", "md")
    f = tmp_path / "a.txt"
    f.write_text("x")
    with pytest.raises(ConversionError, match="already"):
        convert(r, f, "text")
    with pytest.raises(ConversionError, match="no route"):
        convert(r, f, "mp4")


# -- real conversions ------------------------------------------------------
need = lambda *tools: pytest.mark.skipif(not all(shutil.which(t) for t in tools), reason=f"needs {tools}")
REAL = Router()


def test_data_roundtrip(tmp_path):
    f = tmp_path / "rows.json"
    f.write_text(json.dumps([{"a": 1, "b": "x"}, {"a": 2, "c": [1, 2]}]))
    out = convert(REAL, f, "csv").outputs[0]
    assert out.read_text().splitlines() == ["a,b,c", "1,x,", '2,,"[1, 2]"']
    back = convert(REAL, out, "json", tmp_path / "back").outputs[0]
    assert json.loads(back.read_text())[0] == {"a": "1", "b": "x", "c": ""}


def test_archive_zip_to_targz(tmp_path):
    z = tmp_path / "p.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("a.txt", "a")
        zf.writestr("d/b.txt", "b")
    out = convert(REAL, z, "tgz").outputs[0]
    assert out.name == "p.tgz"
    with tarfile.open(out) as t:
        assert sorted(n for n in t.getnames() if n.endswith(".txt")) == ["a.txt", "d/b.txt"]


@need("magick")
def test_image_png_to_jpg_and_pdf(tmp_path):
    png = tmp_path / "i.png"
    subprocess.run(["magick", "-size", "20x10", "xc:red", png], check=True)
    jpg = convert(REAL, png, "jpeg").outputs[0]
    assert jpg.name == "i.jpeg" and jpg.read_bytes()[:2] == b"\xff\xd8"
    pdf = convert(REAL, jpg, "pdf").outputs[0]  # .jpeg alias handled
    assert pdf.read_bytes()[:4] == b"%PDF"


@need("ffmpeg")
def test_audio_wav_to_mp3(tmp_path):
    wav = tmp_path / "t.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=0.5", wav], check=True)
    assert convert(REAL, wav, "mp3").outputs[0].stat().st_size > 0


@need("soffice")
def test_txt_pdf_docx_odt(tmp_path):
    txt = tmp_path / "doc.txt"
    txt.write_text("page one\fpage two\n")
    pdf = convert(REAL, txt, "pdf").outputs[0]
    pngs = convert(REAL, pdf, "png", opts=Options(dpi=40)).outputs
    assert [p.name for p in pngs] == ["doc-1.png", "doc-2.png"]
    odt = convert(REAL, pdf, "odt", overwrite=True)
    assert [e.backend.name for e in odt.route] == ["pdf2docx", "libreoffice"]
    assert zipfile.ZipFile(odt.outputs[0]).read("mimetype") == b"application/vnd.oasis.opendocument.text"


def test_cli_list_and_exit_codes(tmp_path, capsys):
    f = tmp_path / "a.csv"
    f.write_text("x\n1\n")
    assert main([str(f)]) == 0
    assert "json" in capsys.readouterr().out
    assert main([str(f), "-t", "json"]) == 0
    assert main([str(f), "-t", "json"]) == 1  # exists now
    assert main([str(f), "-t", "nope"]) == 1
