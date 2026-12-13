"""Run a conversion route for one file: temp workspace, step by step, then move results out."""
from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .backends import ConversionError, Edge, Options
from .formats import canon, split_name
from .router import Router


@dataclass
class Result:
    src: Path
    outputs: list[Path]
    route: list[Edge]


def _link(target: Path, link: Path) -> None:
    """Symlink, or hard link / copy where symlinks need admin rights (Windows)."""
    try:
        link.symlink_to(target)
    except OSError:
        try:
            os.link(target, link)
        except OSError:
            shutil.copy2(target, link)


def plan(router: Router, src: Path, target: str) -> list[Edge]:
    if not src.is_file():
        raise ConversionError("file not found")
    stem, ext = split_name(src)
    s, d = canon(ext), canon(target)
    if not ext:
        raise ConversionError("file has no extension; can't tell its format")
    if s == d:
        raise ConversionError(f"already a .{ext} file")
    if s not in router.graph:
        raise ConversionError(f"no installed tool reads .{ext} files (see `conv --doctor`)")
    route = router.route(s, d)
    if not route:
        raise ConversionError(f"no route from .{ext} to .{target} with the installed tools "
                              f"(try `conv {src.name}` to list targets, `conv --doctor` for missing tools)")
    return route


def final_names(src: Path, target: str, out_dir: Path, produced: list[Path]) -> list[Path]:
    stem = split_name(src)[0]
    if len(produced) == 1:
        return [out_dir / f"{stem}.{target}"]
    width = len(str(len(produced)))
    return [out_dir / f"{stem}-{i:0{width}d}.{target}" for i in range(1, len(produced) + 1)]


def convert(router: Router, src: Path, target: str, out_dir: Path | None = None,
            overwrite: bool = False, opts: Options | None = None) -> Result:
    opts = opts or Options()
    target = target.lower().lstrip(".")
    src = Path(src)
    route = plan(router, src, target)
    out_dir = Path(out_dir) if out_dir else src.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    single = out_dir / f"{split_name(src)[0]}.{target}"
    if single.exists() and not overwrite:
        raise ConversionError(f"{single} already exists (use -y to overwrite)")

    stem = split_name(src)[0]
    with tempfile.TemporaryDirectory(prefix="conv-", ignore_cleanup_errors=True) as tmp:
        cur = src.resolve()
        produced: list[Path] = []
        for i, edge in enumerate(route):
            step_dir = Path(tmp) / f"step{i}"
            step_dir.mkdir()
            # backends see canonical extensions; the requested spelling is applied at the end
            dst = step_dir / f"{stem}.{edge.dst}"
            if split_name(cur)[1] != edge.src and canon(split_name(cur)[1]) == edge.src:
                # e.g. photo.jpeg -> give the backend photo.jpg (tools pick format by suffix)
                alias = step_dir / f"in-{stem}.{edge.src}"
                _link(cur, alias)
                cur = alias
            try:
                produced = edge.backend.convert(cur, dst, opts)
            except ConversionError:
                raise
            except Exception as e:  # library errors (pdf2docx, pymupdf, ...)
                raise ConversionError(f"{edge.backend.name}: {type(e).__name__}: {e}") from e
            cur = produced[0]
        finals = final_names(src, target, out_dir, produced)
        if not overwrite:
            clash = [f for f in finals if f.exists()]
            if clash:
                raise ConversionError(f"{clash[0]} already exists (use -y to overwrite)")
        for p, f in zip(produced, finals):
            shutil.move(str(p), f)
    return Result(src, finals, route)
