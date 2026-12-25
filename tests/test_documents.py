"""Document backends: LibreOffice, PDF, markup and OCR. Tests with a real tool skip when it is missing."""
import logging
import os
import subprocess
import sys
import threading
import types
import zipfile
from pathlib import Path

import pytest

from conv.backends import ConversionError, Options
from conv.backends import libreoffice as lo
from conv.backends import pdf, text
from conv.router import Router
from conv.system import find

pymupdf = pytest.importorskip("pymupdf")
needs_lo = pytest.mark.skipif(not (find("soffice") or find("libreoffice")), reason="LibreOffice not installed")
needs_pandoc = pytest.mark.skipif(not find("pandoc"), reason="pandoc not installed")
needs_tesseract = pytest.mark.skipif(not find("tesseract"), reason="tesseract not installed")
OPTS = Options()


def make_png(path, words=""):
    with pymupdf.open() as d:
        page = d.new_page(width=500, height=120)
        page.insert_text((20, 70), words, fontsize=36)
        page.get_pixmap(dpi=100).save(str(path))
    return path


def make_pdf(path, pages, **save):
    """pages: a str is typed text, a Path is a full-page picture."""
    with pymupdf.open() as d:
        for p in pages:
            page = d.new_page(width=500, height=120)
            page.insert_image(page.rect, filename=str(p)) if isinstance(p, Path) else page.insert_text((20, 70), p)
        d.save(str(path), **save)
    return path


def fods(path, *sheets):
    ns = "urn:oasis:names:tc:opendocument:xmlns:"
    body = "".join(f'<table:table table:name="{n}"><table:table-row><table:table-cell office:value-type="string">'
                   f"<text:p>{v}</text:p></table:table-cell></table:table-row></table:table>" for n, v in sheets)
    path.write_text(f'<?xml version="1.0" encoding="UTF-8"?><office:document xmlns:office="{ns}office:1.0" '
                    f'xmlns:table="{ns}table:1.0" xmlns:text="{ns}text:1.0" office:version="1.3" '
                    'office:mimetype="application/vnd.oasis.opendocument.spreadsheet"><office:body>'
                    f"<office:spreadsheet>{body}</office:spreadsheet></office:body></office:document>", "utf-8")
    return path


# -- pdf -------------------------------------------------------------------
@pytest.mark.parametrize("backend,ext", [(pdf.PyMuPDF, "txt"), (pdf.PyMuPDF, "md"), (pdf.PyMuPDF, "png"),
                                         (pdf.Pdf2Docx, "docx")])
