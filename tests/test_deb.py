"""Run the package build test on Debian 13 with CONV_TEST_DEB=1."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conv import __version__, updater


def test_deb_update_stops_before_git_or_pip(monkeypatch, capsys):
    from conv.cli import main

    monkeypatch.setattr(updater, "DEBIAN", True, raising=False)
    monkeypatch.setattr(updater, "repo_root", lambda: pytest.fail("checked for a git checkout"))
    monkeypatch.setattr(updater, "fetch_latest", lambda: pytest.fail("contacted GitHub"))
    assert main(["--update"]) == 1
    assert "apt install ./" in capsys.readouterr().out


def test_deb_update_notices(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(updater, "DEBIAN", True, raising=False)
    monkeypatch.setattr(updater, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(updater, "fetch_latest", lambda timeout=5: "v999.0.0")
    monkeypatch.delenv("CONV_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(updater.sys.stderr, "isatty", lambda: True)
    assert updater.check() == 10
    message = capsys.readouterr().out
    assert ".deb" in message and "conv --update" not in message
    assert not updater.Notice().enabled


@pytest.mark.skipif(os.environ.get("CONV_TEST_DEB") != "1", reason="needs Debian 13 and the build wheels")
def test_deb_package(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts/build-deb.py"
    subprocess.run([script, tmp_path], check=True, cwd=tmp_path)
    arch = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    package = tmp_path / f"conv_{__version__}_{arch}.deb"
    assert subprocess.check_output(["dpkg-deb", "-f", package, "Version"], text=True).strip() == __version__
    root = tmp_path / "unpacked files"
    subprocess.run(["dpkg-deb", "--raw-extract", package, root], check=True)
    control = (root / "DEBIAN/control").read_text()
    assert ",\n " not in control
    for field, tool in (("Depends", "python3-tk"), ("Recommends", "ffmpeg"), ("Suggests", "calibre")):
        line = next(s for s in control.splitlines() if s.startswith(field + ": "))
        assert tool in line.split(": ")[1].split(", ")
    for name in ("conv", "conv-gui", "pdf2doc"):
        assert (root / f"usr/share/man/man1/{name}.1.gz").is_file()
    lib = root / "usr/lib/conv"
    for module in ("pdf2docx", "pymupdf", "pymupdf4llm", "onnxruntime", "tkinterdnd2"):
        assert (lib / module / "__init__.py").is_file()
    # Use the test environment for apt dependencies missing on a build host.
    # Debian's ONNX runtime prints hundreds of schema errors on this conversion.
    code = """
import sys
sys.path.insert(0, sys.argv[1])
import pymupdf
from conv.cli import main
with pymupdf.open() as pdf:
    pdf.new_page().insert_text((85, 90), "Green mangoes 702")
    pdf.save("example.pdf")
sys.exit(main(["example.pdf", "-t", "md"]))
"""
    pdf = subprocess.run([sys.executable, "-I", "-c", code, lib], cwd=tmp_path, capture_output=True, text=True)
    assert pdf.returncode == 0 and "Schema error:" not in pdf.stderr, pdf.stderr[:500]
    assert "Green mangoes 702" in (tmp_path / "example.md").read_text()

    commands = root / "usr/bin"
    conv = commands / "conv"
    assert subprocess.check_output([conv, "-V"], text=True).strip() == f"conv {__version__}"
    assert "--gui" in subprocess.check_output([conv, "--help"], text=True)
    subprocess.run([commands / "pdf2doc", "--help"], check=True)
    result = subprocess.run([conv, "--update"], text=True, capture_output=True)
    assert result.returncode == 1 and "apt install ./" in result.stdout

    source = tmp_path / "example data.csv"
    source.write_text("code;name\n001;Test\n")
    subprocess.run([conv, source, "-t", "json"], check=True)
    assert json.loads(source.with_suffix(".json").read_text()) == [{"code": "001", "name": "Test"}]

    desktop = (root / "usr/share/applications/conv.desktop").read_text()
    assert "Exec=conv-gui %F" in desktop and "Icon=conv" in desktop
    assert (root / "usr/share/icons/hicolor/scalable/apps/conv.svg").is_file()
    for command in ([conv, "--gui"], [commands / "conv-gui"]):
        result = subprocess.run(command, env={"DISPLAY": ""}, capture_output=True, text=True, timeout=10)
        assert result.returncode == 1 and "Cannot open the conv window" in result.stderr
