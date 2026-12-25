"""Tests: process handling, images, audio/video, archives and data files (real tools; skipped when missing)."""
import json
import os
import shutil
import struct
import subprocess
import tarfile
import time
import zipfile

import pytest

from conv.backends import ConversionError, Options
from conv.backends import ffmpeg as ff
from conv.backends.archive import Archive, Data, _seven
from conv.backends.base import expect, run
from conv.backends.ffmpeg import FFmpeg
from conv.backends.imagemagick import ImageMagick
from conv.router import Router

need = lambda *tools: pytest.mark.skipif(not all(shutil.which(t) for t in tools), reason=f"needs {tools}")
posix = pytest.mark.skipif(os.name == "nt", reason="POSIX only")
seven = pytest.mark.skipif(not _seven(), reason="needs 7z")
OPTS = Options()


def step(backend, src, name, tmp_path):
    """Convert src with one backend, the way the engine does: into an empty folder. Returns the files."""
    out = tmp_path / f"out-{len(list(tmp_path.glob('out-*')))}"
    out.mkdir()
    made = backend.convert(src, out / name, OPTS)
    assert sorted(out.iterdir()) == sorted(made)    # no temp files left behind
    return made


# -- running tools -----------------------------------------------------------
@posix
def test_timeout_kills_the_whole_process_tree(tmp_path):
    pid = tmp_path / "pid"
    with pytest.raises(ConversionError, match="timed out"):
        run(["sh", "-c", f"sleep 60 & echo $! > '{pid}'; wait"], OPTS, timeout=1)
    child = int(pid.read_text())
    for _ in range(40):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(child, 9)
    pytest.fail("the grandchild was left running")


@posix
def test_run_error_messages():
    with pytest.raises(ConversionError, match="could not run nope"):
        run(["/no/such/nope"], OPTS)
    with pytest.raises(ConversionError, match="not installed"):
        run([None, "x"], OPTS)
    with pytest.raises(ConversionError, match="exit code 3") as e:
        run(["sh", "-c", "exit 3"], OPTS)
    assert e.value.returncode == 3
    with pytest.raises(ConversionError, match="cause.*end"):    # the first line often is the real reason
        run(["sh", "-c", "echo cause >&2; seq 20 >&2; echo end >&2; exit 1"], OPTS)


def test_expect_empty(tmp_path):
    f = tmp_path / "e"
    f.write_text("")
    assert expect(f, allow_empty=True) == [f]
    with pytest.raises(ConversionError, match="no output"):
        expect(f)


# -- images --------------------------------------------------------------------
IM = ImageMagick()


def magick(*args):
    subprocess.run(["magick", *map(str, args)], check=True)


def look(path, fmt="%wx%h %[pixel:s.p{0,0}]"):
    out = subprocess.run(["magick", "identify", "-format", fmt + "\n", str(path)], capture_output=True, text=True)
    return out.stdout.split("\n")[:-1]


@need("magick")
@posix
@pytest.mark.parametrize("name", ["a%d", "a*", "a?", "a[1]", "a%[fx:1]", "a:b"])
def test_image_special_file_names(tmp_path, name):
    d = tmp_path / "dir %d [1]"
    d.mkdir()
    magick("-size", "9x9", "xc:red", tmp_path / "r.png")
    magick("-size", "9x9", "xc:blue", tmp_path / "b.png")
    shutil.copy(tmp_path / "b.png", d / "a0.png")
    shutil.copy(tmp_path / "r.png", d / f"{name}.png")
    out, = step(IM, d / f"{name}.png", f"{name}.bmp", tmp_path)
    assert out.name == f"{name}.bmp"
    assert look(out.rename(tmp_path / "plain.bmp")) == ["9x9 srgb(255,0,0)"]


