"""ffmpeg: audio and video."""
from __future__ import annotations

import json
import subprocess
from functools import lru_cache

from ..system import find
from .base import Backend, ConversionError, Options, expect, run

VIDEO = "mp4 mkv webm mov avi flv wmv m4v mpeg ts 3gp ogv".split()
AUDIO = "mp3 wav flac ogg opus m4a aac wma aiff".split()
EVEN = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
H264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-vf", EVEN]
AAC = ["-c:a", "aac", "-b:a", "192k"]
# libopus and wmav2 refuse layouts/rates they don't know (5.1(side) = most films, 96 kHz): use the nearest
OPUS = ["-c:a", "libopus", "-b:a", "128k", "-af", "aformat=channel_layouts=mono|stereo|3.0|quad|5.0|5.1|6.1|7.1"]
WMA = ["-c:a", "wmav2", "-b:a", "192k", "-af",
       "aformat=channel_layouts=mono|stereo:sample_rates=48000|44100|32000|22050|16000|11025|8000"]

# container -> (video, audio) encoder settings
VIDEO_ARGS = {
    **{c: (H264, AAC) for c in ("mp4", "m4v", "mov", "mkv", "flv", "ts", "3gp")},
    "webm": (["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-deadline", "good",
              "-cpu-used", "4", "-pix_fmt", "yuv420p"], OPUS),
    "ogv": (["-c:v", "libtheora", "-q:v", "7", "-pix_fmt", "yuv420p"], ["-c:a", "libvorbis", "-q:a", "5"]),
    "avi": (["-c:v", "mpeg4", "-q:v", "4"], ["-c:a", "libmp3lame", "-q:a", "4"]),
    "wmv": (["-c:v", "wmv2", "-b:v", "3M", "-vf", EVEN], WMA),
    "mpeg": (["-c:v", "mpeg2video", "-q:v", "4"], ["-c:a", "mp2", "-b:a", "192k"]),
}
AUDIO_ARGS = {
    "mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
    "wav": ["-c:a", "pcm_s16le"],
    "flac": ["-c:a", "flac", "-sample_fmt", "s16"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "5"],
    "opus": OPUS,
    "m4a": AAC,
    "aac": AAC,
    "wma": WMA,
    "aiff": ["-c:a", "pcm_s16be", "-write_id3v2", "1"],
}
HIRES_ARGS = {   # for lossless sources with more than 16 bits
    "wav": ["-c:a", "pcm_s24le"],
    "flac": ["-c:a", "flac"],
    "aiff": ["-c:a", "pcm_s24be", "-write_id3v2", "1"],
}
MOV = ("mp4", "m4v", "mov")
FASTSTART = ["-movflags", "+faststart"]

# Stream copy (no re-encoding: fast and lossless). Only codecs that every player of the target expects.
COPY_FROM = {*MOV, "mkv", "webm", "flv", "3gp", *AUDIO}     # avi/ts/wmv/mpeg timestamps are too unreliable
COPY_VIDEO = {**{c: {"h264"} for c in (*MOV, "flv", "ts", "3gp")}, "webm": {"vp8", "vp9", "av1"},
              "mkv": {"h264", "hevc", "vp8", "vp9", "av1"}}
COPY_AUDIO = {**{c: {"aac"} for c in (*MOV, "flv", "ts", "3gp", "m4a", "aac")}, "webm": {"opus", "vorbis"},
              "mkv": {"aac", "mp3", "opus", "vorbis", "flac", "ac3", "eac3"},
              "mp3": {"mp3"}, "opus": {"opus"}, "ogg": {"vorbis"}}
MULTI_AUDIO = {*MOV, "mkv", "webm", "ts"}                   # keep every audio track
SUBTITLES = {**{c: "mov_text" for c in MOV}, "mkv": "srt", "webm": "webvtt"}
TEXT_SUBS = {"subrip", "ass", "ssa", "webvtt", "mov_text", "text"}
COVER = {"mp3", "m4a", "flac"}

STILL = {"jpg": ["-q:v", "2"], "png": [], "bmp": []}         # first frame of a video
GIF_SCALE = "fps=12,scale='min(640,iw)':-1:flags=lanczos"


def _scale(resize: tuple) -> str:
    """Scale filter for --resize: keeps the shape, rounds to even sizes (most codecs need that)."""
    a, b = resize
    if a == "%":
        by = f"{b / 100:g}"
    else:       # never bigger than it was
        by = "min(1,min({},{}))".format(f"{a}/iw" if a else "1", f"{b}/ih" if b else "1")
    return f"scale='max(2,trunc(iw*{by}/2)*2)':'max(2,trunc(ih*{by}/2)*2)':flags=lanczos"