def test_locked_pdf_says_password(tmp_path, backend, ext):
    src = make_pdf(tmp_path / "a.pdf", ["hi"], encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    with pytest.raises(ConversionError, match="password-protected"):
        backend().convert(src, tmp_path / f"out.{ext}", OPTS)


@pytest.mark.parametrize("ext", ["txt", "md"])
def test_scanned_pdf_without_ocr_is_not_silent(tmp_path, monkeypatch, capsys, ext):
    monkeypatch.setattr(pdf, "_tessdata", lambda: None)
    monkeypatch.setattr(pymupdf, "get_tessdata", lambda *a: None)
    pic = make_png(tmp_path / "p.png", "scan")
    dst = tmp_path / f"out.{ext}"
    with pytest.raises(ConversionError, match="scanned"):
        pdf.PyMuPDF().convert(make_pdf(tmp_path / "scan.pdf", [pic]), dst, OPTS)
    pdf.PyMuPDF().convert(make_pdf(tmp_path / "mixed.pdf", ["typed", pic]), dst, OPTS)
    assert "typed" in dst.read_text()
    assert "mixed.pdf: text left out, page is a scanned picture: 2 " in capsys.readouterr().err
    with pytest.raises(ConversionError, match="no text found in this PDF"):
        pdf.PyMuPDF().convert(make_pdf(tmp_path / "blank.pdf", [""]), dst, OPTS)


@needs_tesseract
def test_scanned_pdf_is_ocred(tmp_path):
    pdf._tessdata.cache_clear()
    src = make_pdf(tmp_path / "a.pdf", [make_png(tmp_path / "p.png", "Scanned words"), "typed"])
    out = pdf.PyMuPDF().convert(src, tmp_path / "a.txt", OPTS)[0].read_text()
    assert "Scanned words" in out and "typed" in out
    with pytest.raises(ConversionError, match="--lang xxx"):
        pdf.PyMuPDF().convert(src, tmp_path / "a.txt", Options(extra={"lang": "xxx"}))


def test_pdf_to_md_mutes_only_itself(tmp_path, monkeypatch, capsys):
    """Progress lines printed by other threads during a pdf -> md conversion used to vanish."""
    seen = {}

    def to_markdown(path, **kw):
        seen.update(kw)
        print("library noise")
        t = threading.Thread(target=print, args=("progress line",))
        t.start()
        t.join()
        return "text"
    monkeypatch.setitem(sys.modules, "pymupdf4llm", types.SimpleNamespace(to_markdown=to_markdown))
    pdf.PyMuPDF().convert(make_pdf(tmp_path / "a.pdf", ["x"]), tmp_path / "a.md", Options(extra={"lang": "fil"}))
    assert capsys.readouterr().out == "progress line\n"
    assert seen["ocr_language"] == "fil"


def test_pdf2docx_reports_lost_pages(tmp_path, monkeypatch, capsys):
    from pdf2docx.page.Page import Page
    real, bad, root = Page.parse, {1}, logging.getLogger()

    def parse(self, **kw):
        if self.id in bad:
            raise ValueError("boom")
        return real(self, **kw)
    monkeypatch.setattr(Page, "parse", parse)
    src, level = make_pdf(tmp_path / "a.pdf", ["one", "two", "three"]), root.level
    pdf.Pdf2Docx().convert(src, tmp_path / "a.docx", OPTS)
    assert "a.pdf: missing or incomplete in the DOCX: page 2" in capsys.readouterr().err
    assert root.level == level
    bad.update({0, 2})
    with pytest.raises(Exception, match="(?i)page"):
        pdf.Pdf2Docx().convert(src, tmp_path / "b.docx", OPTS)


# -- LibreOffice, without running it ----------------------------------------
@pytest.mark.parametrize("data,delim,keep", [
    ("a,b\n1,2\n", 44, ""),
    ("a;b\n1,5;x\n", 59, ""),
    ("a\tb\n1\t2\n", 9, ""),
    ("only\none\n", 44, ""),
    ("zip,n,tel\n00123,0.5,+63917\n", 44, "1/2/3/2"),
    ("id,when,x\n12345678901234567890,1/2,1E5\n", 44, "1/2/2/2/3/2"),
    ("a,b\r007,2\r", 44, "1/2"),
    ('a,b\n"x\n00",-3\n', 44, ""),
])
def test_csv_filter(data, delim, keep):
    assert lo._csv_filter(data, "csv", lo.MAX_ROWS) == f"CSV:{delim},34,76,1,{keep}"


def test_csv_too_long_for_xls(tmp_path, monkeypatch):
    monkeypatch.setattr(lo, "cache_dir", lambda: tmp_path / "cache")
    src = tmp_path / "a.csv"
    src.write_text("n\n" * (lo.XLS_ROWS + 1))
    with pytest.raises(ConversionError, match="65537 rows"):
        lo.LibreOffice().convert(src, tmp_path / "a.xls", OPTS)


def test_profiles_are_locked_between_processes(tmp_path, monkeypatch):
    monkeypatch.setattr(lo, "cache_dir", lambda: tmp_path / "cache")
    code = ("import sys; from pathlib import Path; from conv.backends import libreoffice as lo\n"
            "lo.cache_dir = lambda: Path(sys.argv[1])\n"
            "with lo._profile() as p: print(p.name, flush=True); sys.stdin.read()")
    with subprocess.Popen([sys.executable, "-c", code, str(tmp_path / "cache")], text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}) as p:
        assert p.stdout.readline().strip() == "lo-profile-0"
        with lo._profile() as a, lo._profile() as b:
            assert [a.name, b.name] == ["lo-profile-1", "lo-profile-2"]
        p.stdin.close()
        p.wait(10)
    with lo._profile() as a:
        assert a.name == "lo-profile-0"