def _tiff(pages):
    """A minimal grey TIFF; pages = (width, height, grey value, NewSubfileType)."""
    data, dirs, pos = b"", [], 8
    for w, h, v, sub in pages:
        off = 8 + len(data)
        data += bytes([v]) * (w * h)
        dirs.append([(254, 4, sub), (256, 3, w), (257, 3, h), (258, 3, 8), (259, 3, 1), (262, 3, 1), (273, 4, off),
                     (277, 3, 1), (278, 3, h), (279, 4, w * h)])
    pos, out = 8 + len(data), b""
    for i, tags in enumerate(dirs):
        size = 6 + 12 * len(tags)
        out += struct.pack("<H", len(tags)) + b"".join(struct.pack("<HHII", t, k, 1, v) for t, k, v in tags)
        out += struct.pack("<I", pos + size * (i + 1) if i < len(dirs) - 1 else 0)
    return b"II*\0" + struct.pack("<I", pos) + data + out


@need("magick")
def test_multipage_tiff_gives_every_page(tmp_path):
    f = tmp_path / "scan.tiff"
    f.write_bytes(_tiff([(8, 8, 0, 2), (8, 6, 255, 2)]))
    made = step(IM, f, "scan.png", tmp_path)
    assert [look(p, "%wx%h")[0] for p in made] == ["8x8", "8x6"]
    f.write_bytes(_tiff([(8, 8, 0, 0), (4, 4, 255, 1)]))    # an embedded thumbnail is not a page
    assert look(step(IM, f, "scan.png", tmp_path)[0], "%wx%h") == ["8x8"]


