"""Engine, router and CLI edge cases, using fake backends only (no external tools)."""
import errno
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conv import cli, engine
from conv.backends import ConversionError
from conv.backends.base import Backend
from conv.engine import Batch, convert
from conv.formats import FAMILIES, families, family, split_name
from conv.router import Router

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX only")


class Fake(Backend):
    """Appends '>ext' to the text of the source. `pages` > 1 writes that many files."""
    def __init__(self, pairs, multi=(), pages=1, name="fake", hook=None):
        self.name, self.pairs, self.multi, self.pages = name, pairs, set(multi), pages
        self.hook, self.calls = hook, []

    def available(self):
        return True

    def edges(self):
        return [e for s, d, c in self.pairs for e in self._e([s], [d], c, multi=(s, d) in self.multi)]

    def convert(self, src, dst, opts):
        self.calls.append((src, dst))
        if self.hook:
            self.hook(src, dst)
        text = src.read_text() + f">{dst.suffix[1:]}"
        if self.pages == 1:
            dst.write_text(text)
            return [dst]
        outs = [dst.with_name(f"{dst.stem}-{i}{dst.suffix}") for i in range(1, self.pages + 1)]
        for i, o in enumerate(outs, 1):
            o.write_text(f"{text}{i}")
        return outs


@pytest.fixture
def use(monkeypatch):
    """Make the CLI use these backends; TMPDIR changes made by the CLI are undone afterwards."""
    monkeypatch.setenv("TMPDIR", os.environ.get("TMPDIR", ""))

    def set_backends(*backends):
        monkeypatch.setattr(cli, "Router", lambda: Router(list(backends)))
        return backends[0]
    return set_backends


def write(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


IMG = [("png", "jpg", 1), ("bmp", "jpg", 1), ("jpg", "png", 1)]


# -- nothing gets overwritten by accident ------------------------------------
@pytest.mark.parametrize("extra", [[], ["-y"]])
def test_batch_same_stem_keeps_first_and_reports_second(tmp_path, use, capsys, extra):
    use(Fake(IMG, hook=lambda s, d: time.sleep(0.05 if s.suffix == ".png" else 0)))
    a, b = write(tmp_path / "a.png", "PNG"), write(tmp_path / "a.bmp", "BMP")
    assert cli.main([str(a), str(b), "-t", "jpg", *extra]) == 1
    assert (tmp_path / "a.jpg").read_text() == "PNG>jpg"
    err = capsys.readouterr().err
    assert "a.bmp" in err and "same file as" in err


def test_batch_same_name_from_two_folders(tmp_path, use, capsys):
    use(Fake(IMG))
    files = [write(tmp_path / d / "a.png", d) for d in ("one", "two")]
    assert cli.main([*map(str, files), "-t", "jpg", "-y", "-o", str(tmp_path / "out")]) == 1
    assert (tmp_path / "out/a.jpg").read_text() == "one>jpg"
    assert "same file as" in capsys.readouterr().err


def test_batch_pages_do_not_replace_another_output(tmp_path, use):
    use(Fake([("pdf", "png", 1)], multi=[("pdf", "png")], pages=2), Fake(IMG))
    pdf, jpg = write(tmp_path / "a.pdf", "PDF"), write(tmp_path / "a-1.jpg", "JPG")
    assert cli.main([str(pdf), str(jpg), "-t", "png", "-y"]) == 1  # a-1.png is wanted by both
    assert (tmp_path / "a-1.png").read_text() == "JPG>png"


def test_batch_never_replaces_an_input(tmp_path, use, capsys):
    use(Fake(IMG))
    a, b = write(tmp_path / "a.png", "PNG"), write(tmp_path / "a.jpg", "original")
    assert cli.main([str(a), str(b), "-t", "jpg", "-y"]) == 1
    assert b.read_text() == "original"
    assert "also an input" in capsys.readouterr().err


def test_same_file_listed_twice_is_converted_once(tmp_path, use, capsys, monkeypatch):
    fake = use(Fake(IMG))
    write(tmp_path / "a.png")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["a.png", "./a.png", str(tmp_path / "a.png"), "-t", "jpg"]) == 0
    assert len(fake.calls) == 1


