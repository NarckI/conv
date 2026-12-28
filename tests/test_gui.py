"""Desktop batch tests. Run the actual window tests with CONV_TEST_GUI=1 under Xvfb."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conv import cli, gui
from conv.backends.base import Backend, run
from conv.engine import Batch
from conv.router import Router


@pytest.fixture
def window():
    if os.environ.get("CONV_TEST_GUI") != "1":
        pytest.skip("needs CONV_TEST_GUI=1 and a virtual display")
    from tkinterdnd2 import TkinterDnD
    from conv.window import Window

    root = TkinterDnD.Tk()
    app = Window(root, Router())
    root.update()
    try:
        yield app
    finally:
        if app.job:
            app.cancel()
            wait_for(app, lambda: not app.job)
        root.destroy()


def wait_for(app, condition):
    limit = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < limit
        app.root.update()
        time.sleep(0.02)


def test_empty_window(window):
    assert window.empty.winfo_ismapped()
    assert window.action.instate(["disabled"])
    assert window.format.instate(["disabled"])
    assert not window.replace.get()
    assert not window.open.winfo_ismapped()


def test_drop_and_choose_files(window, tmp_path, monkeypatch):
    from conv import window as ui

    a, b = tmp_path / "files 2026.csv", tmp_path / "résumé {draft}.json"
    a.touch()
    b.touch()
    data = window.root.tk.call("list", str(a), str(b))
    assert window.drop(SimpleNamespace(data=data)) == "copy"
    assert window.files == [a, b]
    assert window.folder == tmp_path
    assert "jsonl" in window.format["values"]
    assert "csv" not in window.format["values"]
    assert window.action.instate(["disabled"])

    monkeypatch.setattr(ui.filedialog, "askopenfilenames", lambda **kw: [str(a)])
    window.add.invoke()
    assert window.files == [a, b]
    window.format.set("tsv")
    window.format.event_generate("<<ComboboxSelected>>")
    window.root.update()
    assert not window.action.instate(["disabled"])
    other = tmp_path / "photos.zip"
    other.touch()
    window.add_files([other])
    assert not window.format.get() and not window.format["values"]
    assert window.action.instate(["disabled"])
    assert "No shared format" in window.summary["text"]

    window.table.selection_set(str(other))
    window.root.update()
    window.remove.invoke()
    assert window.files == [a, b]
    assert "tsv" in window.format["values"]
    window.clear.invoke()
    assert window.files == [] and window.folder is None
    assert window.action.instate(["disabled"])


def test_choose_folder_convert_overwrite_and_open(window, tmp_path, monkeypatch):
    from conv import window as ui

    source = tmp_path / "report.csv"
    source.write_text("id\n5\n")
    destination = tmp_path / "Saved files"
    destination.mkdir()
    result = destination / "report.json"
    result.write_text("original")
    opened = []
    monkeypatch.setattr(ui.filedialog, "askdirectory", lambda **kw: str(destination))
    monkeypatch.setattr(ui, "open_folder", opened.append)
    window.add_files([source])
    window.format.set("json")
    window.format.event_generate("<<ComboboxSelected>>")
    window.browse.invoke()
    window.action.invoke()
    assert window.job and window.add.instate(["disabled"])
    assert window.drop(SimpleNamespace(data=str(source))) == "refuse_drop"
    wait_for(window, lambda: not window.job)
    assert result.read_text() == "original"
    assert window.details[source][0] == "Failed"
    assert "Replace existing files" in window.details[source][1]
    assert not window.open.winfo_ismapped()

    window.overwrite.invoke()
    window.action.invoke()
    wait_for(window, lambda: not window.job)
    assert "5" in result.read_text()
    assert window.details[source] == ("Done", "report.json")
    assert window.progress["value"] == 1
    assert not window.replace.get()
    assert window.open.winfo_ismapped()
    window.open.invoke()
    assert opened == [destination]


def test_cli_without_desktop_imports(tmp_path):
    source = tmp_path / "rows.json"
    source.write_text('[{"id": 123}]')
    code = """
import sys
from conv.cli import main
assert main([sys.argv[1], "-t", "csv"]) == 0
assert not {"tkinter", "tkinterdnd2", "conv.window", "conv.gui"}.intersection(sys.modules)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(cli.__file__).parents[1]), "CONV_NO_UPDATE_CHECK": "1"}
    subprocess.run([sys.executable, "-S", "-c", code, source], check=True, env=env)
    assert "123" in source.with_suffix(".csv").read_text()


