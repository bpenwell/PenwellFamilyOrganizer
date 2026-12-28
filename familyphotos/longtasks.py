"""Manage › Clean up › Long tasks (web/longtasks.js): every task that can take long, how it stands, and how long it takes before
anybody starts it.

The time comes from how fast this computer did the same work before: every `jobs.Job` tells how much it did and in how many running
seconds (`learn`), kept in `task-speeds.json` in the app data folder (a few numbers, never a name). What it never did here is a guess
from `GUESS`, and the page shows that as a range. Videos count by their length, not by how many there are."""
from __future__ import annotations

import os
import sqlite3
import threading
import time

from . import ai_tags, diag, faces, filedates, jobs, knownsums, paths, pets, printed, scanner, secondcheck, speechoffer, tones, transcribe, videos
from .catalog import Library

SPEEDS = "task-speeds.json"
LEAST = 5.0       # running seconds: less says nothing about how fast it goes
SURE = 20.0       # so many seconds of it, and the time isn't called a guess any more
REMEMBER = 3600.0 # older runs count for at most this many seconds, so another drive or a new computer shows soon

# Seconds for one, on 4 cores, where this computer never did it: (task, unit)
GUESS = {
    ("tiles", "items"): 0.01, ("posters", "items"): 1.5, ("documents", "items"): 0.4, ("looks", "items"): 0.015, ("sharpness", "items"): 0.012,
    ("screenshots", "items"): 0.02, ("bestshot", "items"): 0.04, ("tones", "items"): 0.004, ("faces", "photos"): 0.2, ("pets", "photos"): 0.05,
    ("printed", "photos"): 0.25, ("printed", "video seconds"): 150 / 3600, ("aitags", "events"): 12.0, ("filedates", "photos"): 0.03,
    ("phonesums", "bytes"): 1 / 100e6, ("clone", "bytes"): 1 / 70e6, ("secondcheck", "bytes"): 1 / 100e6, ("reorganize", "files"): 0.1,
}
LOW, HIGH = 0.6, 2.0          # a guess is a range
BYTES_A_SECOND = 1.5e6        # of a video whose length isn't known, where no other video says it better

_lock = threading.Lock()


# --------------------------------------------------------------------------- how fast it goes
def _file() -> str:
    return os.path.join(paths.app_data_dir(), SPEEDS)


def learn(key: str, unit: str, done: float, seconds: float) -> None:
    """A task did so many more of these in so many running seconds."""
    if done <= 0 or seconds < LEAST:
        return
    with _lock:
        all_ = paths.read_json(_file(), {})
        all_ = all_ if isinstance(all_, dict) else {}
        n, s = _of(all_, key, unit)
        keep = min(1.0, REMEMBER / s) if s else 0.0
        all_[f"{key} {unit}"] = [n * keep + done, s * keep + seconds]
        try:
            paths.write_json(_file(), all_)
        except OSError:  # then the next one is a guess again
            pass


def _of(all_: dict, key: str, unit: str) -> tuple[float, float]:
    try:
        n, s = all_[f"{key} {unit}"]
        return (float(n), float(s)) if n > 0 and s > 0 else (0.0, 0.0)
    except (KeyError, TypeError, ValueError):
        return 0.0, 0.0


jobs.on_speed(learn)


def takes(key: str, unit: str, n: float) -> tuple[float, float] | None:
    """Seconds for `n` of them, from and to. The same twice when this computer did it before."""
    done, seconds = _of(paths.read_json(_file(), {}) or {}, key, unit)
    if seconds >= SURE:
        return (n * seconds / done,) * 2
    if key == "transcribe":
        cpus = min(speechoffer.MOST_CPUS, jobs.threads_for_program())
        return n / (cpus * speechoffer.FASTEST), n / (cpus * speechoffer.SLOWEST)
    one = GUESS.get((key, unit))
    if one is None:
        return None
    if unit not in ("bytes", "events", "files") and key != "filedates":  # the processor does these
        one *= max(0.5, min(2.0, 4 / jobs.CPUS)) * 100 / jobs.cpu_limit()
    return n * one * LOW, n * one * HIGH


def _add(*parts) -> tuple[float, float] | None:
    parts = [p for p in parts if p]
    return (sum(p[0] for p in parts), sum(p[1] for p in parts)) if parts else None


# --------------------------------------------------------------------------- what is left
_counts: dict = {}
COUNT_AGAIN = 20.0  # seconds


