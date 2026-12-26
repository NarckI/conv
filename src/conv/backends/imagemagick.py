"""ImageMagick: raster image formats (formats detected from `magick -list format`)."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from ..formats import FAMILIES
from ..system import find
from .base import Backend, ConversionError, Options, expect, run

# magick format name -> our extension
NAME_MAP = {"JPEG": "jpg", "TIFF": "tiff", "ICO": "ico", "HEIC": "heic", "PNM": "pnm", "JP2": "jp2"}
ANIMATED = {"gif", "webp", "tiff", "avif"}   # keep all frames when converting between these
NO_ALPHA = {"jpg", "bmp", "pcx", "ppm", "pgm", "pbm", "pnm", "hdr"}
ICO_SIZES = [256, 128, 64, 48, 32, 16]
LOSSY = {"jpg", "webp", "avif", "heic", "jxl"}     # formats with a quality setting
USUAL = set("png jpg webp bmp gif tiff ico tga ppm pgm pbm pnm avif heic psd jp2 pcx".split())
MAGIC_CHARS = re.compile(r"[%*?\[\]{}]")      # magick expands these in file names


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


def _plain(src: Path, link: Path) -> Path:
    """Give src a name without special characters: symlink, or hard link / copy on Windows."""
    for make in (link.symlink_to, link.hardlink_to):
        try:
            make(src)
            return link
        except OSError:
            pass
    shutil.copyfile(src, link)
    return link


def _frames(path: Path, opts: Options, size="%w %h") -> list[tuple[int, int, str]]:
    """(width, height, tiff subfile type) of every frame, read from the headers only."""
    out = run([_bin(), "-ping", path, "-format", f"{size} %[tiff:subfiletype]\n", "info:"], opts,
              timeout=600).stdout
    rows = [(ln + " ").split(" ") for ln in out.splitlines() if ln.strip()]
    return [(int(r[0]), int(r[1]), r[2]) for r in rows]


def _shrink(inp: Path, pick: str, args: list[str], percent: float, opts: Options) -> list[str] | None:
    """Input arguments that scale to a percentage but keep at least 1 pixel per side, or None when nothing gets
    that small. ImageMagick clamps sizes given in pixels itself, but fails on a percentage below 1 pixel."""
    if percent >= 100:
        return None
    whole = "-coalesce" in args or "-layers" in args    # every frame becomes as large as the canvas
    frames = _frames(inp, opts, "%W %H" if whole else "%w %h")
    if whole:
        frames = frames[:1]
    elif pick:
        frames = [frames[int(i)] for i in pick[1:-1].split(",")]
    if all(min(w, h) * percent >= 100 for w, h, _ in frames):
        return None
    side = lambda n: max(1, int(n * percent / 100 + 0.5))
    exact = [f"{side(w)}x{side(h)}!" for w, h, _ in frames]
    at = args.index("-auto-orient")                     # sizes are from before turning
    steps = lambda size: [*args[:at], "-resize", size, *args[at:]]
    if len(set(exact)) == 1:
        return [f"{inp}{pick}", *steps(exact[0])]
    # pages of different sizes: each gets its own
    nums = pick[1:-1].split(",") if pick else range(len(frames))
    return [a for i, size in zip(nums, exact) for a in ("(", f"{inp}[{i}]", *steps(size), ")")]


class ImageMagick(Backend):
    name = "imagemagick"
    apt = "imagemagick"
    about = "raster images (png, jpg, webp, heic, avif, ico, tiff, ...)"

    def available(self):
        return bool(_bin())

    def possible(self):
        return self.edges() if self.available() else self._e(sorted(USUAL), sorted(USUAL))

    def accepts(self, src, dst, option):
        return (option == "quality" and dst in LOSSY) or (option == "resize" and dst != "ico")

    def edges(self):
        rd, wr = _formats()
        # svg rendering via magick's internal renderer is crude; let it be a fallback
        rest = sorted(rd - {"svg"})
        svg = ["svg"] if "svg" in rd else []
        # PNG is a little cheaper, so routes through an image (heic -> ? -> pdf) use it and not e.g. 1-bit pbm
        return [e for dsts, extra in ((wr & {"png"}, 0), (sorted(wr - {"svg", "png"}), 0.1))
                for e in self._e(rest, dsts, 1 + extra) + self._e(svg, dsts, 2.8 + extra)]

    def convert(self, src, dst, opts: Options):
        s, d = src.suffix[1:].lower(), dst.suffix[1:].lower()
        with tempfile.TemporaryDirectory(prefix="im-", dir=dst.parent, ignore_cleanup_errors=True) as tmp:
            work = Path(tmp).resolve()
            inp = src.resolve()
            if MAGIC_CHARS.search(str(inp)):
                inp = _plain(inp, work / f"in.{s}")
            frames = _frames(inp, opts) if d == "ico" or s in ("ico", "tiff") else []
            pick, args = "[0]", ["-auto-orient"]
            if s in ANIMATED and d in ANIMATED:
                pick = ""
                if s in ("gif", "webp") and d in ("tiff", "avif"):
                    args = ["-coalesce", *args]     # these can't store partial frames
            elif s == "xcf":
                pick, args = "", ["-background", "none", "-layers", "flatten", *args]
            elif s == "ico" and frames:             # the best icon, not just the first
                pick = f"[{max(range(len(frames)), key=lambda i: frames[i][0] * frames[i][1])}]"
            elif s == "tiff" and d != "ico":        # every page (but not embedded thumbnails) becomes a file
                pages = [str(i) for i, f in enumerate(frames) if f[2] != "REDUCEDIMAGE"]
                pick = f"[{','.join(pages or ['0'])}]"
            start = None
            if opts.resize:
                if not pick and "-coalesce" not in args and s in ("gif", "webp"):
                    args = ["-coalesce", *args]     # frames that only hold what changed can't be scaled one by one
                a, b = opts.resize
                if a == "%":
                    start = _shrink(inp, pick, args, b, opts)
                # ">" = only ever make it smaller
                args += ["-resize", f"{b}%" if a == "%" else f"{a or ''}x{b or ''}>"]
            args = start or [f"{inp}{pick}", *args]
            if d in NO_ALPHA:
                args += ["-background", "white", "-alpha", "remove", "-alpha", "off"]
            if d == "ico":
                args += self._ico(s, frames)
            if d == "jpg" or (opts.quality and d in LOSSY):
                args += ["-quality", str(opts.quality or 92)]
            if "," in pick:
                out = ["+adjoin", f"out-%05d.{d}"]
            else:
                out = [f"out.{d}"]
            run([_bin(), *args, *out], opts, timeout=600, cwd=work)
            made = sorted(work.glob(f"out*.{d}"))
            if not made:
                raise ConversionError(f"no output produced ({dst.name})")
            dsts = [dst] if len(made) == 1 else [dst.with_name(f"{dst.stem}-{i}.{d}")
                                                 for i in range(1, len(made) + 1)]
            for m, f in zip(made, dsts):
                expect(m)
                shutil.move(m, f)
        return dsts

    @staticmethod
    def _ico(s, frames) -> list[str]:
        """Pad to a square (auto-resize would squash it) and don't blow small images up."""
        if not frames:
            return ["-define", "icon:auto-resize=" + ",".join(map(str, ICO_SIZES))]
        side = max(frames[0][:2])
        sizes = ICO_SIZES if s == "svg" else sorted({min(max(side, 16), 256), *(n for n in ICO_SIZES if n <= side)},
                                                    reverse=True)
        return ["-background", "none", "-gravity", "center", "-extent", f"{side}x{side}",
                "-define", "icon:auto-resize=" + ",".join(map(str, sizes))]
