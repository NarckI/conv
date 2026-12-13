"""conv: convert files between formats using whatever converters are installed."""
from __future__ import annotations

import argparse
import glob
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import __version__
from .backends import ALL, ConversionError, Options
from .engine import convert, plan
from .formats import FAMILIES, canon, family, split_name
from .router import Router
from .system import WINDOWS, install_all_hint, install_hint, os_name
from .updater import Notice, check as check_update, update as do_update

EPILOG = """examples:
  conv video.webm -t mp4            convert one file
  conv *.heic -t jpg -o out/        batch into a folder
  conv report.pdf -t docx           PDF to Word (pdf2docx)
  conv slides.pptx -t pdf           office files via LibreOffice
  conv notes.md -t docx             markup via pandoc
  conv photo.png                    list what a file can become
  conv report.pdf -t odt -n         show the route without converting
  conv --formats                    every format and its targets
  conv --doctor                     which tools are installed / missing
  conv --update                     update conv itself from GitHub
"""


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
    for f in files:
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
    print("\nuse: conv FILE -t EXT")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="conv", description="Convert files between formats.",
                                epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="*", type=Path, help="input file(s)")
    p.add_argument("-t", "--to", metavar="EXT", help="target format, e.g. pdf, mp4, jpg, docx")
    p.add_argument("-o", "--outdir", type=Path, help="output folder (default: next to each input)")
    p.add_argument("-y", "--overwrite", action="store_true", help="replace existing outputs")
    p.add_argument("-j", "--jobs", type=int, default=min(4, os.cpu_count() or 1),
                   help="files converted in parallel (default: %(default)s)")
    p.add_argument("-n", "--dry-run", action="store_true", help="show the route only")
    p.add_argument("--dpi", type=int, default=150, help="resolution for PDF -> image (default: 150)")
    p.add_argument("--lang", default="eng", help="OCR language for tesseract (default: eng)")
    p.add_argument("-v", "--verbose", action="store_true", help="print the commands being run")
    p.add_argument("--formats", action="store_true", help="list every supported conversion")
    p.add_argument("--doctor", action="store_true", help="show installed and missing converters")
    p.add_argument("--update", action="store_true", help="update conv to the latest version on GitHub")
    p.add_argument("--check-update", action="store_true", help="only check whether an update exists")
    p.add_argument("-V", "--version", action="version", version=f"conv {__version__}")
    a = p.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # odd file names must not crash a Windows console
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    if a.update:
        return do_update()
    if a.check_update:
        return check_update()
    if WINDOWS:
        a.files = expand_globs(a.files)

    notice = Notice()
    try:
        return run(p, a)
    finally:
        notice.finish()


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


def run(p: argparse.ArgumentParser, a: argparse.Namespace) -> int:
    router = Router()
    if a.doctor:
        return cmd_doctor(router)
    if a.formats:
        return cmd_formats(router)
    if not a.files:
        p.print_help()
        return 2
    if not a.to:
        return cmd_list(router, a.files)

    target = a.to.lower().lstrip(".")
    opts = Options(dpi=a.dpi, verbose=a.verbose, extra={"lang": a.lang})

    if a.dry_run:
        bad = 0
        for f in a.files:
            try:
                print(f"{f}: {route_str(plan(router, f, target))}")
            except ConversionError as e:
                print(f"{f}: error: {e}", file=sys.stderr)
                bad += 1
        return 1 if bad else 0

    total, failed, done = len(a.files), 0, 0
    width = len(str(total))

    def job(f: Path):
        t0 = time.monotonic()
        r = convert(router, f, target, a.outdir, a.overwrite, opts)
        return r, time.monotonic() - t0

    with ThreadPoolExecutor(max_workers=max(1, a.jobs)) as ex:
        futs = {ex.submit(job, f): f for f in a.files}
        try:
            for fut in as_completed(futs):
                f = futs[fut]
                done += 1
                tag = f"[{done:{width}d}/{total}] " if total > 1 else ""
                try:
                    r, secs = fut.result()
                except ConversionError as e:
                    failed += 1
                    print(f"{tag}error: {f}: {e}", file=sys.stderr, flush=True)
                    continue
                outs = r.outputs
                shown = str(outs[0]) if len(outs) == 1 else f"{outs[0]} ... ({len(outs)} files)"
                via = "+".join(e.backend.name for e in r.route)
                print(f"{tag}{f} -> {shown}  [{via}, {secs:.1f}s]", flush=True)
        except KeyboardInterrupt:
            for fu in futs:
                fu.cancel()
            print("\ninterrupted", file=sys.stderr)
            return 130
    if total > 1:
        print(f"{total - failed}/{total} converted" + (f", {failed} failed" if failed else ""))
    return 1 if failed else 0


def pdf2doc_main(argv=None) -> int:
    """Old `pdf2doc` command: pdf2doc FILE.pdf [-f docx|odt] [-o DIR]."""
    p = argparse.ArgumentParser(prog="pdf2doc", description="Convert PDF to DOCX or ODT (alias of conv).")
    p.add_argument("files", nargs="+")
    p.add_argument("-f", "--format", choices=("docx", "odt"), default="docx")
    p.add_argument("-o", "--outdir")
    a = p.parse_args(argv)
    args = [*a.files, "-t", a.format] + (["-o", a.outdir] if a.outdir else [])
    return main(args)


if __name__ == "__main__":
    sys.exit(main())
