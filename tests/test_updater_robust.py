"""Updater and cache-folder edge cases: damaged state, odd clocks, failed installs."""
import http.client
import json
import subprocess
import shutil
import time
from pathlib import Path

import pytest

from conv import system, updater


@pytest.fixture
def notice_env(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(updater, "fetch_latest", lambda timeout=5: "v0.0.1")
    monkeypatch.setattr(updater.sys.stderr, "isatty", lambda: True, raising=False)
    monkeypatch.delenv("CONV_NO_UPDATE_CHECK", raising=False)
    return tmp_path / updater.STATE_FILE


@pytest.mark.parametrize("body", ["[]", "null", "{", '{"checked": "x"}', '{"checked": 1e12, "latest": 5}'])
def test_damaged_state_file_never_crashes(notice_env, body):
    notice_env.write_text(body)
    updater.Notice().finish()


def test_clock_set_back_still_checks(notice_env):
    notice_env.write_text(json.dumps({"checked": time.time() + 9e8, "latest": "v0.0.1"}))
    first = updater.Notice()
    assert first.thread is not None
    first.thread.join()     # it writes the same file
    notice_env.write_text(json.dumps({"checked": time.time(), "latest": "v0.0.1"}))
    assert updater.Notice().thread is None


def test_cut_off_reply_is_an_update_error(monkeypatch):
    def cut(*a, **k):
        raise http.client.IncompleteRead(b"")
    monkeypatch.setattr(updater.urllib.request, "urlopen", cut)
    with pytest.raises(updater.UpdateError):
        updater.fetch_latest()


@pytest.mark.parametrize("tag,ok", [("v1.2.3", True), ("--upload-pack=x", False), ("v1\x1b[2J", False), (5, False)])
def test_only_version_tags_are_accepted(monkeypatch, tag, ok):
    class Reply:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return json.dumps({"tag_name": tag}).encode()
    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda *a, **k: Reply())
    if ok:
        assert updater.fetch_latest() == tag
    else:
        with pytest.raises(updater.UpdateError):
            updater.fetch_latest()


@pytest.mark.skipif(system.WINDOWS or system.MACOS, reason="XDG is Linux only")
def test_relative_xdg_cache_is_ignored(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "rel/dir")
    assert system.cache_dir() == Path.home() / ".cache" / "conv"


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_failed_install_rolls_the_checkout_back(monkeypatch, tmp_path):
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "t")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "t@t")
    dev, user = tmp_path / "dev", tmp_path / "user"

    def g(cwd, *a):
        return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    g(tmp_path, "init", "-q", "-b", "main", "dev")
    (dev / "pyproject.toml").write_text("a\n")
    g(dev, "add", "."); g(dev, "commit", "-qm", "one")
    g(tmp_path, "clone", "-q", "dev", "user")
    (dev / "pyproject.toml").write_text("b\n")
    g(dev, "commit", "-qam", "two"); g(dev, "tag", "v99.0.0")
    before = g(user, "rev-parse", "HEAD")

    monkeypatch.setattr(updater, "cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(updater, "repo_root", lambda: user)
    monkeypatch.setattr(updater, "fetch_latest", lambda timeout=5: "v99.0.0")

    def broken(*a):
        raise updater.UpdateError("pip install failed (see above)")
    monkeypatch.setattr(updater, "_pip", broken)
    out = []
    assert updater.update(out.append) == 1 and "went back" in out[-1]
    assert g(user, "rev-parse", "HEAD") == before
    monkeypatch.setattr(updater, "_pip", lambda *a: None)
    assert updater.update(out.append) == 0 and (user / "pyproject.toml").read_text() == "b\n"
