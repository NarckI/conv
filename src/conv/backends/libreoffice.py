"""LibreOffice headless: office documents, spreadsheets, slides, drawings."""
from __future__ import annotations

import os
import queue
import shutil
import tempfile
from pathlib import Path

from .base import Backend, ConversionError, Options, run

WRITER_IN = "doc docx docm odt ott fodt rtf txt html wpd wps pages".split()
WRITER_OUT = "doc docx odt fodt rtf txt pdf html epub".split()
CALC_IN = "xls xlsx xlsm ods fods csv tsv numbers dbf".split()
CALC_OUT = "xls xlsx ods fods csv pdf html".split()
IMPRESS_IN = "ppt pptx odp fodp key".split()
IMPRESS_OUT = "ppt pptx odp fodp pdf".split()
DRAW_IN = "odg vsd vsdx cdr pub svg".split()
DRAW_OUT = "odg pdf png svg".split()

# export filter overrides (ext -> "ext:Filter:options")
WRITER_FILTERS = {"txt": "txt:Text (encoded):UTF8", "html": "html:XHTML Writer File:UTF8"}
CALC_FILTERS = {"csv": 'csv:Text - txt - csv (StarCalc):44,34,76,1', "html": "html:XHTML Calc File:UTF8"}
IMPORT_FILTERS = {"html": "HTML (StarWriter)", "csv": "CSV:44,34,76,1", "tsv": "CSV:9,34,76,1", "txt": "Text (encoded):UTF8"}


class LibreOffice(Backend):
    name = "libreoffice"
    apt = "libreoffice"
    about = "office documents, spreadsheets, presentations, drawings"

    def __init__(self):
        self._profiles: queue.Queue | None = None

    def _bin(self):
        return shutil.which("soffice") or shutil.which("libreoffice")

    def available(self):
        return bool(self._bin())

    def edges(self):
        e = []
        e += self._e(WRITER_IN, WRITER_OUT, 2)
        e += self._e(CALC_IN, CALC_OUT, 2)
        e += self._e(IMPRESS_IN, IMPRESS_OUT, 2)
        e += self._e(DRAW_IN, DRAW_OUT, 2.5)
        # LibreOffice's HTML->PDF is mediocre; prefer other routes when they exist
        return [x if not (x.src == "html" and x.dst == "pdf") else x.__class__(x.src, x.dst, 3.5, self) for x in e]

    def _profile(self) -> str:
        # One profile dir per concurrent worker: parallel soffice runs on one profile collide.
        if self._profiles is None:
            self._profiles = queue.Queue()
            base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "conv"
            for i in range(16):
                self._profiles.put(str(base / f"lo-profile-{i}"))
        return self._profiles.get()

    def convert(self, src, dst, opts: Options):
        s, d = src.suffix[1:].lower(), dst.suffix[1:].lower()
        if s in CALC_IN:
            filt = CALC_FILTERS.get(d, d)
        elif s in WRITER_IN:
            filt = WRITER_FILTERS.get(d, d)
        else:
            filt = d
        if s in DRAW_IN and d == "png":
            filt = "png"
        prof = self._profile()
        try:
            with tempfile.TemporaryDirectory(prefix="conv-lo-") as tmp:
                cmd = [self._bin(), f"-env:UserInstallation=file://{prof}", "--headless", "--norestore"]
                if s in IMPORT_FILTERS:
                    cmd.append(f"--infilter={IMPORT_FILTERS[s]}")
                cmd += ["--convert-to", filt, "--outdir", tmp, src]
                r = run(cmd, opts, timeout=600)
                outs = [p for p in Path(tmp).iterdir() if p.is_file()]
                if not outs:
                    msg = (r.stderr.strip() or r.stdout.strip() or "no output").splitlines()[-1]
                    raise ConversionError(f"LibreOffice could not convert {s} -> {d}: {msg}")
                shutil.move(str(outs[0]), dst)
        finally:
            self._profiles.put(prof)
        return [dst]
