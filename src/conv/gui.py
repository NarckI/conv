"""Optional desktop entry point and batch worker. Only the window needs Tk."""
from __future__ import annotations

import io
import multiprocessing
import os
import sys
import tempfile
import threading
import time
from contextlib import redirect_stderr
from pathlib import Path

from .backends import ConversionError, Options
from .cli import GRACE
from .engine import Batch, convert, reserve, temp_root
from .formats import canon, split_name
from .router import Router


def common_targets(router: Router, files: list[Path]) -> list[str]:
    """Ask once per source format, including aliases and compound extensions."""
    extensions = {canon(split_name(f)[1]) for f in files}
    choices = [set(router.targets(ext)) for ext in extensions]
    return sorted(set.intersection(*choices)) if choices else []


def run_batch(router, files, target, folder, overwrite, batch, report):
    """Reserve in CLI order, then run one file at a time in the worker."""
    opts = Options(extra={"stop": batch.stop})
    ready = []
    for src in files:
        if batch.stop.is_set():
            return
        try:
            reserve(router, src, target, folder, batch, opts)
            ready.append(src)
        except (ConversionError, OSError) as e:
            report(src, "Failed", str(e))

    for src in ready:
        if batch.stop.is_set():
            return
        try:
            # Keep backend warnings (e.g. missing PDF pages) visible without a console.
            with redirect_stderr(io.StringIO()) as warnings:
                result = convert(router, src, target, folder, overwrite, opts, batch)
        except Exception as e:
            if batch.stop.is_set():
                return
            report(src, "Failed", str(e) or type(e).__name__)
        else:
            outputs = result.outputs
            detail = outputs[0].name if len(outputs) == 1 else f"{len(outputs)} files · {outputs[0].name} …"
            note = warnings.getvalue().strip()
            report(src, "Warning" if note else "Done", detail + ("\n" + note if note else ""))


def _worker(pipe, stop, work, router, files, target, folder, overwrite):
    os.environ.update(TMPDIR=work, TEMP=work, TMP=work)

    def report(src, status, detail):
        pipe.send((src, status, detail))

    def step(src, number, total, edge):
        report(src, "Converting", f"Step {number} of {total} · {edge.backend.name}")

    def cancel():
        stop.wait()
        # External tools watch stop. In-process libraries may not return for minutes.
        time.sleep(GRACE)
        try:
            batch.abort()
        finally:
            os._exit(130)  # only this dedicated worker, as for Ctrl-C in the CLI

    batch = Batch(files, stop=stop, on_step=step)
    threading.Thread(target=cancel, daemon=True).start()
    run_batch(router, files, target, folder, overwrite, batch, report)


class Conversion:
    """One isolated batch. The Tk thread polls the pipe, never waits for a converter."""

    def __init__(self, router, files, target, folder, overwrite):
        ctx = multiprocessing.get_context("spawn")  # never fork a running Tk interpreter
        self.stop = ctx.Event()
        # Keep control of temporary files even if a tool (e.g. LibreOffice) is killed.
        self.work = tempfile.TemporaryDirectory(prefix="conv-", dir=temp_root(), ignore_cleanup_errors=True)
        self.reader, writer = ctx.Pipe(duplex=False)
        args = (writer, self.stop, self.work.name, router, files, target, folder, overwrite)
        self.process = ctx.Process(target=_worker, args=args)
        with writer:
            self.process.start()

    def poll(self):
        # Check for exit first, then drain any final messages, including the last result.
        finished = not self.process.is_alive()
        updates = []
        while self.reader.poll():
            try:
                updates.append(self.reader.recv())
            except EOFError:
                break
        if finished:
            self.reader.close()
            self.process.join()
            self.process.close()
            self.work.cleanup()
        return updates, finished


def _startup_error(message: str) -> int:
    if sys.stderr:
        print(message, file=sys.stderr)
    elif sys.platform == "win32":  # A GUI launcher has no console and Tk itself might be missing.
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, "conv", 0x10)
    return 1


def main(files=None) -> int:
    try:
        import tkinter as tk
    except ImportError:
        return _startup_error("The conv window needs Tk for Python. On Debian, run sudo apt install python3-tk. "
                              "See README.md for other systems.")

    try:
        from tkinterdnd2 import TkinterDnD
        root = TkinterDnD.Tk()
    except (ImportError, RuntimeError) as e:
        return _startup_error(f"The conv window needs tkinterdnd2 ({e}). Install the gui extra in the conv "
                              'folder with python -m pip install -e ".[gui]".')
    except tk.TclError as e:
        return _startup_error(f"Cannot open the conv window. {e}")

    from .window import Window
    Window(root, Router(), list(map(Path, sys.argv[1:])) if files is None else files)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
