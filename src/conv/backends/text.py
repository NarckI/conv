"""Markup and ebook tools: pandoc, calibre, tesseract OCR, python-markdown fallback."""
from __future__ import annotations

import base64
import html
import importlib.util
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote
from urllib.request import url2pathname

from ..system import find
from .base import Backend, ConversionError, Edge, Options, expect, run

# ext -> pandoc format name
PANDOC_FMT = {
    "md": "markdown", "html": "html", "docx": "docx", "odt": "odt", "epub": "epub", "rst": "rst",
    "tex": "latex", "org": "org", "ipynb": "ipynb", "txt": "plain", "rtf": "rtf", "typ": "typst",
    "adoc": "asciidoc", "fb2": "fb2", "textile": "textile", "pptx": "pptx", "json": None,
}
# as people write it (GitHub style): lists and headings right after a line of text, bare web addresses
PANDOC_MD_IN = ("markdown+lists_without_preceding_blankline+autolink_bare_uris"
                "-blank_before_header-blank_before_blockquote")
OFFICE = ("docx", "odt", "rtf")
HOLDS_PICTURES = "docx odt epub fb2 ipynb rtf".split()
LINKS_PICTURES = "md rst tex org adoc textile typ".split()
PDF_ENGINES = ("typst", "weasyprint", "wkhtmltopdf", "pdflatex", "xelatex", "lualatex")

# html written into a temp folder -> the folder its relative links and images are meant from
ORIGIN: dict[Path, Path] = {}
IMG_SRC = re.compile(r"""(<img\b[^>]*?\ssrc\s*=\s*)("[^"]*"|'[^']*'|[^\s"'>]+)""", re.I)

MAX_EMBED = 50 * 1024 * 1024  # bytes per picture
FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(?=[\w-]+[ \t]*:).*?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)", re.S)


def read_text(path: Path) -> str:
    """Text of a file in any common encoding: UTF-8, UTF-16 or, failing that, Windows-1252."""
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _folder(src: Path) -> Path:
    """Where relative links in src start from (src may be a stand-in in a temp folder)."""
    return ORIGIN.get(src) or src.resolve().parent


def _warn(src: Path, msg: str) -> None:
    print(f"warning: {src.name}: {msg}", file=sys.stderr, flush=True)


def _picture_count(src: Path) -> int:
    """Pictures stored inside a docx, odt or epub."""
    if not zipfile.is_zipfile(src):
        return 0
    with zipfile.ZipFile(src) as z:
        return sum((mimetypes.guess_type(n)[0] or "").startswith("image/") and "Thumbnails/" not in n
                   for n in z.namelist())


def embed_images(src: Path, dst: Path) -> None:
    """Copy an html file with its local images stored inside it, so the result doesn't depend on its folder."""
    base = _folder(src)
    text = src.read_bytes().decode("latin-1")  # keeps every byte, whatever the encoding

    def embed(m):
        ref = unquote(html.unescape(m[2].strip("\"'").encode("latin-1").decode("utf-8", "replace")))
        if ref.lower().startswith("file:"):
            ref = url2pathname(ref[5:].removeprefix("//"))
        kind = mimetypes.guess_type(ref)[0] or ""
        if not kind.startswith("image/") or ref.startswith(("//", "\\\\")):  # "//host/a.png" is a web address
            return m[0]
        for folder in (base, src.parent):
            try:
                if (folder / ref).stat().st_size > MAX_EMBED:
                    _warn(src, f"picture too big to store in the document, only linked: {ref}")
                    return m[0]
                data = base64.b64encode((folder / ref).read_bytes()).decode()
                return f'{m[1]}"data:{kind};base64,{data}"'
            except (OSError, ValueError):  # missing, or a web address
                continue
        return m[0]

    text = IMG_SRC.sub(embed, text)
    if not re.search(r"<base\s", text, re.I):  # other relative links (css) still start from the original folder
        tag, n = f'<base href="{base.as_uri()}/">', 0
        text, n = re.subn(r"<head(\s[^>]*)?>", lambda m: m[0] + tag, text, count=1, flags=re.I)
        text = text if n else tag + text
    dst.write_bytes(text.encode("latin-1"))