def test_profile_path_is_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lo, "cache_dir", lambda: Path("rel/conv"))
    with lo._profile() as p:
        assert p.as_uri().startswith("file://")


def test_picks_the_right_output_file(tmp_path, monkeypatch):
    monkeypatch.setattr(lo, "cache_dir", lambda: tmp_path / "cache")

    def fake(cmd, opts, **kw):
        out = Path(cmd[cmd.index("--outdir") + 1])
        out.mkdir(exist_ok=True)
        for n in ("a_html_1.png", "a.html", "a_html_2.png"):
            (out / n).write_text(n)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(lo, "run", fake)
    src = tmp_path / "a.odt"
    src.write_text("x")
    assert lo.LibreOffice().convert(src, tmp_path / "o.html", OPTS)[0].read_text() == "a.html"


def test_drawings_reach_png_through_pdf():
    """LibreOffice's own png export writes the first page only."""
    edges = {(e.src, e.dst) for e in lo.LibreOffice().edges()}
    assert ("odg", "png") not in edges and ("odg", "pdf") in edges and ("svg", "png") in edges


# -- LibreOffice for real --------------------------------------------------
@needs_lo
def test_csv_values_survive_xlsx(tmp_path):
    src = tmp_path / "a.csv"
    src.write_bytes("zip;name;price\n00123;café;1.5\n".encode("cp1252"))
    b = lo.LibreOffice()
    b.convert(src, tmp_path / "a.xlsx", OPTS)
    out = b.convert(tmp_path / "a.xlsx", tmp_path / "back.csv", OPTS)
    assert out[0].read_text("utf-8") == 'zip,name,price\n00123,café,1.5\n'


@needs_lo
def test_every_sheet_becomes_a_csv(tmp_path, capsys):
    src = fods(tmp_path / "b.fods", ("Zed", "one"), ("Empty", ""), ("Ünits", "two"))
    out = lo.LibreOffice().convert(src, tmp_path / "b.csv", OPTS)
    assert [(p.name, p.read_text("utf-8").strip()) for p in out] == [("b-1.csv", "one"), ("b-2.csv", "two")]
    assert "in this order: Zed, Ünits" in capsys.readouterr().err


@needs_lo
def test_markdown_pictures_reach_docx(tmp_path):
    """md -> html happens in a temp folder: the picture has to be found from the md file's folder."""
    pytest.importorskip("markdown")
    home, work = tmp_path / "my docs", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    make_png(home / "pic 1.png", "x")
    (home / "a.md").write_text("![p](<pic 1.png>)\n")
    page = text.MarkdownLib().convert(home / "a.md", work / "a.html", OPTS)[0]
    lo.LibreOffice().convert(page, work / "a.docx", OPTS)
    names = zipfile.ZipFile(work / "a.docx").namelist()
    assert any(n.startswith("word/media/") for n in names)


@needs_lo
def test_text_file_in_old_windows_encoding(tmp_path):
    src = tmp_path / "a.txt"
    src.write_bytes("café “q”\n".encode("cp1252"))
    b = lo.LibreOffice()
    b.convert(src, tmp_path / "a.odt", OPTS)
    out = b.convert(tmp_path / "a.odt", tmp_path / "back.txt", OPTS)[0]
    assert out.read_bytes().strip() == "café “q”".encode()  # and no invisible mark at the start


@needs_lo
def test_two_commands_at_once(tmp_path):
    (tmp_path / "a.txt").write_text("hi")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), "XDG_CACHE_HOME": str(tmp_path / "cache")}
    cmd = [sys.executable, "-m", "conv.cli", str(tmp_path / "a.txt"), "-t", "odt", "-o"]
    ps = [subprocess.Popen([*cmd, str(tmp_path / f"o{i}")], env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True) for i in range(2)]
    logs = [p.communicate(timeout=120)[0] for p in ps]
    assert [p.returncode for p in ps] == [0, 0], logs


