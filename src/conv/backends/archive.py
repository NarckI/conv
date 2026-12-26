"""Archives (stdlib zip/tar, 7z for 7z and rar) and plain data formats (csv/tsv/json/yaml/toml)."""
from __future__ import annotations

import base64
import bz2
import codecs
import csv
import datetime
import gzip
import importlib.util
import io
import json
import lzma
import math
import os
import re
import shutil
import stat
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

from ..formats import split_name
from ..system import find
from .base import Backend, ConversionError, Options, expect, run

TAR_MODES = {"tar": "", "tar.gz": "gz", "tar.bz2": "bz2", "tar.xz": "xz"}
TAR_OPEN = {"tar": open, "tar.gz": gzip.open, "tar.bz2": bz2.open, "tar.xz": lzma.open}
LOCKED = "the archive is password-protected"


def _seven():
    return find("7z") or find("7zz")


def _retar(src: Path, dst: Path, d: str) -> None:
    """tar -> tar only changes the compression: copy the tar stream, keeping owners, links and all metadata."""
    with tarfile.open(src) as t:
        t.getmembers()  # reads it to the end: a damaged archive fails here
        t.fileobj.seek(0)
        with TAR_OPEN[d](dst, "wb") as out:
            shutil.copyfileobj(t.fileobj, out, 1 << 20)


def _un7z(src: Path, root: Path, opts: Options) -> None:
    try:  # -p: an empty password instead of a prompt; -spd: * and ? in the name are not wildcards
        run([_seven(), "x", "-y", "-p", "-spd", f"-o{root}", src], opts)
    except ConversionError as e:
        raise ConversionError(LOCKED) if "password" in str(e).lower() else e
    for p in root.rglob("*"):   # 7z turns a link to /x into one to <root>/x: undo that
        if p.is_symlink() and os.readlink(p).startswith(f"{root}{os.sep}"):
            target = os.readlink(p)[len(str(root)):]
            p.unlink()
            p.symlink_to(target)


def _unzip(src: Path, root: Path, opts: Options) -> None:
    """extractall() plus what it leaves out: permissions, dates and symlinks."""
    with zipfile.ZipFile(src) as z:
        items = z.infolist()
        if any(i.flag_bits & 1 for i in items):
            raise ConversionError(LOCKED)
        try:
            done = [(Path(z.extract(i, root)), i) for i in items]  # strips absolute paths and '..'
        except NotImplementedError:     # e.g. Deflate64, used by Windows for big files
            if not _seven():
                raise
            return _un7z(src, root, opts)
    links = []
    for p, i in reversed(done):         # folders after their contents
        mode = i.external_attr >> 16
        if stat.S_ISLNK(mode):
            links.append(p)
            continue
        if mode:
            p.chmod(mode & 0o777 | (0o700 if p.is_dir() else 0o600))
        try:
            when = time.mktime((*i.date_time, 0, 0, -1))
            os.utime(p, (when, when))
        except (ValueError, OverflowError, OSError):
            pass  # impossible date in the archive
    for p in links:                     # last, so nothing is ever written through a link
        if p.is_symlink():
            continue
        target = p.read_bytes()
        p.unlink()
        try:
            p.symlink_to(os.fsdecode(target))
        except (OSError, ValueError):   # not allowed on Windows
            p.write_bytes(target)


def _zip(root: Path, dst: Path) -> None:
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=9, strict_timestamps=False) as z:
        for p in sorted(root.rglob("*")):
            name = p.relative_to(root)
            if p.is_symlink():          # store the link itself: following it could pull in files from outside
                info = zipfile.ZipInfo(name.as_posix(), max(time.localtime(p.lstat().st_mtime)[:6], (1980, 1, 1, 0, 0, 0)))
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(info, os.fsencode(os.readlink(p)))
            elif p.is_file() or p.is_dir():
                z.write(p, name)