@need("magick")
def test_exif_rotation_is_applied(tmp_path):
    magick("-size", "20x10", "xc:red", tmp_path / "p.jpg")
    raw = (tmp_path / "p.jpg").read_bytes()
    exif = b"Exif\0\0II*\0" + struct.pack("<IHHHIII", 8, 1, 0x112, 3, 1, 6, 0)
    (tmp_path / "p.jpg").write_bytes(raw[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + raw[2:])
    for ext in ("bmp", "png"):
        out, = step(IM, tmp_path / "p.jpg", f"p.{ext}", tmp_path)
        assert look(out, "%wx%h %[orientation]")[0] in ("10x20 Undefined", "10x20 TopLeft")


@need("magick")
def test_ico_both_ways(tmp_path):
    magick("-size", "16x16", "xc:red", tmp_path / "s.png")
    magick("-size", "64x64", "xc:blue", tmp_path / "b.png")
    magick(tmp_path / "s.png", tmp_path / "b.png", tmp_path / "i.ico")
    for ext in ("png", "webp"):         # the biggest icon, and only that one
        assert look(step(IM, tmp_path / "i.ico", f"i.{ext}", tmp_path)[0], "%wx%h") == ["64x64"]
    magick("-size", "48x24", "xc:red", tmp_path / "wide.png")
    got = look(step(IM, tmp_path / "wide.png", "wide.ico", tmp_path)[0], "%wx%h %[fx:s.p{0,0}.a] %[fx:s.p{w/2,h/2}.a]")
    assert got == ["48x48 0 1", "32x32 0 1", "16x16 0 1"]   # padded, not squashed; not blown up to 256


@need("magick")
def test_layers_are_not_animation_frames(tmp_path):
    magick("-size", "8x8", "xc:red", "xc:blue", "xc:lime", tmp_path / "l.psd")
    for ext in ("gif", "webp", "tiff"):
        assert look(step(IM, tmp_path / "l.psd", f"l.{ext}", tmp_path)[0]) == look(
            step(IM, tmp_path / "l.psd", f"l.{ext}", tmp_path)[0])[:1]


def _xcf(layers, w=8, h=8):
    """A minimal RLE GIMP file; layers = (rgba, width, height), top layer first."""
    u = lambda *a: struct.pack(f">{len(a)}I", *a)
    head = b"gimp xcf file\0" + u(w, h, 0) + u(17, 1) + b"\1" + u(0, 0)
    start, offs, body = len(head) + 4 * (len(layers) + 2), [], b""
    for rgba, lw, lh in layers:
        at = start + len(body)
        offs.append(at)
        lay = u(lw, lh, 1, 2) + b"L\0" + u(6, 4, 255) + u(8, 4, 1) + u(15, 8, 0, 0) + u(0, 0)
        at += len(lay) + 8
        body += lay + u(at, 0) + u(lw, lh, 4, at + 20, 0) + u(lw, lh, at + 36, 0)
        body += b"".join(bytes([lw * lh - 1, v]) for v in rgba)
    return head + u(*offs, 0, 0) + body + bytes(40000)


@need("magick")
def test_xcf_layers_are_merged(tmp_path):
    f = tmp_path / "x.xcf"
    f.write_bytes(_xcf([((0, 255, 0, 255), 4, 4), ((255, 0, 0, 255), 8, 8)]))
    out, = step(IM, f, "x.png", tmp_path)
    assert look(out, "%[pixel:s.p{0,0}] %[pixel:s.p{7,7}]") == ["srgb(0,255,0) srgb(255,0,0)"]


@need("magick")
def test_optimised_gif_to_tiff_has_full_frames(tmp_path):
    magick("-delay", "10", "-size", "20x20", "xc:red", "(", "-size", "5x5", "xc:blue", "-repage", "+10+10", ")",
           tmp_path / "o.gif")
    assert look(step(IM, tmp_path / "o.gif", "o.tiff", tmp_path)[0], "%wx%h") == ["20x20", "20x20"]
    assert look(step(IM, tmp_path / "o.gif", "o.png", tmp_path)[0], "%wx%h") == ["20x20"]   # still: first frame


@need("magick")
def test_transparency(tmp_path):
    magick("-size", "8x8", "xc:none", tmp_path / "t.png")
    assert look(step(IM, tmp_path / "t.png", "t.jp2", tmp_path)[0], "%[fx:s.p{0,0}.a]") == ["0"]        # kept
    assert look(step(IM, tmp_path / "t.png", "t.hdr", tmp_path)[0], "%[fx:round(s.p{0,0}.r)]") == ["1"]  # white


def test_image_routes_go_through_png(monkeypatch):
    # sets have a random order: heic -> pdf used to go through 1-bit pbm on some runs
    from conv.backends import imagemagick
    fmts = {"heic", "png", "pbm", "pgm", "ppm", "pnm", "gif", "bmp", "jpg", "tiff"}
    monkeypatch.setattr(imagemagick, "_formats", lambda: (fmts, fmts))

    class Pdf(ImageMagick):
        def edges(self):
            return self._e(sorted(fmts - {"heic"}), ["pdf"], 1)
    monkeypatch.setattr(imagemagick, "_bin", lambda: "magick")
    assert [e.dst for e in Router([IM, Pdf()]).route("heic", "pdf")] == ["png", "pdf"]


# -- audio and video -------------------------------------------------------------
FF = FFmpeg()
VID = ["-f", "lavfi", "-i", "testsrc=s=64x64:r=10:d=1"]
SND = ["-f", "lavfi", "-i", "sine=d=1:r=48000"]
video = need("ffmpeg", "ffprobe")


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-nostdin", "-y", *map(str, args)], check=True)
    return args[-1]


def probe(path, *extra):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", *extra, str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def codecs(path):
    return [s["codec_name"] for s in probe(path)["streams"]]


def packets(path, kind):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", kind, "-show_entries", "packet=data_hash",
                          "-show_data_hash", "md5", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return [ln for ln in out.stdout.split() if ln]


@pytest.fixture
def encodes(monkeypatch):
    """Records the ffmpeg command lines."""
    calls = []
    monkeypatch.setattr(ff, "run", lambda cmd, *a, **k: calls.append([str(c) for c in cmd]) or run(cmd, *a, **k))
    return lambda: [c for c in calls if "-i" in c]


@video
def test_mkv_to_mp4_is_copied(tmp_path, encodes):
    src = ffmpeg(*VID, *SND, "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac", tmp_path / "a.mkv")
    out, = step(FF, src, "a.mp4", tmp_path)
    assert len(encodes()) == 1 and encodes()[0].count("copy") == 2
    assert codecs(out) == ["h264", "aac"] and len(packets(out, "v")) == 10
    assert packets(step(FF, out, "a.m4a", tmp_path)[0], "a") == packets(out, "a")     # the very same audio


@video
def test_copy_only_what_fits(tmp_path, encodes):
    src = ffmpeg(*VID, *SND, "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "ac3", tmp_path / "a.mkv")
    assert codecs(step(FF, src, "a.mp4", tmp_path)[0]) == ["h264", "aac"]
    cmd = encodes()[-1]
    assert cmd[cmd.index("-c:v") + 1] == "copy" and cmd[cmd.index("-c:a") + 1] == "aac"
    src = ffmpeg(*VID, "-pix_fmt", "yuv444p", "-c:v", "libx264", tmp_path / "b.mkv")   # most players can't show it
    assert probe(step(FF, src, "b.mp4", tmp_path)[0])["streams"][0]["pix_fmt"] == "yuv420p"


@video
def test_failed_copy_falls_back_to_encoding(tmp_path, monkeypatch):
    src = ffmpeg(*VID, "-pix_fmt", "yuv420p", "-c:v", "libx264", tmp_path / "a.mkv")

    def flaky(cmd, *a, **k):
        if "copy" in cmd:
            err = ConversionError("copy failed")
            err.returncode = code
            raise err
        return run(cmd, *a, **k)
    monkeypatch.setattr(ff, "run", flaky)
    code = 1
    assert codecs(step(FF, src, "a.mp4", tmp_path)[0]) == ["h264"]
    code = 255      # ffmpeg was interrupted: must stop, not start encoding
    with pytest.raises(ConversionError, match="copy failed"):
        step(FF, src, "a.mp4", tmp_path)


@video
def test_trimmed_parts_stay_hidden(tmp_path):
    full = ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x64:r=10:d=2", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-g", "50",
                  tmp_path / "f.mp4")
    cut = ffmpeg("-ss", "1", "-i", full, "-c", "copy", tmp_path / "cut.mp4")    # keeps 2 s, edit list hides 1 s
    assert float(probe(step(FF, cut, "cut.mkv", tmp_path)[0])["format"]["duration"]) < 1.3


@video
def test_all_audio_tracks_and_subtitles_are_kept(tmp_path):
    srt = tmp_path / "s.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:00,900\nhello\n")
    src = ffmpeg(*VID, *SND, "-i", srt, "-map", "0", "-map", "1", "-map", "1", "-map", "2", "-pix_fmt", "yuv420p",
                 "-c:v", "libx264", "-c:a", "aac", "-c:s", "srt", tmp_path / "m.mkv")
    assert codecs(step(FF, src, "m.mp4", tmp_path)[0]) == ["h264", "aac", "aac", "mov_text"]
    assert codecs(step(FF, src, "m.avi", tmp_path)[0]) == ["mpeg4", "mp3"]


