"""Which photo of a look-alike set to keep: the best shot, not just the biggest file.

The family asked (2.3) for the suggested keeper to be the one that looks best: for people, faces that are
sharp, eyes open and looking at the camera; otherwise the sharpest picture. Resolution still decides between
photos that are otherwise as good, and a smaller resized copy never wins over the full-size photo.

Two things are worked out in the background (a `jobs.Job`, "Best-shot check") for the photos that are in a
look-alike set, and kept in the catalog:

  * face_quality: for every face found in them, from its 160 px crop in faces.sqlite. The face finder's
    detector (YuNet) is run again on the crop for its five landmarks: the nose's place between the eyes says
    whether the face looks at the camera, and the contrast inside each eye (a dark iris against the white of
    the eye, or a plain eyelid) says whether the eyes are open. Sharpness is the edge energy of the face.
  * people_hint: photos in those sets where the face finder found nobody are checked once more on their
    preview, also turned on their side and with a lower bar, so a child asleep on a pillow or a batter in a
    helmet still counts as "people in it" (the No people filter showed such photos before).

Nothing here changes a photo. If the face models aren't there, only sharpness is used.
"""
from __future__ import annotations

import io
import math
import threading
import time

from PIL import Image

from . import jobs, metadata, thumbcache  # noqa: F401  (metadata lets Pillow open HEIC photos)
from .catalog import Library, now

VERSION = 1
SAVE_EVERY = 2.0   # seconds between saves: each one makes the page's kept answers old
EYE_LOW, EYE_SPAN = 0.1, 1.0  # eye contrast range seen on the family's face crops (open eyes 0.3-1.1)
HINT_SCORE = 0.6   # detector score for "there is someone in this photo" (the face finder uses a higher one)


def ensure_schema(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS face_quality (face_id INTEGER PRIMARY KEY, photo_id INTEGER,"
              " sharp REAL, eyes REAL, facing REAL, quality REAL, v INTEGER)")
    c.execute("CREATE INDEX IF NOT EXISTS ix_fq_photo ON face_quality(photo_id)")
    c.execute("CREATE TABLE IF NOT EXISTS people_hint (photo_id INTEGER PRIMARY KEY, faces INTEGER, checked_at TEXT)")
    c.commit()


# ------------------------------------------------------------------ rating one face
def _detector(size: int = 160):
    try:
        import cv2

        from .faces import find_model

        path = find_model("detector")
        if not path:
            return None
        return cv2.FaceDetectorYN.create(path, "", (size, size), 0.3, 0.3, 20)
    except Exception:
        return None


def _grey(img: Image.Image):
    import numpy as np

    return np.asarray(img.convert("L"), dtype=np.float32)


def _lap_var(a) -> float:
    lap = a[1:-1, 1:-1] * -4 + a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:]
    return float(lap.var())


