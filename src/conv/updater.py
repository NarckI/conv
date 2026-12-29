"""Self-update from GitHub, plus a once-a-day "new version available" notice.

Updates follow GitHub *releases* (tags like v0.3.0), not every commit on main.
Three kinds of install:
- a Debian package: leave updates to apt;
- a git clone (the install scripts make one): fast-forward `main` to the release tag, then
  reinstall only if pyproject.toml changed;
- anything else (zip download, pip): `pip install --upgrade` from the release's source zip.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__
from .system import WINDOWS, cache_dir

REPO = "NarckI/conv"
BRANCH = "main"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
CHECK_EVERY = 24 * 3600
STATE_FILE = "update.json"
LAUNCHERS = ("conv.exe", "pdf2doc.exe")
DEBIAN = Path(__file__).with_name("deb-installed").is_file()
DEB_UPDATE = ("To update conv, get or build the newer .deb and run "
              "'apt install ./conv_VERSION_ARCH.deb' as root, using the actual filename.")


class UpdateError(Exception):
    pass


def zip_url(tag: str) -> str:
    return f"https://github.com/{REPO}/archive/refs/tags/{tag}.zip"


def parse_version(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def is_newer(remote: str, local: str = __version__) -> bool:
    return parse_version(remote) > parse_version(local)


def fetch_latest(timeout: float = 5) -> str:
    """Tag of the latest GitHub release, e.g. 'v0.3.0'."""
    req = urllib.request.Request(LATEST_URL, headers={"User-Agent": f"conv/{__version__}",
                                                      "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read(1024 * 1024).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("no releases published on GitHub yet") from e
        raise UpdateError(f"GitHub answered HTTP {e.code}") from e
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise UpdateError(f"can't reach GitHub: {getattr(e, 'reason', e)}") from e
    tag = data.get("tag_name") if isinstance(data, dict) else None
    if not isinstance(tag, str) or not re.fullmatch(r"v?\d+(\.\d+)*", tag):
        raise UpdateError("couldn't read the latest release")  # the tag ends up in git and pip commands
    return tag


def repo_root() -> Path | None:
    """The git checkout conv runs from (editable install), or None."""
    root = Path(__file__).resolve().parents[2]
    if (root / ".git").exists() and (root / "pyproject.toml").is_file():
        return root
    return None


# -- state (last check) ------------------------------------------------------
def _state_path() -> Path:
    return cache_dir() / STATE_FILE


def load_state() -> dict:
    """{"checked": float, "latest": str}; a damaged file counts as never checked."""
    try:
        d = json.loads(_state_path().read_text(encoding="utf-8"))
        return {"checked": float(d["checked"]), "latest": str(d["latest"])}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def save_state(latest: str) -> None:
    try:
        p = _state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"checked": time.time(), "latest": latest}), encoding="utf-8")
    except OSError:
        pass


# -- helpers -----------------------------------------------------------------
def _git(root: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise UpdateError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def _hash(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


def _scripts_dir() -> Path:
    return Path(sys.executable).parent


def _move_launchers_aside() -> list[tuple[Path, Path]]:
    """Windows can't overwrite a running .exe but can rename it: free the name for pip."""
    moved = []
    if not WINDOWS:
        return moved
    for n in LAUNCHERS:
        p = _scripts_dir() / n
        old = p.with_name(n + ".old")
        if p.exists():
            try:
                old.unlink(missing_ok=True)
                p.rename(old)
                moved.append((p, old))
            except OSError:
                pass
    return moved


def cleanup_old_launchers() -> None:
    if WINDOWS:
        for n in LAUNCHERS:
            try:
                (_scripts_dir() / (n + ".old")).unlink(missing_ok=True)
            except OSError:
                pass  # still running from the previous update; next time


def _pip(*args: str) -> None:
    moved = _move_launchers_aside()
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", *args],
                       stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        for p, old in moved:  # put the old launchers back
            if not p.exists():
                try:
                    old.rename(p)
                except OSError:
                    pass
        raise UpdateError("pip install failed (see above)")


