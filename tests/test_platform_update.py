"""Tests: OS-specific tool lookup and install hints (simulated), and the self-updater."""
import shutil
import subprocess
from pathlib import Path

import pytest

from conv import system, updater
from conv.cli import expand_globs


@pytest.fixture
def fake_os(monkeypatch):
    def set_os(name):
        monkeypatch.setattr(system, "WINDOWS", name == "windows")
        monkeypatch.setattr(system, "MACOS", name == "macos")
        monkeypatch.setattr(system.shutil, "which", lambda n: None)
        system.find.cache_clear()
    yield set_os
    system.find.cache_clear()


def _exe(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("")
    p.chmod(0o755)
    return p


def test_find_windows_program_files(fake_os, monkeypatch, tmp_path):
    fake_os("windows")
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "PF"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    for v in ("ProgramFiles(x86)", "ProgramW6432"):
        monkeypatch.delenv(v, raising=False)
    com = _exe(tmp_path / "PF/LibreOffice/program/soffice.com")
    _exe(tmp_path / "PF/LibreOffice/program/soffice.exe")
    _exe(tmp_path / "PF/ImageMagick-7.1.0-Q16/magick.exe")
    new = _exe(tmp_path / "PF/ImageMagick-7.1.2-Q16/magick.exe")
    ff = _exe(tmp_path / "local/Microsoft/WinGet/Links/ffmpeg.exe")
    assert system.find("soffice") == str(com)        # console build preferred
    assert system.find("magick") == str(new)         # newest version
    assert system.find("ffmpeg") == str(ff)          # winget links folder
    assert system.find("convert") is None            # never Windows' disk tool
    assert system.find("tesseract") is None


def test_find_macos_app_bundle(fake_os, monkeypatch, tmp_path):
    fake_os("macos")
    app = _exe(tmp_path / "LibreOffice.app/Contents/MacOS/soffice")
    monkeypatch.setitem(system.MAC_PLACES, "soffice", [str(app)])
    monkeypatch.setattr(system, "MAC_BIN_DIRS", [str(tmp_path / "brew")])
    pd = _exe(tmp_path / "brew/pandoc")
    assert system.find("soffice") == str(app)
    assert system.find("pandoc") == str(pd)


def test_install_hints(fake_os):
    fake_os("windows")
    assert system.install_hint("ffmpeg") == "winget install -e --id Gyan.FFmpeg"
    fake_os("macos")
    assert system.install_all_hint(["ffmpeg", "libreoffice", "calibre", "pdf2docx"]) == [
        "brew install ffmpeg", "brew install --cask calibre libreoffice"]
    fake_os("linux")
    assert system.install_all_hint(["archive", "pandoc"]) == ["sudo apt install 7zip pandoc"]
    assert system.install_hint("data") is None


def test_cache_dir(fake_os, monkeypatch, tmp_path):
    fake_os("windows")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert system.cache_dir() == tmp_path / "conv"


def test_expand_globs(tmp_path):
    for n in ("a.png", "b.png", "c.jpg"):
        (tmp_path / n).write_text("")
    got = expand_globs([tmp_path / "*.png", tmp_path / "c.jpg", tmp_path / "none*.gif"])
    assert got == [tmp_path / "a.png", tmp_path / "b.png", tmp_path / "c.jpg", tmp_path / "none*.gif"]


def test_versions():
    assert updater.is_newer("0.10.0", "0.9.5")
    assert not updater.is_newer("0.3.0", "0.3.0")
    assert updater.parse_version("v1.2") == (1, 2)


def test_pip_update_skips_when_current(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(updater, "repo_root", lambda: None)
    monkeypatch.setattr(updater, "fetch_latest", lambda timeout=5: updater.__version__)
    calls = []
    monkeypatch.setattr(updater, "_pip", lambda *a: calls.append(a))
    out = []
    assert updater.update(out.append) == 0 and not calls and "up to date" in out[0]
    monkeypatch.setattr(updater, "fetch_latest", lambda timeout=5: "v99.0.0")
    assert updater.update(out.append) == 0
    assert calls == [("--upgrade", updater.zip_url("v99.0.0"))]


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_git_update(monkeypatch, tmp_path):
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    g = lambda *a, cwd=tmp_path: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
    g("init", "-q", "--bare", "-b", "main", "origin.git")
    g("clone", "-q", "origin.git", "dev")
    dev = tmp_path / "dev"
    (dev / "src/conv").mkdir(parents=True)
    (dev / "src/conv/__init__.py").write_text('__version__ = "0.3.0"\n')
    (dev / "pyproject.toml").write_text("a\n")
    g("add", ".", cwd=dev); g("commit", "-qm", "one", cwd=dev); g("push", "-q", "origin", "main", cwd=dev)
    g("clone", "-q", "origin.git", "user")
    user = tmp_path / "user"

    monkeypatch.setattr(updater, "cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(updater, "repo_root", lambda: user)
    latest = ["v0.3.0"]
    monkeypatch.setattr(updater, "fetch_latest", lambda timeout=5: latest[0])
    pips = []
    monkeypatch.setattr(updater, "_pip", lambda *a: pips.append(a))
    out = []

    def release(tag, path="src/conv/__init__.py", text=None):
        (dev / path).write_text(text or f'__version__ = "{tag[1:]}"\n')
        g("commit", "-qam", tag, cwd=dev)
        g("tag", tag, cwd=dev)
        g("push", "-q", "--tags", "origin", "main", cwd=dev)
        latest[0] = tag

    assert updater.update(out.append) == 0 and "already up to date" in out[-1]

    release("v99.4.0")
    (dev / "later.txt").write_text("unreleased")      # commit after the release: must not be pulled
    g("add", ".", cwd=dev); g("commit", "-qm", "wip", cwd=dev); g("push", "-q", cwd=dev)
    assert updater.update(out.append) == 0
    assert "-> 99.4.0" in out[-1] and not pips          # pyproject unchanged: no reinstall
    assert "99.4.0" in (user / "src/conv/__init__.py").read_text()
    assert not (user / "later.txt").exists()

    release("v99.5.0", "pyproject.toml", "b\n")
    assert updater.update(out.append) == 0 and pips == [("-e", str(user))]
    assert (user / "later.txt").exists()

    latest[0] = "v99.6.0"
    (user / "pyproject.toml").write_text("local edit\n")
    assert updater.update(out.append) == 1 and "uncommitted" in out[-1]