class Archive(Backend):
    name = "archive"
    apt = "7zip"
    about = "archives: zip, tar(.gz/.bz2/.xz), 7z, rar (read)"

    def available(self):
        return True

    def possible(self):
        return self.edges(seven=True)

    def edges(self, seven=None):
        rd = ["zip", *TAR_MODES]
        wr = ["zip", *TAR_MODES]
        if seven or _seven():
            rd += ["7z", "rar"]
            wr += ["7z"]
        return self._e(rd, wr, 1)

    def convert(self, src, dst, opts: Options):
        s = split_name(src)[1]
        d = split_name(dst)[1]
        if s in TAR_MODES and d in TAR_MODES:
            _retar(src, dst, d)
            return expect(dst)
        with tempfile.TemporaryDirectory(prefix="ar-", dir=dst.parent, ignore_cleanup_errors=True) as tmp:
            root = Path(tmp).resolve() / "x"
            root.mkdir()
            if s == "zip":
                _unzip(src, root, opts)
            elif s in TAR_MODES:
                with tarfile.open(src) as t:
                    t.extractall(root, filter="data")
            else:
                _un7z(src, root, opts)
            if d == "zip":
                _zip(root, dst)
            elif d in TAR_MODES:
                with tarfile.open(dst, "w:" + TAR_MODES[d]) as t:
                    for p in sorted(root.iterdir()):
                        t.add(p, p.name)
            else:
                run([_seven(), "a", "-y", "-snl", "-mx=7", dst.resolve(), "."], opts, cwd=str(root))
        return expect(dst)


def _has(mod):
    return importlib.util.find_spec(mod) is not None


