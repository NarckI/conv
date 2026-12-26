"""OS differences: where tools live, where caches go, how to install missing converters."""
from __future__ import annotations

import glob
import os
import shutil
import sys
from functools import lru_cache
from pathlib import Path

WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"


def os_name() -> str:
    return "windows" if WINDOWS else "macos" if MACOS else "linux"


def cache_dir() -> Path:
    if WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif MACOS:
        base = Path.home() / "Library" / "Caches"
    else:
        xdg = os.environ.get("XDG_CACHE_HOME", "")
        base = Path(xdg) if os.path.isabs(xdg) else Path.home() / ".cache"  # the XDG spec ignores relative paths
    return base / "conv"


def _program_dirs() -> list[str]:
    dirs = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.append(os.path.join(local, "Programs"))
    return [d for d in dict.fromkeys(dirs) if d]


# Installers on Windows and macOS often don't put tools on PATH: look in their usual places.
WIN_PLACES = {
    "soffice": ["LibreOffice/program/soffice.com", "LibreOffice/program/soffice.exe"],
    "ebook-convert": ["Calibre2/ebook-convert.exe", "Calibre/ebook-convert.exe"],
    "tesseract": ["Tesseract-OCR/tesseract.exe"],
    "7z": ["7-Zip/7z.exe"],
    "magick": ["ImageMagick-*/magick.exe"],
    "pandoc": ["Pandoc/pandoc.exe"],
    "ffmpeg": ["ffmpeg/bin/ffmpeg.exe"],
}
MAC_PLACES = {
    "soffice": ["/Applications/LibreOffice.app/Contents/MacOS/soffice"],
    "ebook-convert": ["/Applications/calibre.app/Contents/MacOS/ebook-convert"],
}
MAC_BIN_DIRS = ["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"]


def candidates(name: str) -> list[str]:
    out: list[str] = []
    if WINDOWS:
        for d in _program_dirs():
            for rel in WIN_PLACES.get(name, []):
                hits = glob.glob(os.path.normpath(os.path.join(d, rel)))
                out += sorted(hits, reverse=True)  # newest version first
        local = os.environ.get("LOCALAPPDATA")
        if local:  # winget puts command-line tools here
            out.append(os.path.join(local, "Microsoft", "WinGet", "Links", name + ".exe"))
            if name == "pandoc":
                out.append(os.path.join(local, "Pandoc", "pandoc.exe"))
    elif MACOS:
        out += MAC_PLACES.get(name, [])
        out += [os.path.join(d, name) for d in MAC_BIN_DIRS]  # apps started from Finder lack brew's PATH
    return out


@lru_cache(maxsize=None)
def find(name: str) -> str | None:
    """Full path of an executable, or None. Searches PATH, then the usual install places."""
    if WINDOWS and name == "convert":
        return None  # C:\Windows\System32\convert.exe converts disks to NTFS, not images
    if WINDOWS and name == "soffice":
        # soffice.com is the console build: it waits and prints errors; soffice.exe doesn't
        exe = shutil.which("soffice")
        if exe and Path(exe).with_suffix(".com").exists():
            return str(Path(exe).with_suffix(".com"))
    p = shutil.which(name)
    if p:
        return p
    for c in candidates(name):
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


# backend name -> package to install it with (apt, Homebrew, winget id)
PACKAGES = {
    "libreoffice": ("libreoffice", "--cask libreoffice", "TheDocumentFoundation.LibreOffice"),
    "ffmpeg": ("ffmpeg", "ffmpeg", "Gyan.FFmpeg"),
    "imagemagick": ("imagemagick", "imagemagick", "ImageMagick.ImageMagick"),
    "pandoc": ("pandoc", "pandoc", "JohnMacFarlane.Pandoc"),
    "calibre": ("calibre", "--cask calibre", "calibre.calibre"),
    "tesseract": ("tesseract-ocr", "tesseract", "UB-Mannheim.TesseractOCR"),
    "ocrmypdf": ("ocrmypdf", "ocrmypdf", None),  # Windows: pip only
    "archive": ("7zip", "sevenzip", "7zip.7zip"),
}


def package(backend: str) -> str | None:
    pk = PACKAGES.get(backend)
    if not pk:
        return None
    return pk[2] if WINDOWS else pk[1] if MACOS else pk[0]


def install_hint(backend: str) -> str | None:
    pk = package(backend)
    if not pk:
        return None
    if WINDOWS:
        return f"winget install -e --id {pk}"
    if MACOS:
        return f"brew install {pk}"
    return f"sudo apt install {pk}"


def install_all_hint(backends: list[str]) -> list[str]:
    """Shell commands that install every listed backend on this OS."""
    pkgs = [p for p in (package(b) for b in backends) if p]
    if not pkgs:
        return []
    if WINDOWS:
        return [f"winget install -e --id {p}" for p in pkgs]
    if MACOS:
        casks = sorted(p.split()[-1] for p in pkgs if p.startswith("--cask"))
        forms = sorted(p for p in pkgs if not p.startswith("--cask"))
        return ([f"brew install {' '.join(forms)}"] if forms else []) + \
               ([f"brew install --cask {' '.join(casks)}"] if casks else [])
    return [f"sudo apt install {' '.join(sorted(set(pkgs)))}"]
