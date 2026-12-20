"""Blurry photos: a sharpness score for every photo, worked out from its 512px preview.

The score is how much fine detail the sharpest part of the picture has: the preview is cut into a 4x4 grid
and the busiest square's edge strength (variance of a Laplacian filter) is kept. Using the sharpest square
rather than the whole picture means a sharp face against a plain sky or a soft background still counts as
sharp; a photo where even the best square is soft is out of focus or shaken.

It only reads previews inside the library folder, never the photo files, and it never changes a photo.
A family member can say "this one is fine" (photos.blur_ok = 1); that is never overwritten.
"""
from __future__ import annotations

import io
import os
import threading

from PIL import Image, ImageFilter, ImageStat

from . import jobs
from .catalog import Library

# Tuned on real family photos' previews: most that people called blurry scored 10-300 (a few only partly
# blurry ones scored higher), while sharp ones from the same days scored 340-5800.
BLURRY_BELOW = 320.0
GRID = 4
_LAPLACE = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)


def sharpness(jpeg: bytes) -> float | None:
    """Sharpness of a preview image (bigger is sharper). None if it can't be read or is too small to tell."""
    try:
        with Image.open(io.BytesIO(jpeg)) as im:
            g = im.convert("L")
    except Exception:
        return None
    w, h = g.size
    if w < 64 or h < 64:
        return None
    if max(w, h) > 600:  # score at the same size as the app's previews, so the cut-off means the same thing
        g.thumbnail((512, 512), Image.Resampling.LANCZOS)
        w, h = g.size
    if ImageStat.Stat(g).stddev[0] < 4:
        return None  # almost one colour (black frame, plain wall): not a focus problem, can't tell
    lap = g.filter(_LAPLACE)
    best = 0.0
    for i in range(GRID):
        for j in range(GRID):
            box = (w * i // GRID + 1, h * j // GRID + 1, w * (i + 1) // GRID - 1, h * (j + 1) // GRID - 1)
            best = max(best, ImageStat.Stat(lap.crop(box)).var[0])
    return round(best, 1)


def sharpness_of_file(path: str) -> float | None:
    try:
        with open(path, "rb") as f:
            return sharpness(f.read())
    except OSError:
        return None


def is_blurry(score) -> bool:
    return score is not None and score >= 0 and score < BLURRY_BELOW


def blur_pct(score) -> int | None:
    """How blurry, 0-100, for people to read: 100 is a smear (score 5 or less), 0 is clearly sharp
    (score 1000 or more), on a log scale between. The Blurry list starts at about 21% (score 320)."""
    import math

    if score is None or score < 0:
        return None
    s = min(max(float(score), 5.0), 1000.0)
    return round(100 * (math.log(1000) - math.log(s)) / (math.log(1000) - math.log(5)))


def ensure_schema(c) -> None:
    cols = {r[1] for r in c.execute("PRAGMA table_info(photos)")}
    if "sharpness" not in cols:  # -1 = couldn't tell (no preview); NULL = not worked out yet
        c.execute("ALTER TABLE photos ADD COLUMN sharpness REAL")
    if "blur_ok" not in cols:  # 1 = a family member said it's fine
        c.execute("ALTER TABLE photos ADD COLUMN blur_ok INTEGER NOT NULL DEFAULT 0")
    c.execute("CREATE INDEX IF NOT EXISTS ix_photos_sharp ON photos(sharpness)")
    c.commit()


def blurry_sql(alias: str = "p") -> str:
    return (f"({alias}.kind='photo' AND {alias}.sharpness >= 0 AND {alias}.sharpness < {BLURRY_BELOW}"
            f" AND {alias}.blur_ok = 0 AND {alias}.id NOT IN (SELECT photo_id FROM enhanced))")


def set_ok(lib: Library, ids: list[int], ok: bool = True) -> dict:
    c = lib.conn()
    ensure_schema(c)
    c.executemany("UPDATE photos SET blur_ok=? WHERE id=?", [(1 if ok else 0, int(i)) for i in ids])
    c.commit()
    return {"updated": len(ids), "blurry": count(lib)}


def count(lib: Library) -> int:
    c = lib.conn()
    ensure_schema(c)
    return c.execute(f"SELECT COUNT(*) FROM photos p WHERE p.status NOT IN ('missing','archived') AND {blurry_sql()}").fetchone()[0]


class Scorer:
    """Background: score photos scanned before this existed (reads their previews, not the photos)."""

    def __init__(self, lib: Library, busy=lambda: False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.busy = busy
        self.stop = threading.Event()
        self.total = self.done = 0
        self.state = "starting"
        self.ctl = jobs.Job("sharpness", "Blur check", stop=self.stop, busy=busy)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Scorer":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def status(self) -> dict:
        return {"state": self.state, "total": self.total, "done": self.done}

    def _run(self) -> None:
        try:
            c = self.lib.conn()
            ensure_schema(c)
            rows = c.execute(
                "SELECT id, thumb FROM photos WHERE kind='photo' AND thumb IS NOT NULL AND sharpness IS NULL"
            ).fetchall()
            self.total = len(rows)
            self.state = "working" if rows else "done"
            pending = []
            for r in rows:
                if not self.ctl.checkpoint():
                    break
                s = sharpness_of_file(os.path.join(self.lib.lib_dir, *r["thumb"].split("/")))
                pending.append((-1 if s is None else s, r["id"]))
                self.done += 1
                if len(pending) >= 200:
                    c.executemany("UPDATE photos SET sharpness=? WHERE id=?", pending)
                    c.commit()
                    pending = []
                if self.done % 50 == 0:
                    self.ctl.progress(self.done, self.total)
            c.executemany("UPDATE photos SET sharpness=? WHERE id=?", pending)
            c.commit()
            self.state = "stopped" if self.stop.is_set() else "done"
        except Exception:
            self.state = "failed"
        finally:
            self.ctl.finish(self.state if self.state in ("done", "stopped", "failed") else "done")
            self.lib.close()