csv.field_size_limit(2**31 - 1)     # the default refuses cells over 128 KB
BOMS = [(codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")]


def _text(src: Path, table: bool) -> str:
    """File contents with line ends untouched. Tables that aren't Unicode are read as Windows-1252 (Excel's CSV)."""
    raw = src.read_bytes()
    enc = next((e for bom, e in BOMS if raw.startswith(bom)), "utf-8")
    try:
        return raw.decode(enc)
    except UnicodeDecodeError as e:
        if not table or enc != "utf-8":
            raise ConversionError(f"the file is not valid {enc.upper().removesuffix('-SIG')} text") from e
        try:
            return raw.decode("cp1252")
        except UnicodeDecodeError:
            return raw.decode("latin-1")


def _table(text: str, ext: str) -> list[list[str]]:
    """Rows of a csv/tsv, without blank lines. Also reads Excel's `;` and tab separated .csv files."""
    sep = "\t"
    if ext == "csv":
        hint = re.match(r"sep=(.)\r?\n", text)
        if hint:
            sep, text = hint[1], text[hint.end():]
        else:
            head = re.sub(r'"[^"]*"', "", text.lstrip("\r\n")).splitlines()[:1] or [""]
            sep = "," if "," in head[0] else ";" if ";" in head[0] else "\t" if "\t" in head[0] else ","
    return [r for r in csv.reader(io.StringIO(text, newline=""), delimiter=sep) if r]


def _unique(names: list[str], width: int) -> list[str]:
    """Column names: repeated ones get _2, _3...; cells beyond the header get column_N."""
    out: list[str] = []
    taken = set(names)
    for i, n in enumerate(names + [f"column_{i + 1}" for i in range(len(names), width)]):
        new, k = n, 2
        while new in out or (new != n and new in taken):
            new, k = f"{n}_{k}", k + 1
        out.append(new)
    return out


def _plain(x):
    """Make values from yaml/toml/json fit for JSON: text keys, no NaN, dates and binary as text."""
    if isinstance(x, dict):
        return {k if isinstance(k, (str, int, float, bool, type(None))) else str(k): _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    if isinstance(x, (set, frozenset)):
        return sorted((_plain(v) for v in x), key=str)
    if isinstance(x, float) and not math.isfinite(x):
        return None
    if isinstance(x, bytes):
        return base64.b64encode(x).decode()
    return x if isinstance(x, (str, int, float, type(None))) else str(x)


def _cell(v):
    """A csv cell: nested values and true/false as JSON."""
    return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list, bool)) else v


class Data(Backend):
    name = "data"
    apt = "(builtin)"
    about = "data: csv, tsv, json, jsonl, yaml, toml"

    def available(self):
        return True

    def edges(self):
        rd = ["csv", "tsv", "json", "jsonl", "toml"]
        wr = ["csv", "tsv", "json", "jsonl"]
        if _has("yaml"):
            rd.append("yaml")
            wr.append("yaml")
        return self._e(rd, wr, 1)

    # -- load ---------------------------------------------------------------
    def _load(self, src: Path):
        s = src.suffix[1:].lower()
        text = _text(src, table=s in ("csv", "tsv"))
        if s in ("csv", "tsv"):
            head, *rows = _table(text, s) or [[]]
            head = _unique(head, max(map(len, rows), default=0))
            return [dict(zip(head, r + [None] * (len(head) - len(r)))) for r in rows]
        if s == "json":
            return json.loads(text)
        if s == "jsonl":
            out = []
            for n, ln in enumerate(text.split("\n"), 1):   # not splitlines(): U+2028 etc. are legal inside strings
                if ln.strip():
                    try:
                        out.append(json.loads(ln))
                    except ValueError as e:
                        raise ConversionError(f"line {n} is not valid JSON: {e}") from e
            return out
        if s == "toml":
            import tomllib
            return tomllib.loads(text)
        import yaml
        docs = list(yaml.safe_load_all(text))
        if len(docs) > 1:   # a multi-document file becomes a list
            docs = [[x for x in docs if x is not None]]
        return docs[0] if docs else None

    # -- dump ---------------------------------------------------------------
    def convert(self, src, dst, opts: Options):
        s, d = src.suffix[1:].lower(), dst.suffix[1:].lower()
        sep = "\t" if d == "tsv" else ","
        if s in ("csv", "tsv") and d in ("csv", "tsv"):     # only the separator changes: keep every cell as it is
            with dst.open("w", newline="", encoding="utf-8") as f:
                csv.writer(f, delimiter=sep).writerows(_table(_text(src, table=True), s))
            return expect(dst, allow_empty=True)
        data = self._load(src)
        if d == "yaml":
            import yaml

            class Dumper(yaml.SafeDumper):
                pass
            Dumper.add_representer(datetime.time, lambda y, v: y.represent_str(str(v)))
            dst.write_text(yaml.dump(data, Dumper=Dumper, allow_unicode=True, sort_keys=False), encoding="utf-8",
                           newline="\n")
            return expect(dst)
        data = _plain(data)
        if d == "json":
            dst.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
            return expect(dst)
        rows = self._rows(data)
        if d == "jsonl":
            dst.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8",
                           newline="\n")
        else:
            keys = list(dict.fromkeys(k for r in rows for k in r))
            with dst.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, keys, delimiter=sep)
                if keys:
                    w.writeheader()
                w.writerows({k: _cell(v) for k, v in r.items()} for r in rows)
        return expect(dst, allow_empty=True)     # an empty list is a valid, empty table

    @staticmethod
    def _rows(data) -> list[dict]:
        if isinstance(data, dict):
            # {"items": [{...}, ...], "page": 1} -> the items, each with the other fields; otherwise one row
            lists = [k for k, v in data.items() if isinstance(v, list)]
            items = data[lists[0]] if len(lists) == 1 else []
            if (items or len(data) == 1) and lists and all(isinstance(x, dict) for x in items):
                used = {k for r in items for k in r}
                rest = {f"parent.{k}" if k in used else k: v for k, v in data.items() if k != lists[0]}
                data = [{**r, **rest} for r in items]
            else:
                data = [data]
        if not isinstance(data, list):
            raise ConversionError("data is not a list of records; cannot make a table")
        return [r if isinstance(r, dict) else {"value": r} for r in data]