def rate_face(crop: bytes, det=None) -> dict | None:
    """sharp, eyes, facing and overall quality, each 0-1, for one face crop (the face in the middle)."""
    import numpy as np

    try:
        with Image.open(io.BytesIO(crop)) as im:
            img = im.convert("RGB")
    except Exception:
        return None
    W, H = img.size
    g = _grey(img)
    # the face is the middle 1/1.6 of the crop
    m0, m1 = int(W * 0.2), int(W * 0.8)
    face = g[m0:m1, m0:m1]
    v = _lap_var(face)
    sharp = min(1.0, max(0.0, (math.log(max(v, 1.0)) - math.log(15)) / (math.log(600) - math.log(15))))
    eyes = facing = None
    if det is not None:
        try:
            det.setInputSize((W, H))
            bgr = np.ascontiguousarray(np.asarray(img)[:, :, ::-1])
            _, found = det.detect(bgr)
        except Exception:
            found = None
        if found is not None and len(found):
            # the detection nearest the middle is this face
            row = min(found, key=lambda r: (r[0] + r[2] / 2 - W / 2) ** 2 + (r[1] + r[3] / 2 - H / 2) ** 2)
            rex, rey, lex, ley, nx, ny = (float(x) for x in row[4:10])
            d = math.hypot(lex - rex, ley - rey)
            if d > 4:
                off = abs(nx - (rex + lex) / 2) / d
                facing = min(1.0, max(0.0, 1 - off / 0.35))
                spread = float(face.std()) or 1.0
                opens = []
                for ex, ey in ((rex, rey), (lex, ley)):
                    hw, hh = max(2, int(d * 0.22)), max(2, int(d * 0.13))
                    x0, x1 = int(ex - hw), int(ex + hw)
                    y0, y1 = int(ey - hh), int(ey + hh)
                    if x0 < 0 or y0 < 0 or x1 > W or y1 > H:
                        continue
                    patch = g[y0:y1, x0:x1]
                    # an open eye: dark iris and pupil, white around them; a shut one: a plain eyelid
                    opens.append(float(patch.std()) / spread + (float(patch.mean()) - float(patch.min())) / 255)
                if opens:
                    raw = sum(opens) / len(opens)
                    eyes = min(1.0, max(0.0, (raw - EYE_LOW) / EYE_SPAN))
        else:
            facing = 0.2  # the detector can't find it again in its own crop: turned away, or hardly a face
    parts = [(sharp, 0.45)]
    if eyes is not None:
        parts.append((eyes, 0.30))
    if facing is not None:
        parts.append((facing, 0.25))
    total = sum(w for _, w in parts)
    quality = sum(x * w for x, w in parts) / total
    return {"sharp": round(sharp, 3), "eyes": None if eyes is None else round(eyes, 3),
            "facing": None if facing is None else round(facing, 3), "quality": round(quality, 3)}


def people_in_preview(jpeg: bytes, det=None) -> int | None:
    """How many faces show on the preview, upright or on their side, at a lower bar than the face finder."""
    import numpy as np

    if det is None:
        return None
    try:
        import cv2

        with Image.open(io.BytesIO(jpeg)) as im:
            rgb = np.asarray(im.convert("RGB"))
    except Exception:
        return None
    bgr = np.ascontiguousarray(rgb[:, :, ::-1])
    best = 0
    for rot in (None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE):
        img = bgr if rot is None else cv2.rotate(bgr, rot)
        try:
            det.setInputSize((img.shape[1], img.shape[0]))
            det.setScoreThreshold(HINT_SCORE)
            _, found = det.detect(img)
        except Exception:
            found = None
        if found is not None:
            best = max(best, len(found))
    return best