def _tuned(vargs: list[str], opts: Options) -> list[str]:
    """Video encoder settings with --crf and --resize put in."""
    pairs = dict(zip(vargs[::2], vargs[1::2]))
    if opts.crf is not None and "-crf" in pairs:
        pairs["-crf"] = str(opts.crf)
    if opts.resize:
        pairs["-vf"] = _scale(opts.resize)
    return [x for kv in pairs.items() for x in kv]


@lru_cache(maxsize=1)
def _encoders() -> set[str]:
    try:
        out = subprocess.run([find("ffmpeg"), "-hide_banner", "-encoders"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL).stdout
    except (OSError, TypeError):
        return set()
    return {ln.split()[1] for ln in out.splitlines() if len(ln.split()) > 1 and ln.startswith(" ")}


def _drop_missing(args: list[str]) -> list[str]:
    """Remove '-c:x <enc>' pairs (and their tuning flags) whose encoder isn't built in."""
    enc = _encoders()
    if not enc:
        return args
    out, dropping = [], False
    for flag, value in zip(args[::2], args[1::2]):
        if flag in ("-c:v", "-c:a"):
            dropping = value not in enc
        if not dropping or flag in ("-pix_fmt", "-vf", "-af"):
            out += [flag, value]
    return out


def _probe(src, opts: Options) -> list[dict] | None:
    """The streams of src according to ffprobe, or None when that can't be told."""
    if not find("ffprobe"):
        return None
    try:
        out = run([find("ffprobe"), "-v", "error", "-show_streams", "-of", "json", src], opts, timeout=120).stdout
        return json.loads(out).get("streams")
    except (ConversionError, ValueError):
        return None


def _hidden_media(src, opts: Options) -> bool:
    """True for mp4-style files trimmed with an edit list: a plain copy would bring the cut parts back."""
    try:
        out = run([find("ffprobe"), "-v", "error", "-show_entries", "packet=codec_type,flags", "-of", "csv=p=0", src],
                  opts, timeout=3600).stdout
    except ConversionError:
        return True
    cut = [ln.split(",")[0] for ln in out.splitlines() if "D" in ln.partition(",")[2]]
    return "video" in cut or cut.count("audio") > 5     # a few priming packets are normal


def _main_video(streams: list[dict] | None) -> list[dict]:
    """The video stream ffmpeg would pick (the largest), as a list of at most one. Cover art doesn't count."""
    found = [x for x in streams or [] if x.get("codec_type") == "video" and x.get("codec_name")
             and not x.get("disposition", {}).get("attached_pic")]
    return sorted(found, key=lambda v: -v.get("width", 0) * v.get("height", 0))[:1]


def _rotated(video: dict) -> bool:
    return any(sd.get("rotation") for sd in video.get("side_data_list", []))


def _hires(audio: dict) -> bool:
    codec = audio["codec_name"]
    if codec.startswith("pcm_"):
        return any(b in codec for b in ("24", "32", "64"))
    return codec in ("flac", "alac", "wavpack", "truehd") and int(audio.get("bits_per_raw_sample") or 0) > 16


class FFmpeg(Backend):
    name = "ffmpeg"
    needs = ("ffmpeg",)
    apt = "ffmpeg"
    about = "audio and video"

    def edges(self):
        e = self._e(VIDEO, VIDEO, 2) + self._e(VIDEO, AUDIO, 1.5) + self._e(AUDIO, AUDIO, 1)
        e += self._e(VIDEO, ["gif"], 2) + self._e(["gif"], ["mp4", "webm", "mkv", "mov"], 2)
        # multi: last step only. As a stepping stone it would turn mp4 -> webp/tiff/avif (animated) into a still
        return e + self._e(VIDEO, STILL, 2, multi=True)

    def accepts(self, src, dst, option):
        if option == "crf":
            return dst in VIDEO and "-crf" in VIDEO_ARGS[dst][0]
        # gif -> gif is ImageMagick's: here it would become 12 frames a second
        return option == "resize" and dst not in AUDIO and not src == dst == "gif"

    def convert(self, src, dst, opts: Options):
        d = dst.suffix[1:].lower()
        if opts.crf is not None and opts.crf > 51 and d != "webm":
            raise ConversionError(f"--crf goes up to 51 for .{d}")
        streams = _probe(src, opts)
        if d == "gif" or d in STILL:
            video = _main_video(streams)
            if streams is not None and not video:
                raise ConversionError("the file has no video track")
            index = video[0]["index"] if video else "v:0"
            return (self._gif if d == "gif" else self._still)(src, dst, index, opts)
        attempts = self._attempts(src, d, streams, opts)
        for i, args in enumerate(attempts):
            try:
                self._ffmpeg([src], [*args, dst], opts)
                return expect(dst)
            except ConversionError as e:
                # exit code 255 / a signal means it was stopped (Ctrl-C): don't start over
                code = getattr(e, "returncode", 0)
                if i == len(attempts) - 1 or code == 255 or code < 0:
                    raise

    @staticmethod
    def _ffmpeg(inputs, args, opts: Options):
        cmd = [find("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
        for i in inputs:
            cmd += ["-i", i]
        run(cmd + args, opts, timeout=24 * 3600)

    def _attempts(self, src, d, streams, opts: Options) -> list[list]:
        """ffmpeg arguments to try in order: stream copy where possible, then re-encoding, then the bare minimum."""
        s = src.suffix[1:].lower()
        mux = FASTSTART if d in MOV else []
        vargs, aargs = ([], AUDIO_ARGS[d]) if d in AUDIO else VIDEO_ARGS[d]
        vargs, aargs = _drop_missing(_tuned(vargs, opts) if vargs else []), _drop_missing(aargs)
        plain = (["-vn"] if d in AUDIO else vargs) + aargs + mux
        if streams is None:
            return [plain]

        videos = _main_video(streams) if d in VIDEO else []
        audios = [x for x in streams if x.get("codec_type") == "audio" and x.get("codec_name")]
        if d not in MULTI_AUDIO:    # same choice as ffmpeg: the default track with the most channels
            audios = sorted(audios, key=lambda a: (-a.get("disposition", {}).get("default", 0),
                                                   -a.get("channels", 0)))[:1]
        if not audios and not videos:
            raise ConversionError("the file has no audio track" if d in AUDIO else "no audio or video in the file")
        if d in HIRES_ARGS and _hires(audios[0]):
            aargs = HIRES_ARGS[d]

        select = lambda xs: [a for x in xs for a in ("-map", f"0:{x['index']}")]
        base, extra = select(videos + audios), []
        if d in SUBTITLES and videos:
            subs = [x for x in streams if x.get("codec_type") == "subtitle" and x.get("codec_name") in TEXT_SUBS]
            if subs:
                extra = [*select(subs), "-c:s", SUBTITLES[d]]
        elif d in COVER and s in AUDIO:
            pics = [x for x in streams if x.get("disposition", {}).get("attached_pic")
                    and x.get("codec_name") in ("mjpeg", "png")][:1]
            if pics:
                extra = [*select(pics), "-c:v", "copy", "-disposition:v", "attached_pic"]
        if d in AUDIO and s in ("ogg", "opus"):     # these keep their tags on the stream, not on the file
            base += ["-map_metadata", f"0:s:{audios[0]['index']}"]

        out = [[*base, *extra, *(vargs if videos else []), *(aargs if audios else []), *mux]]
        if extra:
            out.append([*base, *(vargs if videos else []), *(aargs if audios else []), *mux])
        copy_v = bool(videos) and not opts.resize and opts.crf is None and videos[0]["codec_name"] in COPY_VIDEO.get(d, ()) and (
            d == "mkv" or videos[0].get("pix_fmt") in ("yuv420p", "yuvj420p")) and (
            d in MOV or not _rotated(videos[0]))
        copy_a = bool(audios) and all(a["codec_name"] in COPY_AUDIO.get(d, ()) for a in audios)
        if s in COPY_FROM and (copy_v or copy_a) and not (
                s in (*MOV, "3gp", "m4a") and _hidden_media(src, opts)):
            out.insert(0, [*base, *extra, *(["-c:v", "copy"] if copy_v else vargs if videos else []),
                           *(["-c:a", "copy"] if copy_a else aargs if audios else []), *mux])
        return out

    def _still(self, src, dst, index, opts: Options):
        size = "," + _scale(opts.resize) if opts.resize else ""
        self._ffmpeg([src], ["-map", f"0:{index}", "-frames:v", "1", "-update", "1",
                             "-vf", "scale='if(sar,iw*sar,iw)':ih,setsar=1" + size, *STILL[dst.suffix[1:].lower()], dst], opts)
        return expect(dst)

    def _gif(self, src, dst, index, opts: Options):
        """Two passes: with a single one ffmpeg holds every frame in RAM until the palette is ready."""
        palette = dst.with_name("palette.png")
        look = f"fps=12,{_scale(opts.resize)}" if opts.resize else GIF_SCALE
        self._ffmpeg([src], ["-map", f"0:{index}", "-vf", f"{look},palettegen", "-frames:v", "1",
                             "-update", "1", palette], opts)
        self._ffmpeg([src, palette], ["-lavfi", f"[0:{index}]{look}[a];[a][1:v]paletteuse",
                                      "-loop", "0", dst], opts)
        palette.unlink()
        return expect(dst)