@lru_cache(maxsize=None)
def _pandoc_list(kind: str) -> set[str]:
    try:
        out = subprocess.run([find("pandoc"), f"--list-{kind}-formats"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout
    except (OSError, TypeError):
        return set()
    return set(out.split())


class Pandoc(Backend):
    name = "pandoc"
    needs = ("pandoc",)
    apt = "pandoc"
    about = "markup: markdown, html, docx, odt, epub, rst, latex, org, ipynb, ..."

    def edges(self):
        ins, outs = _pandoc_list("input"), _pandoc_list("output")
        src = [e for e, f in PANDOC_FMT.items() if f and f in ins]
        dst = [e for e, f in PANDOC_FMT.items() if f and f in outs]
        if any(find(x) for x in PDF_ENGINES):
            dst.append("pdf")
        return [x for s in src for d in dst for x in self._e([s], [d], self._cost(s, d))]

    def possible(self):
        if self.available():
            return self.edges()
        fmts = [e for e, f in PANDOC_FMT.items() if f]
        return [x for s in fmts if s != "txt" for d in fmts for x in self._e([s], [d], self._cost(s, d))]

    @staticmethod
    def _cost(s: str, d: str) -> float:
        # pandoc keeps the text but not the look: leave office -> office/pdf to LibreOffice when it's there
        if s in OFFICE and d in (*OFFICE, "pdf"):
            return 3
        if s == "md" and d in ("odt", "rtf"):
            return 2.1  # so that pdf -> odt goes through docx (keeps the layout), not through md
        return 1.5 if d == "pdf" else 1

    def convert(self, src, dst, opts: Options):
        s, d = src.suffix[1:].lower(), dst.suffix[1:].lower()
        folder = _folder(src)
        cmd = [find("pandoc"), "-f", PANDOC_MD_IN if s == "md" else PANDOC_FMT[s], "-s", "--resource-path", folder]
        if d == "pdf":
            cmd.append(f"--pdf-engine={next(p for p in map(find, PDF_ENGINES) if p)}")
        else:
            cmd += ["-t", "gfm" if d == "md" else PANDOC_FMT[d]]
        if d == "html" and s in HOLDS_PICTURES:
            cmd.append("--embed-resources")  # the pictures would be lost: only the html file is kept
        with tempfile.TemporaryDirectory(prefix="conv-pandoc-", ignore_cleanup_errors=True) as tmp:
            source = src
            with src.open("rb") as f:
                utf16 = f.read(2) in (b"\xff\xfe", b"\xfe\xff")
            if utf16:  # pandoc doesn't read it
                source = Path(tmp) / src.name
                source.write_text(read_text(src), encoding="utf-8", newline="")
            r = run([*cmd, "-o", dst, source], opts, cwd=str(folder))
        for line in r.stderr.splitlines():
            if "Could not fetch resource" in line:
                _warn(src, "picture left out: " + line.split("Could not fetch resource", 1)[1].strip())
        if d in LINKS_PICTURES and (n := _picture_count(src)):
            _warn(src, f"{n} picture(s) not saved, .{d} files hold text only (html keeps them)")
        if d == "html":
            ORIGIN[dst] = folder
        return expect(dst)


class MarkdownLib(Backend):
    """Used only when pandoc is missing: markdown -> html so LibreOffice can take it further."""
    name = "python-markdown"
    apt = "(pip) markdown"
    about = "markdown -> html fallback when pandoc is not installed"

    def available(self):
        return importlib.util.find_spec("markdown") is not None and not find("pandoc")

    def edges(self):
        return self._e(["md"], ["html"], 1.2)

    def convert(self, src, dst, opts: Options):
        import markdown
        text = FRONT_MATTER.sub("", read_text(src), count=1)
        body = markdown.markdown(self._separate_lists(text),
                                 extensions=["tables", "fenced_code", "toc", "sane_lists"])
        dst.write_text(f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>{html.escape(src.stem)}</title>'
                       f"</head><body>\n{body}\n</body></html>\n", encoding="utf-8")
        ORIGIN[dst] = _folder(src)
        return expect(dst)

    @staticmethod
    def _separate_lists(text: str) -> str:
        """Add the blank line python-markdown needs before a list that follows a line of text."""
        out, fence, prev = [], False, ""
        for line in text.splitlines():
            if re.match(r"\s*(```|~~~)", line):
                fence = not fence
            elif (not fence and re.match(r"([-*+]|1\.)\s+\S", line)
                  and prev.strip() and not re.match(r"\s|([-*+]|\d+\.)\s", prev)):
                out.append("")
            out.append(line)
            prev = line
        return "\n".join(out)


EBOOK = "epub mobi azw3 fb2 pdb lit".split()
CALIBRE_IN = EBOOK + "azw cbz cbr docx odt rtf txt html pdf".split()
CALIBRE_OUT = EBOOK[:4] + "pdf docx txt rtf".split()


class Calibre(Backend):
    name = "calibre"
    needs = ("ebook-convert",)
    apt = "calibre"
    about = "ebooks: epub, mobi, azw3, fb2"

    def edges(self):
        e = []
        for s in CALIBRE_IN:
            for d in CALIBRE_OUT:
                if s != d:
                    e += self._e([s], [d], 1.5 if (s in EBOOK and d in EBOOK) else 3)
        return e

    def convert(self, src, dst, opts: Options):
        run([find("ebook-convert"), src, dst], opts)
        return expect(dst)


class OcrMyPdf(Backend):
    """Not a route of its own: the engine adds it as the last step for --ocr."""
    name = "ocrmypdf"
    needs = ("ocrmypdf", "tesseract")
    apt = "(pip) ocrmypdf"
    about = "OCR: scanned PDF -> searchable PDF (--ocr)"

    def edges(self):
        return []

    def possible(self):
        return [Edge("pdf", "pdf", 1, self)]

    def accepts(self, src, dst, option):
        return option == "ocr" and src == dst == "pdf"

    def convert(self, src, dst, opts: Options):
        lang = opts.extra.get("lang", "eng")
        # it looks for tesseract on PATH only
        env = {**os.environ, "PATH": os.pathsep.join([os.path.dirname(find("tesseract")), os.environ.get("PATH", "")])}
        try:
            # --skip-text leaves pages that already have text alone; "pdf" keeps the file as it is instead of making a PDF/A
            run([find("ocrmypdf"), "--quiet", "--skip-text", "--output-type", "pdf", "-l", lang,
                 "--jobs", opts.extra.get("threads", 1), src, dst], opts, env=env)
        except ConversionError as e:
            if getattr(e, "returncode", None) == 8:
                raise ConversionError("the file is password-protected; save a copy without the password first") from e
            if "language data" in str(e):
                raise ConversionError(f"Tesseract has no language data for --lang {lang}") from e
            raise
        return expect(dst)


class Tesseract(Backend):
    name = "tesseract"
    needs = ("tesseract",)
    apt = "tesseract-ocr"
    about = "OCR: image -> text"

    def edges(self):
        return self._e("png jpg tiff bmp pnm gif webp".split(), ["txt"], 2)

    def convert(self, src, dst, opts: Options):
        # one thread per picture: about twice as fast, and -j already runs several at once
        env = {"OMP_THREAD_LIMIT": "1", **os.environ}
        run([find("tesseract"), src, dst.with_suffix(""), "-l", opts.extra.get("lang", "eng")], opts, env=env)
        if dst.exists() and not dst.read_text("utf-8", "replace").strip():
            raise ConversionError("no readable text found in this picture")
        return expect(dst)
