"""Run a conversion route for one file: temp workspace, step by step, then move results out."""
from __future__ import annotations

import difflib
import os
import re
import shlex
import shutil
import tempfile
import threading
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from .backends import ConversionError, Edge, Options
from .formats import canon, families, split_name
from .router import Router
from .system import MACOS, WINDOWS, install_all_hint, install_hint, os_name

# text formats that point at other files (images, stylesheets) by relative path
MARKUP = {"html", "md", "rst", "tex", "org", "adoc", "textile", "typ", "ipynb"}
# ImageMagick and ffmpeg read these characters in a file name as patterns (a%d.png, a[0].png, *.png)
MEDIA = {"image", "video", "audio"}
ODD_CHARS = re.compile(r"[%*?\[\]{}:]")


@dataclass
class Result:
    src: Path
    outputs: list[Path]
    route: list[Edge]


def _why(e: OSError) -> str:
    return e.strerror or str(e)


def _key(path: Path) -> str:
    """Identity of an output path. The last part isn't resolved: replacing a symlink is not touching its target."""
    path = Path(path)
    k = str(path.parent.resolve() / path.name)
    return k.casefold() if WINDOWS or MACOS else k


class Batch:
    """State shared by the files of one run, so parallel jobs can't overwrite each other's work."""

    def __init__(self, inputs=(), *, stop=None, on_step=None):
        self.lock = threading.Lock()
        self.inputs = {_key(p) for p in inputs}
        self.owners: dict[str, Path] = {}  # output path -> input that will write it
        self.stop = stop if stop is not None else threading.Event()
        self.on_step = on_step
        self.temps: set[Path] = set()

    def claim(self, out: Path, src: Path) -> None:
        k = _key(out)
        if k in self.inputs:
            raise ConversionError(f"would replace {out}, which is also an input of this run")
        with self.lock:
            owner = self.owners.setdefault(k, src)
        if _key(owner) != _key(src):
            raise ConversionError(f"would write the same file as {owner} ({out}); "
                                  "convert it separately into another folder (-o)")

    def check(self) -> None:
        if self.stop.is_set():
            raise ConversionError("interrupted")

    def abort(self) -> None:
        """Stop publishing results and delete the temp files of jobs that are still running."""
        self.stop.set()
        for t in list(self.temps):
            if t.is_dir():
                shutil.rmtree(t, ignore_errors=True)
            else:
                t.unlink(missing_ok=True)


def temp_root() -> str | None:
    """Where to work, or None for Python's default. On Linux /tmp is often RAM: too small for videos."""
    if any(os.environ.get(v) for v in ("TMPDIR", "TEMP", "TMP")):
        return None
    if os_name() == "linux" and os.path.isdir("/var/tmp") and os.access("/var/tmp", os.W_OK | os.X_OK):
        return "/var/tmp"
    return None


def _link(target: Path, link: Path) -> None:
    """Symlink, or hard link / copy where symlinks need admin rights (Windows)."""
    try:
        link.symlink_to(target)
    except OSError:
        try:
            os.link(target, link)
        except OSError:
            shutil.copy2(target, link)


def _link_all(folder: Path, into: Path) -> None:
    """Best effort: symlink everything in `folder` into `into`, keeping what is already there."""
    try:
        with os.scandir(folder) as entries:
            for e in entries:
                try:
                    os.symlink(e.path, into / e.name, target_is_directory=e.is_dir())
                except FileExistsError:
                    continue
    except OSError:
        return  # unreadable folder, or Windows without symlink rights


def _stand_in(cur: Path, name: str, step_dir: Path, beside: Path | None) -> Path:
    """Give a backend `cur` under another name. With `beside`, the files of that folder (and of the one
    above, for ../img/x.png) appear around it so relative links still work; nothing is written there."""
    in_dir = step_dir / "in" / ((beside.name if beside else "") or "x")
    in_dir.mkdir(parents=True)
    link = in_dir / name
    _link(cur, link)
    if beside:
        _link_all(beside, in_dir)
        if beside.parent != beside:
            _link_all(beside.parent, in_dir.parent)
    return link


def _real_source(src: Path, ext: str) -> Path:
    """Absolute path of src. Follow a symlink only if its target says the same format (doc.pdf -> blob123)."""
    real = src.resolve()
    return real if canon(split_name(real)[1]) == ext else src.parent.resolve() / src.name


def clean_target(target: str) -> str:
    return target.strip().lower().lstrip(".")


def _install_tip(router: Router, s: str, d: str) -> str:
    """"calibre can do it: sudo apt install calibre", or nothing when no known tool would help."""
    names = router.missing(s, d)
    cmds = install_all_hint(names)
    if not cmds:
        return ""
    return f"{' + '.join(names)} can do it: {' && '.join(cmds)}"