# ------------------------------------------------------------------ the background job
class Rater:
    """Background: rate the faces of photos in look-alike sets, and check those with no faces for people."""

    def __init__(self, lib: Library, busy=lambda: False, groups=None):
        """`groups(lib)`: the duplicate sets (dupes.find_groups); the server passes its kept answer, so they're worked out once."""
        self.groups = groups
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.stop = threading.Event()
        self.total = self.done = 0
        self.state = "starting"
        self.ctl = jobs.Job("bestshot", "Best-shot check for look-alikes", stop=self.stop, busy=busy)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Rater":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def status(self) -> dict:
        return {"state": self.state, "total": self.total, "done": self.done}

    def _run(self) -> None:
        from . import dupes

        try:
            c = self.lib.conn()
            ensure_schema(c)
            if not self.ctl.checkpoint():  # waits while a scan or the look check runs
                self.state = "stopped"
                return
            self.ctl.note = "finding the look-alikes"
            ids = sorted({x["id"] for g in (self.groups or dupes.find_groups)(self.lib)["groups"] if g["tier"] == "similar"
                          for x in g["items"] if x["kind"] == "photo"})
            have_faces = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='faces'").fetchone()
            todo_faces, todo_hint = [], []
            for chunk in range(0, len(ids), 900):
                part = ids[chunk:chunk + 900]
                q = ",".join("?" * len(part))
                if have_faces:
                    todo_faces += c.execute(
                        f"SELECT f.id, f.photo_id FROM faces f LEFT JOIN face_quality fq ON fq.face_id=f.id"
                        f" WHERE f.status='ok' AND f.photo_id IN ({q}) AND (fq.face_id IS NULL OR fq.v < ?)",
                        part + [VERSION]).fetchall()
                    found = {r[0] for r in c.execute(
                        f"SELECT DISTINCT photo_id FROM faces WHERE status='ok' AND photo_id IN ({q})", part)}
                else:
                    found = set()
                hinted = {r[0] for r in c.execute(f"SELECT photo_id FROM people_hint WHERE photo_id IN ({q})", part)}
                todo_hint += [i for i in part if i not in found and i not in hinted]
            self.total = len(todo_faces) + len(todo_hint)
            self.state = "working" if self.total else "done"
            self.ctl.note = ""
            self.ctl.progress(0, self.total)
            self._rate_all(c, todo_faces, todo_hint)
            if self.state == "working":
                self.state = "stopped" if self.stop.is_set() else "done"
        except Exception:
            self.state = "failed"
        finally:
            self.ctl.finish(self.state if self.state in ("done", "stopped", "failed") else "done")
            self.lib.close()

    def _rate_all(self, c, todo_faces: list, todo_hint: list) -> None:
        """Rate the faces and look for people, on as many cores as the limit allows, saving every `SAVE_EVERY` seconds."""
        from . import faces

        tl = threading.local()  # a detector can't be shared between threads

        def detector(size: int):
            if not hasattr(tl, f"d{size}"):
                setattr(tl, f"d{size}", _detector(size))
            return getattr(tl, f"d{size}")

        if todo_hint and _detector(320) is None:  # no face models: nothing can be said about these
            self.total -= len(todo_hint)
            todo_hint = []
        try:  # the photos are spread over the cores already
            import cv2

            cv2.setNumThreads(1)
        except Exception:  # noqa: BLE001 - without OpenCV only sharpness is rated
            pass
        # the two kinds take very different times: mixed evenly, the time left is right from the start
        work = sorted([((k + 0.5) / len(todo_faces), 0, fid, pid) for k, (fid, pid) in enumerate(todo_faces)]
                      + [((k + 0.5) / len(todo_hint), 1, 0, pid) for k, pid in enumerate(todo_hint)])

        def read():
            for _, hint, fid, pid in work:
                if hint:
                    row = c.execute("SELECT thumb FROM photos WHERE id=?", (pid,)).fetchone()
                    yield hint, fid, pid, thumbcache.read_preview(self.lib, row["thumb"]) if row and row["thumb"] else None
                else:
                    yield hint, fid, pid, faces.read_crop(self.lib, fid)

        def rate(item):
            hint, fid, pid, data = item
            if not data:
                return hint, fid, pid, None
            return hint, fid, pid, people_in_preview(data, detector(320)) if hint else rate_face(data, detector(160))

        rated, hinted, saved = [], [], time.monotonic()

        def save() -> None:
            c.executemany("INSERT OR REPLACE INTO face_quality (face_id, photo_id, sharp, eyes, facing, quality, v)"
                          " VALUES (?,?,?,?,?,?,?)", rated)
            c.executemany("INSERT OR REPLACE INTO people_hint (photo_id, faces, checked_at) VALUES (?,?,?)", hinted)
            c.commit()
            rated.clear()
            hinted.clear()

        try:
            for hint, fid, pid, r in jobs.spread(rate, read(), self.ctl):
                if r is not None and hint:
                    hinted.append((pid, r, now()))
                elif r is not None:
                    rated.append((fid, pid, r["sharp"], r["eyes"], r["facing"], r["quality"], VERSION))
                self.done += 1
                self.ctl.progress(self.done, self.total)
                if time.monotonic() - saved >= SAVE_EVERY:
                    save()
                    saved = time.monotonic()
                if not self.ctl.checkpoint():
                    break
        finally:
            save()


