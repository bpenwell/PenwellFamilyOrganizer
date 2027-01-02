"""Which photo of a look-alike set to keep: the best shot, not just the biggest file.

The family asked (2.3) for the suggested keeper to be the one that looks best: for people, faces that are
sharp, eyes open and looking at the camera; otherwise the sharpest picture. Resolution still decides between
photos that are otherwise as good, and a smaller resized copy never wins over the full-size photo.

Two things are worked out in the background (a `jobs.Job`, "Selecting the Best Shots") for the photos that are in a
look-alike set, and kept in the catalog:

  * face_quality: for every face found in them, from its 160 px crop in faces.sqlite. The face finder's
    detector (YuNet) is run again on the crop for its five landmarks: the nose's place between the eyes says
    whether the face looks at the camera, and the contrast inside each eye (a dark iris against the white of
    the eye, or a plain eyelid) says whether the eyes are open. Sharpness is the edge energy of the face.
  * people_hint: is there somebody in the photo? Asked for every photo in a duplicate set and every blurry one, because
    the family clears whole pages by the "With people" and "No people" filters. A model that knows what a person looks
    like, from behind and far off too, looks at the preview (NanoDet, the one that also looks for pets). Unless that is
    sure, the face detector looks as well, also at the photo turned on its side. What they said is kept as numbers, and
    `level_sql` makes "yes", "maybe" or "no" of them. docs/people-in-photos.md has how often each is right.

Nothing here changes a photo. If the models aren't there, only sharpness is used.
"""
from __future__ import annotations

import io
import json
import math
import threading
import time

from PIL import Image

from . import blur, jobs, metadata, thumbcache  # noqa: F401  (metadata lets Pillow open HEIC photos)
from .catalog import Library, add_column, now

VERSION = 1
SAVE_EVERY = 2.0   # seconds between saves: each one makes the page's kept answers old
EYES_CLOSED = 0.2  # a rating (0-1) this low is a closed eye; open ones start around here
EYE_LOW, EYE_SPAN = 0.1, 1.0  # eye contrast range seen on the family's face crops (open eyes 0.3-1.1)
# is there somebody in the photo? (measured on 5,000 photos: docs/people-in-photos.md)
HINT_VERSION = 2   # raise when the look itself changes: every photo is then looked at again. The numbers below only read what is kept
BODY_SURE, BODY_MAYBE = 0.50, 0.30  # how sure the person model is
BODY_BACKS = 0.20  # with this much from the person model, a face of the face finder counts
FACE_SURE = 0.90   # a face this clear needs nobody to back it
FACE_MAYBE = 0.80  # a face on the preview, upright or on its side
YES, MAYBE, NO, NOT_YET = 2, 1, 0, -1


