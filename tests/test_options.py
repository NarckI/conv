"""--resize, --quality, --crf, and errors that name the tool to install."""
import json
import shutil
import subprocess

import pytest

from conv import engine
from conv.backends import ConversionError, Options
from conv.backends.base import Backend
from conv.cli import main, size
from conv.router import Router

need = lambda *tools: pytest.mark.skipif(not all(shutil.which(t) for t in tools), reason=f"needs {tools}")
magick = pytest.mark.skipif(not (shutil.which("magick") or shutil.which("identify")), reason="needs ImageMagick")
IM = [shutil.which("magick")] if shutil.which("magick") else ["convert"]
IDENTIFY = [shutil.which("magick"), "identify"] if shutil.which("magick") else ["identify"]


class Tool(Backend):
    def __init__(self, name, pairs, here=True, takes=()):
        self.name, self.pairs, self.here, self.takes, self.got = name, pairs, here, takes, []

    def available(self):
        return self.here

    def edges(self):
        return [e for s, d, c in self.pairs for e in self._e([s], [d], c)]

    def accepts(self, src, dst, option):
        return option in self.takes

    def convert(self, src, dst, opts):
        self.got.append((dst.suffix, opts.resize, opts.quality))
        shutil.copy(src, dst)
        return [dst]


# -- which tool to install ---------------------------------------------------
def test_missing_names_only_what_is_needed():
    r = Router([Tool("calibre", [("epub", "mobi", 1), ("epub", "pdf", 1)], here=False),
                Tool("pandoc", [("md", "epub", 1)], here=False), Tool("mu", [("epub", "pdf", 50)])])
    assert r.missing("epub", "mobi") == ["calibre"]
    assert r.missing("md", "mobi") == ["pandoc", "calibre"]
    assert r.missing("md", "pdf") == ["pandoc"]         # the rest works with what is installed, though it costs more
    assert r.missing("epub", "pdf") == [] and r.missing("epub", "xyz") == []


def test_error_names_the_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "install_all_hint", lambda names: [f"get {' '.join(names)}"] if names else [])
    f = tmp_path / "a.epub"
    f.write_text("x")
    r = Router([Tool("calibre", [("epub", "mobi", 1)], here=False)])
    with pytest.raises(ConversionError, match=r"no installed tool reads \.epub files; calibre can do it: get calibre"):
        engine.plan(r, f, "mobi")
    r = Router([Tool("calibre", [("epub", "mobi", 1)], here=False), Tool("mu", [("epub", "pdf", 1)])])
    with pytest.raises(ConversionError, match=r"turns \.epub into \.mobi; calibre can do it"):
        engine.plan(r, f, "mobi")
    with pytest.raises(ConversionError, match="no route"):       # nothing would help: no false promise
        engine.plan(r, f, "mp3")


def test_real_tools_can_say_what_they_would_offer(monkeypatch):
    """possible() must work without the tool, and cover what it offers when installed."""
    from conv.backends import ALL
    for b in ALL:
        assert b.possible(), b.name
    monkeypatch.setattr("conv.backends.archive._seven", lambda: None)
    archive = next(b for b in ALL if b.name == "archive")
    assert Router([archive]).missing("rar", "zip") == ["archive"]


# -- options -----------------------------------------------------------------
def test_size():
    assert size("50%") == ("%", 50) and size("1600") == (1600, 0)
    assert size("x1080") == (0, 1080) and size("1600X1200") == (1600, 1200)
    for bad in ("", "x", "0", "0%", "big", "-5", "50%x", "1x2x3", "5000%"):
        with pytest.raises(Exception, match="not a size"):
            size(bad)


def test_options_go_to_the_last_step_only(tmp_path):
    t = Tool("t", [("psd", "png", 1), ("png", "webp", 1)], takes=("resize", "quality"))
    f = tmp_path / "a.psd"
    f.write_text("x")
    engine.convert(Router([t]), f, "webp", opts=Options(resize=("%", 50), quality=30))
    assert t.got == [(".png", None, None), (".webp", ("%", 50), 30)]


def test_an_option_that_does_nothing_is_refused(tmp_path):
    f = tmp_path / "a.png"
    f.write_text("x")
    r = Router([Tool("t", [("png", "webp", 1)], takes=("resize",))])
    with pytest.raises(ConversionError, match="--quality does nothing for .png -> .webp"):
        engine.plan(r, f, "webp", Options(quality=30))