# -- commands ----------------------------------------------------------------
def check(out=print) -> int:
    """Print whether a newer version exists. Exit code 0 = up to date, 10 = update available."""
    try:
        latest = fetch_latest()
    except UpdateError as e:
        out(f"error: {e}")
        return 1
    save_state(latest)
    if is_newer(latest):
        hint = DEB_UPDATE if DEBIAN else "Run: conv --update"
        out(f"conv {latest} is available (you have {__version__}). {hint}")
        return 10
    out(f"conv {__version__} is up to date.")
    return 0


def update(out=print) -> int:
    if DEBIAN:
        out(DEB_UPDATE)
        return 1
    root = repo_root()
    try:
        if root and shutil.which("git"):
            return _update_git(root, out)
        return _update_pip(out)
    except UpdateError as e:
        out(f"error: {e}")
        return 1


def _update_git(root: Path, out) -> int:
    out(f"Updating the git checkout in {root} ...")
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if branch != BRANCH:
        raise UpdateError(f"checkout is on branch '{branch}', not '{BRANCH}'; switch with `git checkout {BRANCH}`")
    if _git(root, "status", "--porcelain", "--untracked-files=no"):
        raise UpdateError(f"{root} has uncommitted changes; commit or stash them first")
    tag = fetch_latest()
    save_state(tag)
    if not is_newer(tag):
        out(f"conv {__version__} is already up to date (latest release: {tag}).")
        return 0
    _git(root, "fetch", "--quiet", "--tags", "origin")
    before_head = _git(root, "rev-parse", "--short", "HEAD")
    before = _hash(root / "pyproject.toml")
    try:
        _git(root, "merge", "--ff-only", "--quiet", tag)
    except UpdateError:
        raise UpdateError(f"local '{BRANCH}' has commits that aren't in {tag}; can't fast-forward") from None
    after_head = _git(root, "rev-parse", "--short", "HEAD")
    if _hash(root / "pyproject.toml") != before:
        out("Dependencies or commands changed: reinstalling ...")
        try:
            _pip("-e", str(root))
        except UpdateError as e:
            # go back, or the next `conv --update` would say "up to date" with packages missing
            _git(root, "reset", "--quiet", "--keep", before_head)
            raise UpdateError(f"{e}; went back to conv {__version__}, try again later") from e
    new = _read_local_version(root)
    out(f"Updated conv {__version__} -> {new} ({before_head}..{after_head}).")
    return 0


def _update_pip(out) -> int:
    latest = fetch_latest()
    save_state(latest)
    if not is_newer(latest):
        out(f"conv {__version__} is already up to date.")
        return 0
    out(f"Installing conv {latest} from GitHub ...")
    _pip("--upgrade", zip_url(latest))
    out(f"Updated conv {__version__} -> {latest}.")
    return 0


def _read_local_version(root: Path) -> str:
    try:
        text = (root / "src" / "conv" / "__init__.py").read_text(encoding="utf-8")
        return re.search(r'__version__\s*=\s*["\']([^"\']+)', text).group(1)
    except (OSError, AttributeError):
        return "?"


# -- background notice ---------------------------------------------------------
class Notice:
    """Refresh the cached latest version at most once a day; tell the user at the end of a run."""

    def __init__(self):
        self.enabled = not DEBIAN and not os.environ.get("CONV_NO_UPDATE_CHECK") and sys.stderr.isatty()
        self.thread: threading.Thread | None = None
        if not self.enabled:
            return
        cleanup_old_launchers()
        if abs(time.time() - load_state().get("checked", 0)) > CHECK_EVERY:  # abs: clock was set back
            self.thread = threading.Thread(target=self._refresh, daemon=True)
            self.thread.start()

    @staticmethod
    def _refresh():
        try:
            save_state(fetch_latest(timeout=3))  # rate limit is 60/hour; we ask once a day
        except UpdateError:
            save_state(load_state().get("latest", __version__))  # offline: try again tomorrow

    def finish(self):
        if not self.enabled:
            return
        if self.thread:
            self.thread.join(timeout=1.0)
        latest = load_state().get("latest")
        if latest and is_newer(latest):
            print(f"\nconv {latest} is available (you have {__version__}). Run: conv --update",
                  file=sys.stderr)