def _count(lib: Library, what: str, job, fn):
    """Counted again now and then, and as soon as the task begins or ends."""
    key, how = (lib.db_path, what), (id(job), getattr(job, "state", None))
    was = _counts.get(key)
    if was and was[1] == how and time.monotonic() - was[0] < COUNT_AGAIN:
        return was[2]
    n = fn()
    _counts[key] = (time.monotonic(), how, n)
    return n


def count_again() -> None:
    _counts.clear()


def video_seconds(lib: Library, todo: str, args: tuple = ()) -> tuple[int, float]:
    """How many videos `todo` finds (SQL from " FROM photos p" on), and how many seconds of them are left to go through."""
    c = lib.conn()
    videos.ensure_schema(c)
    transcribe.ensure_schema(c)
    n, ms, sized, no_length = c.execute(
        "SELECT COUNT(*), SUM(x.ms), SUM(CASE WHEN x.ms IS NOT NULL THEN x.size END), SUM(CASE WHEN x.ms IS NULL THEN x.size END)"
        " FROM (SELECT p.size, COALESCE((SELECT duration_ms FROM video_info WHERE photo_id=p.id), (SELECT duration_ms FROM transcript_progress WHERE photo_id=p.id)) ms"
        f"{todo}) x", args).fetchone()
    known = (ms or 0) / 1000
    rate = sized / known if known > 600 and sized else BYTES_A_SECOND
    return n, known + (no_length or 0) / rate


def _speech_left(lib: Library) -> tuple[int, float]:
    n, seconds = video_seconds(lib, " FROM photos p LEFT JOIN transcript_progress t ON t.photo_id=p.id WHERE p.kind='video' AND p.status='ok'"
                                    " AND COALESCE(t.state,'') NOT IN ('done','failed')")
    done = lib.conn().execute("SELECT COALESCE(SUM(t.done_ms), 0) FROM transcript_progress t JOIN photos p ON p.id=t.photo_id"
                              " WHERE t.state='partial' AND p.status='ok'").fetchone()[0]
    return n, max(0.0, seconds - done / 1000)


# --------------------------------------------------------------------------- the list
# These start by themselves when the drive opens: (task, where the server keeps it, name, what it counts)
BY_ITSELF = (
    ("tiles", "warmer", "Making Photo Thumbnails", "photos"),
    ("posters", "posters", "Making Video Thumbnails", "videos"),
    ("documents", "doc_looks", "Making Document Thumbnails", "documents"),
    ("looks", "looks", "Finding Look-Alike Photos", "photos"),
    ("sharpness", "sharp", "Finding Blurry Photos", "photos"),
    ("screenshots", "shots", "Finding Screenshots", "photos"),
    ("bestshot", "bestshot", "Picking the Best Shots", "photos"),
)
ASKED_FOR = {
    "faces": "Finding Faces",
    "pets": "Finding Pets",
    "filedates": "Identifying Incorrect Dates",
    "printed": "Finding Printed Dates",
    "transcribe": "Video Transcription",
    "tones": "Checking Photo Colors",
    "phonesums": "Matching Phone Photos",
    "aitags": "AI Tags",
}
ORDER = ("scan", *(b[0] for b in BY_ITSELF), *ASKED_FOR)
NOT_LISTED = {"ahead", "folders"}  # a part of something else, and a list somebody has open


def _live(job) -> dict | None:
    """The task's own numbers while it is under way (or paused)."""
    ctl = getattr(job, "ctl", job)
    return ctl.status() if ctl is not None and ctl.state == "working" else None


def _row(key: str, name: str, st: dict | None, n: int | None, unit: str, time_: tuple | None, **more) -> dict:
    state = ({"stopping": "working"}.get(st["state"], st["state"]) if st else "done" if n == 0 else "todo")
    out = {"key": key, "name": name, "state": state, "left": n, "unit": unit, "from": None, "to": None, "eta": st and st["eta_seconds"],
           "done": st["done"] if st else 0, "total": st["total"] if st else 0, "waiting_for": st["waiting_for"] if st else "", "note": st["note"] if st else "",
           "can_pause": bool(st and st["can_pause"]), "setup": None, "download_mb": 0, "costs": False, **more}
    if time_ and state != "done":
        out["from"], out["to"] = round(time_[0]), round(time_[1])
    return out