def _check_options(route: list[Edge], opts: Options) -> None:
    """Refuse an option that would do nothing, instead of letting people think it worked."""
    last = route[-1]
    for name, works in (("quality", "jpg, webp, avif and heic pictures"), ("crf", "video such as mp4, mkv, mov and webm"),
                        ("resize", "pictures and video")):
        if getattr(opts, name) is not None and not last.backend.accepts(last.src, last.dst, name):
            extra = "; use --dpi for PDF pages" if name == "resize" and last.src == "pdf" else ""
            raise ConversionError(f"--{name} does nothing for .{route[0].src} -> .{last.dst} (it works for {works}{extra})")


def plan(router: Router, src: Path, target: str, opts: Options | None = None) -> list[Edge]:
    opts = opts or Options()
    route = _plan(router, src, target, opts)
    if opts.ocr:
        route = [*route, _ocr_step(router)]
    last = route[-1]
    if opts.resize and not last.multi and not last.backend.accepts(last.src, last.dst, "resize"):
        scale = router.same(last.dst, "resize")     # svg -> png is drawn by LibreOffice, which can't scale
        route = [*route, scale] if scale else route
    _check_options(route, opts)
    return route


def _ocr_step(router: Router) -> Edge:
    for b in router.backends:
        if b.accepts("pdf", "pdf", "ocr"):
            return Edge("pdf", "pdf", 1, b)
    raise ConversionError(f"--ocr needs ocrmypdf and Tesseract; install them with: {install_hint('ocrmypdf') or 'pip install ocrmypdf'}")


def _plan(router: Router, src: Path, target: str, opts: Options) -> list[Edge]:
    try:
        if src.is_dir():
            raise ConversionError("is a folder, not a file")
        if not src.is_file():
            raise ConversionError("file not found")
    except OSError as e:
        raise ConversionError(f"can't read it: {_why(e)}") from e
    if not os.access(src, os.R_OK):
        raise ConversionError("can't read it: Permission denied")
    target = clean_target(target)
    ext = split_name(src)[1]
    s, d = canon(ext), canon(target)
    if not ext:
        raise ConversionError("file has no extension; can't tell its format")
    if opts.ocr and d != "pdf":
        raise ConversionError("--ocr makes searchable PDFs, so it needs -t pdf (txt and md read scanned pages without it)")
    if s == d:
        if opts.ocr:
            return []  # the OCR step is the whole route
        for name in ("resize", "quality", "crf"):
            if getattr(opts, name) is not None:
                same = router.same(s, name)
                if same:
                    return [same]
        tip = " (--resize or --quality can change it)" if router.same(s, "resize") else ""
        raise ConversionError(f"already a .{ext} file{tip}")
    if s not in router.graph:
        tip = _install_tip(router, s, d)
        raise ConversionError(f"no installed tool reads .{ext} files" + (f"; {tip}" if tip else " (see `conv --doctor`)"))
    route = router.route(s, d)
    if not route:
        known = router.all_formats()
        if d not in known and families(d) == {"other"}:
            near = difflib.get_close_matches(d, sorted(known), 1)
            raise ConversionError(f"unknown format '{target}'" + (f", did you mean {near[0]}?" if near else "")
                                  + " (see `conv --formats`)")
        tip = _install_tip(router, s, d)
        if tip:
            raise ConversionError(f"no installed tool turns .{ext} into .{target}; {tip}")
        raise ConversionError(f"no route from .{ext} to .{target} with the installed tools "
                              f"(try `conv {shlex.quote(str(src))}` to list targets, "
                              "`conv --doctor` for missing tools)")
    return route


def final_names(src: Path, target: str, out_dir: Path, produced: list[Path]) -> list[Path]:
    stem = split_name(src)[0]
    if len(produced) == 1:
        return [out_dir / f"{stem}.{target}"]
    width = len(str(len(produced)))
    return [out_dir / f"{stem}-{i:0{width}d}.{target}" for i in range(1, len(produced) + 1)]


def reserve(router: Router, src: Path, target: str, out_dir: Path | None, batch: Batch,
            opts: Options | None = None) -> list[Edge]:
    """Plan src and claim its output name. The names of multi-page results are only known at the end."""
    src = Path(src)
    route = plan(router, src, target, opts)
    if route[0].src == route[0].dst and _key(Path(out_dir or src.parent) / f"{split_name(src)[0]}.{clean_target(target)}") == _key(src):
        raise ConversionError("the result would replace the original; put it in another folder with -o")
    if not route[-1].multi:
        batch.claim(Path(out_dir or src.parent) / f"{split_name(src)[0]}.{clean_target(target)}", src)
    return route