# -- text helpers and markdown ----------------------------------------------
@pytest.mark.parametrize("enc", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
def test_read_text_encodings(tmp_path, enc):
    f = tmp_path / "a.txt"
    f.write_bytes("café “q”".encode(enc))
    assert text.read_text(f) == "café “q”"


def test_embed_images(tmp_path):
    make_png(tmp_path / "a é.png")
    (tmp_path / "secret.txt").write_text("no")
    src, dst = tmp_path / "a.html", tmp_path / "b.html"
    page = ("<html><head><title>é</title></head><IMG alt=1 src='a%20é.png'><img src=\"http://h/x.png\">"
            '<img src="gone.png"><img src="secret.txt"><img src="//h/x.png"><img src="data:image/png;base64,AA==">')
    src.write_text(page, "utf-8")
    text.embed_images(src, dst)
    out = dst.read_text("utf-8")
    assert out.count("data:image/png;base64,") == 2 and "a%20" not in out
    for kept in ('"http://h/x.png"', '"gone.png"', '"secret.txt"', '"//h/x.png"', "base64,AA==", "<title>é</title>"):
        assert kept in out
    assert f'<head><base href="{tmp_path.as_uri()}/">' in out
    assert src.read_text("utf-8") == page


def test_embed_images_from_the_folder_the_engine_prepared(tmp_path):
    """The engine can hand over a link in a temp folder with the pictures linked next to it."""
    real, step = tmp_path / "real", tmp_path / "step"
    real.mkdir()
    step.mkdir()
    (real / "a.htm").write_text('<img src="p.png">')
    (step / "in-a.html").symlink_to(real / "a.htm")
    make_png(step / "p.png")
    text.embed_images(step / "in-a.html", tmp_path / "out.html")
    assert "data:image/png" in (tmp_path / "out.html").read_text()


def test_embed_images_leaves_huge_pictures_out(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(text, "MAX_EMBED", 10)
    make_png(tmp_path / "p.png")
    (tmp_path / "a.html").write_text('<img src="p.png">')
    text.embed_images(tmp_path / "a.html", tmp_path / "b.html")
    assert 'src="p.png"' in (tmp_path / "b.html").read_text()
    assert "too big" in capsys.readouterr().err


def markdown_html(tmp_path, source, name="a.md"):
    pytest.importorskip("markdown")
    (tmp_path / name).write_text(source, "utf-8")
    return text.MarkdownLib().convert(tmp_path / name, tmp_path / "o.html", OPTS)[0].read_text("utf-8")


def test_markdown_title_is_escaped_and_links_stay_relative(tmp_path):
    out = markdown_html(tmp_path, "![p](pic.png)\n", "a & b.md")
    assert "<title>a &amp; b</title>" in out and 'src="pic.png"' in out


def test_markdown_lists_and_front_matter(tmp_path):
    out = markdown_html(tmp_path, "---\ntags:\n  - x\n---\nIntro:\n- a\n- b\n\n```\nk\n- code\n```\n")
    assert "tags" not in out and out.count("<li>") == 2 and "k\n- code" in out
    assert "<hr" in markdown_html(tmp_path, "---\n\ntext\n\n---\n")  # a plain line is not front matter


# -- pandoc ------------------------------------------------------------------
def pandoc(src, dst):
    return text.Pandoc().convert(src, dst, OPTS)[0]


def test_pandoc_command(tmp_path, monkeypatch):
    cmds = []

    def fake(cmd, opts, **kw):
        cmds.append([str(c) for c in cmd])
        Path(cmd[cmd.index("-o") + 1]).write_text("x")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(text, "run", fake)
    monkeypatch.setattr(text, "find", lambda n: None if n == "typst" else f"/opt/{n}")
    src = tmp_path / "a b.rst"
    src.write_text("x")
    for ext in ("pdf", "docx", "md"):
        pandoc(src, tmp_path / f"o.{ext}")
    head = ["/opt/pandoc", "-f", "rst", "-s", "--resource-path", str(tmp_path)]
    assert cmds[0] == [*head, "--pdf-engine=/opt/weasyprint", "-o", str(tmp_path / "o.pdf"), str(src)]
    assert cmds[1][:-3] == [*head, "-t", "docx"]
    assert cmds[2][:-3] == [*head, "-t", "gfm"]


def test_office_files_keep_their_look_when_pandoc_is_installed(monkeypatch):
    monkeypatch.setattr(text, "find", lambda n: f"/opt/{n}")
    monkeypatch.setattr(text, "_pandoc_list", lambda kind: set(text.PANDOC_FMT.values()) - {None})
    for b in (text.Pandoc, lo.LibreOffice):
        monkeypatch.setattr(b, "available", lambda self: True)
    r = Router([text.Pandoc(), lo.LibreOffice(), pdf.Pdf2Docx(), pdf.PyMuPDF()])
    for s, d in (("docx", "pdf"), ("docx", "odt"), ("odt", "docx"), ("rtf", "pdf")):
        assert [e.backend.name for e in r.route(s, d)] == ["libreoffice"], (s, d)
    for d in ("docx", "odt", "rtf", "pdf"):
        assert [e.backend.name for e in r.route("md", d)] == ["pandoc"], d
    assert [e.dst for e in r.route("pdf", "odt")] == ["docx", "odt"]


@needs_pandoc
def test_pandoc_keeps_or_reports_pictures(tmp_path, capsys):
    make_png(tmp_path / "pic.png", "x")
    (tmp_path / "a.markdown").write_text("![p](pic.png)\n\n![q](gone.png)\n")
    work = tmp_path / "work"
    work.mkdir()
    alias = work / "in-a.md"  # what the engine does for .markdown
    alias.symlink_to(tmp_path / "a.markdown")
    doc = pandoc(alias, work / "a.docx")
    assert any("media/" in n for n in zipfile.ZipFile(doc).namelist())
    assert "picture left out: gone.png" in capsys.readouterr().err
    assert "data:image/png;base64," in pandoc(doc, work / "a.html").read_text("utf-8")
    pandoc(doc, work / "a.md")
    assert "a.docx: 1 picture(s) not saved" in capsys.readouterr().err


@needs_pandoc
def test_pandoc_reads_utf16_and_github_style(tmp_path):
    (tmp_path / "a.md").write_text("Intro é:\n- a\n- b\n", "utf-16")
    out = pandoc(tmp_path / "a.md", tmp_path / "a.html").read_text("utf-8")
    assert "Intro é:" in out and out.count("<li>") == 2


# -- tesseract ----------------------------------------------------------------
def test_tesseract_uses_one_thread(tmp_path, monkeypatch):
    monkeypatch.delenv("OMP_THREAD_LIMIT", raising=False)
    env = {}

    def fake(cmd, opts, **kw):
        env.update(kw["env"])
        Path(f"{cmd[2]}.txt").write_text("words")
    monkeypatch.setattr(text, "run", fake)
    assert text.Tesseract().convert(tmp_path / "a.png", tmp_path / "x.y z.txt", OPTS) == [tmp_path / "x.y z.txt"]
    assert env["OMP_THREAD_LIMIT"] == "1" and "PATH" in env


@needs_tesseract
def test_tesseract_reads_words_or_says_none(tmp_path):
    t = text.Tesseract()
    out = t.convert(make_png(tmp_path / "a.png", "Hello words"), tmp_path / "x.y.txt", OPTS)[0]
    assert "Hello words" in out.read_text("utf-8")
    with pytest.raises(ConversionError, match="no readable text"):
        t.convert(make_png(tmp_path / "b.png"), tmp_path / "b.txt", OPTS)


def test_small_signed_numbers_stay_numbers():
    assert lo._csv_filter("change,n\n+5,1\n-3,2\n", "csv", lo.MAX_ROWS) == "CSV:44,34,76,1,"