def _by_itself(lib: Library, state) -> list[dict]:
    out = []
    for key, attr, name, unit in BY_ITSELF:
        job = getattr(state, attr)
        if job is None or job.lib.lib_dir != lib.lib_dir or job.ctl.state == "done" and key == "documents" and not job.total:
            continue
        st = _live(job)
        total = max(getattr(job, "total", 0), job.ctl.total)
        n = 0 if job.ctl.state == "done" else max(0, round(total - max(job.done + getattr(job, "failed", 0), job.ctl.done)))
        # it waits its turn, or was stopped before it could count: how many isn't known yet
        n = None if not total and job.ctl.state != "done" else n
        out.append(_row(key, name, st, n, unit, takes(key, "items", n) if n else None))
    return out


def _faces(lib: Library, state) -> dict | None:
    if not faces.support()["ok"]:
        return None
    job = state.faces if state.faces and state.faces.lib.lib_dir == lib.lib_dir else None
    n = _count(lib, "faces", job, lambda: lib.conn().execute(f"SELECT COUNT(*){faces._TO_CHECK}").fetchone()[0])
    return _row("faces", ASKED_FOR["faces"], _live(job), n, "photos", takes("faces", "photos", n),
                setup=None if faces.agreed(lib) else {"text": "Turn on", "page": "people"})


def _pets(lib: Library, state) -> dict | None:
    sup = pets.support()
    if not sup["ok"]:
        return None
    job = state.pets if state.pets and state.pets.lib.lib_dir == lib.lib_dir else None
    n = _count(lib, "pets", job, lambda: pets.to_check(lib))
    return _row("pets", ASKED_FOR["pets"], _live(job), n, "photos", takes("pets", "photos", n), download_mb=0 if sup["models_ready"] else sup["download_mb"])


def _file_dates(lib: Library, state) -> dict:
    job = state.file_dates if state.file_dates and state.file_dates.lib.lib_dir == lib.lib_dir else None
    n = _count(lib, "filedates", job, lambda: filedates.to_check(lib))
    return _row("filedates", ASKED_FOR["filedates"], _live(job), n, "photos", takes("filedates", "photos", n))


def _printed(lib: Library, state) -> dict | None:
    sup = printed.support()
    if not sup["ok"]:
        return None
    job = state.printed if state.printed and state.printed.lib.lib_dir == lib.lib_dir else None

    def left():
        return printed.to_check(lib, "photo"), *(video_seconds(lib, printed.TODO, ("video",)) if printed.can_read_videos() else (0, 0.0))

    n, tapes, seconds = _count(lib, "printed", job, left)
    time_ = _add(takes("printed", "photos", n) if n else None, takes("printed", "video seconds", seconds) if tapes else None)
    return _row("printed", ASKED_FOR["printed"], _live(job), n + tapes, "photos", time_, videos=tapes, video_seconds=round(seconds),
                download_mb=0 if sup["models_ready"] else sup["download_mb"])


def _speech(lib: Library, state, unlocked: bool) -> dict | None:
    if not transcribe.supported():
        return None
    job = state.transcribe if state.transcribe and state.transcribe.lib.lib_dir == lib.lib_dir else None
    n, seconds = _count(lib, "transcribe", job, lambda: _speech_left(lib))
    if not n and not job and not transcribe.summary(lib)["videos"]:
        return None
    setup = None if transcribe.SETUP.status()["installed"] else {"text": "Set up", "page": "transcribe"}
    return _row("transcribe", ASKED_FOR["transcribe"], _live(job), n, "videos", takes("transcribe", "seconds", seconds), video_seconds=round(seconds),
                setup=setup if unlocked else {"text": "Needs a key", "page": "licence"})


def _phone_sums(lib: Library, state) -> dict | None:
    """Only where a phone sends with Immich."""
    job = state.phone_sums if state.phone_sums and state.phone_sums.lib.lib_dir == lib.lib_dir else None
    if not job and not lib.meta_get(knownsums.WANTED, ""):
        return None
    n, size = _count(lib, "phonesums", job, lambda: knownsums.left(lib))
    return _row("phonesums", ASKED_FOR["phonesums"], _live(job), n, "photos", takes("phonesums", "bytes", size))