def test_missing_tk(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "tkinter", None)
    assert cli.main(["--gui"]) == 1
    assert "python3-tk" in capsys.readouterr().err


def test_missing_tkdnd(monkeypatch, capsys):
    # Even machines without Tk should be able to run this test.
    monkeypatch.setitem(sys.modules, "tkinter", SimpleNamespace(TclError=RuntimeError))
    monkeypatch.setitem(sys.modules, "tkinterdnd2", None)
    assert cli.main(["--gui"]) == 1
    err = capsys.readouterr().err
    assert "tkinterdnd2" in err and ".[gui]" in err


class Example(Backend):
    def edges(self):
        return self._e(["jpg", "tar.gz"], ["zip"]) + self._e(["jpg"], ["png"]) + self._e(["zip"], ["tar"])


def test_common_targets():
    router = Router([Example()])
    assert gui.common_targets(router, []) == []
    files = list(map(Path, ["one.JPEG", "two.tgz", "three.tar.gz"]))
    assert gui.common_targets(router, files) == ["tar", "zip"]
    assert gui.common_targets(router, files + [Path("four")]) == []


def test_reserve_all_names_before_converting(tmp_path):
    class Pages(Backend):
        def edges(self):
            return self._e(["pdf"], ["png"], multi=True) + self._e(["jpg"], ["png"])

        def convert(self, src, dst, opts):
            pages = [dst, dst.with_name("page2.png")] if src.suffix == ".pdf" else [dst]
            for p in pages:
                p.write_text(src.name)
            return pages

    files = [tmp_path / name for name in ("a.pdf", "a-1.jpg", "a-3.jpg")]
    for f in files:
        f.touch()
    events = []
    gui.run_batch(Router([Pages()]), files, "png", tmp_path, True, Batch(files),
                  lambda src, status, detail: events.append((src, status)))
    assert events == [(files[0], "Failed"), (files[1], "Done"), (files[2], "Done")]
    assert (tmp_path / "a-1.png").read_text() == "a-1.jpg"
    assert not (tmp_path / "a-2.png").exists()


class Slow(Backend):
    def edges(self):
        return self._e(["txt"], ["md"])

    def convert(self, src, dst, opts):
        if src.stem == "slow":
            run([sys.executable, "-c", "import pathlib, sys, tempfile, time; "
                 "tempfile.mkdtemp(prefix='converter-'); "
                 "pathlib.Path(sys.argv[1]).touch(); time.sleep(20)", src.with_suffix(".started")], opts)
        elif src.stem == "stuck":
            src.with_suffix(".started").write_text(str(dst.parent))
            time.sleep(20)
        dst.write_text("done")
        return [dst]


def test_cancel_running_and_waiting_files(window, tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("TMPDIR", str(work))
    monkeypatch.setattr(tempfile, "tempdir", None)
    window.router = Router([Slow()])
    files = [tmp_path / name for name in ("quick.txt", "slow.txt", "later.txt")]
    for f in files:
        f.touch()
    window.add_files(files)
    window.action.invoke()
    wait_for(window, lambda: (tmp_path / "slow.started").exists() and window.details[files[1]][0] == "Converting")
    assert list(work.rglob("converter-*"))
    assert "Step 1 of 1" in window.details[files[1]][1]
    assert window.details[files[2]][0] == "Waiting"
    window.action.invoke()
    wait_for(window, lambda: not window.job)
    assert [window.details[f][0] for f in files] == ["Done", "Cancelled", "Cancelled"]
    assert list(tmp_path.glob("*.md")) == [tmp_path / "quick.md"]
    assert not list(work.iterdir())
    assert window.open.winfo_ismapped()


def test_close_during_in_process_conversion(window, tmp_path, monkeypatch):
    window.router = Router([Slow()])
    src = tmp_path / "stuck.txt"
    src.touch()
    marker = src.with_suffix(".started")
    window.add_files([src])
    window.action.invoke()
    wait_for(window, marker.exists)
    closed = []
    with monkeypatch.context() as m:
        m.setattr(window.root, "destroy", lambda: closed.append(True))
        window.close()
        wait_for(window, lambda: closed)
    assert window.job is None
    assert not Path(marker.read_text()).exists()
    assert not src.with_suffix(".md").exists()