@video
def test_webm_uses_playable_colours(tmp_path):
    src = ffmpeg(*VID, "-c:v", "ffv1", "-pix_fmt", "bgr0", tmp_path / "a.mkv")
    for ext in ("webm", "ogv"):
        assert probe(step(FF, src, f"a.{ext}", tmp_path)[0])["streams"][0]["pix_fmt"] == "yuv420p"


@video
def test_surround_and_high_rates(tmp_path):
    wav = ffmpeg("-f", "lavfi", "-i", "sine=d=1:r=96000,aformat=channel_layouts=5.1(side)", tmp_path / "s.wav")
    opus = probe(step(FF, wav, "s.opus", tmp_path)[0])["streams"][0]
    wma = probe(step(FF, wav, "s.wma", tmp_path)[0])["streams"][0]
    assert opus["channels"] == 6 and wma["channels"] == 2 and wma["sample_rate"] == "48000"


@video
def test_odd_size_to_wmv(tmp_path):
    src = ffmpeg("-f", "lavfi", "-i", "testsrc=s=65x33:r=10:d=1", "-c:v", "ffv1", tmp_path / "o.mkv")
    assert probe(step(FF, src, "o.wmv", tmp_path)[0])["streams"][0]["width"] == 64


@video
def test_audio_depth(tmp_path):
    bits = lambda p: probe(p)["streams"][0]["bits_per_raw_sample"]
    wav = ffmpeg(*SND, "-c:a", "pcm_s24le", tmp_path / "h.wav")
    assert probe(step(FF, wav, "h.aiff", tmp_path)[0])["streams"][0]["codec_name"] == "pcm_s24be"
    flac, = step(FF, wav, "h.flac", tmp_path)
    assert bits(flac) == "24"
    assert probe(step(FF, flac, "h.wav", tmp_path)[0])["streams"][0]["codec_name"] == "pcm_s24le"
    mp3 = ffmpeg(*SND, tmp_path / "l.mp3")      # a lossy source must not become a 24-bit file 3x the size
    assert bits(step(FF, mp3, "l.flac", tmp_path)[0]) == "16"