def test_repeated_input_keeps_its_place_in_a_name_clash(tmp_path, use):
    use(Fake(IMG))
    first, second = write(tmp_path / "a.png", "first"), write(tmp_path / "a.bmp", "second")
    assert cli.main([str(first), str(second), str(first), "-t", "jpg"]) == 1
    assert (tmp_path / "a.jpg").read_text() == "first>jpg"


def test_file_that_appears_during_the_conversion_is_kept(tmp_path):
    out = tmp_path / "a.jpg"
    r = Router([Fake(IMG, hook=lambda s, d: out.write_text("mine"))])
    with pytest.raises(ConversionError, match="already exists"):
        convert(r, write(tmp_path / "a.png"), "jpg")
    assert out.read_text() == "mine"


def test_no_hard_links_fallback(tmp_path, monkeypatch):
    def no_link(*a, **k):
        raise OSError(errno.EPERM, "Operation not permitted")
    monkeypatch.setattr(engine.os, "link", no_link)
    r, src = Router([Fake(IMG)]), write(tmp_path / "a.png")
    assert convert(r, src, "jpg").outputs[0].read_text() == "x>jpg"
    with pytest.raises(ConversionError, match="already exists"):
        engine._move_new(src, tmp_path / "a.jpg")


def test_disk_full_keeps_the_old_file_and_leaves_no_rubbish(tmp_path, monkeypatch):
    def full(src, dst, **k):
        Path(dst).write_text("half")
        raise OSError(errno.ENOSPC, "No space left on device")

    def other_disk(*a, **k):
        raise OSError(errno.EXDEV, "Invalid cross-device link")
    src, old = write(tmp_path / "a.png"), write(tmp_path / "a.jpg", "old")
    r = Router([Fake(IMG)])
    monkeypatch.setattr(engine.os, "rename", other_disk)
    for name in ("copyfile", "copy2"):
        monkeypatch.setattr(engine.shutil, name, full)
    with pytest.raises(ConversionError, match="No space left"):
        convert(r, src, "jpg", overwrite=True)
    assert old.read_text() == "old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.jpg", "a.png"]


def test_pages_are_all_written_or_none(tmp_path):
    late = tmp_path / "a-2.png"
    r = Router([Fake([("pdf", "png", 1)], multi=[("pdf", "png")], pages=3)])
    src = write(tmp_path / "a.pdf")
    real, calls = engine._move_new, []

    def move(part, f):
        calls.append(f)
        if len(calls) == 2:
            late.write_text("mine")  # another program takes the name at the last moment
        real(part, f)
    engine._move_new = move
    try:
        with pytest.raises(ConversionError, match="already exists"):
            convert(r, src, "png")
    finally:
        engine._move_new = real
    assert late.read_text() == "mine"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a-2.png", "a.pdf"]


def test_pages_ignore_an_unrelated_single_file(tmp_path):
    r = Router([Fake([("pdf", "png", 1)], multi=[("pdf", "png")], pages=2)])
    write(tmp_path / "a.png", "cover")
    outs = convert(r, write(tmp_path / "a.pdf"), "png").outputs
    assert [o.name for o in outs] == ["a-1.png", "a-2.png"]
    assert (tmp_path / "a.png").read_text() == "cover"


def test_folder_with_the_output_name(tmp_path):
    (tmp_path / "a.jpg").mkdir()
    with pytest.raises(ConversionError, match="is a folder"):
        convert(Router([Fake(IMG)]), write(tmp_path / "a.png"), "jpg", overwrite=True)
    assert not list((tmp_path / "a.jpg").iterdir())