def test_resize_gets_its_own_step_when_the_last_tool_cannot(tmp_path):
    draw, magick_ = Tool("draw", [("svg", "png", 1), ("png", "pdf", 1)]), Tool("im", [("png", "webp", 1), ("webp", "png", 1)], takes=("resize",))
    r = Router([draw, magick_])
    f = tmp_path / "a.svg"
    f.write_text("x")
    engine.convert(r, f, "png", opts=Options(resize=("%", 50)))
    assert draw.got == [(".png", None, None)] and magick_.got == [(".png", ("%", 50), None)]
    assert len(engine.plan(r, f, "png")) == 1       # no extra step without the option
    with pytest.raises(ConversionError, match="--resize does nothing for .svg -> .pdf"):
        engine.plan(r, f, "pdf", Options(resize=("%", 50)))
    with pytest.raises(ConversionError, match="--quality does nothing"):
        engine.plan(r, f, "png", Options(resize=("%", 50), quality=30))


def test_same_format_needs_another_folder(tmp_path):
    r = Router([Tool("t", [("png", "webp", 1), ("webp", "png", 1)], takes=("resize",))])
    f = tmp_path / "a.png"
    f.write_text("original")
    with pytest.raises(ConversionError, match="already a .png file"):
        engine.convert(r, f, "png")
    for overwrite in (False, True):
        with pytest.raises(ConversionError, match="would replace the original"):
            engine.convert(r, f, "png", overwrite=overwrite, opts=Options(resize=(10, 0)))
    assert engine.convert(r, f, "png", tmp_path / "o", opts=Options(resize=(10, 0))).outputs == [tmp_path / "o" / "a.png"]
    assert f.read_text() == "original"


def sizes(path):
    return subprocess.run([*IDENTIFY, "-format", "%wx%h %T\n", path], capture_output=True, text=True, check=True).stdout.split("\n")[:-1]


@magick
def test_resize_and_quality_of_pictures(tmp_path):
    p = tmp_path / "p.jpg"
    subprocess.run([*IM, "-size", "400x300", "plasma:", p], check=True)
    o = tmp_path / "o"
    for arg, want in (("50%", "200x150"), ("100", "100x75"), ("x60", "80x60"), ("200x60", "80x60"), ("9000", "400x300")):
        assert main([str(p), "-t", "jpg", "--resize", arg, "-o", str(o), "-y"]) == 0
        assert sizes(o / "p.jpg")[0].split()[0] == want, arg
    big = p.stat().st_size
    assert main([str(p), "-t", "jpg", "--quality", "20", "-o", str(o), "-y"]) == 0
    assert (o / "p.jpg").stat().st_size < big / 2


@magick
def test_resized_gif_keeps_its_frames_and_timing(tmp_path):
    g = tmp_path / "g.gif"
    subprocess.run([*IM, "-size", "200x100", "-delay", "7", "xc:red", "xc:blue", "xc:green", "-loop", "0", g], check=True)
    assert main([str(g), "-t", "gif", "--resize", "50%", "-o", str(tmp_path / "o")]) == 0
    assert sizes(tmp_path / "o" / "g.gif") == ["100x50 7"] * 3


@need("ffmpeg", "ffprobe")
def test_resize_and_crf_of_video(tmp_path):
    v = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=1", "-pix_fmt", "yuv420p", v], check=True)

    def info(p):
        out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", p], capture_output=True, text=True).stdout
        s = json.loads(out)["streams"][0]
        return s["width"], s["height"]
    for arg, want in (("x180", (320, 180)), ("33%", (210, 118)), ("101x9999", (100, 56)), ("4000", (640, 360))):
        assert main([str(v), "-t", "mp4", "--resize", arg, "-o", str(tmp_path / "o"), "-y"]) == 0
        assert info(tmp_path / "o" / "v.mp4") == want, arg
    made = []
    for crf in ("18", "45"):
        assert main([str(v), "-t", "mkv", "--crf", crf, "-y"]) == 0      # without --crf this would be a plain copy
        made.append((tmp_path / "v.mkv").stat().st_size)
    assert made[1] < made[0] / 2
    assert main([str(v), "-t", "mkv", "--crf", "60", "-y"]) == 1


