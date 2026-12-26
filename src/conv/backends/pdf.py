"""In-process PDF tools: pdf2docx (PDF->DOCX) and PyMuPDF (text, images, ebooks)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import logging
import sys
import threading
import warnings
from functools import lru_cache

from .base import MUPDF_LOCK, Backend, ConversionError, Options, expect

IMG_TO_PDF = "png jpg bmp tiff gif pnm ppm pgm pbm".split()
MUPDF_DOCS = "epub mobi fb2 xps cbz".split()


def _has(mod):
    return importlib.util.find_spec(mod) is not None


def _mupdf():
    warnings.filterwarnings("ignore", category=FutureWarning)
    import pymupdf
    return pymupdf


def _open(m, src):
    """Open a document, with a clear error when it needs a password."""
    doc = m.open(src)
    if doc.needs_pass:
        doc.close()
        raise ConversionError("the file is password-protected; save a copy without the password first")
    return doc


@lru_cache(maxsize=None)
def _tessdata() -> str | None:
    """Tesseract's language folder, or None when it isn't installed."""
    try:
        return _mupdf().get_tessdata()
    except Exception:
        return None


@contextlib.contextmanager
def _ocr_errors(lang: str):
    try:
        yield
    except Exception as e:
        if "language initialisation failed" in str(e):
            raise ConversionError(f"Tesseract has no language data for --lang {lang}") from e
        raise


def _scanned(doc, texts: list[str]) -> list[int]:
    """Numbers of the pages that hold pictures but no text."""
    return [i for i, t in enumerate(texts, 1) if not t.strip() and doc[i - 1].get_images()]


class _MuteThread:
    """Stand-in for sys.stdout that drops what this thread prints and lets other threads through."""

    def __init__(self, stream):
        self._stream, self._thread = stream, threading.get_ident()

    def write(self, s):
        return len(s) if threading.get_ident() == self._thread else self._stream.write(s)

    def __getattr__(self, name):
        return getattr(self._stream, name)


class _LostPages(logging.Handler):
    """pdf2docx skips pages it can't handle and only logs it: remember which ones."""

    def __init__(self):
        super().__init__(logging.ERROR)
        self.pages: set[int] = set()

    def emit(self, record):
        if str(record.msg).startswith("Ignore page") and record.args:
            self.pages.add(record.args[0])


@contextlib.contextmanager
def _pdf2docx_log(verbose: bool):
    """Catch pdf2docx's messages (it logs to the root logger), then put the logger back."""
    root, lost = logging.getLogger(), _LostPages()
    level, handlers = root.level, root.handlers[:]
    root.handlers[:] = [*handlers, lost] if verbose else [lost]
    root.setLevel(logging.INFO if verbose else logging.ERROR)
    try:
        yield lost.pages
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


class Pdf2Docx(Backend):
    name = "pdf2docx"
    apt = "(pip) pdf2docx"
    about = "PDF -> DOCX keeping layout, tables, images"

    def available(self):
        return _has("pdf2docx")

    def edges(self):
        return self._e(["pdf"], ["docx"], 1)

    def convert(self, src, dst, opts: Options):
        warnings.filterwarnings("ignore", category=FutureWarning)
        from pdf2docx import Converter
        with MUPDF_LOCK, _pdf2docx_log(opts.verbose) as lost:
            with _open(_mupdf(), src) as doc:
                total = doc.page_count
            cv = Converter(str(src))
            try:
                cv.convert(str(dst))
            finally:
                cv.close()
        if lost and len(lost) >= total:
            raise ConversionError("pdf2docx could not convert any page of this PDF")
        if lost:
            print(f"warning: {src.name}: missing or incomplete in the DOCX: page "
                  + ", ".join(map(str, sorted(lost))), file=sys.stderr, flush=True)
        return expect(dst)


class PyMuPDF(Backend):
    name = "pymupdf"
    apt = "(pip) pymupdf"
    about = "PDF -> text/markdown/images, images -> PDF, epub/xps/cbz -> PDF"

    def available(self):
        return _has("pymupdf")

    def edges(self):
        e = self._e(["pdf"], ["txt"], 1)
        e += self._e(["pdf"], ["png", "jpg"], 1, multi=True)
        e += self._e(IMG_TO_PDF, ["pdf"], 1)
        e += self._e(MUPDF_DOCS, ["pdf"], 2)
        if _has("pymupdf4llm"):
            e += self._e(["pdf"], ["md"], 1)
        return e

    def accepts(self, src, dst, option):
        return option == "quality" and src == "pdf" and dst == "jpg"

    def convert(self, src, dst, opts: Options):
        s, d = src.suffix[1:].lower(), dst.suffix[1:].lower()
        lang = opts.extra.get("lang", "eng")
        m = _mupdf()
        with MUPDF_LOCK:
            if s == "pdf" and d == "txt":
                with _open(m, src) as doc:
                    pages = [p.get_text() for p in doc]
                    scanned = _scanned(doc, pages)
                    if tessdata := scanned and _tessdata():
                        for i in scanned:
                            page = doc[i - 1]
                            with _ocr_errors(lang):
                                tp = page.get_textpage_ocr(language=lang, dpi=300, full=True, tessdata=tessdata)
                            pages[i - 1] = page.get_text(textpage=tp)
                self._write_text(src, dst, "\f".join(pages), [] if tessdata else scanned)
            elif s == "pdf" and d == "md":
                with _open(m, src) as doc:
                    scanned = [] if _tessdata() else _scanned(doc, [p.get_text() for p in doc])
                # pymupdf4llm prints parser notes ("RapidOCR is missing") via pymupdf.message
                saved = getattr(m, "_g_out_message", None)
                m._g_out_message = io.StringIO()
                try:
                    with contextlib.redirect_stdout(_MuteThread(sys.stdout)), _ocr_errors(lang):
                        import pymupdf4llm
                        text = pymupdf4llm.to_markdown(str(src), ocr_language=lang)
                finally:
                    m._g_out_message = saved
                self._write_text(src, dst, text, scanned)
            elif s == "pdf":
                return self._rasterize(m, src, dst, opts)
            else:
                with _open(m, src) as doc:
                    data = doc.convert_to_pdf()
                dst.write_bytes(data)
        return expect(dst)

    @staticmethod
    def _write_text(src, dst, text, unread):
        """Save the text; say so when scanned pages (pictures of text) had to be left out."""
        hint = "install Tesseract so conv can read it, see `conv --doctor`"
        if not text.strip():
            raise ConversionError("no text found: the PDF is scanned (only pictures); " + hint if unread
                                  else "no text found in this PDF")
        if unread:
            print(f"warning: {src.name}: text left out, page is a scanned picture: {', '.join(map(str, unread))} "
                  f"({hint})", file=sys.stderr, flush=True)
        dst.write_text(text, encoding="utf-8")

    def _rasterize(self, m, src, dst, opts):
        with _open(m, src) as doc:
            if doc.page_count == 0:
                raise ConversionError("PDF has no pages")
            width = len(str(doc.page_count))
            outs = []
            for i, page in enumerate(doc, 1):
                out = dst if doc.page_count == 1 else dst.with_name(f"{dst.stem}-{i:0{width}d}{dst.suffix}")
                page.get_pixmap(dpi=opts.dpi).save(str(out), jpg_quality=opts.quality or 95)
                outs.append(out)
        return outs