@posix
def test_overwriting_a_symlink_spares_its_target(tmp_path, monkeypatch):
    def other_disk(*a, **k):  # a plain copy would write through the symlink, into the input
        raise OSError(errno.EXDEV, "Invalid cross-device link")
    monkeypatch.setattr(engine.os, "rename", other_disk)
    src = write(tmp_path / "a.png", "PNG")
    (tmp_path / "a.jpg").symlink_to(src)
    convert(Router([Fake(IMG)]), src, "jpg", overwrite=True)
    assert src.read_text() == "PNG"
    assert (tmp_path / "a.jpg").read_text() == "PNG>jpg"


# -- one bad file doesn't stop the batch ---------------------------------------
def test_output_folder_is_a_file(tmp_path, use, capsys):
    use(Fake(IMG))
    a, f = write(tmp_path / "a.png"), write(tmp_path / "file")
    assert cli.main([str(a), "-t", "jpg", "-o", str(f)]) == 1
    assert "as the output folder" in capsys.readouterr().err


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a normal POSIX user")
def test_read_only_folder_fails_only_that_file(tmp_path, use, capsys):
    use(Fake(IMG))
    a, b = write(tmp_path / "ro/a.png"), write(tmp_path / "ok/b.png")
    a.parent.chmod(0o555)
    try:
        assert cli.main([str(a), str(b), "-t", "jpg"]) == 1
    finally:
        a.parent.chmod(0o755)
    assert (tmp_path / "ok/b.jpg").exists()
    io = capsys.readouterr()
    assert "Permission denied" in io.err and "1/2 converted, 1 failed" in io.out


def test_unexpected_error_is_reported_not_raised(tmp_path, use, capsys, monkeypatch):
    use(Fake(IMG))
    monkeypatch.setattr(cli, "convert", lambda *a: 1 / 0)
    assert cli.main([str(write(tmp_path / "a.png")), "-t", "jpg"]) == 1
    assert "ZeroDivisionError" in capsys.readouterr().err


def test_backend_that_returns_nothing(tmp_path):
    fake = Fake(IMG)
    fake.convert = lambda *a: []
    with pytest.raises(ConversionError, match="no output"):
        convert(Router([fake]), write(tmp_path / "a.png"), "jpg")


# -- what the backends get to see ------------------------------------------------
@posix
def test_symlink_to_a_file_without_extension(tmp_path):
    write(tmp_path / "blob123", "PDF")
    (tmp_path / "report.pdf").symlink_to("blob123")
    fake = Fake([("pdf", "docx", 1)])
    out = convert(Router([fake]), tmp_path / "report.pdf", "docx").outputs[0]
    assert fake.calls[0][0].name == "report.pdf"
    assert out == tmp_path / "report.docx"


@posix
@pytest.mark.parametrize("name", ["page.md", "page.markdown"])
def test_files_next_to_markup_stay_reachable(tmp_path, name):
    seen = []

    def look(src, dst):
        near = (src.parent / "pic.png", src.parent / "img/deep.png", src.parent / "../shared/logo.png")
        seen.append((src.name, [p.read_text() for p in near]))
        dst.with_name("junk").write_text("a backend may write next to dst")
    write(tmp_path / "docs/pic.png", "pic")
    write(tmp_path / "docs/img/deep.png", "deep")
    write(tmp_path / "shared/logo.png", "logo")
    mine = write(tmp_path / "docs/page.html", "mine")  # same name as the intermediate file
    src = write(tmp_path / "docs" / name, "MD")
    before = sorted(tmp_path.rglob("*"))
    res = convert(Router([Fake([("md", "html", 1), ("html", "pdf", 1)], hook=look)]), src, "pdf")
    assert res.outputs[0].read_text() == "MD>html>pdf"
    files = ["pic", "deep", "logo"]
    assert seen == [("page.md", files), ("page.html", files)]  # no "in-page" that leaks into titles
    assert mine.read_text() == "mine"
    assert sorted(tmp_path.rglob("*")) == sorted([*before, tmp_path / "docs/page.pdf"])


@posix
def test_media_names_with_pattern_characters(tmp_path):
    fake = Fake(IMG)
    for name in ("100%d.png", "scan[1].png", "what*.png"):
        out = convert(Router([fake]), write(tmp_path / name), "jpg").outputs[0]
        assert out.name == name.replace(".png", ".jpg")
    for src, dst in fake.calls:
        assert not set("%[]*") & set(src.name + dst.name)


