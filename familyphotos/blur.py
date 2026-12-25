"""Blurry photos: a sharpness score for every photo, worked out from its 512px preview.

The score is how much fine detail the sharpest part of the picture has: the preview is cut into a 4x4 grid
and the busiest square's edge strength (variance of a Laplacian filter) is kept. Using the sharpest square
rather than the whole picture means a sharp face against a plain sky or a soft background still counts as
sharp; a photo where even the best square is soft is out of focus or shaken.

Since 2.3 (score version 2) two more things are weighed, because the family found sunsets, the moon, fog and
night skies on the Blurry list that were perfectly sharp:
  * a picture with almost nothing in it to focus on (a plain sky, a rainbow, the moon in a blue sky) can't be
    called blurry: "can't tell", like a black frame;
  * a low-contrast but crisp edge (a dim horizon, a silhouette at dusk) has little Laplacian energy only
    because it is faint. The finest detail is compared with the coarser detail around it, which doesn't
    depend on brightness or contrast, and a crisp picture gets its score raised for it.
Tuned on 54 of the family's previews labelled by eye: false alarms went from 24 to 5, and 17 of 19 blurry
ones are still caught.

It only reads previews inside the library folder, never the photo files, and it never changes a photo.
A family member can say "this one is fine" (photos.blur_ok = 1); that is never overwritten.
"""
from __future__ import annotations

import io
import os
import threading

from PIL import Image, ImageFilter, ImageStat

from . import jobs, thumbcache
from .catalog import Library

# Tuned on real family photos' previews: most that people called blurry scored 10-250 (a few only partly
# blurry ones scored higher), while sharp ones from the same days scored 340-5800.
BLURRY_BELOW = 250.0
GRID = 4
SCORE_VERSION = 2   # photos.sharp_v: scores made before this are worked out again in the background
FINE_GRID = 8       # squares checked for something to focus on, and for crisp edges
MIN_STRUCTURED = 12 # fewer squares than this with any detail: nothing to focus on, can't tell
CRISP_BASE = 0.7    # fine/coarse detail ratio of a typical in-focus picture
_LAPLACE = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)


def sharpness(jpeg: bytes) -> float | None:
    """Sharpness of a preview image (bigger is sharper). None if it can't be read, is too small to tell, or
    has nothing in it to focus on."""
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
    crisp = _crispness(g)
    if crisp is None:
        return None  # a plain sky, a rainbow, the moon: nothing to focus on, so it can't be called blurry
    return round(best * min(4.0, max(1.0, crisp / CRISP_BASE)) ** 1.5, 1)


def _crispness(g: Image.Image) -> float | None:
    """How crisp the picture's edges are whatever their contrast: the finest detail (the picture minus a
    slight blur) against the coarser detail around it, in the 3 crispest of 8x8 squares that have any detail
    at all. None when too few squares have anything in them."""
    import numpy as np

    a = np.asarray(g, dtype=np.float32)
    b1 = np.asarray(g.filter(ImageFilter.GaussianBlur(1)), dtype=np.float32)
    b3 = np.asarray(g.filter(ImageFilter.GaussianBlur(3)), dtype=np.float32)
    b9 = np.asarray(g.filter(ImageFilter.GaussianBlur(9)), dtype=np.float32)
    h, w = a.shape
    ys, xs = ([n * i // FINE_GRID for i in range(FINE_GRID + 1)] for n in (h, w))
    size = np.outer(np.diff(ys), np.diff(xs))
    # the mean of each square, all of them in one go: this runs for every photo of a first scan
    fine, coarse, broad = (np.add.reduceat(np.add.reduceat((x - y) ** 2, ys[:-1], axis=0, dtype=np.float64), xs[:-1], axis=1) / size
                           for x, y in ((a, b1), (b1, b3), (b3, b9)))
    shapes = int((broad > 4).sum())
    ratios = (fine[coarse > 4] / coarse[coarse > 4]).tolist()
    if len(ratios) < MIN_STRUCTURED:
        # no fine detail anywhere: a plain sky (nothing to focus on, can't tell), or shapes so smeared that
        # only their broad outline is left (very blurry: no crispness bonus)
        return 0.0 if shapes >= 2 * MIN_STRUCTURED else None
    ratios.sort(reverse=True)
    return sum(ratios[:3]) / 3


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
    (score 1000 or more), on a log scale between. The Blurry list starts at about 26% (score 250)."""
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
    if "sharp_v" not in cols:  # which version of the score `sharpness` holds (SCORE_VERSION)
        c.execute("ALTER TABLE photos ADD COLUMN sharp_v INTEGER")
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
        self.ctl = jobs.Job("sharpness", "Looking for blurry photos", stop=self.stop, busy=busy)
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
            # new photos first, then ones scored the old way (2.3 re-scores the whole library once)
            rows = c.execute(
                "SELECT id, thumb FROM photos WHERE kind='photo' AND thumb IS NOT NULL"
                " AND (sharpness IS NULL OR sharp_v IS NULL OR sharp_v < ?) AND status NOT IN ('missing')"
                " ORDER BY sharpness IS NOT NULL, id", (SCORE_VERSION,)
            ).fetchall()
            self.total = len(rows)
            self.state = "working" if rows else "done"
            pending = []

            def one(x):
                pid, data = x
                s = sharpness(data) if data else None
                return -1 if s is None else s, SCORE_VERSION, pid

            for got in jobs.spread(one, ((r["id"], thumbcache.read_preview(self.lib, r["thumb"])) for r in rows), self.ctl):
                if not self.ctl.checkpoint():
                    break
                pending.append(got)
                self.done += 1
                if len(pending) >= 200:
                    c.executemany("UPDATE photos SET sharpness=?, sharp_v=? WHERE id=?", pending)
                    c.commit()
                    pending = []
                if self.done % 50 == 0:
                    self.ctl.progress(self.done, self.total)
            c.executemany("UPDATE photos SET sharpness=?, sharp_v=? WHERE id=?", pending)
            c.commit()
            self.state = "stopped" if self.stop.is_set() else "done"
        except Exception:
            self.state = "failed"
        finally:
            self.ctl.finish(self.state if self.state in ("done", "stopped", "failed") else "done")
            self.lib.close()
