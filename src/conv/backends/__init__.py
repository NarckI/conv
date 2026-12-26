from .archive import Archive, Data
from .base import Backend, ConversionError, Edge, Options
from .ffmpeg import FFmpeg
from .imagemagick import ImageMagick
from .libreoffice import LibreOffice
from .pdf import Pdf2Docx, PyMuPDF
from .text import Calibre, MarkdownLib, OcrMyPdf, Pandoc, Tesseract

ALL: list[Backend] = [
    Pdf2Docx(), PyMuPDF(), LibreOffice(), Pandoc(), MarkdownLib(), FFmpeg(), ImageMagick(),
    Calibre(), Tesseract(), OcrMyPdf(), Archive(), Data(),
]

__all__ = ["ALL", "Backend", "ConversionError", "Edge", "Options"]