def _colors(lib: Library, state) -> dict:
    job = state.tones if state.tones and state.tones.lib.lib_dir == lib.lib_dir else None
    st = _live(job)
    n = _count(lib, "tones", job, lambda: len(tones.missing(lib)))
    if st and st["total"]:  # it may only be about the thumbnails
        n = max(0, round(st["total"] - st["done"]))
    return _row("tones", st["label"] if st else ASKED_FOR["tones"], st, n, "photos", takes("tones", "items", n))


def _ai(lib: Library, unlocked: bool) -> dict | None:
    way = ai_tags.provider()
    if way == "files":  # another agent does it, on its own schedule
        return None
    run = ai_tags.RUNNER
    job = run if run and run.lib.lib_dir == lib.lib_dir else None
    n = _count(lib, "aitags", job, lambda: len(ai_tags.pending_events(lib)))
    setup = None
    try:
        ai_tags.check_ready(way)
        if not ai_tags.consented(way):
            raise ai_tags.CantRun("")
        if not ai_tags.checked(lib, way):
            raise ai_tags.CantRun("")
    except ai_tags.CantRun:
        setup = {"text": "Set up", "page": "tagging"}
    return _row("aitags", ASKED_FOR["aitags"], _live(job), n, "events", takes("aitags", "events", n),
                setup=setup if unlocked else {"text": "Needs a key", "page": "licence"}, costs="plan" if way == "cloud" else True)


def _scan(lib: Library, state) -> dict:
    scan = state.scan_now()
    st = scan.ctl.status() if scan else None
    if st:  # it knows how many once it has found them
        n = max(0, round(st["total"] - st["done"])) if st["total"] else None
        return _row("scan" if scan is state.scan else "phone_scan", st["label"], st, n, "files", None)
    return _row("scan", "Finding New Photos", None, None if scanner.unfinished(lib) else 0, "files", None)


def _own_pages(lib: Library, going: set) -> list[dict]:
    """What asks something first (which drive, or yes to the moves), so Start can't begin it: its button on the list opens its page."""
    from . import reorganize

    c, out = lib.conn(), []

    def add(key, page, name, n, unit, time_, part=False):
        out.append({"key": key, "page": page, "name": name, "left": n, "unit": unit, "from": round(time_[0]), "to": round(time_[1]), "part": part})

    if "reorganize" not in going:
        n = _count(lib, "reorganize", None, lambda: reorganize.waiting(lib)) or 0
        if n:
            add("reorganize", "organize", "Sorting Photos", n, "photos", takes("reorganize", "files", n))
    size = _count(lib, "bytes", None, lambda: c.execute("SELECT COALESCE(SUM(size),0) FROM photos WHERE status NOT IN ('missing','archived')").fetchone()[0])
    if size and "clone" not in going:
        add("clone", "clone", "Copying Drive", size, "bytes", takes("clone", "bytes", 2 * size))  # written, then read back
    if size and "secondcheck" not in going:  # both drives are read at the same time
        left = _count(lib, "secondcheck", None, lambda: secondcheck.bytes_left(lib))
        add("secondcheck", "secondcheck", "Checking Second Copy", left or size, "bytes", takes("secondcheck", "bytes", left or size), part=bool(left))
    return out


def overview(lib: Library, state, unlocked: bool) -> dict:
    """Everything for the page. One task that can't be counted doesn't take the others with it."""
    rows: list[dict] = []
    for fn in (lambda: [_scan(lib, state)], lambda: _by_itself(lib, state), lambda: [_faces(lib, state)], lambda: [_pets(lib, state)],
               lambda: [_file_dates(lib, state)], lambda: [_printed(lib, state)],
               lambda: [_speech(lib, state, unlocked)], lambda: [_colors(lib, state)], lambda: [_phone_sums(lib, state)], lambda: [_ai(lib, unlocked)]):
        try:
            rows += [r for r in fn() if r]
        except Exception as e:  # noqa: BLE001
            diag.record("Counting what a task has left", e)
    listed = {r["key"] for r in rows} | NOT_LISTED
    others = [st for st in jobs.all_status() if st["key"] not in listed and st["state"] in ("working", "waiting", "paused", "stopping")
              and (st["total"] or st["note"] or st["state"] == "paused")]
    rows += [_row(st["key"], st["label"], st, None, st["unit"], None, elsewhere=True) for st in others]
    try:
        pages = _own_pages(lib, {st["key"] for st in others})
    except (OSError, sqlite3.Error) as e:
        diag.record("Counting what a task has left", e)
        pages = []
    return {"tasks": rows, "pages": pages}
