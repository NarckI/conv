"""ffmpeg: audio and video."""
from __future__ import annotations

import subprocess
from functools import lru_cache

from ..system import find
from .base import Backend, Options, expect, run

VIDEO = "mp4 mkv webm mov avi flv wmv m4v mpeg ts 3gp ogv".split()
AUDIO = "mp3 wav flac ogg opus m4a aac wma aiff".split()
EVEN = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
H264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-vf", EVEN]
AAC = ["-c:a", "aac", "-b:a", "192k"]

VIDEO_ARGS = {
    "mp4": H264 + AAC + ["-movflags", "+faststart"],
    "m4v": H264 + AAC + ["-movflags", "+faststart"],
    "mov": H264 + AAC + ["-movflags", "+faststart"],
    "mkv": H264 + AAC,
    "flv": H264 + AAC,
    "ts": H264 + AAC,
    "3gp": H264 + AAC,
    "webm": ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-deadline", "good",
             "-cpu-used", "4", "-c:a", "libopus", "-b:a", "128k"],
    "ogv": ["-c:v", "libtheora", "-q:v", "7", "-c:a", "libvorbis", "-q:a", "5"],
    "avi": ["-c:v", "mpeg4", "-q:v", "4", "-c:a", "libmp3lame", "-q:a", "4"],
    "wmv": ["-c:v", "wmv2", "-b:v", "3M", "-c:a", "wmav2", "-b:a", "192k"],
    "mpeg": ["-c:v", "mpeg2video", "-q:v", "4", "-c:a", "mp2", "-b:a", "192k"],
}
AUDIO_ARGS = {
    "mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
    "wav": ["-c:a", "pcm_s16le"],
    "flac": ["-c:a", "flac"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "5"],
    "opus": ["-c:a", "libopus", "-b:a", "128k"],
    "m4a": ["-c:a", "aac", "-b:a", "192k"],
    "aac": ["-c:a", "aac", "-b:a", "192k"],
    "wma": ["-c:a", "wmav2", "-b:a", "192k"],
    "aiff": ["-c:a", "pcm_s16be"],
}
GIF = ["-vf", "fps=12,scale='min(640,iw)':-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse",
       "-loop", "0"]


@lru_cache(maxsize=1)
def _encoders() -> set[str]:
    try:
        out = subprocess.run([find("ffmpeg"), "-hide_banner", "-encoders"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout
    except (OSError, TypeError):
        return set()
    return {ln.split()[1] for ln in out.splitlines() if len(ln.split()) > 1 and ln.startswith(" ")}


def _drop_missing(args: list[str]) -> list[str]:
    """Remove '-c:x <enc>' pairs (and their tuning flags) whose encoder isn't built in."""
    enc = _encoders()
    if not enc:
        return args
    out, i = [], 0
    while i < len(args):
        if args[i] in ("-c:v", "-c:a") and args[i + 1] not in enc:
            i += 2
            continue
        out.append(args[i])
        i += 1
    return out


class FFmpeg(Backend):
    name = "ffmpeg"
    needs = ("ffmpeg",)
    apt = "ffmpeg"
    about = "audio and video"

    def edges(self):
        e = self._e(VIDEO, VIDEO, 2) + self._e(VIDEO, AUDIO, 1.5) + self._e(AUDIO, AUDIO, 1)
        e += self._e(VIDEO, ["gif"], 2) + self._e(["gif"], ["mp4", "webm", "mkv", "mov"], 2)
        return e

    def convert(self, src, dst, opts: Options):
        d = dst.suffix[1:].lower()
        if d == "gif":
            args = GIF
        elif d in AUDIO:
            args = ["-vn"] + AUDIO_ARGS[d]
        else:
            args = VIDEO_ARGS.get(d, [])
        cmd = [find("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", src,
               *_drop_missing(list(args)), dst]
        run(cmd, opts, timeout=24 * 3600)
        return expect(dst)
