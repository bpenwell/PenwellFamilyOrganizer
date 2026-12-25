"""Playing videos a browser can't open by itself: camcorder and DVD files (.vob .mod .dv .mts), .avi, .wmv, .mpg, and the
odd .mov or .mp4 with an old kind of picture inside.

`stream` has ffmpeg turn the video into one the browser plays, while it plays: nothing is written, on the drive or on this
computer, and the family's file is only read. ffmpeg waits whenever the browser has enough, so it works no harder than
watching takes, and it stops when the viewer is closed. A stream like that can't be wound to another place, so the page asks
for a new one that starts there (`?t=` seconds; `madeVideo` in web/app.js), with a slider as long as `length_ms`."""
from __future__ import annotations

import sqlite3
import subprocess
import sys

from . import metadata, transcribe
from .catalog import Library

CHUNK = 64 * 1024


def plays_as_is(ext: str) -> bool:
    """Browsers open this kind of file themselves. (Not every one: when it fails, the page asks for `stream` after all.)"""
    return ext.lower() in metadata.BROWSER_VIDEO_EXTS


def command(ffmpeg: str, path: str, start: float = 0.0) -> list[str]:
    return [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{max(0.0, start):.3f}", "-i", path,
            "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
            # tapes and DVDs hold every picture as two halves: joined here, or moving things get combs for edges
            "-vf", "yadif=deint=interlaced,scale='min(1280,iw)':-2",
            "-c:v", "libx264", "-preset", "superfast", "-crf", "22", "-pix_fmt", "yuv420p", "-g", "60",
            "-c:a", "aac", "-b:a", "128k", "-ac", "2",
            "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-frag_duration", "500000", "-f", "mp4", "pipe:1"]


def stream(path: str, start: float = 0.0):
    """The video from `start` seconds on, piece by piece, or None when it can't be read. Close it to stop ffmpeg."""
    from .scanner import find_ffmpeg

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return None
    flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    try:
        p = subprocess.Popen(command(ffmpeg, path, start), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, creationflags=flags)
    except OSError:
        return None
    first = p.stdout.read1(CHUNK)  # comes only once ffmpeg could read the video
    if not first:
        _end(p)
        return None

    def pieces():
        try:
            data = first
            while data:
                yield data
                data = p.stdout.read1(CHUNK)
        finally:
            _end(p)

    return pieces()


def _end(p: subprocess.Popen) -> None:
    p.kill()  # (nothing happens to one that is done)
    p.stdout.close()
    p.wait()


def length_ms(lib: Library, pid: int) -> int | None:
    """How long a video is, read once and then remembered with the lengths the Videos tab shows."""
    from . import videos
    from .scanner import find_ffmpeg

    c = lib.conn()
    videos.ensure_schema(c)
    r = c.execute("SELECT p.path, COALESCE(vi.duration_ms, tp.duration_ms) ms FROM photos p LEFT JOIN video_info vi ON vi.photo_id=p.id"
                  " LEFT JOIN transcript_progress tp ON tp.photo_id=p.id WHERE p.id=? AND p.kind='video'", (pid,)).fetchone()
    if not r or r["ms"]:
        return r["ms"] if r else None
    ffmpeg = find_ffmpeg()
    ms = transcribe.video_ms(ffmpeg, lib.abs_path(r["path"])) if ffmpeg else None
    if ms:
        try:
            c.execute("INSERT OR REPLACE INTO video_info(photo_id, duration_ms, read_at) VALUES (?,?,datetime('now'))", (pid, ms))
            c.commit()
        except sqlite3.OperationalError:  # something else is saving: it's asked again next time
            c.rollback()
    return ms