def ensure_schema(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS face_quality (face_id INTEGER PRIMARY KEY, photo_id INTEGER,"
              " sharp REAL, eyes REAL, facing REAL, quality REAL, v INTEGER)")
    c.execute("CREATE INDEX IF NOT EXISTS ix_fq_photo ON face_quality(photo_id)")
    c.execute("CREATE TABLE IF NOT EXISTS people_hint (photo_id INTEGER PRIMARY KEY, faces INTEGER, checked_at TEXT)")
    have = {r[1] for r in c.execute("PRAGMA table_info(people_hint)")}
    for col in ("body REAL", "face REAL", "v INTEGER"):
        if col.split()[0] not in have:
            add_column(c, "people_hint", col)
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


def can_see_people() -> bool:
    """Is the model that knows what a person looks like there? It comes with the app."""
    from . import faces, pets

    return faces.cv2 is not None and faces.np is not None and bool(pets.find_model("gate"))


class Looker:
    """Is there somebody in this photo? One per thread."""

    SIDE = 416

    def __init__(self):
        import cv2

        from . import pets

        self.net = cv2.dnn.readNet(pets.find_model("gate"))
        self.out = self.net.getUnconnectedOutLayersNames()
        self.det = _detector(320)

    def body(self, rgb) -> float:
        """How sure it is that there is a person somewhere, 0-1."""
        import numpy as np

        from . import pets

        sq, _ = pets._square(rgb, self.SIDE, 114)
        x = (sq[:, :, ::-1].astype(np.float32) - (103.53, 116.28, 123.675)) / (57.375, 57.12, 58.395)
        self.net.setInput(x.astype(np.float32).transpose(2, 0, 1)[None])
        return max(float(o[..., 0].max()) for o in self.net.forward(self.out) if o.shape[-1] == 80)

    def face(self, rgb) -> tuple[float, int]:
        """The clearest face, upright or on its side, and how many faces are about that clear."""
        import cv2
        import numpy as np

        if self.det is None:
            return 0.0, 0
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        self.det.setScoreThreshold(FACE_MAYBE)
        best = (0.0, 0)
        for rot in (None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE):
            img = bgr if rot is None else cv2.rotate(bgr, rot)
            self.det.setInputSize((img.shape[1], img.shape[0]))
            _, found = self.det.detect(img)
            if found is not None and len(found):
                best = max(best, (float(found[:, -1].max()), len(found)))
        return best

    def look(self, jpeg: bytes) -> dict | None:
        import numpy as np

        try:
            with Image.open(io.BytesIO(jpeg)) as im:
                rgb = np.asarray(im.convert("RGB"))
        except Exception:  # noqa: BLE001 - a preview that can't be read says nothing about the photo
            return None
        body = self.body(rgb)
        face, n = (0.0, 0) if body >= BODY_SURE else self.face(rgb)
        return {"body": round(body, 3), "face": round(face, 3), "faces": n}


def level_sql(c) -> str:
    """SQL for photo `p`: YES, MAYBE or NO, there is somebody in it, or NOT_YET looked at. Needs `ensure_schema`.

    A name on the photo or a clear face is a yes. A face the finder was less sure of (a rusty bolt, a pattern on a hull)
    has to be backed by the person model.

    Strangers (`faces.set_stranger`) don't count as somebody. The person model can't say whom it saw, though, so where it is sure the
    photo stays a maybe, and so does one whose stranger was only found by look: whole pages are deleted by a "no"."""
    found = stranger = by_look = "0"
    named = ("EXISTS (SELECT 1 FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=p.id"
             " AND t.grp='People' AND pt.status!='rejected')")
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='faces'").fetchone():
        found = "EXISTS (SELECT 1 FROM faces f WHERE f.photo_id=p.id AND f.status='ok')"
        stranger = "EXISTS (SELECT 1 FROM faces f WHERE f.photo_id=p.id AND f.status='stranger')"
        by_look = "EXISTS (SELECT 1 FROM faces f WHERE f.photo_id=p.id AND f.status='stranger' AND f.match IS NOT NULL)"
        named += (" OR EXISTS (SELECT 1 FROM faces f WHERE f.photo_id=p.id AND f.status='ok'"
                  f" AND (f.person_source IN ('user','auto') OR COALESCE(f.score, 1) >= {FACE_SURE}))")
    return (f"(CASE WHEN {named} THEN {YES} ELSE COALESCE((SELECT CASE"
            f" WHEN ph.body IS NULL THEN {MAYBE}"  # its picture couldn't be read
            f" WHEN {stranger} AND NOT {found} THEN CASE WHEN ph.body >= {BODY_SURE} OR {by_look} THEN {MAYBE} ELSE {NO} END"
            f" WHEN ph.body >= {BODY_SURE} OR (ph.body >= {BODY_BACKS} AND {found}) THEN {YES}"
            f" WHEN ph.body >= {BODY_MAYBE} OR ph.face >= {FACE_MAYBE} OR {found} THEN {MAYBE} ELSE {NO} END"
            f" FROM people_hint ph WHERE ph.photo_id=p.id AND ph.v={HINT_VERSION}),"
            f" CASE WHEN {found} THEN {YES} ELSE {NOT_YET if can_see_people() else f'CASE WHEN {stranger} THEN {MAYBE} ELSE {NO} END'} END) END)")


def people_levels(c, ids: list[int]) -> dict[int, int]:
    ensure_schema(c)
    return dict(c.execute(f"SELECT p.id, {level_sql(c)} FROM photos p WHERE p.id IN (SELECT value FROM json_each(?))",
                          (json.dumps(list(ids)),)).fetchall())


# ------------------------------------------------------------------ the background job
class Rater:
    """Background: look for people in the photos of duplicate sets and the blurry ones, then rate the faces in look-alike sets.

    `people_busy`: what the first part waits for. The second waits for `busy`, which can be the search for faces: days on a big drive."""

    def __init__(self, lib: Library, busy=lambda: False, sets=None, people_busy=None):
        self.faces_busy = busy
        self.people = {"done": 0, "total": 0, "waiting": can_see_people()}  # for the Duplicates page
        self.sets = sets  # the duplicate sets, from whoever has them already (the app keeps the last answer)
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.stop = threading.Event()
        self.total = self.done = 0
        self.state = "starting"
        self.ctl = jobs.Job("bestshot", "Selecting the Best Shots", stop=self.stop, busy=people_busy or busy)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Rater":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def status(self) -> dict:
        return {"state": self.state, "total": self.total, "done": self.done,
                "people": {**self.people, "working": self.thread.is_alive() and not self.stop.is_set() and (self.people["waiting"] or self.people["done"] < self.people["total"])}}

    def _run(self) -> None:
        from . import dupes

        try:
            c = self.lib.conn()
            ensure_schema(c)
            if not self.ctl.checkpoint():  # waits while a scan or the look check runs
                self.state = "stopped"
                return
            self.ctl.note = "Finding photos that look alike"
            groups = (self.sets or dupes.find_groups)(self.lib)["groups"]
            blur.ensure_schema(c)
            check = {x["id"] for g in groups for x in g["items"]}
            check |= {r[0] for r in c.execute(f"SELECT p.id FROM photos p WHERE p.status NOT IN ('missing','archived') AND {blur.blurry_sql()}")}
            check -= {r[0] for r in c.execute("SELECT photo_id FROM people_hint WHERE v=?", (HINT_VERSION,))}
            todo_hint = sorted(check) if can_see_people() else []
            self.people = {"done": 0, "total": len(todo_hint), "waiting": False}
            if todo_hint:
                self.state = "working"
                self.ctl.note = ""
                self._look_all(c, todo_hint)
                if not self.stop.is_set():
                    self.ctl.note = ""
            self.ctl.busy = self.faces_busy
            if not self.ctl.checkpoint():
                self.state = "stopped"
                return
            ids = sorted({x["id"] for g in groups if g["tier"] == "similar" for x in g["items"] if x["kind"] == "photo"})
            todo_faces = []
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='faces'").fetchone():
                todo_faces = c.execute(
                    "SELECT f.id, f.photo_id FROM faces f LEFT JOIN face_quality fq ON fq.face_id=f.id"
                    " WHERE f.status='ok' AND f.photo_id IN (SELECT value FROM json_each(?)) AND (fq.face_id IS NULL OR fq.v < ?)",
                    (json.dumps(ids), VERSION)).fetchall()
            self.done, self.total = 0, len(todo_faces)
            self.state = "working" if self.total else "done"
            self.ctl.note = ""
            self.ctl.progress(0, self.total)
            self._rate_all(c, todo_faces)
            if self.state == "working":
                self.state = "stopped" if self.stop.is_set() else "done"
        except Exception:
            self.state = "failed"
        finally:
            self.ctl.finish(self.state if self.state in ("done", "stopped", "failed") else "done")
            self.lib.close()

    def _look_all(self, c, ids: list[int]) -> None:
        """Look for people in the photos' previews."""
        tl = threading.local()  # a model can't be shared between threads

        def read():
            for pid in ids:
                row = c.execute("SELECT thumb FROM photos WHERE id=?", (pid,)).fetchone()
                yield pid, thumbcache.read_preview(self.lib, row["thumb"]) if row and row["thumb"] else None

        def look(item):
            pid, data = item
            if not hasattr(tl, "looker"):
                tl.looker = Looker()
            r = tl.looker.look(data) if data else None
            # without a picture nothing can be said: that is kept too, or it would be tried again each time
            return (pid, r["faces"], r["body"], r["face"], HINT_VERSION, now()) if r else (pid, 0, None, None, HINT_VERSION, now())

        self._spread(c, look, read(), "people_hint (photo_id, faces, body, face, v, checked_at)", len(ids), self.people)

    def _rate_all(self, c, todo: list) -> None:
        """Rate the faces."""
        from . import faces

        tl = threading.local()

        def read():
            for fid, pid in todo:
                yield fid, pid, faces.read_crop(self.lib, fid)

        def rate(item):
            fid, pid, data = item
            if not hasattr(tl, "det"):
                tl.det = _detector(160)
            r = rate_face(data, tl.det) if data else None
            return r and (fid, pid, r["sharp"], r["eyes"], r["facing"], r["quality"], VERSION)

        self._spread(c, rate, read(), "face_quality (face_id, photo_id, sharp, eyes, facing, quality, v)", len(todo))

    def _spread(self, c, fn, items, into: str, total: int, count: dict | None = None) -> None:
        """`fn` over `items` on as many cores as the limit allows, its rows saved every `SAVE_EVERY` seconds."""
        rows, saved = [], time.monotonic()

        def save() -> None:
            if rows:
                c.executemany(f"INSERT OR REPLACE INTO {into} VALUES ({','.join('?' * len(rows[0]))})", rows)
                c.commit()
                rows.clear()

        self.done, self.total = 0, total
        self.ctl.progress(0, total)
        try:
            for row in jobs.spread(fn, items, self.ctl):
                if row:
                    rows.append(row)
                self.done += 1
                if count is not None:
                    count["done"] = self.done
                self.ctl.progress(self.done, total)
                if time.monotonic() - saved >= SAVE_EVERY:
                    save()
                    saved = time.monotonic()
                if not self.ctl.checkpoint():
                    break
        finally:
            save()


class Look(Rater):
    """Look for people in these photos: somebody asked for the ones without anybody in them, and these weren't looked at yet."""

    def __init__(self, lib: Library, ids: list[int]):
        super().__init__(lib)
        self.ids, self.people = ids, {"done": 0, "total": len(ids), "waiting": False}
        self.ctl = jobs.Job("peoplelook", "Finding Photos with Someone in Them", stop=self.stop)

    def _run(self) -> None:
        self.state = "working"
        try:
            c = self.lib.conn()
            ensure_schema(c)
            self._look_all(c, self.ids)
            self.state = "stopped" if self.stop.is_set() else "done"
        except Exception as e:  # noqa: BLE001
            from . import diag

            diag.record("Looking for people in photos", e)
            self.state = "failed"
        finally:
            self.ctl.finish(self.state)
            self.lib.close()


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


def _sharp01(score) -> float:
    if score is None or score < 0:
        return 0.5  # can't tell (nothing to focus on): neither sharp nor blurry
    s = min(max(float(score), 5.0), 1000.0)
    return (math.log(s) - math.log(5)) / (math.log(1000) - math.log(5))


def choose(rows: list, faces_by_photo: dict, fallback) -> tuple[int, dict[int, list[str]]]:
    """The best shot among a look-alike set's rows, and why, per photo ("Sharpest", "Eyes open"...).

    `fallback(row)` is the old order (resolution, file name...), used between shots that are as good. A photo
    with much fewer pixels than the biggest (a resized copy) is never picked over a full-size one."""
    px = lambda r: (r["width"] or 0) * (r["height"] or 0)  # noqa: E731
    biggest = max(px(r) for r in rows)
    full = [r for r in rows if px(r) >= 0.6 * biggest] or rows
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
                why.setdefault(max(full, key=lambda r: fp[r["id"]])["id"], []).append("Everyone looks best")
    return best["id"], why


def eyes_closed(ids: list[int], faces_by_photo: dict) -> set[int]:
    """Photos of a look-alike set with somebody's eyes closed, when another one of the set has them all open. Somebody whose eyes can't be
    told in any of them (glasses, far away) counts nowhere."""
    lowest = {i: min(e) for i in ids if (e := faces_by_photo.get(i, {}).get("eyes"))}
    best = max(lowest.values(), default=0)
    return {i for i, e in lowest.items() if e <= EYES_CLOSED and best - e >= 0.25}
