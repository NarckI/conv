"""conv: convert files between formats using whatever converters are installed."""
from __future__ import annotations

import argparse
import glob
import os
import re
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from pathlib import Path

from . import __version__
from .backends import ALL, ConversionError, Options
from .engine import Batch, clean_target, convert, plan, reserve, temp_root
from .formats import FAMILIES, canon, family, split_name
from .router import Router
from .system import WINDOWS, install_all_hint, install_hint, os_name
from .updater import DEBIAN, Notice, check as check_update, update as do_update

EPILOG = """examples:
  conv video.webm -t mp4            convert one file
  conv *.heic -t jpg -o out/        batch into a folder
  conv report.pdf -t docx           PDF to Word (pdf2docx)
  conv slides.pptx -t pdf           office files via LibreOffice
  conv notes.md -t docx             markup via pandoc
  conv *.jpg -t jpg --resize 1600 --quality 80 -o small/
                                    smaller copies of pictures
  conv scan.pdf -t pdf --ocr -o out/
                                    make a scanned PDF searchable
  conv photo.png                    list what a file can become
  conv report.pdf -t odt -n         show the route without converting
  conv --formats                    every format and its targets
  conv --doctor                     which tools are installed / missing
  conv --gui                        open the file converter window
"""


MAX_DPI = 1200  # an A4 page is already 400 MB in memory at this resolution
GRACE = 3.0  # seconds that running jobs get to stop after Ctrl-C


def int_between(low: int, high: int | None = None):
    def parse(text: str) -> int:
        try:
            n = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"'{text}' is not a whole number") from None
        if n < low or (high is not None and n > high):
            raise argparse.ArgumentTypeError(f"must be {low} to {high}" if high else f"must be {low} or more")
        return n
    return parse


