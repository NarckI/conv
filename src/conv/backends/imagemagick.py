"""ImageMagick: raster image formats (formats detected from `magick -list format`)."""
from __future__ import annotations

import subprocess
from functools import lru_cache

from ..formats import FAMILIES
from ..system import find
from .base import Backend, Options, expect, run

# magick format name -> our extension
NAME_MAP = {"JPEG": "jpg", "TIFF": "tiff", "ICO": "ico", "HEIC": "heic", "PNM": "pnm", "JP2": "jp2"}
ANIMATED = {"gif", "webp", "tiff", "avif"}   # keep all frames when writing these
NO_ALPHA = {"jpg", "bmp", "pcx", "ppm", "pgm", "pbm", "pnm", "jp2"}


def _bin():
    return find("magick") or find("convert")  # find() never returns convert on Windows


@lru_cache(maxsize=1)
def _formats() -> tuple[set[str], set[str]]:
    exts = set(FAMILIES["image"])
    rd, wr = set(), set()
    try:
        out = subprocess.run([_bin(), "-list", "format"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout
    except (OSError, TypeError):
        return rd, wr
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) < 3:
            continue
        name = parts[0].rstrip("*")
        mode = parts[2]
        if len(mode) != 3 or mode[0] not in "r-":
            continue
        ext = NAME_MAP.get(name, name.lower())
        if ext not in exts:
            continue
        if mode[0] == "r":
            rd.add(ext)
        if mode[1] == "w":
            wr.add(ext)
    return rd, wr


class ImageMagick(Backend):
    name = "imagemagick"
    apt = "imagemagick"
    about = "raster images (png, jpg, webp, heic, avif, ico, tiff, ...)"

    def available(self):
        return bool(_bin())

    def edges(self):
        rd, wr = _formats()
        # svg rendering via magick's internal renderer is crude; let it be a fallback
        e = self._e(rd - {"svg"}, wr - {"svg"}, 1)
        if "svg" in rd:
            e += self._e(["svg"], wr - {"svg"}, 2.8)
        return e

    def convert(self, src, dst, opts: Options):
        d = dst.suffix[1:].lower()
        inp = str(src) if d in ANIMATED else f"{src}[0]"
        args = []
        if d in NO_ALPHA:
            args += ["-background", "white", "-alpha", "remove", "-alpha", "off"]
        if d == "ico":
            args += ["-define", "icon:auto-resize=256,128,64,48,32,16"]
        if d == "jpg":
            args += ["-quality", "92"]
        run([_bin(), inp, *args, dst], opts, timeout=600)
        return expect(dst)
