"""Backend interface shared by every converter."""
from __future__ import annotations

import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from ..system import find


class ConversionError(Exception):
    pass


# PyMuPDF (and pdf2docx, built on it) is not thread-safe: serialize in-process use.
MUPDF_LOCK = threading.Lock()


@dataclass
class Options:
    dpi: int = 150
    verbose: bool = False
    extra: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    cost: float
    backend: "Backend"
    multi: bool = False  # may produce several files (only allowed as the last step)

    def __repr__(self):
        return f"{self.src}->{self.dst}[{self.backend.name}]"


class Backend:
    name = "base"
    needs: tuple[str, ...] = ()     # executables
    apt: str = ""                   # label for non-system deps, e.g. "(pip) pymupdf"
    about = ""

    def available(self) -> bool:
        return all(find(n) for n in self.needs)

    def edges(self) -> list[Edge]:
        raise NotImplementedError

    def convert(self, src: Path, dst: Path, opts: Options) -> list[Path]:
        """Write dst (or several files next to it) and return the produced files."""
        raise NotImplementedError

    # helpers ---------------------------------------------------------------
    def _e(self, srcs, dsts, cost=1.0, multi=False) -> list[Edge]:
        out = []
        for s in srcs:
            for d in dsts:
                if s != d:
                    out.append(Edge(s, d, cost, self, multi))
        return out


def run(cmd: list, opts: Options, timeout: int = 3600, cwd=None, env=None) -> subprocess.CompletedProcess:
    if opts.verbose:
        print("  $ " + " ".join(str(c) for c in cmd), flush=True)
    try:
        r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, cwd=cwd, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ConversionError(f"{Path(str(cmd[0])).name} timed out after {timeout}s")
    if r.returncode != 0:
        msg = (r.stderr.strip() or r.stdout.strip()).splitlines()[-5:]
        raise ConversionError(f"{Path(str(cmd[0])).name} failed: " + " | ".join(msg))
    return r


def expect(path: Path) -> list[Path]:
    if not path.exists() or path.stat().st_size == 0:
        raise ConversionError(f"no output produced ({path.name})")
    return [path]