def size(text: str) -> tuple:
    """--resize: 50% | 1600 (width) | x1080 (height) | 1600x1200 (fit inside)."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)%", text)
    if m and 0 < float(m[1]) <= 1000:
        return "%", float(m[1])
    m = re.fullmatch(r"(\d{1,5})?(?:[xX](\d{1,5})?)?", text)
    w, h = (int(m[1] or 0), int(m[2] or 0)) if m else (0, 0)
    if not w and not h:
        raise argparse.ArgumentTypeError(f"'{text}' is not a size; use 50%, 1600 (width), x1080 (height) or 1600x1200")
    return w, h


def route_str(route) -> str:
    return " -> ".join([route[0].src] + [f"{e.dst} ({e.backend.name})" for e in route])


def cmd_doctor(router: Router) -> int:
    have = {b.name for b in router.backends}
    print("Converters:\n")
    for b in ALL:
        mark = "ok " if b.name in have else "-- "
        hint = "" if b.name in have else f"   install: {install_hint(b.name) or b.apt}"
        print(f"  {mark} {b.name:16} {b.about}{hint}")
    missing = [b.name for b in ALL if b.name not in have]
    cmds = install_all_hint(missing)
    if cmds:
        print("\nInstall the missing ones with:")
        for c in cmds:
            print(f"  {c}")
    print(f"\n{len(router.all_formats())} formats available ({os_name()}, conv {__version__}).")
    return 0


def cmd_formats(router: Router) -> int:
    fmts = router.all_formats()
    by_fam: dict[str, list[str]] = {}
    for f in sorted(fmts):
        by_fam.setdefault(family(f), []).append(f)
    order = list(FAMILIES) + ["other"]
    for fam in order:
        if fam not in by_fam:
            continue
        print(f"\n{fam.upper()}")
        for f in by_fam[fam]:
            tg = router.targets(f)
            if tg:
                print(f"  {f:8} -> {' '.join(tg)}")
    return 0


def cmd_list(router: Router, files: list[Path]) -> int:
    bad = 0
    for f in files:
        if not os.path.isfile(f):  # unlike Path.is_file, never raises
            why = "is a folder, not a file" if os.path.isdir(f) else "file not found"
            print(f"error: {f}: {why}", file=sys.stderr)
            bad += 1
            continue
        ext = canon(split_name(f)[1])
        tg = router.targets(ext)
        if not tg:
            print(f"{f}: no converters for .{ext or '?'} files")
            continue
        print(f"{f} (.{ext}) can become:")
        groups: dict[str, list[str]] = {}
        for d in tg:
            groups.setdefault(family(d), []).append(d)
        for fam, ds in groups.items():
            print(f"  {fam:13} {' '.join(ds)}")
    if bad < len(files):
        print("\nuse: conv FILE -t EXT")
    return 1 if bad else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="conv", description="Convert files between formats.",
                                epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="*", type=Path, help="input file(s)")
    p.add_argument("-t", "--to", metavar="EXT", help="target format, e.g. pdf, mp4, jpg, docx")
    p.add_argument("-o", "--outdir", type=Path, help="output folder (default: next to each input)")
    p.add_argument("-y", "--overwrite", action="store_true", help="replace existing outputs")
    p.add_argument("-j", "--jobs", type=int_between(1), default=min(4, os.cpu_count() or 1),
                   help="files converted in parallel (default: %(default)s)")
    p.add_argument("-n", "--dry-run", action="store_true", help="show the route only")
    p.add_argument("--dpi", type=int_between(1, MAX_DPI), default=150,
                   help="resolution for PDF -> image (default: %(default)s)")
    p.add_argument("--resize", type=size, metavar="SIZE",
                   help="pictures and video: 50%%, 1600 (width), x1080 (height) or 1600x1200 (fit inside); "
                        "keeps the shape, and only a percentage can enlarge")
    p.add_argument("--quality", type=int_between(1, 100), metavar="1-100",
                   help="jpg, webp, avif, heic pictures: lower is smaller (jpg default: 92)")
    p.add_argument("--crf", type=int_between(0, 63), metavar="N",
                   help="video quality: lower is better and bigger (default: 20, webm 32)")
    p.add_argument("--ocr", action="store_true",
                   help="with -t pdf: make scanned pages searchable (needs ocrmypdf); pages with text stay as they are")
    p.add_argument("--lang", default="eng", help="OCR language for tesseract, e.g. eng, fil or eng+fil (default: eng)")
    p.add_argument("-v", "--verbose", action="store_true", help="print the commands being run")
    p.add_argument("--gui", action="store_true", help="open the file converter window" +
                   ("" if DEBIAN else " (needs the gui extra)"))
    p.add_argument("--formats", action="store_true", help="list every supported conversion")
    p.add_argument("--doctor", action="store_true", help="show installed and missing converters")
    p.add_argument("--update", action="store_true", help="show how to update the .deb with apt" if DEBIAN
                   else "update conv to the latest version on GitHub")
    p.add_argument("--check-update", action="store_true", help="check for a newer release on GitHub")
    p.add_argument("-V", "--version", action="version", version=f"conv {__version__}")
    a = p.parse_intermixed_args(argv)  # allows `conv a.png -t jpg b.png`
    for stream in (sys.stdout, sys.stderr):  # odd file names must not crash a Windows console
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    if a.update:
        return do_update()
    if a.check_update:
        return check_update()
    if WINDOWS:
        a.files = expand_globs(a.files)
    if a.gui:
        from .gui import main as gui_main
        return gui_main(a.files)

    notice = Notice()
    try:
        code = run(p, a)
        sys.stdout.flush()
        return code
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except BrokenPipeError:  # e.g. `conv --formats | head`
        mute_stdout()
        return 1
    finally:
        notice.finish()


def mute_stdout() -> None:
    """The reader is gone: send the rest to nowhere, so Python doesn't complain while exiting."""
    try:
        fd = sys.stdout.fileno()
    except (OSError, ValueError):
        return
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, fd)
    os.close(null)


def expand_globs(files: list[Path]) -> list[Path]:
    """cmd.exe and PowerShell pass `*.png` through unexpanded: do it here."""
    out: list[Path] = []
    for f in files:
        s = str(f)
        if any(c in s for c in "*?[") and not f.exists():
            hits = sorted(glob.glob(s))
            out += [Path(h) for h in hits] or [f]
        else:
            out.append(f)
    return out


def unique(files: list[Path]) -> list[Path]:
    """Keep the first occurrence and its place in the output reservation order."""
    first = {}
    for f in files:
        first.setdefault(f.parent.resolve() / f.name, f)
    return list(first.values())


