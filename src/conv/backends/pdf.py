"""In-process PDF tools: pdf2docx (PDF->DOCX) and PyMuPDF (text, images, ebooks)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import logging
import warnings

from .base import MUPDF_LOCK, Backend, ConversionError, Options, expect

IMG_TO_PDF = "png jpg bmp tiff gif pnm ppm pgm pbm".split()
MUPDF_DOCS = "epub mobi fb2 xps cbz".split()


def _has(mod):
    return importlib.util.find_spec(mod) is not None


def _mupdf():
    warnings.filterwarnings("ignore", category=FutureWarning)
    import pymupdf
    return pymupdf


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
        if not opts.verbose:
            logging.getLogger().setLevel(logging.ERROR)
        with MUPDF_LOCK:
            cv = Converter(str(src))
            try:
                cv.convert(str(dst))
            finally:
                cv.close()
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

    def convert(self, src, dst, opts: Options):
        s, d = src.suffix[1:].lower(), dst.suffix[1:].lower()
        m = _mupdf()
        with MUPDF_LOCK:
            if s == "pdf" and d == "txt":
                with m.open(src) as doc:
                    dst.write_text("\f".join(p.get_text() for p in doc), encoding="utf-8")
            elif s == "pdf" and d == "md":
                # pymupdf4llm prints parser notes ("RapidOCR is missing") via pymupdf.message
                saved = getattr(m, "_g_out_message", None)
                m._g_out_message = io.StringIO()
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        import pymupdf4llm
                        text = pymupdf4llm.to_markdown(str(src))
                finally:
                    m._g_out_message = saved
                dst.write_text(text, encoding="utf-8")
            elif s == "pdf":
                return self._rasterize(m, src, dst, opts)
            else:
                with m.open(src) as doc:
                    data = doc.convert_to_pdf()
                dst.write_bytes(data)
        return expect(dst)

    def _rasterize(self, m, src, dst, opts):
        with m.open(src) as doc:
            if doc.page_count == 0:
                raise ConversionError("PDF has no pages")
            width = len(str(doc.page_count))
            outs = []
            for i, page in enumerate(doc, 1):
                out = dst if doc.page_count == 1 else dst.with_name(f"{dst.stem}-{i:0{width}d}{dst.suffix}")
                page.get_pixmap(dpi=opts.dpi).save(str(out))
                outs.append(out)
        return outs