@need("ffmpeg", "ffprobe", "magick")
def test_cover_art_and_tags_survive(tmp_path):
    magick("-size", "16x16", "xc:red", tmp_path / "c.jpg")
    src = ffmpeg(*SND, "-i", tmp_path / "c.jpg", "-map", "0", "-map", "1", "-c:v", "copy", "-disposition:v",
                 "attached_pic", "-metadata", "title=T", "-metadata", "artist=A", tmp_path / "s.mp3")
    for ext in ("m4a", "flac"):
        info = probe(step(FF, src, f"s.{ext}", tmp_path)[0])
        assert [s["codec_name"] for s in info["streams"]][1:] == ["mjpeg"]
        assert {k.lower(): v for k, v in info["format"]["tags"].items()}["artist"] == "A"
    ogg, = step(FF, src, "s.ogg", tmp_path)
    assert probe(step(FF, ogg, "s.mp3", tmp_path)[0])["format"]["tags"]["title"] == "T"
    assert probe(step(FF, src, "s.aiff", tmp_path)[0])["format"]["tags"]["artist"] == "A"


@video
def test_missing_tracks_are_explained(tmp_path):
    silent = ffmpeg(*VID, tmp_path / "v.mp4")
    with pytest.raises(ConversionError, match="no audio track"):
        step(FF, silent, "v.mp3", tmp_path)
    sound = ffmpeg(*SND, tmp_path / "a.mp4")
    for ext in ("gif", "png"):
        with pytest.raises(ConversionError, match="no video track"):
            step(FF, sound, f"a.{ext}", tmp_path)


@video
def test_gif_does_not_buffer_the_video(tmp_path, encodes):
    src = ffmpeg(*VID, tmp_path / "v.mp4")
    assert codecs(step(FF, src, "v.gif", tmp_path)[0]) == ["gif"]
    assert len(encodes()) == 2 and not any("split" in a for c in encodes() for a in c)


@video
def test_video_still_is_full_size(tmp_path):
    src = ffmpeg("-f", "lavfi", "-i", "testsrc=s=700x64:r=10:d=0.2", "-c:v", "mpeg4", tmp_path / "v.mkv")
    for ext, codec in (("jpg", "mjpeg"), ("png", "png")):
        out, = step(FF, src, f"v %d.{ext}", tmp_path)
        s = probe(out.rename(tmp_path / f"plain.{ext}"))["streams"][0]
        assert (s["codec_name"], s["width"]) == (codec, 700)


def test_still_edges_are_never_a_stepping_stone(monkeypatch):
    from conv.backends import imagemagick
    fmts = {"gif", "png", "jpg", "bmp", "webp", "tiff", "avif"}
    monkeypatch.setattr(imagemagick, "_formats", lambda: (fmts, fmts))
    monkeypatch.setattr(imagemagick, "_bin", lambda: "magick")
    monkeypatch.setattr(FFmpeg, "available", lambda self: True)
    r = Router([FF, IM])
    assert [e.dst for e in r.route("mp4", "png")] == ["png"]
    for anim in ("webp", "tiff", "avif"):
        assert [e.dst for e in r.route("mp4", anim)] == ["gif", anim]


