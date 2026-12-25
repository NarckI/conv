"""LibreOffice headless: office documents, spreadsheets, slides, drawings."""
from __future__ import annotations

import contextlib
import csv
import io
import itertools
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from ..system import cache_dir, find
from .base import Backend, ConversionError, Options, run
from .text import embed_images, read_text

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

WRITER_IN = "doc docx docm odt ott fodt rtf txt html wpd wps pages".split()
WRITER_OUT = "doc docx odt fodt rtf txt pdf html epub".split()
CALC_IN = "xls xlsx xlsm ods fods csv tsv numbers dbf".split()
CALC_OUT = "xls xlsx ods fods csv pdf html".split()
IMPRESS_IN = "ppt pptx odp fodp key".split()
IMPRESS_OUT = "ppt pptx odp fodp pdf".split()
DRAW_IN = "odg vsd vsdx cdr pub svg".split()
DRAW_OUT = "odg pdf svg".split()  # no png: it would hold the first page only, going through pdf keeps them all

# export filter overrides (ext -> "ext:Filter:options")
WRITER_FILTERS = {"txt": "txt:Text (encoded):UTF8,,,,false", "html": "html:XHTML Writer File:UTF8"}
# csv: comma, double quotes (only where needed), UTF-8, from line 1, values as shown, -1 = every sheet
CALC_FILTERS = {"csv": "csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1",
                "html": "html:XHTML Calc File:UTF8"}
IMPORT_FILTERS = {"html": "HTML (StarWriter)", "txt": "Text (encoded):UTF8"}

PROFILES = 16
MAX_ROWS, XLS_ROWS = 1048576, 65536  # rows per sheet: LibreOffice, .xls
# csv values LibreOffice would change on import: 00123, +639171234567, 16+ digits, 1/2 (a date), 1E5
FRAGILE = re.compile(r"0\d+|\+\d{5,}|\d{16,}|\d{1,2}[/-]\d{1,2}|\d+[eE]\d+")


def _csv_filter(text: str, ext: str, max_rows: int) -> str:
    """Import filter for this csv/tsv: its delimiter, and which columns must stay plain text."""
    def rows(delim):
        return csv.reader(io.StringIO(text, newline=None), delimiter=delim)

    delim, keep, n = "\t" if ext == "tsv" else ",", set(), 0
    try:
        if ext == "csv":
            for d in ",;\t|":
                widths = {len(row) for row in itertools.islice(rows(d), 50) if row}
                if len(widths) == 1 and widths != {1}:
                    delim = d
                    break
        for n, row in enumerate(rows(delim), 1):
            keep.update(i for i, v in enumerate(row, 1) if FRAGILE.fullmatch(v.strip()))
    except csv.Error:  # oddly formed file: let LibreOffice make what it can of it
        pass
    if n > max_rows:  # LibreOffice would drop the rest without a word
        raise ConversionError(f"{n} rows don't fit: this conversion holds at most {max_rows} per sheet"
                              + (" (use xlsx instead of xls)" if max_rows == XLS_ROWS else ""))
    return f"CSV:{ord(delim)},34,76,1," + "/".join(f"{i}/2" for i in sorted(keep))


def _try_lock(f) -> bool:
    try:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except (BlockingIOError, PermissionError):  # in use
        return False
    except OSError:  # a disk without locks (some network homes): go on unlocked rather than wait forever
        return True


@contextlib.contextmanager
def _profile():
    """A profile folder nobody else is using: soffice runs sharing one collide, even across conv commands.
    The lock goes away with the process, so a crash never leaves a profile stuck."""
    base = cache_dir().absolute()
    base.mkdir(parents=True, exist_ok=True)
    while True:
        for i in range(PROFILES):
            with open(base / f"lo-profile-{i}.lock", "a") as f:  # closing the file unlocks it
                if _try_lock(f):
                    yield base / f"lo-profile-{i}"
                    return
        time.sleep(0.2)


