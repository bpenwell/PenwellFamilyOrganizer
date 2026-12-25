"""Offering speech to text when a drive is full of home videos (transcribe.py does the work, web/speech.js shows the offer).

Only long videos count (tapes, not phone clips), and only once their lengths are known. The Videos tab reads lengths as pages of
it are opened, so here the biggest files without one are measured in the background, a small read each, and remembered with the
others in `video_info`. Nothing is offered once somebody has started speech to text, or where it can't run."""
from __future__ import annotations

import os
import sqlite3
import threading
import time

from . import diag, jobs, metadata, playable, transcribe, videos
from .catalog import Library

LONG_MS = 10 * 60_000          # a tape or a long recording; phone clips are shorter
ENOUGH_MS = 60 * 60_000        # an hour of long videos in all, or nothing is said
BIG_BYTES = 30_000_000         # ten minutes of even a small video takes about this much
MOST_FILES = 300               # the biggest ones say enough
# Hours of video written down per hour, for each processor (logical ones, as jobs.CPUS counts). Measured with the small.en model:
# 0.8 on real cores of a 2.8 GHz Xeon. Two logical ones often share a core, and home computers are slower, so this is a range.
FASTEST, SLOWEST, MOST_CPUS = 0.8, 0.3, 10

_lock = threading.Lock()
_measuring: set[str] = set()              # catalogs being measured now
_tried: set[tuple[str, int]] = set()      # videos whose length nothing could say: not asked again until the app is restarted

_LENGTH = "COALESCE(tp.duration_ms, vi.duration_ms)"
_FROM = (" FROM photos p LEFT JOIN transcript_progress tp ON tp.photo_id=p.id LEFT JOIN video_info vi ON vi.photo_id=p.id"
         " WHERE p.kind='video' AND p.status='ok' AND COALESCE(tp.state,'') NOT IN ('done','failed')")


def wanted(lib: Library) -> bool:
    """Could it be news to them? Not once it was started here (or by the older script), and only where it runs."""
    if not transcribe.supported() or lib.meta_get("transcribe_state", ""):
        return False
    return not transcribe.summary(lib)["script_done"]


def known(lib: Library) -> dict | None:
    """The long videos nobody has written down yet, from the lengths known so far. None: too few to mention."""
    if not wanted(lib):
        return None
    c = lib.conn()
    videos.ensure_schema(c)
    n, ms = c.execute(f"SELECT COUNT(*), COALESCE(SUM({_LENGTH}), 0){_FROM} AND {_LENGTH} >= ?", (LONG_MS,)).fetchone()
    if ms < ENOUGH_MS:
        return None
    hours = ms / 3_600_000
    cpus = min(MOST_CPUS, jobs.threads_for_program())
    return {"videos": n, "hours": round(hours, 1), "takes_from": round(hours / (cpus * FASTEST), 1), "takes_to": round(hours / (cpus * SLOWEST), 1)}


def _to_measure(lib: Library) -> list[int]:
    c = lib.conn()
    videos.ensure_schema(c)
    rows = c.execute(f"SELECT p.id{_FROM} AND {_LENGTH} IS NULL AND p.size >= ? ORDER BY p.size DESC LIMIT ?", (BIG_BYTES, MOST_FILES))
    return [r[0] for r in rows if (lib.db_path, r[0]) not in _tried]


def measure(lib: Library, alive=lambda: True, busy=lambda: False) -> bool:
    """Measure the big videos without a length in the background. True while that is going on."""
    with _lock:
        if lib.db_path in _measuring:
            return True
        ids = _to_measure(lib) if wanted(lib) else []
        if not ids:
            return False
        _measuring.add(lib.db_path)
    threading.Thread(target=_measure, args=(lib.drive_root, lib.lib_dir, lib.db_path, ids, alive, busy), name="video-lengths", daemon=True).start()
    return True


def _measure(root: str, lib_dir: str, db_path: str, ids: list[int], alive, busy) -> None:
    lib = Library(root, lib_dir)
    try:
        for pid in ids:
            while busy() and alive():
                time.sleep(0.5)
            if not alive():
                return
            jobs.breathe()  # a photo being opened comes first
            _tried.add((db_path, pid))
            _length(lib, pid)
    except Exception as e:  # noqa: BLE001 - without it there's no offer, and nothing else is missing
        diag.record("Measuring the videos", e)
    finally:
        lib.close()
        with _lock:
            _measuring.discard(db_path)


def _length(lib: Library, pid: int) -> None:
    c = lib.conn()
    r = c.execute("SELECT path FROM photos WHERE id=? AND status='ok'", (pid,)).fetchone()
    path = lib.abs_path(r["path"]) if r else ""
    if not os.path.isfile(path):
        return
    ms = metadata.mp4_duration_ms(path)
    if not ms:
        playable.length_ms(lib, pid)  # asks ffmpeg, and remembers
        return
    try:
        c.execute("INSERT OR REPLACE INTO video_info(photo_id, duration_ms, read_at) SELECT id, ?, datetime('now') FROM photos WHERE id=?", (ms, pid))
        c.commit()
    except sqlite3.OperationalError:  # something else is saving: it's asked again next time the app opens
        c.rollback()
