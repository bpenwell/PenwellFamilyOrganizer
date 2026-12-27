"""How much color is in a picture, for Manage › Thumbnails: which ones are almost one color (black, white, a wall, a sky), so they
can be looked at together and cleared.

Four numbers are kept for a picture, measured on its small grid tile (the photo file isn't opened):

  spread   how far nearly all of it is from its middle color: 97 of 100 points are this close or closer (0 to 255)
  far      the same for 999 of 1000 points: when that is close too, nothing can be printed on it, not even a small date
  light    how light that middle color is (0 black, 255 white)
  color    how colorful its most colorful points are (0 is black and white)

A tiny bright spot doesn't count, so the moon on a black sky is "almost all black". What `toolpics.found` lists is measured once,
when the page is open, and every other photo when somebody opens its "Plain photos". A picture that changed since (`mtime`) is measured again.
"""
from __future__ import annotations

import io
import json
import threading
from array import array

from PIL import Image

from . import diag, jobs, thumbcache
from .catalog import Library

PLAIN = 40       # spread up to this: almost one color (a strip of sky is about 30)
FLAT = 45        # far up to this: nothing printed on it (a faint gray date on that sky is about 70)
BLACK = 60       # light up to this: almost all black
WHITE = 205      # ... from this on: almost all white
GRAY = 14        # color up to this: black and white (a saved JPG is never quite gray)
MOST = 97        # percent of the picture
SHOWS = ("one", "black", "white", "gray")


def measure(jpeg: bytes) -> tuple[int, int, int, int] | None:
    """(spread, far, light, color) of a picture, or None when it can't be read."""
    import numpy as np

    try:
        with Image.open(io.BytesIO(jpeg)) as im:
            a = np.asarray(im.convert("RGB"), np.int16).reshape(-1, 3)
    except Exception:  # noqa: BLE001 - a damaged tile
        return None
    middle = np.median(a, axis=0).astype(np.int16)
    spread, far = np.percentile(np.abs(a - middle).max(axis=1), (MOST, 99.9))
    color = np.percentile(a.max(axis=1) - a.min(axis=1), 99)
    return round(float(spread)), round(float(far)), round(float(middle @ (.299, .587, .114))), round(float(color))


def shows(tone) -> tuple[str, ...]:
    """Which of `SHOWS` a picture belongs to. Black and white photos are the ones with something on them."""
    if not tone or tone[0] is None:
        return ()
    spread, _, light, color = tone
    if spread <= PLAIN:
        return ("one", "black") if light <= BLACK else ("one", "white") if light >= WHITE else ("one",)
    return ("gray",) if color <= GRAY else ()


def flat(tone) -> bool:
    """Is there nothing on it at all, so no date either?"""
    return bool(tone and tone[1] is not None and tone[1] <= FLAT)


def ensure_schema(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS thumb_tones (photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,"
              " mtime REAL, spread INTEGER, far INTEGER, light INTEGER, color INTEGER)")
    c.commit()


def known(lib: Library, ids) -> dict[int, tuple]:
    """What was measured of these: id -> (spread, far, light, color), all None for one that can't be read."""
    c = lib.conn()
    ensure_schema(c)
    return {r[0]: (r[1], r[2], r[3], r[4]) for r in c.execute(
        "SELECT t.photo_id, t.spread, t.far, t.light, t.color FROM thumb_tones t JOIN photos p ON p.id=t.photo_id AND t.mtime IS p.mtime"
        " WHERE t.photo_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(ids)),))}


def plain(lib: Library) -> set[int]:
    """Every photo in the library that is known to be almost one color."""
    c = lib.conn()
    ensure_schema(c)
    return {r[0] for r in c.execute("SELECT t.photo_id FROM thumb_tones t JOIN photos p ON p.id=t.photo_id AND t.mtime IS p.mtime"
                                    f" WHERE t.spread <= {PLAIN} AND p.kind='photo' AND p.status NOT IN ('missing','archived')")}


def missing(lib: Library, ids=None) -> array:
    """The ones that are here and still have to be measured. No `ids`: of every photo in the library."""
    c = lib.conn()
    ensure_schema(c)
    some = "p.kind='photo'" if ids is None else "p.id IN (SELECT value FROM json_each(?))"
    return array("q", (r[0] for r in c.execute(
        "SELECT p.id FROM photos p LEFT JOIN thumb_tones t ON t.photo_id=p.id AND t.mtime IS p.mtime"
        " WHERE t.photo_id IS NULL AND p.status NOT IN ('missing','archived') AND " + some,
        () if ids is None else (json.dumps(sorted(ids)),))))


class Measurer:
    """Background: measure the pictures that weren't yet. Somebody is looking at the page, so it doesn't wait for other tasks."""

    def __init__(self, lib: Library, ids, everything: bool = False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.ids = array("q", sorted(ids))
        self.everything = everything  # every photo, not only the thumbnails
        self.stop = threading.Event()
        self.total, self.done = len(self.ids), 0
        self.state = "working"
        self.ctl = jobs.Job("tones", "Checking the colors of your photos" if everything else "Checking the colors of thumbnails", stop=self.stop)
        self.ctl.progress(0, self.total)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Measurer":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def _save(self, c, rows) -> None:
        # only of photos that are still here: one may have been hidden or deleted meanwhile
        c.executemany("INSERT OR REPLACE INTO thumb_tones (photo_id, mtime, spread, far, light, color) SELECT id, ?, ?, ?, ?, ? FROM photos WHERE id=?", rows)
        c.commit()

    def _run(self) -> None:
        state = "failed"
        try:
            c = self.lib.conn()
            ensure_schema(c)

            def tiles():
                for n in range(0, len(self.ids), 500):  # never a row of every photo at once
                    for r in c.execute("SELECT id, thumb, mtime FROM photos WHERE id IN (SELECT value FROM json_each(?))",
                                       (json.dumps(self.ids[n:n + 500].tolist()),)).fetchall():
                        yield r, thumbcache.read_tile(self.lib, r["thumb"]) if r["thumb"] else None

            def one(x):
                r, tile = x
                return (r["mtime"], *((measure(tile) if tile else None) or (None,) * 4), r["id"])

            pending = []
            for got in jobs.spread(one, tiles(), self.ctl):
                if not self.ctl.checkpoint():
                    break
                pending.append(got)
                self.done += 1
                if len(pending) >= 200:
                    self._save(c, pending)
                    pending = []
                if self.done % 50 == 0:
                    self.ctl.progress(self.done, self.total)
            self._save(c, pending)
            self.ctl.progress(self.done, self.total)
            state = "stopped" if self.stop.is_set() else "done"
        except Exception as e:  # noqa: BLE001 - the page says so and offers to go on
            diag.record("Checking the colors of thumbnails", e)
        finally:
            self.state = state
            self.ctl.finish(state)
            self.lib.close()
