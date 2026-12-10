"""Archives (stdlib zip/tar, 7z for 7z and rar) and plain data formats (csv/tsv/json/yaml/toml)."""
from __future__ import annotations

import csv
import importlib.util
import io
import json
import shutil
import tarfile
import tempfile
import zipfile
from pathlib import Path

from ..formats import split_name
from .base import Backend, ConversionError, Options, expect, run

TAR_MODES = {"tar": "", "tar.gz": "gz", "tar.bz2": "bz2", "tar.xz": "xz"}


def _seven():
    return shutil.which("7z") or shutil.which("7zz")


class Archive(Backend):
    name = "archive"
    apt = "7zip"
    about = "archives: zip, tar(.gz/.bz2/.xz), 7z, rar (read)"

    def available(self):
        return True

    def edges(self):
        rd = ["zip", *TAR_MODES]
        wr = ["zip", *TAR_MODES]
        if _seven():
            rd += ["7z", "rar"]
            wr += ["7z"]
        return self._e(rd, wr, 1)

    def convert(self, src, dst, opts: Options):
        s = split_name(src)[1]
        d = split_name(dst)[1]
        with tempfile.TemporaryDirectory(prefix="conv-ar-") as tmp:
            root = Path(tmp) / "x"
            root.mkdir()
            if s == "zip":
                with zipfile.ZipFile(src) as z:
                    z.extractall(root)  # zipfile strips absolute paths and '..'
            elif s in TAR_MODES:
                with tarfile.open(src) as t:
                    t.extractall(root, filter="data")
            else:
                run([_seven(), "x", "-y", f"-o{root}", src], opts)
            files = sorted(p for p in root.rglob("*") if p.is_file() or p.is_dir())
            if d == "zip":
                with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
                    for p in files:
                        z.write(p, p.relative_to(root))
            elif d in TAR_MODES:
                with tarfile.open(dst, "w:" + TAR_MODES[d]) as t:
                    for p in root.iterdir():
                        t.add(p, p.name)
            else:
                run([_seven(), "a", "-y", "-mx=7", dst.resolve(), "."], opts, cwd=str(root))
        return expect(dst)


def _has(mod):
    return importlib.util.find_spec(mod) is not None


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
        text = src.read_text(encoding="utf-8-sig")
        if s in ("csv", "tsv"):
            return list(csv.DictReader(io.StringIO(text), delimiter="\t" if s == "tsv" else ","))
        if s == "json":
            return json.loads(text)
        if s == "jsonl":
            return [json.loads(ln) for ln in text.splitlines() if ln.strip()]
        if s == "toml":
            import tomllib
            return tomllib.loads(text)
        import yaml
        return yaml.safe_load(text)

    # -- dump ---------------------------------------------------------------
    def convert(self, src, dst, opts: Options):
        data = self._load(src)
        d = dst.suffix[1:].lower()
        if d == "json":
            dst.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
        elif d == "yaml":
            import yaml
            dst.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        else:
            rows = self._rows(data)
            if d == "jsonl":
                dst.write_text("".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows),
                               encoding="utf-8")
            else:
                keys = list(dict.fromkeys(k for r in rows for k in r))
                with dst.open("w", newline="", encoding="utf-8") as f:
                    w = csv.DictWriter(f, keys, delimiter="\t" if d == "tsv" else ",")
                    w.writeheader()
                    for r in rows:
                        w.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
                                    for k, v in r.items()})
        return expect(dst)

    @staticmethod
    def _rows(data) -> list[dict]:
        if isinstance(data, dict):
            # {"items": [...]} -> the list; otherwise one row
            lists = [v for v in data.values() if isinstance(v, list)]
            data = lists[0] if len(lists) == 1 and all(isinstance(x, dict) for x in lists[0]) else [data]
        if not isinstance(data, list):
            raise ConversionError("data is not a list of records; cannot make a table")
        return [r if isinstance(r, dict) else {"value": r} for r in data]
