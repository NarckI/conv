"""Backend interface shared by every converter."""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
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
    quality: int | None = None      # 1-100, pictures
    crf: int | None = None          # video: lower is better and bigger
    resize: tuple | None = None     # ("%", 50) or (width, height); 0 = no limit on that side
    ocr: bool = False               # add a text layer to scanned pages (target pdf)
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

    def possible(self) -> list[Edge]:
        """What it would offer when fully installed, for "install X" hints. Only differs where edges() asks the tool."""
        return self.edges()

    def accepts(self, src: str, dst: str, option: str) -> bool:
        """Whether converting src -> dst can use this option (quality, crf or resize)."""
        return False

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


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill proc and everything it started: wrappers like soffice leave the real program running otherwise.

    Children stay in our process group (no new session), so Ctrl-C in the terminal still reaches them all.
    """
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        else:
            out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
            kids: dict[int, list[int]] = {}
            for pid, ppid in (map(int, ln.split()) for ln in out.splitlines()):
                kids.setdefault(ppid, []).append(pid)
            todo = list(kids.get(proc.pid, []))
            while todo:
                pid = todo.pop()
                todo += kids.get(pid, [])
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
    except (OSError, ValueError, subprocess.SubprocessError):
        pass  # no ps/taskkill: the direct child is still killed below
    proc.kill()


def _communicate(proc, timeout, stop):
    """A window can cancel a long-running tool without sending Ctrl-C to the whole app."""
    if stop is None:
        return proc.communicate(timeout=timeout)
    deadline = time.monotonic() + timeout
    while not stop.is_set():
        try:
            return proc.communicate(timeout=min(0.2, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                raise
    raise ConversionError("interrupted")  # run() kills this tool and its children


def run(cmd: list, opts: Options, timeout: int = 3600, cwd=None, env=None) -> subprocess.CompletedProcess:
    """Run a tool quietly. Raises ConversionError (with .returncode when the tool ran and failed)."""
    if not cmd[0]:
        raise ConversionError("a needed tool is not installed (see `conv --doctor`)")
    cmd = [str(c) for c in cmd]
    name = Path(cmd[0]).name
    if opts.verbose:
        print("  $ " + " ".join(cmd), flush=True)
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", cwd=cwd, env=env)
    except OSError as e:
        raise ConversionError(f"could not run {name}: {e.strerror or e}") from e
    with proc:
        try:
            out, err = _communicate(proc, timeout, opts.extra.get("stop"))
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            raise ConversionError(f"{name} timed out after {timeout}s")
        except BaseException:
            _kill_tree(proc)
            raise
    if proc.returncode != 0:
        lines = [ln.strip() for ln in (err.strip() or out.strip()).splitlines() if ln.strip()]
        if len(lines) > 5:  # the cause is usually first (ffmpeg) or last (most others)
            lines = [*lines[:2], "...", *lines[-3:]]
        code = proc.returncode
        failure = ConversionError(f"{name} failed: " + (" | ".join(lines) or (
            f"killed by signal {-code}" if code < 0 else f"exit code {code}, no message")))
        failure.returncode = code
        raise failure
    return subprocess.CompletedProcess(cmd, 0, out, err)


def expect(path: Path, allow_empty: bool = False) -> list[Path]:
    if not path.exists() or (path.stat().st_size == 0 and not allow_empty):
        raise ConversionError(f"no output produced ({path.name})")
    return [path]