def test_drop_missing_encoder_and_its_flags(monkeypatch):
    monkeypatch.setattr(ff, "_encoders", lambda: {"aac"})
    assert ff._drop_missing(ff.H264 + ff.AAC) == ["-pix_fmt", "yuv420p", "-vf", ff.EVEN] + ff.AAC
    assert ff._drop_missing(ff.OPUS)[0] == "-af"
    monkeypatch.setattr(ff, "_encoders", set)       # unknown: leave everything
    assert ff._drop_missing(ff.H264) == ff.H264


@video
def test_works_without_ffprobe(tmp_path, monkeypatch):
    src = ffmpeg(*VID, *SND, tmp_path / "v.mkv")
    real = ff.find
    monkeypatch.setattr(ff, "find", lambda n: None if n == "ffprobe" else real(n))
    for name, want in (("v.mp4", ["h264", "aac"]), ("v.mp3", ["mp3"]), ("v.gif", ["gif"]), ("v.png", ["png"])):
        assert codecs(step(FF, src, name, tmp_path)[0]) == want


# -- archives --------------------------------------------------------------------
AR = Archive()


def _tree(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "run.sh").write_text("#!/bin/sh\n")
    (d / "run.sh").chmod(0o755)
    os.utime(d / "run.sh", (1_000_000_000, 1_000_000_000))
    return d


def _tar(tmp_path, d, name="d.tar"):
    with tarfile.open(tmp_path / name, "w") as t:
        t.add(d, "d")
    return tmp_path / name


def test_tar_with_old_dates_to_zip(tmp_path):
    d = _tree(tmp_path)
    os.utime(d / "run.sh", (0, 0))
    out, = step(AR, _tar(tmp_path, d), "d.zip", tmp_path)
    assert zipfile.ZipFile(out).getinfo("d/run.sh").date_time[0] == 1980


@posix
def test_zip_keeps_permissions_dates_and_links(tmp_path):
    d = _tree(tmp_path)
    (d / "link").symlink_to("run.sh")
    (d / "broken").symlink_to("nowhere")
    z, = step(AR, _tar(tmp_path, d), "d.zip", tmp_path)
    out, = step(AR, z, "d.tar", tmp_path)
    with tarfile.open(out) as t:
        sh = t.getmember("d/run.sh")
        assert sh.mode & 0o777 == 0o755 and sh.mtime == 1_000_000_000
        assert t.getmember("d/link").linkname == "run.sh" and t.getmember("d/broken").linkname == "nowhere"


@seven
@posix
def test_links_never_pull_in_outside_files(tmp_path):
    d = _tree(tmp_path)
    (tmp_path / "secret").write_text("top secret")
    (d / "abs").symlink_to(tmp_path / "secret")
    subprocess.run([_seven(), "a", "-snl", tmp_path / "d.7z", "d"], cwd=tmp_path, check=True, capture_output=True)
    try:
        z, = step(AR, tmp_path / "d.7z", "d.zip", tmp_path)
    except ConversionError as e:    # older 7-Zip (Ubuntu 24.04) refuses such archives: just as safe
        assert "Dangerous link" in str(e)
        return
    assert zipfile.ZipFile(z).read("d/abs").decode() == str(tmp_path / "secret")    # still a link, same target
    t, = step(AR, tmp_path / "d.7z", "d.tar", tmp_path)
    assert tarfile.open(t).getmember("d/abs").linkname == str(tmp_path / "secret")
    s, = step(AR, z, "d.7z", tmp_path)
    assert b"top secret" not in subprocess.run([_seven(), "x", "-so", s], capture_output=True).stdout