# -- temp folder -------------------------------------------------------------------
def test_temp_root(monkeypatch):
    for v in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(engine, "os_name", lambda: "macos")
    assert engine.temp_root() is None
    monkeypatch.setattr(engine, "os_name", lambda: "linux")
    monkeypatch.setattr(engine.os.path, "isdir", lambda p: True)
    monkeypatch.setattr(engine.os, "access", lambda p, m: True)
    assert engine.temp_root() == "/var/tmp"
    monkeypatch.setenv("TMPDIR", "/somewhere")
    assert engine.temp_root() is None  # the user's choice wins


# -- arguments -----------------------------------------------------------------------
@pytest.mark.parametrize("args", [["-t", ""], ["-t", "."], ["-t", "jpg", "--dpi", "0"], ["-t", "jpg", "--dpi", "-5"],
                                  ["-t", "jpg", "--dpi", "999999"], ["-t", "jpg", "-j", "0"],
                                  ["-t", "jpg", "-j", "-1"]])
def test_bad_arguments(tmp_path, use, args):
    use(Fake(IMG))
    with pytest.raises(SystemExit) as e:
        cli.main([str(write(tmp_path / "a.png")), *args])
    assert e.value.code == 2
    assert not (tmp_path / "a.jpg").exists()


def test_target_cannot_leave_the_output_folder(tmp_path):
    r, src = Router([Fake(IMG)]), write(tmp_path / "in/a.png")
    for t in ("../jpg", "/jpg", "x/../../jpg"):
        with pytest.raises(ConversionError, match="unknown format"):
            convert(r, src, t)


def test_unknown_format_suggests_a_close_one(tmp_path):
    with pytest.raises(ConversionError, match="did you mean jpg"):
        convert(Router([Fake(IMG)]), write(tmp_path / "a.png"), "jpgg")


def test_files_after_options(tmp_path, use):
    use(Fake(IMG))
    a, b = write(tmp_path / "a.png"), write(tmp_path / "b.png")
    assert cli.main([str(a), "-t", "jpg", str(b)]) == 0
    assert (tmp_path / "a.jpg").exists() and (tmp_path / "b.jpg").exists()


def test_list_mode_reports_missing_files_and_folders(tmp_path, use, capsys):
    use(Fake(IMG))
    assert cli.main([str(tmp_path / "gone.png"), str(tmp_path), str(write(tmp_path / "a.png"))]) == 1
    io = capsys.readouterr()
    assert "file not found" in io.err and "is a folder" in io.err
    assert io.out.count("can become") == 1


def test_folder_as_input(tmp_path):
    (tmp_path / "d.png").mkdir()
    with pytest.raises(ConversionError, match="is a folder"):
        convert(Router([Fake(IMG)]), tmp_path / "d.png", "jpg")


def test_pdf2doc_with_names_starting_with_a_dash(tmp_path, use, monkeypatch):
    use(Fake([("pdf", "docx", 1)]))
    write(tmp_path / "-x.pdf")
    monkeypatch.chdir(tmp_path)
    assert cli.pdf2doc_main(["-o", "out", "--", "-x.pdf"]) == 0
    assert (tmp_path / "out/-x.docx").exists()


# -- stopping early ---------------------------------------------------------------------
def test_stopped_batch_publishes_nothing(tmp_path):
    batch = Batch()
    r = Router([Fake(IMG, hook=lambda s, d: batch.stop.set())])
    with pytest.raises(ConversionError, match="interrupted"):
        convert(r, write(tmp_path / "a.png"), "jpg", batch=batch)
    assert [p.name for p in tmp_path.iterdir()] == ["a.png"]


SLOW = """
import subprocess, sys, threading, time
sys.path[:0] = {paths!r}
from test_core import Fake, IMG
from conv import cli
from conv.router import Router
def slow(src, dst):
    threading.Timer(0.3, lambda: print("started", flush=True)).start()
    if {tool}:
        subprocess.Popen(["sleep", "30"]).communicate()
    else:
        time.sleep(30)
cli.GRACE = 0.2
cli.Router = lambda: Router([Fake(IMG, hook=slow)])
sys.exit(cli.main(sys.argv[1:]))
"""