def run(p: argparse.ArgumentParser, a: argparse.Namespace) -> int:
    root = temp_root()
    if root:  # the converters' own temp files too
        os.environ["TMPDIR"] = root
    router = Router()
    if a.doctor:
        return cmd_doctor(router)
    if a.formats:
        return cmd_formats(router)
    if not a.files:
        p.print_help()
        return 2
    if a.to is None:
        return cmd_list(router, a.files)

    target = clean_target(a.to)
    if not target:
        p.error("argument -t/--to: give a format, e.g. -t pdf")
    a.files = unique(a.files)
    opts = Options(dpi=a.dpi, verbose=a.verbose, quality=a.quality, crf=a.crf, resize=a.resize, ocr=a.ocr,
                   extra={"lang": a.lang, "threads": max(1, (os.cpu_count() or 1) // min(a.jobs, len(a.files)))})

    if a.dry_run:
        bad = 0
        for f in a.files:
            try:
                print(f"{f}: {route_str(plan(router, f, target, opts))}")
            except ConversionError as e:
                print(f"{f}: error: {e}", file=sys.stderr)
                bad += 1
        return 1 if bad else 0

    total, failed, done = len(a.files), 0, 0
    width = len(str(total))
    batch = Batch(a.files)

    def tag() -> str:
        return f"[{done:{width}d}/{total}] " if total > 1 else ""

    def fail(f: Path, e: Exception) -> None:
        nonlocal failed
        failed += 1
        text = str(e) if isinstance(e, ConversionError) else f"{type(e).__name__}: {e}"
        print(f"{tag()}error: {f}: {text}", file=sys.stderr, flush=True)

    def job(f: Path):
        t0 = time.monotonic()
        r = convert(router, f, target, a.outdir, a.overwrite, opts, batch)
        return r, time.monotonic() - t0

    # Claim the output names in the order given, so which file wins a clash doesn't depend on timing.
    ready = []
    for f in a.files:
        try:
            reserve(router, f, target, a.outdir, batch, opts)
            ready.append(f)
        except (ConversionError, OSError) as e:
            done += 1
            fail(f, e)

    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        futs = {}
        try:
            for f in ready:
                futs[ex.submit(job, f)] = f
            for fut in as_completed(futs):
                f = futs[fut]
                done += 1
                try:
                    r, secs = fut.result()
                except Exception as e:  # one bad file must not stop the others
                    fail(f, e)
                    continue
                outs = r.outputs
                shown = str(outs[0]) if len(outs) == 1 else f"{outs[0]} ... ({len(outs)} files)"
                via = "+".join(e.backend.name for e in r.route)
                print(f"{tag()}{f} -> {shown}  [{via}, {secs:.1f}s]", flush=True)
        except KeyboardInterrupt:
            interrupted(futs, batch)
            return 130
    if total > 1:
        print(f"{total - failed}/{total} converted" + (f", {failed} failed" if failed else ""))
    return 1 if failed else 0


def children(pid: int) -> list[int]:
    """Processes started by pid, and theirs (soffice is a wrapper). Empty where pgrep is missing (Windows)."""
    try:
        out = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout
    except OSError:
        return []
    kids = [int(x) for x in out.split()]
    return kids + [g for k in kids for g in children(k)]


def signal_children(sig: int) -> None:
    for pid in children(os.getpid()):
        try:
            os.kill(pid, sig)
        except OSError:
            pass  # already gone


def interrupted(futs, batch: Batch) -> None:
    """Ctrl-C: publish nothing more, stop the running converters and quit without waiting for a long job."""
    batch.stop.set()
    print("\ninterrupted", file=sys.stderr, flush=True)
    running = [fu for fu in futs if not fu.cancel()]
    try:
        signal_children(signal.SIGTERM)
        busy = wait(running, timeout=GRACE).not_done
        if busy:
            signal_children(getattr(signal, "SIGKILL", signal.SIGTERM))
            busy = wait(running, timeout=1).not_done
    except KeyboardInterrupt:  # pressed again
        signal_children(getattr(signal, "SIGKILL", signal.SIGTERM))
        busy = running
    if busy:  # in-process work (pdf2docx) can't be stopped, and a normal exit would wait for it
        batch.abort()
        os._exit(130)


def pdf2doc_main(argv=None) -> int:
    """Old `pdf2doc` command: pdf2doc FILE.pdf [-f docx|odt] [-o DIR]."""
    p = argparse.ArgumentParser(prog="pdf2doc", description="Convert PDF to DOCX or ODT (alias of conv).")
    p.add_argument("files", nargs="+")
    p.add_argument("-f", "--format", choices=("docx", "odt"), default="docx")
    p.add_argument("-o", "--outdir")
    a = p.parse_args(argv)
    args = ["-t", a.format] + ([f"--outdir={a.outdir}"] if a.outdir else [])
    return main([*args, "--", *a.files])  # names may start with "-"


if __name__ == "__main__":
    sys.exit(main())