@seven
@posix
def test_broken_links_survive_7z(tmp_path):
    d = _tree(tmp_path)
    (d / "broken").symlink_to("nowhere")
    subprocess.run([_seven(), "a", "-snl", tmp_path / "d.7z", "d"], cwd=tmp_path, check=True, capture_output=True)
    z, = step(AR, tmp_path / "d.7z", "d.zip", tmp_path)
    assert zipfile.ZipFile(z).read("d/broken") == b"nowhere"
    s, = step(AR, z, "d.7z", tmp_path)      # a broken link used to make this fail
    t, = step(AR, s, "d.tar", tmp_path)
    assert tarfile.open(t).getmember("d/broken").linkname == "nowhere"


def test_zip_link_is_not_written_through(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    with zipfile.ZipFile(tmp_path / "e.zip", "w") as z:
        i = zipfile.ZipInfo("l")
        i.create_system, i.external_attr = 3, 0o120777 << 16
        z.writestr(i, str(outside))
        z.writestr("l2/f", "x")
        z.writestr("../../up", "x")
    step(AR, tmp_path / "e.zip", "e.tar", tmp_path)
    assert not list(outside.iterdir()) and not (tmp_path / "up").exists()


@posix
def test_tar_to_tar_keeps_everything(tmp_path):
    with tarfile.open(tmp_path / "r.tar", "w") as t:    # absolute links and devices: common in system images
        for name, kind, link in (("l", tarfile.SYMTYPE, "/usr/bin/env"), ("p", tarfile.FIFOTYPE, "")):
            i = tarfile.TarInfo(name)
            i.type, i.linkname, i.uid, i.uname = kind, link, 1234, "bob"
            t.addfile(i)
    for ext in ("tar.gz", "tar.bz2", "tar.xz"):
        out, = step(AR, tmp_path / "r.tar", f"r.{ext}", tmp_path)
        back, = step(AR, out, "r.tar", tmp_path)
        assert back.read_bytes() == (tmp_path / "r.tar").read_bytes()
    gz = tmp_path / "cut.tar.gz"
    gz.write_bytes(step(AR, _tar(tmp_path, _tree(tmp_path)), "x.tar.gz", tmp_path)[0].read_bytes()[:-60])
    with pytest.raises(Exception):
        step(AR, gz, "cut.tar.xz", tmp_path)


@seven
def test_password_and_odd_archives(tmp_path):
    (tmp_path / "f.txt").write_text("hello " * 500)
    z7 = lambda *a: subprocess.run([_seven(), "a", *a, "f.txt"], cwd=tmp_path, check=True, capture_output=True)
    z7("-pxx", "p.zip")
    z7("-pxx", "p.7z")
    z7("-pxx", "-mhe=on", "h.7z")
    for name in ("p.zip", "p.7z", "h.7z"):
        with pytest.raises(ConversionError, match="password"):
            step(AR, tmp_path / name, "o.tar", tmp_path)
    z7("-mm=Deflate64", "d64.zip")      # Windows makes these; Python can't read them
    assert zipfile.ZipFile(tmp_path / "d64.zip").infolist()[0].compress_type == 9
    assert tarfile.open(step(AR, tmp_path / "d64.zip", "o.tar", tmp_path)[0]).getnames() == ["f.txt"]


@seven
@posix
def test_7z_name_is_not_a_wildcard(tmp_path):
    for n in ("a", "b"):
        (tmp_path / f"{n}.txt").write_text(n)
        subprocess.run([_seven(), "a", f"A{n}.7z", f"{n}.txt"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "Aa.7z").rename(tmp_path / "A*.7z")
    assert zipfile.ZipFile(step(AR, tmp_path / "A*.7z", "o.zip", tmp_path)[0]).namelist() == ["a.txt"]


# -- data --------------------------------------------------------------------------
def data(tmp_path, src, content, dst):
    f = tmp_path / src
    f.write_bytes(content if isinstance(content, bytes) else content.encode())
    out, = step(Data(), f, dst, tmp_path)
    text = out.read_bytes().decode()
    return json.loads(text) if dst.endswith(".json") else text


def test_empty_tables(tmp_path):
    assert data(tmp_path, "a.json", "[]", "a.jsonl") == "" == data(tmp_path, "a.json", "[]", "a.csv")
    assert data(tmp_path, "a.csv", "a,b\n", "a.jsonl") == ""
    assert data(tmp_path, "a.csv", "a,b\n", "a.tsv") == "a\tb\r\n"


def test_csv_loses_nothing(tmp_path):
    assert data(tmp_path, "a.csv", "a,b\n1,2,3,4\n5\n", "a.json") == [
        {"a": "1", "b": "2", "column_3": "3", "column_4": "4"}, {"a": "5", "b": None, "column_3": None, "column_4": None}]
    assert data(tmp_path, "a.csv", "x,x,x_2\n1,2,3\n", "a.json") == [{"x": "1", "x_3": "2", "x_2": "3"}]
    assert data(tmp_path, "a.csv", "x,x\n1,2,3\n", "a.tsv") == "x\tx\r\n1\t2\t3\r\n"
    assert data(tmp_path, "a.csv", '\n\na,b\r\n"l1\r\nl2",2\r\n', "a.json") == [{"a": "l1\r\nl2", "b": "2"}]
    big = "x" * 200_000
    assert data(tmp_path, "a.csv", f"a\n{big}\n", "a.json") == [{"a": big}]


@pytest.mark.parametrize("raw", [
    "n;m\ncaf\u00e9;1,5\n".encode("cp1252"), "n;m\ncaf\u00e9;1,5\n".encode("utf-16"), "\ufeffn;m\ncaf\u00e9;1,5\n".encode(),
    'sep=;\r\nn;m\r\ncaf\u00e9;1,5\r\n'.encode(), 'n\tm\ncaf\u00e9\t1,5\n'.encode(), 'n,m\ncaf\u00e9,"1,5"\n'.encode()])
def test_csv_dialects_from_excel(tmp_path, raw):
    assert data(tmp_path, "a.csv", raw, "a.json") == [{"n": "caf\u00e9", "m": "1,5"}]


def test_json_must_be_unicode(tmp_path):
    with pytest.raises(ConversionError, match="not valid UTF-8"):
        data(tmp_path, "a.json", '{"a": "\u00e9"}'.encode("cp1252"), "a.jsonl")


def test_jsonl_lines(tmp_path):
    assert data(tmp_path, "a.jsonl", '{"a":"x\u2028y\u0085z"}\r\n\n{"a":1}', "a.json") == [{"a": "x\u2028y\u0085z"}, {"a": 1}]
    with pytest.raises(ConversionError, match="line 2"):
        data(tmp_path, "a.jsonl", '{"a":1}\nxx\n', "a.json")


def test_wrapped_list_keeps_the_other_fields(tmp_path):
    src = json.dumps({"page": 1, "id": 9, "items": [{"id": 1, "ok": True}, {"id": 2}]})
    assert data(tmp_path, "a.json", src, "a.csv").split() == ["id,ok,page,parent.id", "1,true,1,9", "2,,1,9"]
    assert data(tmp_path, "a.json", '{"items": [{"x": 1}]}', "a.csv").split() == ["x", "1"]
    assert data(tmp_path, "a.json", '{"name": "n", "tags": []}', "a.csv").split() == ["name,tags", "n,[]"]


def test_yaml_and_toml_types(tmp_path):
    pytest.importorskip("yaml")
    assert data(tmp_path, "a.yaml", "a: 1\n---\na: 2\n---\n", "a.json") == [{"a": 1}, {"a": 2}]
    src = "2020-01-01: x\nd: [2020-01-02]\nb: !!binary aGk=\ns: !!set {q, p}\nn: .nan\n"
    want = {"2020-01-01": "x", "d": ["2020-01-02"], "b": "aGk=", "s": ["p", "q"], "n": None}
    assert data(tmp_path, "a.yaml", src, "a.json") == want
    assert '"[""2020-01-02""]"' in data(tmp_path, "a.yaml", src, "a.csv")
    assert data(tmp_path, "a.toml", "t = 13:04:05\n", "a.yaml") == "t: '13:04:05'\n"
