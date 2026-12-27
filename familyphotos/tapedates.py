"""Dates printed in a home video (docs/printed-dates.md): a camcorder shows "JUN.22 1998" in a corner, often for only a few seconds
of each scene, and one tape can hold several days.

ffmpeg hands over a small picture for every other second (`stills`: nothing is written anywhere), the readers of printed.py look at
each one, and `days` makes one answer of it: which days are on the tape, and where each one starts."""
from __future__ import annotations

import io
import subprocess
import sys

from PIL import Image

from . import jobs, transcribe
from .printed import MIN_SCORE, SURE_SCORE, Found

EVERY = 2.0      # seconds between two stills
WIDE = 640       # the finder is twice as fast at this size, and a tape has no more to show
SD = 1000        # up to this wide nearly every picture is looked at; above it only the whole ones (a tape is never that wide)
NEAR = 3 * EVERY  # a misread date stands between good reads of the right one


def _start(cmd: list[str]) -> subprocess.Popen:
    flags = 0x08000000 | 0x00004000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
    jobs._programs.add(p)  # its memory counts as the app's
    return p


def _end(p: subprocess.Popen) -> None:
    p.kill()  # (nothing happens to one that is done)
    p.stdout.close()
    p.wait()
    jobs._programs.discard(p)


def _picture(f) -> Image.Image | None:
    """The next picture ffmpeg wrote: "P6", its width and height, then the dots."""
    if f.readline().strip() != b"P6":
        return None
    w, h = (int(x) for x in f.readline().split())
    f.readline()  # 255
    dots = f.read(w * h * 3)
    return Image.frombytes("RGB", (w, h), dots) if len(dots) == w * h * 3 else None


def _pictures(before: list[str], after: list[str], path: str, vf: str = "") -> list[str]:
    from .scanner import find_ffmpeg

    return [find_ffmpeg() or "ffmpeg", "-v", "error", "-nostdin", "-threads", "2", *before, "-i", path, "-map", "0:v:0", "-an", "-sn", "-dn", *after,
            "-vf", f"{vf}scale='min({WIDE},iw)':-2", "-f", "image2pipe", "-c:v", "ppm", "pipe:1"]


def stills(path: str, wide: int = 0):
    """(seconds, picture) for every other second. The picture is None when it is the same one again: videos keep some for a while.
    Nobody asking for the next one makes ffmpeg wait. Close it to stop."""
    p = _start(_pictures(["-skip_frame", "nokey" if wide > SD else "bidir"], [], path, f"fps=1/{EVERY:g},"))
    try:
        n, last = 0, None
        while (img := _picture(p.stdout)) is not None:
            now = img.tobytes()
            yield n * EVERY, None if now == last else img
            n, last = n + 1, now
    finally:
        _end(p)


def still_at(path: str, at: float) -> Image.Image | None:
    """One picture, to show the date in it. The same kind of picture `stills` found it in."""
    p = _start(_pictures(["-ss", f"{max(0.0, at):.2f}"], ["-frames:v", "1"], path))
    try:
        return _picture(io.BytesIO(p.communicate(timeout=60)[0]))
    except (subprocess.TimeoutExpired, ValueError):
        return None
    finally:
        _end(p)


def days(reads: list[tuple[float, Found]]) -> Found | None:
    """One answer for the whole video. `dates`: the first day on it (never the January 1 of a camera whose clock wasn't set, when there is
    another). `more`: the other days, in the order they come. `at`: where the date can be seen best. `spans`: where each day starts."""
    hits: dict[str, list[tuple[float, Found]]] = {}
    for t, f in reads:
        hits.setdefault(f.dates[0], []).append((t, f))

    def misread(day: str) -> bool:
        """Read far less often than another date that is on the screen at the same moments."""
        return any(len(other) >= 3 * len(hits[day]) and all(any(abs(t - u) <= NEAR for u, _ in other) for t, _ in hits[day])
                   for d, other in hits.items() if d != day)

    kept = {d: h for d, h in hits.items() if (len(h) > 1 or h[0][1].score >= SURE_SCORE) and not misread(d)}
    if not kept:
        return None
    order = sorted(kept, key=lambda d: kept[d][0][0])
    main = next((d for d in order if not d.endswith("-01-01")), order[0])
    # the best place to show it: read well, with the date still there in the stills around it
    seen = {t for t, _ in kept[main]}
    at, best = max(kept[main], key=lambda x: x[1].score + 0.2 * ((x[0] - EVERY in seen) + (x[0] + EVERY in seen)))
    # as sure as of the day it is least sure of; one seen in one still only, or another day that can be read two ways, is never sure
    score = min(SURE_SCORE - 0.01 if len(h) == 1 or d != main and len(h[0][1].dates) > 1 else max(f.score for _, f in h) for d, h in kept.items())
    out = Found(best.dates, best.text, max(MIN_SCORE, round(score, 3)), best.box, [d for d in order if d != main])
    out.at, out.spans = at, [(d, kept[d][0][0]) for d in order]
    return out


def about(path: str) -> tuple[float | None, int]:
    """How long a video is, in seconds, and how wide."""
    from .scanner import find_ffmpeg

    return transcribe.video_look(find_ffmpeg() or "ffmpeg", path)