@posix
@pytest.mark.parametrize("tool", [False, True], ids=["in-process", "external tool"])
def test_ctrl_c_does_not_wait_for_running_jobs(tmp_path, tool):
    work = tmp_path / "work"
    work.mkdir()
    files = [write(tmp_path / f"{n}.png") for n in "abc"]
    code = SLOW.format(tool=tool, paths=[str(Path(__file__).parent), str(Path(cli.__file__).parents[1])])
    p = subprocess.Popen([sys.executable, "-c", code, *map(str, files), "-t", "jpg", "-j", "1"],
                         start_new_session=True, env={**os.environ, "TMPDIR": str(work)}, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    guard = threading.Timer(15, p.kill)
    guard.start()
    try:
        assert p.stdout.readline() == "started\n"
        assert list(work.iterdir())
        p.send_signal(signal.SIGINT)
        err = p.communicate()[1]
    finally:
        guard.cancel()
        p.kill()
    assert p.returncode == 130
    with pytest.raises(ProcessLookupError):  # no converter left running
        os.killpg(p.pid, 0)
    assert "interrupted" in err and "Traceback" not in err
    assert not list(work.iterdir())
    assert not list(tmp_path.glob("*.jpg"))


@posix
def test_closed_pipe_is_quiet():
    r, w = os.pipe()
    os.close(r)
    env = {**os.environ, "PYTHONPATH": str(Path(cli.__file__).parents[1])}
    try:
        p = subprocess.run([sys.executable, "-m", "conv.cli", "--doctor"], stdout=w, stderr=subprocess.PIPE,
                           text=True, env=env, timeout=60)
    finally:
        os.close(w)
    assert p.returncode == 1 and p.stderr == ""


# -- routing -------------------------------------------------------------------------------
def test_formats_can_have_two_families():
    assert families("csv") == {"spreadsheet", "data"} and family("csv") == "spreadsheet"
    assert families("epub") == {"document", "ebook"}
    assert family("nope") == "other"


def test_csv_works_as_a_step_for_data_files():
    r = Router([Fake([("json", "csv", 1), ("csv", "pdf", 1), ("csv", "html", 1), ("html", "epub", 1)])])
    assert [e.dst for e in r.route("json", "pdf")] == ["csv", "pdf"]
    assert r.route("json", "epub") is None  # data -> document stays blocked
    assert r.route("csv", "epub")


def test_comics_do_not_become_empty_documents():
    r = Router([Fake([("cbz", "pdf", 1), ("pdf", "md", 1), ("pdf", "docx", 1), ("pdf", "png", 1), ("cbz", "epub", 3)],
                     multi=[("pdf", "png")])])
    assert r.route("cbz", "md") is None and r.route("cbz", "docx") is None
    assert r.route("cbz", "png") and r.route("cbz", "epub")


def test_every_known_format_has_a_family():
    from conv.backends import text
    exts = {*text.PANDOC_FMT, *text.CALIBRE_IN, *text.CALIBRE_OUT}
    assert not [e for e in exts if family(e) == "other"]


def test_multi_output_step_does_not_hide_a_usable_one():
    # both reach png in two steps; the cheap one may give several files and can't be continued
    r = Router([Fake([("odg", "pdf", 1), ("pdf", "png", 1), ("odg", "svg", 2), ("svg", "png", 2), ("png", "jpg", 1)],
                     multi=[("pdf", "png")])])
    assert [e.dst for e in r.route("odg", "jpg")] == ["svg", "png", "jpg"]


def test_split_name_dotfiles(tmp_path):
    assert split_name(tmp_path / ".tar.gz") == (".tar", "gz")
    assert split_name(tmp_path / ".hidden") == (".hidden", "")
    assert set(FAMILIES) >= {"document", "image", "video", "audio"}
