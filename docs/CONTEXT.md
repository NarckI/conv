# Project context (read this first)

**What:** CLI app that converts PDF to DOCX or ODT. Target OS: Debian.
**Status:** v0.1 scaffold. Not yet tested on real PDFs (built offline).

## How it works
- DOCX: `pdf2docx` (Python, PyMuPDF based). Keeps layout, tables, images.
- ODT: PDF -> DOCX -> `soffice --headless --convert-to odt` (LibreOffice).
- Code: `src/pdf2doc/convert.py` (logic), `cli.py` (argparse).

## Known limits
- Scanned PDFs (images only) won't have text. Needs OCR (see TODO).
- Complex layouts may shift a bit; that's inherent to PDF.

## TODO / ideas
- [ ] Test on real PDFs (text, tables, multi-column)
- [ ] OCR for scanned PDFs (ocrmypdf + tesseract, apt installable)
- [ ] Optional GUI (GTK or simple web UI)
- [ ] Build a .deb package (dpkg-deb / debian/ folder)
- [ ] Direct ODT path without LibreOffice?

## Working notes
Add dated entries below as you go.

- 2026-11-27: Project created.
