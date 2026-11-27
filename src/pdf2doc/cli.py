import argparse
import sys
from pathlib import Path

from . import __version__
from .convert import FORMATS, ConversionError, convert


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="pdf2doc", description="Convert PDF to DOCX or ODT.")
    p.add_argument("files", nargs="+", type=Path, help="PDF file(s)")
    p.add_argument("-f", "--format", choices=FORMATS, default="docx")
    p.add_argument("-o", "--outdir", type=Path, help="output folder (default: next to input)")
    p.add_argument("-V", "--version", action="version", version=__version__)
    args = p.parse_args(argv)

    failed = 0
    for f in args.files:
        try:
            out = convert(f, args.format, args.outdir)
            print(f"{f} -> {out}")
        except ConversionError as e:
            print(f"error: {f}: {e}", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