def _check_free(f: Path, overwrite: bool) -> None:
    if f.is_dir():
        raise ConversionError(f"{f} is a folder")
    if not overwrite and os.path.lexists(f):
        raise ConversionError(f"{f} already exists (use -y to overwrite)")


def _move_new(part: Path, f: Path) -> None:
    """Move part to f, failing if f appeared in the meantime."""
    try:
        os.link(part, f)
    except FileExistsError:
        raise ConversionError(f"{f} already exists (use -y to overwrite)") from None
    except OSError:  # no hard links here (USB sticks, some network drives)
        _check_free(f, False)
        os.rename(part, f)


def _publish(produced: list[Path], finals: list[Path], overwrite: bool, batch: Batch) -> None:
    """Move results into place. Each file appears complete or not at all, even if we are interrupted."""
    parts: list[Path] = []
    made: list[Path] = []
    f = finals[0]
    try:
        for p, f in zip(produced, finals):
            part = f.with_name(f".conv-{uuid.uuid4().hex}.part")
            parts.append(part)
            batch.temps.add(part)
            try:
                os.rename(p, part)
            except OSError:  # another disk
                shutil.copyfile(p, part)
        batch.check()
        for part, f in zip(parts, finals):
            if overwrite:
                os.replace(part, f)
            else:
                _move_new(part, f)
                made.append(f)
    except (OSError, ConversionError) as e:
        for m in made:  # don't leave half a set of pages
            m.unlink(missing_ok=True)
        if isinstance(e, OSError):
            raise ConversionError(f"can't write {f}: {_why(e)}") from e
        raise
    finally:
        for part in parts:
            part.unlink(missing_ok=True)
            batch.temps.discard(part)


def convert(router: Router, src: Path, target: str, out_dir: Path | None = None,
            overwrite: bool = False, opts: Options | None = None, batch: Batch | None = None) -> Result:
    opts = opts or Options()
    batch = batch or Batch()
    target = clean_target(target)
    src = Path(src)
    out_dir = Path(out_dir) if out_dir else src.parent
    route = reserve(router, src, target, out_dir, batch, opts)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        why = "it is not a folder" if isinstance(e, FileExistsError) else _why(e)
        raise ConversionError(f"can't use {out_dir} as the output folder: {why}") from e
    if not route[-1].multi:
        _check_free(out_dir / f"{split_name(src)[0]}.{target}", overwrite)

    try:
        with tempfile.TemporaryDirectory(prefix="conv-", dir=temp_root(), ignore_cleanup_errors=True) as tmp:
            batch.temps.add(Path(tmp))
            try:
                produced = _run_route(route, src, Path(tmp), opts, batch)
                finals = final_names(src, target, out_dir, produced)
                for f in finals:
                    batch.claim(f, src)
                    _check_free(f, overwrite)
                _publish(produced, finals, overwrite, batch)
            finally:
                batch.temps.discard(Path(tmp))
    except OSError as e:
        raise ConversionError(f"{_why(e)}" + (f": {e.filename}" if e.filename else "")) from e
    return Result(src, finals, route)


def _run_route(route: list[Edge], src: Path, tmp: Path, opts: Options, batch: Batch) -> list[Path]:
    stem = split_name(src)[0]
    cur = _real_source(src, route[0].src)
    home = cur.parent
    produced: list[Path] = []
    for i, edge in enumerate(route):
        batch.check()
        if batch.on_step:
            batch.on_step(src, i + 1, len(route), edge)
        step_dir = tmp / f"step{i}"
        step_dir.mkdir()
        # backends see canonical extensions; the requested spelling is applied at the end
        name, needs_link = f"{stem}.{edge.dst}", split_name(cur)[1] != edge.src
        in_name = f"{split_name(cur)[0]}.{edge.src}"
        if (families(edge.src) | families(edge.dst)) & MEDIA:
            name, in_name = ODD_CHARS.sub("_", name), ODD_CHARS.sub("_", in_name)
            needs_link = needs_link or bool(ODD_CHARS.search(str(cur.relative_to(cur.anchor))))
        # an html step made from notes.md still points at the images next to notes.md
        beside = home if edge.src in MARKUP and route[0].src in MARKUP else None
        if needs_link or (beside and i > 0):
            cur = _stand_in(cur, in_name, step_dir, beside)
        try:
            # size and quality belong to the last step only: twice 50% would be 25%
            step = opts if i == len(route) - 1 else replace(opts, quality=None, crf=None, resize=None)
            produced = edge.backend.convert(cur, step_dir / name, step)
        except ConversionError:
            raise
        except Exception as e:  # library errors (pdf2docx, pymupdf, ...)
            raise ConversionError(f"{edge.backend.name}: {type(e).__name__}: {e}") from e
        if not produced:
            raise ConversionError(f"{edge.backend.name}: no output produced")
        cur = produced[0]
    return produced