# ------------------------------------------------------------------ choosing the keeper
def photo_scores(c, ids: list[int]) -> dict[int, dict]:
    """Per photo: the faces' ratings (quality list, eyes list), for photos that have any."""
    out: dict[int, dict] = {}
    if not ids:
        return out
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='face_quality'").fetchone():
        return out
    for chunk in range(0, len(ids), 900):
        part = ids[chunk:chunk + 900]
        q = ",".join("?" * len(part))
        for r in c.execute(f"SELECT fq.photo_id, fq.quality, fq.eyes FROM face_quality fq JOIN faces f ON f.id=fq.face_id"
                           f" WHERE f.status='ok' AND fq.photo_id IN ({q})", part):
            d = out.setdefault(r[0], {"q": [], "eyes": []})
            d["q"].append(r[1])
            if r[2] is not None:
                d["eyes"].append(r[2])
    return out


def people_hints(c, ids: list[int]) -> dict[int, int]:
    out: dict[int, int] = {}
    if not ids or not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='people_hint'").fetchone():
        return out
    for chunk in range(0, len(ids), 900):
        part = ids[chunk:chunk + 900]
        q = ",".join("?" * len(part))
        out.update({r[0]: r[1] for r in c.execute(
            f"SELECT photo_id, faces FROM people_hint WHERE faces > 0 AND photo_id IN ({q})", part)})
    return out


def _sharp01(score) -> float:
    if score is None or score < 0:
        return 0.5  # can't tell (nothing to focus on): neither sharp nor blurry
    s = min(max(float(score), 5.0), 1000.0)
    return (math.log(s) - math.log(5)) / (math.log(1000) - math.log(5))


def choose(rows: list, faces_by_photo: dict, fallback) -> tuple[int, dict[int, list[str]]]:
    """The best shot among a look-alike set's rows, and why, per photo ("Sharpest", "Eyes open"...).

    `fallback(row)` is the old order (resolution, file name...), used between shots that are as good. A photo
    with much fewer pixels than the biggest (a resized copy) is never picked over a full-size one."""
    live = [r for r in rows if not r["archived"]] or rows
    px = lambda r: (r["width"] or 0) * (r["height"] or 0)  # noqa: E731
    biggest = max(px(r) for r in live)
    full = [r for r in live if px(r) >= 0.6 * biggest] or live
    nfaces = max((len(faces_by_photo.get(r["id"], {}).get("q", [])) for r in full), default=0)

    def face_part(r):
        q = sorted(faces_by_photo.get(r["id"], {}).get("q", []), reverse=True)[:nfaces]
        return sum(q) / nfaces if nfaces else None  # a face missing (turned away, hidden) counts as 0

    def total(r):
        s = _sharp01(r["sharpness"])
        f = face_part(r)
        return s if f is None else 0.35 * s + 0.65 * f

    scored = {r["id"]: total(r) for r in full}
    top = max(scored.values())
    # within a hair of the best: let resolution and the file name decide, as before
    close = [r for r in full if scored[r["id"]] >= top - 0.03]
    best = max(close, key=fallback)
    why: dict[int, list[str]] = {}
    if len(full) > 1:
        sharpest = max(full, key=lambda r: _sharp01(r["sharpness"]))
        if _sharp01(sharpest["sharpness"]) - min(_sharp01(r["sharpness"]) for r in full) >= 0.05:
            why.setdefault(sharpest["id"], []).append("Sharpest")
        if nfaces:
            def eyes(r):
                e = faces_by_photo.get(r["id"], {}).get("eyes", [])
                return sum(e) / len(e) if e else None
            ev = {r["id"]: eyes(r) for r in full}
            known = [v for v in ev.values() if v is not None]
            if known and max(known) - min(known) >= 0.25:
                for r in full:
                    if ev[r["id"]] is not None and ev[r["id"]] >= max(known) - 0.05:
                        why.setdefault(r["id"], []).append("Eyes open")
            fp = {r["id"]: face_part(r) or 0 for r in full}
            if max(fp.values()) - min(fp.values()) >= 0.1:
                why.setdefault(max(full, key=lambda r: fp[r["id"]])["id"], []).append("Best faces")
    return best["id"], why