def test_quality_of_pdf_pages(tmp_path):
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(40):
        page.insert_text((20, 20 + i * 18), f"line {i} " * 9, color=(i / 40, 0.2, 0.7))
    doc.save(tmp_path / "d.pdf")
    got = []
    for q in ("95", "15"):
        assert main([str(tmp_path / "d.pdf"), "-t", "jpg", "--quality", q, "-y"]) == 0
        got.append((tmp_path / "d.jpg").stat().st_size)
    assert got[1] < got[0]
    assert main([str(tmp_path / "d.pdf"), "-t", "jpg", "--resize", "50%", "-y"]) == 1


# -- shrinking below one pixel -------------------------------------------------
THIN = [(ext, to) for ext in ("png", "jpg", "webp", "gif", "tiff", "bmp") for to in ("png", "jpg", "webp", "gif", "tiff")]


def resized(src, to, arg, out):
    assert main([str(src), "-t", to, "--resize", arg, "-o", str(out), "-y"]) == 0
    return [s for f in sorted(out.iterdir()) for s in sizes(f)]


@magick
@pytest.mark.parametrize("ext,to", THIN)
def test_a_thin_picture_keeps_at_least_one_pixel(tmp_path, ext, to):
    p = tmp_path / f"p.{ext}"
    subprocess.run([*IM, "-size", "300x2", "xc:red", p], check=True)
    assert [s.split()[0] for s in resized(p, to, "10%", tmp_path / "o")] == ["30x1"]


@magick
@pytest.mark.parametrize("arg,want", [("1%", "30x1"), ("0.001%", "1x1"), ("24.9%", "747x1"), ("40%", "1200x1"),
                                      ("50%", "1500x1"), ("100%", "3000x2"), ("10", "10x1"), ("x1", "1500x1"),
                                      ("1x1", "1x1")])
def test_every_way_to_give_a_tiny_size(tmp_path, arg, want):
    p, tall = tmp_path / "p.png", tmp_path / "tall.png"
    subprocess.run([*IM, "-size", "3000x2", "xc:red", p], check=True)
    subprocess.run([*IM, "-size", "2x3000", "xc:red", tall], check=True)
    assert resized(p, "png", arg, tmp_path / "o")[0].split()[0] == want
    if arg.endswith("%"):
        assert resized(tall, "png", arg, tmp_path / "t")[0].split()[0] == "x".join(want.split("x")[::-1])


@magick
def test_tiny_animations_and_pages(tmp_path):
    g = tmp_path / "g.gif"      # the second frame holds only the part that changed
    subprocess.run([*IM, "-delay", "7", "-size", "200x3", "xc:red", "(", "-size", "20x1", "xc:blue", "-repage", "200x3+50+1", ")",
                    "-loop", "0", g], check=True)
    assert resized(g, "gif", "10%", tmp_path / "g") == ["20x1 7"] * 2
    t = tmp_path / "t.tiff"     # pages of different sizes each keep their own shape
    subprocess.run([*IM, "-size", "300x2", "xc:red", "-size", "100x50", "xc:blue", t], check=True)
    for to in ("png", "tiff"):
        assert [s.split()[0] for s in resized(t, to, "10%", tmp_path / to)] == ["30x1", "10x5"]


@magick
def test_tiny_photo_is_still_turned_upright(tmp_path):
    p = tmp_path / "p.tiff"
    subprocess.run([*IM, "-size", "300x2", "xc:red", "-orient", "RightTop", p], check=True)
    assert resized(p, "png", "10%", tmp_path / "o")[0].split()[0] == "1x30"


@need("ffmpeg")
def test_tiny_video_keeps_the_smallest_size_codecs_take(tmp_path):
    v = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=2000x4:d=0.2", "-pix_fmt", "yuv420p", v], check=True)
    for to in ("mkv", "png", "gif"):
        for arg, want in (("1%", "20x2"), ("0.001%", "2x2"), ("1x1", "2x2")):
            assert main([str(v), "-t", to, "--resize", arg, "-o", str(tmp_path / "o"), "-y"]) == 0
            out = subprocess.run(["ffmpeg", "-hide_banner", "-i", tmp_path / "o" / f"v.{to}"], capture_output=True, text=True).stderr
            assert f" {want}" in out, (to, arg)
