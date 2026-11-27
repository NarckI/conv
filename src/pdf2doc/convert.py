"""Conversion logic. PDF -> DOCX via pdf2docx; DOCX -> ODT via LibreOffice."""
import shutil
import subprocess
import tempfile
from pathlib import Path

FORMATS = ("docx", "odt")


class ConversionError(Exception):
    pass


def pdf_to_docx(src: Path, dst: Path) -> Path:
    try:
        from pdf2docx import Converter
    except ImportError as e:
        raise ConversionError("pdf2docx not installed. Run ./scripts/install-debian.sh") from e
    cv = Converter(str(src))
    try:
        cv.convert(str(dst))
    finally:
        cv.close()
    return dst


def docx_to_odt(src: Path, out_dir: Path) -> Path:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise ConversionError("LibreOffice not found. sudo apt install libreoffice-writer")
    r = subprocess.run(
        [soffice, "--headless", "--convert-to", "odt", "--outdir", str(out_dir), str(src)],
        capture_output=True, text=True, timeout=300,
    )
    out = out_dir / (src.stem + ".odt")
    if r.returncode != 0 or not out.exists():
        raise ConversionError(f"LibreOffice failed: {r.stderr.strip() or r.stdout.strip()}")
    return out


def convert(src: Path, fmt: str, out_dir: Path | None = None) -> Path:
    src = Path(src)
    if fmt not in FORMATS:
        raise ConversionError(f"Unsupported format: {fmt}")
    if src.suffix.lower() != ".pdf" or not src.is_file():
        raise ConversionError(f"Not a PDF file: {src}")
    out_dir = Path(out_dir) if out_dir else src.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    if fmt == "docx":
        return pdf_to_docx(src, out_dir / (src.stem + ".docx"))

    # odt: go through a temp docx so no stray files are left behind
    with tempfile.TemporaryDirectory() as tmp:
        docx = pdf_to_docx(src, Path(tmp) / (src.stem + ".docx"))
        return docx_to_odt(docx, out_dir)
