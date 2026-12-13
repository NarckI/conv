"""Markup and ebook tools: pandoc, calibre, tesseract OCR, python-markdown fallback."""
from __future__ import annotations

import importlib.util
import subprocess
from functools import lru_cache

from ..system import find
from .base import Backend, Options, expect, run

# ext -> pandoc format name
PANDOC_FMT = {
    "md": "markdown", "html": "html", "docx": "docx", "odt": "odt", "epub": "epub", "rst": "rst",
    "tex": "latex", "org": "org", "ipynb": "ipynb", "txt": "plain", "rtf": "rtf", "typ": "typst",
    "adoc": "asciidoc", "fb2": "fb2", "textile": "textile", "pptx": "pptx", "json": None,
}
PDF_ENGINES = ("typst", "weasyprint", "wkhtmltopdf", "pdflatex", "xelatex", "lualatex")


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
        e = self._e(src, dst, 1)
        if any(find(x) for x in PDF_ENGINES):
            e += self._e(src, ["pdf"], 1.5)
        return e

    def convert(self, src, dst, opts: Options):
        s, d = src.suffix[1:].lower(), dst.suffix[1:].lower()
        cmd = [find("pandoc"), "-f", PANDOC_FMT[s], "-s", "--resource-path", str(src.parent), "-o", dst, src]
        if d == "pdf":
            eng = next(x for x in PDF_ENGINES if find(x))
            cmd[1:1] = [f"--pdf-engine={eng}"]
        else:
            cmd[3:3] = ["-t", "gfm" if d == "md" else PANDOC_FMT[d]]
        run(cmd, opts, cwd=str(src.parent))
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
        body = markdown.markdown(src.read_text(encoding="utf-8", errors="replace"),
                                 extensions=["tables", "fenced_code", "toc", "sane_lists"])
        dst.write_text(f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>{src.stem}</title>'
                       f"</head><body>\n{body}\n</body></html>\n", encoding="utf-8")
        return expect(dst)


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


class Tesseract(Backend):
    name = "tesseract"
    needs = ("tesseract",)
    apt = "tesseract-ocr"
    about = "OCR: image -> text"

    def edges(self):
        return self._e("png jpg tiff bmp pnm gif webp".split(), ["txt"], 2)

    def convert(self, src, dst, opts: Options):
        run([find("tesseract"), src, dst.with_suffix(""), "-l", opts.extra.get("lang", "eng")], opts)
        return expect(dst)