class LibreOffice(Backend):
    name = "libreoffice"
    apt = "libreoffice"
    about = "office documents, spreadsheets, presentations, drawings"

    def _bin(self):
        return find("soffice") or find("libreoffice")

    def available(self):
        return bool(self._bin())

    def edges(self):
        e = []
        e += self._e(WRITER_IN, WRITER_OUT, 2)
        e += self._e(CALC_IN, CALC_OUT, 2)
        e += self._e(IMPRESS_IN, IMPRESS_OUT, 2)
        e += self._e(DRAW_IN, DRAW_OUT, 2.5)
        e += self._e(["svg"], ["png"], 2.5)
        # LibreOffice's HTML->PDF is mediocre; prefer other routes when they exist
        return [x if not (x.src == "html" and x.dst == "pdf") else x.__class__(x.src, x.dst, 3.5, self) for x in e]

    def _prepare(self, src: Path, ext: str, target: str, tmp: Path) -> tuple[Path, str | None]:
        """The file to load and its import filter. Text formats are loaded from a cleaned-up copy."""
        if ext not in ("html", "csv", "tsv", "txt"):
            return src, None
        copy = tmp / "in" / src.name
        copy.parent.mkdir()
        if ext == "html":
            embed_images(src, copy)
            return copy, IMPORT_FILTERS["html"]
        text = read_text(src)
        copy.write_text(text, encoding="utf-8", newline="")
        return copy, IMPORT_FILTERS.get(ext) or _csv_filter(text, ext, XLS_ROWS if target == "xls" else MAX_ROWS)

    def convert(self, src, dst, opts: Options):
        s, d = src.suffix[1:].lower(), dst.suffix[1:].lower()
        if s in CALC_IN:
            filt = CALC_FILTERS.get(d, d)
        elif s in WRITER_IN:
            filt = WRITER_FILTERS.get(d, d)
        else:
            filt = d
        with _profile() as prof, tempfile.TemporaryDirectory(prefix="conv-lo-", ignore_cleanup_errors=True) as tmp:
            src, infilter = self._prepare(src, s, d, Path(tmp))
            out = Path(tmp) / "out"
            cmd = [self._bin(), f"-env:UserInstallation={prof.as_uri()}", "--headless", "--norestore"]
            if infilter:
                cmd.append(f"--infilter={infilter}")
            r = run([*cmd, "--convert-to", filt, "--outdir", out, src], opts, timeout=600)
            outs = [p for p in out.glob("*") if p.suffix.lower() == f".{d}"]
            if not outs:
                lines = [x for x in (r.stdout + "\n" + r.stderr).splitlines() if x.strip() and "javaldx" not in x]
                msg = lines[-1] if lines else "no output"
                if "could not be loaded" in msg:
                    msg = "the file can't be opened (damaged or password-protected?)"
                raise ConversionError(f"LibreOffice could not convert {s} -> {d}: {msg}")
            if len(outs) > 1:
                outs = self._sheets(src, outs, r.stdout)
            if len(outs) == 1:
                shutil.move(outs[0], dst)
                return [dst]
            width = len(str(len(outs)))
            return [Path(shutil.move(p, dst.with_name(f"{dst.stem}-{i:0{width}d}{dst.suffix}")))
                    for i, p in enumerate(outs, 1)]

    @staticmethod
    def _sheets(src: Path, outs: list[Path], log: str) -> list[Path]:
        """csv files LibreOffice wrote for a workbook, in sheet order, without the empty sheets."""
        outs = sorted(outs, key=lambda p: (log.find(f"{p.name}\n"), p.stat().st_mtime_ns))
        order = [p for p in outs if p.read_text("utf-8").strip('", \r\n')]
        if len(order) > 1:
            names = ", ".join(p.stem[len(src.stem) + 1:] for p in order)
            print(f"note: {src.name} has {len(order)} sheets, saved as one csv each, in this order: {names} "
                  "(converting on to another format uses the first sheet only)", file=sys.stderr, flush=True)
        return order or outs[:1]
