"""Faces: find them, group look-alikes, and spread a name the family gives to every photo.

How it works

1. **Find.** A background job opens each photo (the original, decoded at about 1280 px; the
   512 px preview for videos and when the original can't be read), finds faces with OpenCV's
   YuNet detector and turns each face into a 128-number "faceprint" with SFace. A small crop
   of every face is kept in ``_PhotoLibrary/faces.sqlite`` for the People tab.
2. **Group.** Faces nobody has named yet are grouped by how alike their faceprints are. Groups
   will have mistakes; the family clicks the wrong faces away when they name a group.
3. **Name.** Naming a group (or single faces) marks those faces as confirmed for that person. Of the faces in a big
   group nobody looked at, the ones that don't clearly belong aren't confirmed (``name_group``): matching decides.
4. **Spread.** Every other face in the library is compared with each person's confirmed faces.
   Close matches are named automatically and tagged ``People/<name>`` (``photo_tags.source =
   'face'``), so search finds them. Near misses become suggestions to confirm on the People tab.
5. **Subjects first.** People who are only in the background of a photo (``background_flags``: much smaller than
   the biggest face, or small and at the edge or unclear) are left out of the groups and get no guesses. They wait
   under "In the background" on the People page and folded away in the viewer; naming one works as for any face,
   and a sure match still gets its name. ``set_show_background`` treats everyone alike instead.

Rules kept here

* A face the family named (``person_source = 'user'``) is never renamed by matching.
* "Not this person" is remembered per face (``rejected``), and removing a People tag from a photo
  by hand stops faces in that photo from being matched to that person again. A face that looks more like one the
  family said isn't them than like the person's own faces isn't matched to them either (``_ruled_out``), and a face
  somebody said no to only gets another name when it is a close match, never a string of guesses. It may join another
  group, but never one that looks like the person it isn't (``_settle_groups``).
* A confirmed face that looks like somebody else teaches the matching nothing (``_trusted``), so one slip in a big
  group doesn't bring in more of the same stranger. Its name stays.
* People tags from faces never replace a tag the family set (``Library.set_tag`` keeps 'user').
* Everything is written inside the library folder; the face models live on this computer.
"""
from __future__ import annotations

import hashlib
import sqlite3
import io
import os
import sys
import threading
import time
import urllib.request

from PIL import Image, ImageOps

from . import diag, jobs, metadata, paths
from .catalog import Library, add_column, now

try:  # optional: the app still runs without face support
    import numpy as np
except Exception:  # pragma: no cover - depends on the install
    np = None
try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None


def _share_opencv() -> None:
    """How many processor threads OpenCV uses: said once, before anything uses it, and never again. All tasks share its threads, and
    another number throws them away while a task may be in the middle of a photo: that ends the whole app without a word
    (seen on Linux; on Windows OpenCV has other threads, and millions of tries did no harm).
    A limit picked later is kept by `jobs`: the cap on the whole app on Windows, the rests at each `checkpoint()` elsewhere."""
    if cv2 is not None and jobs.threads_for_program() < jobs.CPUS:
        cv2.setNumThreads(jobs.threads_for_program())


_share_opencv()


# --------------------------------------------------------------------------- tuning
DETECT_SIDE = 1280          # longest side the detector sees
MIN_FACE_PX = 28            # smaller faces make poor faceprints
MIN_SCORE = 0.82            # detector confidence
# a hand or a tire can score as high as a face lying on its side, so one below SURE_FACE is looked at again (docs/not-a-face.md)
SURE_FACE = 0.90            # detector confidence that needs no second look
LOOKS = ((2.0, 160, False), (2.0, 160, True), (3.0, 320, True), (4.0, 256, False))  # how much around the face, how many pixels, mirrored
NOT_A_FACE = 1.00           # `clear` below this: left out
CLEAR = 1.10                # `clear` below this: perhaps a face, too poor to be named without asking...
UNCLEAR_SIM = 0.62          # ...unless it is this alike (things that aren't faces reach 0.56 with each other)
# the detector only knows faces the right way up: of the photos lying on their side it misses more than 9 in 10 (docs/sideways-faces.md)
SURE_UPRIGHT = 0.90         # with a face this clear the photo is the right way up, and isn't looked at turned
TURNED_SCORE = {1: 0.85, 2: 0.88, 3: 0.85}  # a face in the photo turned clockwise this many quarters: three more looks, so a little stricter
QUICK_SIDE = 640            # the turned photo is looked at this small first...
QUICK_SCORE = 0.50          # ...and at full size only when there may be a face in it
# "Find face" for somebody tagged on a photo: the family says who it is, so a face the app isn't sure of is worth asking about
CLOSER_SCORE = 0.50         # detector confidence that is enough to ask
CLOSER_SIDE = 2560          # the photo is looked at this big too...
CLOSER_PX = 18              # ...and for faces this small
GROUP_SIM = 0.50            # two faces this alike go in the same group (cosine similarity)
AUTO_SIM = 0.52             # named automatically when this alike a person's confirmed faces...
AUTO_MARGIN = 0.06          # ...and clearly more alike them than anyone else
SUGGEST_SIM = 0.40          # shown as "is this X?" on the People tab
TOP_K = 3                   # compare with a person's 3 closest confirmed faces
MAX_REFS = 400              # confirmed faces used per person (spread over time)
CROP_SIZE = 160
LOAD_WORKERS = 2            # threads reading photos while the detector works
READ_AHEAD = 3              # decoded photos waiting for the detector, at most
COMMIT_EVERY = 2.0          # seconds between writes of face crops to faces.sqlite
UNNAMED = "(f.person IS NULL OR f.person_source='suggested')"  # still to be named (a guess doesn't count)
# a face on a live photo: archived and missing photos keep their faces (for putting back), but the sorter and the
# People counts leave them out like every other live-photos list
LIVE = "NOT EXISTS (SELECT 1 FROM photos lp WHERE lp.id=f.photo_id AND lp.status IN ('missing','archived'))"
# in the background: sizes are the side of the face box as a share of the photo's shorter side
BG_RULE = "1"               # raise when the numbers below change: every face is then looked at again
BG_MUCH_SMALLER = 0.35      # this small beside the biggest face in the photo: background
BG_SMALLER = 0.50           # this small, and at the edge or unclear: background too
BG_EDGE = 0.15              # the middle of the face is this close to the left, right or bottom edge
BG_UNCLEAR = 0.88           # detector confidence below this is a turned, blurred or half hidden face
BG_TINY = 0.045             # a face this small is hard to make out whoever else is there
NO_AGAIN_SIM = 0.50         # at least this alike a face somebody said isn't them to be ruled out with it
MAX_STRANGERS = 4000        # faces called strangers that others are compared with, the latest first
STRANGER_SIM = 0.55         # this alike a face somebody called a stranger, and clearly less like anyone named: the same stranger
SAMPLE = 12                 # faces shown on each group card
DOUBTS = 4                  # ...and this many of the ones least like the rest, to check
SURE_FIT = 0.55             # a face this alike the middle of its group is named with it, also when nobody looked at it

MODELS = {
    "detector": (
        "face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/"
        "face_detection_yunet_2023mar.onnx",
    ),
    "recognizer": (
        "face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_recognition_sface/"
        "face_recognition_sface_2021dec.onnx",
    ),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS faces (
    id INTEGER PRIMARY KEY,
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    x REAL, y REAL, w REAL, h REAL,     -- box as a fraction of the (upright) image
    score REAL,
    embedding BLOB,                     -- 128 float32, unit length
    cluster_id INTEGER,                 -- look-alike group for unnamed faces
    person TEXT,                        -- People tag name
    person_source TEXT,                 -- user | auto | suggested
    match REAL,                         -- similarity behind auto / suggested
    rejected TEXT,                      -- names the family said this face is not, one per line
    solo INTEGER NOT NULL DEFAULT 0,    -- taken out of a group by hand without saying who it isn't; not regrouped
    status TEXT NOT NULL DEFAULT 'ok',  -- ok | ignored (not a face) | stranger (nobody to name: `match` is empty when said by hand)
    unknown INTEGER NOT NULL DEFAULT 0, -- "don't know them" yet: out of the groups, still nameable later
    updated_at TEXT,
    background INTEGER NOT NULL DEFAULT 0, -- only in the background of the photo: no groups, no guesses
    familiar INTEGER NOT NULL DEFAULT 0, -- somebody said this one is no stranger: never set aside as one by itself
    clear REAL,                         -- how surely it is a face, by a second look (`Engine.clearness`); empty: sure at once, or found before there was one
    by_hand INTEGER NOT NULL DEFAULT 0, -- added by the family with "Find face": looking for faces again never takes it out
    turns INTEGER NOT NULL DEFAULT 0    -- quarter turns clockwise that put this face the right way up (the box is in the photo as it is)
);
CREATE INDEX IF NOT EXISTS ix_faces_photo ON faces(photo_id);
CREATE INDEX IF NOT EXISTS ix_faces_cluster ON faces(cluster_id);
CREATE INDEX IF NOT EXISTS ix_faces_person ON faces(person);
CREATE TABLE IF NOT EXISTS face_scans (
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
    quick_hash TEXT,
    faces INTEGER,
    source TEXT,                        -- original | preview | none
    scanned_at TEXT,
    turned INTEGER NOT NULL DEFAULT 0   -- 1: looked at lying on its side and upside down too
);
CREATE TABLE IF NOT EXISTS person_refs ( -- pictures of somebody a relative shared (sharefile.py): a face to go by, in no photo here
    id INTEGER PRIMARY KEY,
    person TEXT NOT NULL,
    embedding BLOB NOT NULL,
    picture BLOB,
    run TEXT NOT NULL                   -- the merge run it came with, which undo takes out again
);
"""
OWN_ENOUGH = 5  # with this many faces named by hand here, somebody's shared pictures aren't used: what was named here is the better guide


def ensure_schema(c) -> None:
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(faces)")}
    if "unknown" not in cols:  # "Don't know them" pile (v2.3)
        add_column(c, "faces", "unknown INTEGER NOT NULL DEFAULT 0")
    if "background" not in cols:
        add_column(c, "faces", "background INTEGER NOT NULL DEFAULT 0")
    if "familiar" not in cols:
        add_column(c, "faces", "familiar INTEGER NOT NULL DEFAULT 0")
    if "clear" not in cols:
        add_column(c, "faces", "clear REAL")
    if "turns" not in cols:
        add_column(c, "faces", "turns INTEGER NOT NULL DEFAULT 0")
    if "by_hand" not in cols:
        add_column(c, "faces", "by_hand INTEGER NOT NULL DEFAULT 0")
    if "turned" not in {r[1] for r in c.execute("PRAGMA table_info(face_scans)")}:
        add_column(c, "face_scans", "turned INTEGER NOT NULL DEFAULT 0")
    c.commit()


def support() -> dict:
    """Can this install find faces? Missing models can be fetched; missing libraries can't."""
    if np is None or cv2 is None:
        return {"ok": False, "reason": "Finding family and friends isn't included in this copy of the app."}
    if not (hasattr(cv2, "FaceDetectorYN") and hasattr(cv2, "FaceRecognizerSF")):
        return {"ok": False, "reason": "This copy of the app can't find family and friends."}
    from . import bestshot

    missing = [k for k in MODELS if not find_model(k)]
    return {"ok": True, "models_ready": not missing, "people_ready": bestshot.can_see_people()}


# --------------------------------------------------------------------------- models
def model_dirs() -> list[str]:
    here = os.path.dirname(os.path.abspath(__file__))
    out = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        out.append(os.path.join(meipass, "familyphotos", "models"))
    out.append(os.path.join(here, "models"))
    if getattr(sys, "frozen", False):
        out.append(os.path.join(os.path.dirname(sys.executable), "models"))
    out.append(os.path.join(paths.app_data_dir(), "models"))
    return out


def find_model(kind: str) -> str | None:
    name = MODELS[kind][0]
    for d in model_dirs():
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.path.getsize(p) > 100_000:
            return p
    return None


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download_models(dest: str | None = None, progress=None, models: dict | None = None) -> None:
    """Fetch the two face models (about 39 MB) once, or `models`. They're checked against known fingerprints."""
    explicit = dest is not None
    dest = dest or os.path.join(paths.app_data_dir(), "models")
    os.makedirs(dest, exist_ok=True)
    for kind, (name, sha, url) in (models or MODELS).items():
        if not explicit and find_model(kind):
            continue
        out = os.path.join(dest, name)
        if os.path.isfile(out) and _sha256(out) == sha:
            continue
        tmp = out + ".part"
        req = urllib.request.Request(url, headers={"User-Agent": "FamilyPhotos"})
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got = 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if progress:
                    progress(name, got, total)
        if _sha256(tmp) != sha:
            os.unlink(tmp)
            raise RuntimeError("The part that finds family and friends didn't download properly. Try again later.")
        os.replace(tmp, out)


# --------------------------------------------------------------------------- engine
class Face:
    __slots__ = ("box", "score", "embedding", "crop", "turns", "clear")

    def __init__(self, box, score, embedding, crop, turns=0, clear=None):
        self.box = box              # (x, y, w, h) fractions
        self.score = score
        self.embedding = embedding  # np.float32[128], unit length
        self.crop = crop            # JPEG bytes, the face the right way up
        self.turns = turns          # quarter turns clockwise that put it the right way up
        self.clear = clear          # how surely it is a face, None when the first look was sure

    @property
    def poor(self) -> bool:
        """The second look says it isn't a face."""
        return self.clear is not None and self.clear < NOT_A_FACE


def turn_box(box, turns: int) -> tuple:
    """Where a box (x, y, w, h as fractions) is once the photo is turned clockwise by so many quarters."""
    x, y, w, h = box
    for _ in range(turns % 4):
        x, y, w, h = 1 - y - h, x, h, w
    return x, y, w, h


def turn_image(img: Image.Image, turns: int) -> Image.Image:
    """The picture turned clockwise by so many quarters."""
    how = {1: Image.Transpose.ROTATE_270, 2: Image.Transpose.ROTATE_180, 3: Image.Transpose.ROTATE_90}.get(turns % 4)
    return img if how is None else img.transpose(how)


def _overlap(a, b) -> float:
    """How much two boxes cover the same place: 0 to 1."""
    iw = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    ih = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    both = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - both
    return both / union if union > 0 else 0


def crop_jpeg(img: Image.Image, x: float, y: float, w: float, h: float) -> bytes:
    """A square crop around a face with some room around it, as a small JPEG."""
    cx, cy = x + w / 2, y + h / 2
    side = min(max(w, h) * 1.6, img.width, img.height)
    # slide the square inside the photo rather than padding it with black
    left = min(max(0.0, cx - side / 2), img.width - side)
    top = min(max(0.0, cy - side / 2), img.height - side)
    box = (int(left), int(top), int(left + side), int(top + side))
    c = img.crop(box).resize((CROP_SIZE, CROP_SIZE), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    c.convert("RGB").save(buf, "JPEG", quality=82)
    return buf.getvalue()


class Engine:
    """OpenCV YuNet (find) + SFace (faceprint). One per thread."""

    def __init__(self):
        det, rec = find_model("detector"), find_model("recognizer")
        if not det or not rec:
            raise RuntimeError("The part that finds family and friends isn't downloaded yet.")
        self.det = cv2.FaceDetectorYN.create(det, "", (320, 320), MIN_SCORE, 0.3, 5000)
        self.rec = cv2.FaceRecognizerSF.create(rec, "")
        self.again = cv2.FaceDetectorYN.create(det, "", (320, 320), 0.1, 0.3, 50)

    def clearness(self, bgr, x: float, y: float, w: float, h: float, strength: float) -> float:
        """How surely is this a face? A real one is still found when only the part around it is looked at, smaller, bigger or
        mirrored, and its faceprint is strong (`strength`: its length). A hand looks like a face from one look only."""
        cx, cy, side = x + w / 2, y + h / 2, max(w, h)
        total = 0.0
        for around, px, mirrored in LOOKS:
            k = px / (side * around)
            move = np.float32([[k, 0, px / 2 - cx * k], [0, k, px / 2 - cy * k]])
            part = cv2.warpAffine(bgr, move, (px, px), flags=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            if mirrored:
                part = cv2.flip(part, 1)
            self.again.setInputSize((px, px))
            _, found = self.again.detect(part)
            size, best = side * k, 0.0
            for r in () if found is None else found:
                fx, fy, fw, fh = (float(v) for v in r[:4])
                if (abs(fx + fw / 2 - px / 2) < size * 0.35 and abs(fy + fh / 2 - px / 2) < size * 0.35
                        and 0.5 < max(0.0, fw * fh) ** 0.5 / size < 2):
                    best = max(best, float(r[-1]))
            total += best
        return total / len(LOOKS) + strength / 20

    def analyze(self, img: Image.Image, hint: str = "") -> list[Face]:
        img = img.convert("RGB")
        scale = 1.0
        if max(img.size) > DETECT_SIDE:
            scale = DETECT_SIDE / max(img.size)
            img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                             Image.Resampling.BILINEAR)
        out = self._faces_in(img, 0, MIN_SCORE)
        if not any(f.score >= SURE_UPRIGHT for f in out):
            for turns in self._ways_up(img):
                for f in self._faces_in(turn_image(img, turns), turns, TURNED_SCORE[turns]):
                    same = [o for o in out if _overlap(o.box, f.box) > 0.3]
                    if not f.poor and all(f.score > o.score or o.poor for o in same):  # the clearest look at a face is the right way up
                        out = [o for o in out if o not in same] + [f]
        return out

    def look_closer(self, img: Image.Image) -> list[Face]:
        """Every place that may be a face, the likeliest first: also small, unclear and turned ones. Only to ask about."""
        img = img.convert("RGB")
        small = img.copy()
        small.thumbnail((DETECT_SIDE, DETECT_SIDE), Image.Resampling.BILINEAR)
        found = [f for t in range(4) for f in self._faces_in(turn_image(small, t), t, CLOSER_SCORE, CLOSER_PX, second=False)]
        if max(img.size) > DETECT_SIDE:
            img.thumbnail((CLOSER_SIDE, CLOSER_SIDE), Image.Resampling.BILINEAR)
            found += self._faces_in(img, 0, CLOSER_SCORE, CLOSER_PX, second=False)
        out: list[Face] = []
        for f in sorted(found, key=lambda f: -f.score):
            if all(_overlap(f.box, o.box) <= 0.3 for o in out):
                out.append(f)
        return out

    def maybe_turned(self, img: Image.Image) -> bool:
        """A quick look at a small picture: may there be a face in it that isn't the right way up?"""
        return bool(self._ways_up(img.convert("RGB")))

    def _detect(self, img: Image.Image, score: float):
        """What the detector sees (its rows), and the pixels it looked at."""
        bgr = np.ascontiguousarray(np.asarray(img)[:, :, ::-1])
        self.det.setInputSize(img.size)
        self.det.setScoreThreshold(score)
        _, found = self.det.detect(bgr)
        return ([] if found is None else found), bgr

    def _ways_up(self, img: Image.Image) -> list[int]:
        """The turns after which there may be a face the right way up."""
        small = img.copy()
        small.thumbnail((QUICK_SIDE, QUICK_SIDE), Image.Resampling.BILINEAR)
        return [t for t in TURNED_SCORE if any(_level(row) for row in self._detect(turn_image(small, t), QUICK_SCORE)[0])]

    def _faces_in(self, img: Image.Image, turns: int, score: float, least: int = MIN_FACE_PX, second: bool = True) -> list[Face]:
        """The faces in a photo that was turned by `turns`, their boxes as they are in the photo before that."""
        W, H = img.size
        rows, bgr = self._detect(img, score)
        out: list[Face] = []
        for row in rows:
            x, y, w, h = (float(v) for v in row[:4])
            if min(w, h) < least or float(row[-1]) < score or turns and not _level(row):
                continue
            aligned = self.rec.alignCrop(bgr, row)
            feat = self.rec.feature(aligned).reshape(-1).astype(np.float32)
            n = float(np.linalg.norm(feat))
            if n <= 0:
                continue
            x0, y0 = max(0.0, x), max(0.0, y)
            box = (x0 / W, y0 / H, min(w, W - x0) / W, min(h, H - y0) / H)
            clear = None if not second or float(row[-1]) >= SURE_FACE else self.clearness(bgr, x, y, w, h, n)
            out.append(Face(turn_box(box, -turns), float(row[-1]), feat / n, crop_jpeg(img, x, y, w, h), turns, clear))
        return out


def _level(row) -> bool:
    """Is the face in this row of the detector more upright than lying on its side? (By the line between the eyes.)"""
    dx, dy = float(row[6] - row[4]), float(row[7] - row[5])
    return dx > 0 and abs(dy) <= dx


def _preview(lib: Library, row) -> Image.Image:
    """The photo's preview the way the file is, also when somebody turned the photo for viewing."""
    with Image.open(os.path.join(lib.lib_dir, *row["thumb"].split("/"))) as im:
        return turn_image(im.convert("RGB"), -(row["view_turns"] or 0) if "view_turns" in row.keys() else 0)


def load_for_faces(lib: Library, row, side: int = DETECT_SIDE) -> tuple[Image.Image | None, str]:
    """The photo, upright, at about detector size. Falls back to the 512 px preview."""
    if row["kind"] == "photo":
        try:
            with Image.open(lib.abs_path(row["path"])) as im:
                try:
                    im.draft("RGB", (side, side))
                except Exception:
                    pass
                im = ImageOps.exif_transpose(im)
                im.thumbnail((side, side), Image.Resampling.BILINEAR)
                return im.convert("RGB"), "original"
        except Exception:
            pass
    if row["thumb"]:
        try:
            return _preview(lib, row), "preview"
        except Exception:
            pass
    return None, "none"


# --------------------------------------------------------------------------- crops
def crop_store(lib: Library):
    from .thumbcache import _store

    return _store(os.path.join(lib.lib_dir, "faces.sqlite"))


def read_crop(lib: Library, face_id: int) -> bytes | None:
    data = crop_store(lib).get(str(face_id))
    if data:
        return data
    # crops can be remade from the preview if faces.sqlite was deleted
    r = lib.conn().execute(
        "SELECT f.x, f.y, f.w, f.h, f.turns, p.thumb, p.view_turns FROM faces f JOIN photos p ON p.id=f.photo_id WHERE f.id=?", (face_id,)
    ).fetchone()
    if not r or not r["thumb"]:
        return None
    try:
        im = turn_image(_preview(lib, r), r["turns"])
        W, H = im.size
        x, y, w, h = turn_box((r["x"], r["y"], r["w"], r["h"]), r["turns"])
        data = crop_jpeg(im, x * W, y * H, w * W, h * H)
    except Exception:
        return None
    crop_store(lib).put(str(face_id), data)
    return data


# --------------------------------------------------------------------------- vectors
def _vec(blob) -> "np.ndarray":
    return np.frombuffer(blob, dtype=np.float32)


def _matrix(rows, col="embedding"):
    if not rows:
        return np.zeros((0, 128), dtype=np.float32)
    return np.vstack([_vec(r[col]) for r in rows]).astype(np.float32)


def _stream(c, sql: str, params=()) -> tuple[list, "np.ndarray"]:
    """Run a query whose last column is ``embedding``: (the other columns as dicts, an n x 128 matrix).

    The faceprints go straight into one float32 matrix as rows arrive, instead of keeping every row and
    its blob around (with 200,000 faces that is about 100 MB instead of several hundred).
    """
    meta: list = []
    buf = np.empty((1024, 128), dtype=np.float32)
    n = 0
    cur = c.execute(sql, params)
    cols = [d[0] for d in cur.description][:-1]
    while True:
        chunk = cur.fetchmany(5000)
        if not chunk:
            break
        for r in chunk:
            if n == len(buf):
                buf = np.resize(buf, (len(buf) * 2, 128))
            buf[n] = np.frombuffer(r[-1], dtype=np.float32)
            meta.append({k: r[i] for i, k in enumerate(cols)})
            n += 1
    return meta, buf[:n].copy()


def _rejected(r) -> set[str]:
    return {x.lower() for x in (r["rejected"] or "").split("\n") if x}


def _unclear(r) -> bool:
    return r["clear"] is not None and r["clear"] < CLEAR


def _person_refs(lib: Library) -> dict[str, "np.ndarray"]:
    """Each person's confirmed faceprints, at most MAX_REFS spread evenly over the years."""
    rows = lib.conn().execute(
        "SELECT f.person, f.embedding, f.clear FROM faces f JOIN photos p ON p.id=f.photo_id"
        " WHERE f.person_source='user' AND f.status='ok' AND f.embedding IS NOT NULL"
        " ORDER BY f.person, p.taken_at"
    ).fetchall()
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r["person"], []).append(r)
    out = {}
    for name, lst in by.items():
        good = [r for r in lst if not _unclear(r)]  # poor pictures look like each other, whoever they are of
        lst = good if len(good) >= OWN_ENOUGH else lst
        if len(lst) > MAX_REFS:
            step = len(lst) / MAX_REFS
            lst = [lst[int(i * step)] for i in range(MAX_REFS)]
        out[name] = _matrix(lst)
    spell = {n.lower(): n for n in out}
    extra: dict[str, list] = {}
    for r in lib.conn().execute("SELECT person, embedding FROM person_refs ORDER BY id"):
        name = spell.get(r["person"].lower(), r["person"])
        if name not in out or len(out[name]) < OWN_ENOUGH:
            extra.setdefault(name, []).append(r)
    for name, lst in extra.items():
        X = _matrix(lst[:MAX_REFS])
        out[name] = np.vstack([out[name], X]) if name in out else X
    return _trusted(lib, out)


def add_ref(c, person: str, embedding, picture: bytes | None, run: str) -> bool:
    """A shared picture of somebody. False when it's there already."""
    data = embedding if isinstance(embedding, bytes) else np.asarray(embedding, dtype=np.float32).tobytes()
    if c.execute("SELECT 1 FROM person_refs WHERE person=? COLLATE NOCASE AND embedding=?", (person, data)).fetchone():
        return False
    c.execute("INSERT INTO person_refs(person, embedding, picture, run) VALUES (?,?,?,?)", (person, data, picture, run))
    return True


def known_well(lib: Library) -> set[str]:
    """Lower-case names of the people with enough faces named by hand here to go by."""
    return {r[0].lower() for r in lib.conn().execute(
        "SELECT person FROM faces WHERE person_source='user' AND status='ok' AND embedding IS NOT NULL GROUP BY person COLLATE NOCASE HAVING COUNT(*)>=?", (OWN_ENOUGH,))}


def _closest(sims: "np.ndarray") -> "np.ndarray":
    """Per row: the mean of the TOP_K highest."""
    k = min(TOP_K, sims.shape[1])
    return np.partition(sims, -k, axis=1)[:, -k:].mean(axis=1)


def _trusted(lib: Library, refs: dict[str, "np.ndarray"]) -> dict[str, "np.ndarray"]:
    """Leave out confirmed faces that must be a slip: unlike the person's other faces, and clearly like somebody
    else, or like a face the family said isn't them. A face that is only unusual (a baby, a turned head) stays."""
    odd: dict[str, tuple] = {}
    for name, R in refs.items():
        if len(R) <= TOP_K:
            continue
        sims = R @ R.T
        np.fill_diagonal(sims, -1.0)
        own = _closest(sims)
        idx = np.flatnonzero(own < SUGGEST_SIM)
        if len(idx):
            odd[name] = (idx, own[idx])
    if not odd:
        return refs
    no = _no_faces(lib, odd)
    out = dict(refs)
    for name, (idx, own) in odd.items():
        X = refs[name][idx]
        slip = np.zeros(len(idx), dtype=bool)
        for other, R in refs.items():
            if other != name:
                slip |= _closest(X @ R.T) >= np.maximum(own + 0.10, GROUP_SIM)
        if name in no:
            slip |= (X @ no[name].T).max(axis=1) >= np.maximum(own + 0.10, NO_AGAIN_SIM)
        if slip.any() and slip.sum() * 2 < len(refs[name]):
            out[name] = np.delete(refs[name], idx[slip], axis=0)
    return out


def _no_faces(lib: Library, names) -> dict[str, "np.ndarray"]:
    """The faces the family said aren't these people, the latest first."""
    by = {n.lower(): n for n in names}
    no: dict[str, list] = {}
    for r in lib.conn().execute("SELECT rejected, embedding FROM faces WHERE rejected IS NOT NULL AND rejected!=''"
                                " AND status='ok' AND embedding IS NOT NULL ORDER BY updated_at DESC"):
        for who in _rejected(r):
            if who in by and len(no.setdefault(by[who], [])) < MAX_REFS:
                no[by[who]].append(r)
    return {n: _matrix(rows) for n, rows in no.items()}


def _scores(cands: "np.ndarray", refs: dict[str, "np.ndarray"], tick=None) -> tuple[list[str], "np.ndarray"]:
    """cands x people: mean similarity to each person's TOP_K closest confirmed faces. Where not even the closest one
    is SUGGEST_SIM alike, it is that closest one's: too little to be anybody either way, and much quicker.
    ``tick`` is called between people."""
    names = sorted(refs)
    out = np.full((len(cands), len(names)), -1.0, dtype=np.float32)
    for j, name in enumerate(names):
        if tick:
            tick()
        R = refs[name]
        k = min(TOP_K, len(R))
        for s in range(0, len(cands), 20000):
            sims = cands[s:s + 20000] @ R.T
            top = sims.max(axis=1)
            near = np.flatnonzero(top >= SUGGEST_SIM)
            if len(near):
                sims = sims[near]
                if k < sims.shape[1]:
                    sims = np.partition(sims, -k, axis=1)[:, -k:]
                top[near] = sims.mean(axis=1)
            out[s:s + 20000, j] = top
    return names, out


# --------------------------------------------------------------------------- subjects and background
SHOW_BG = "faces_show_background"  # the family wants guesses for people in the background too
BG_DONE = "faces_background_rule"  # the rule (and choice) the faces in the catalog were last checked with


def background_flags(boxes, width=None, height=None) -> list[bool]:
    """Which of a photo's faces are only in the background. ``boxes``: (x, y, w, h, score) as shares of the photo.

    What counts is a face's size beside the biggest one in the same photo, so a big group standing far away stays
    a group of subjects, and someone alone in a landscape does too unless they are tiny and at its edge."""
    W, H = (width or 4), (height or 3)
    shape = (W * H) ** 0.5 / min(W, H)
    sizes = [max(0.0, (b[2] or 0) * (b[3] or 0)) ** 0.5 * shape for b in boxes]
    biggest = max(sizes, default=0) or 1
    out = []
    for (x, y, w, h, score), size in zip(boxes, sizes):
        cx, bottom = (x or 0) + (w or 0) / 2, (y or 0) + (h or 0) / 2
        edge = cx < BG_EDGE or cx > 1 - BG_EDGE or bottom > 1 - BG_EDGE
        unclear = score is not None and score < BG_UNCLEAR
        rel = size / biggest
        out.append(rel < BG_MUCH_SMALLER or rel < BG_SMALLER and (edge or unclear)
                   or size < BG_TINY and (unclear or edge and len(boxes) <= 2))
    return out


def show_background(lib: Library) -> bool:
    return lib.meta_get(SHOW_BG, "0") == "1"


def set_show_background(lib: Library, on: bool) -> None:
    """Treat people in the background like everyone else, or leave them out again. The next check applies it."""
    _edited(lib)
    lib.meta_set(SHOW_BG, 1 if on else 0)


def _bg_wanted(lib: Library) -> str:
    return BG_RULE + ("+all" if show_background(lib) else "")


def mark_background(lib: Library, photo_ids=None) -> int:
    """Work out who is in the background: every face once after the rule or the choice changed (otherwise there is
    nothing to do), or the faces of ``photo_ids`` now. Only faces whose answer changed are written."""
    c = lib.conn()
    want = _bg_wanted(lib)
    if photo_ids is None:
        if lib.meta_get(BG_DONE, "") == want:
            return 0
        parts = [("", [])]
    else:
        pids = sorted({int(p) for p in photo_ids})
        parts = [(f" WHERE f.photo_id IN ({_in(x)})", x) for x in (pids[s:s + 500] for s in range(0, len(pids), 500))]
    everyone = want.endswith("+all")
    updates = []
    for where, args in parts:
        by_photo: dict[int, list] = {}
        for r in c.execute("SELECT f.photo_id, f.id, f.x, f.y, f.w, f.h, f.score, f.background, f.status, p.width, p.height, f.turns"
                           " FROM faces f JOIN photos p ON p.id=f.photo_id" + where, args):
            by_photo.setdefault(r[0], []).append(tuple(r)[1:])
        for rows in by_photo.values():
            rows = [r for r in rows if r[7] != "ignored"]  # a pattern that isn't a face says nothing about the others
            flags = [False] * len(rows) if everyone else background_flags(
                [(*turn_box([v or 0 for v in r[1:5]], r[10]), r[5]) for r in rows], *(rows[0][8:10] if rows else ()))  # its bottom edge is where the feet are
            updates += [(int(b), r[0]) for r, b in zip(rows, flags) if int(b) != r[6]]
    c.commit()
    if updates:
        c.executemany("UPDATE faces SET background=? WHERE id=?", updates)
        c.execute(f"UPDATE faces AS f SET cluster_id=NULL WHERE cluster_id IS NOT NULL AND background=1 AND {UNNAMED}")
        _drop_lone_groups(c)
    if photo_ids is None:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (BG_DONE, want))
    c.commit()
    return len(updates)


def _drop_lone_groups(c) -> None:
    """A group is at least two faces to look at: when the others left it, or their photos were archived or deleted, the one
    left behind goes to the faces without a name."""
    c.execute("UPDATE faces SET cluster_id=NULL WHERE cluster_id IN (SELECT f.cluster_id FROM faces f"
              f" WHERE f.cluster_id IS NOT NULL AND {LIVE} GROUP BY f.cluster_id HAVING COUNT(*)=1)")


def photos_left(lib: Library) -> None:
    """Photos were archived, put back or deleted: no group of one face stays in the sorter."""
    c = lib.conn()
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='faces'").fetchone():
        _drop_lone_groups(c)
        c.commit()


def _background_due(lib: Library) -> bool:
    return (np is not None and lib.meta_get(BG_DONE, "") != _bg_wanted(lib)
            and lib.conn().execute("SELECT 1 FROM faces LIMIT 1").fetchone() is not None)


# --------------------------------------------------------------------------- matching
MATCH_DUE = "faces_match_due"  # the family changed a face and the others haven't been checked again since
SAME_MATCH = 0.005             # a match that moved less than this isn't written again
_edit_marks: dict[str, int] = {}
_edit_lock = threading.Lock()


def _edited(lib: Library) -> None:
    """Note a change to who is who, so a check of all the faces that started before it knows it is out of date."""
    with _edit_lock:
        _edit_marks[lib.db_path] = _edit_marks.get(lib.db_path, 0) + 1


def match_due(lib: Library) -> bool:
    return lib.meta_get(MATCH_DUE, "0") == "1" or _background_due(lib)


def _tagged_people(c, faces_where: str) -> dict[int, set[str]]:
    """The people on each photo by its own tags (the family, the file or the AI put them there, not a face), for
    photos with a face that fits ``faces_where``."""
    tagged: dict[int, set[str]] = {}
    for r in c.execute(
        "SELECT pt.photo_id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        " WHERE t.grp='People' AND pt.status='ok' AND pt.source!='face'"
        " AND pt.photo_id IN (SELECT photo_id FROM faces WHERE status IN ('ok','stranger')"
        f" AND {faces_where})"
    ):
        tagged.setdefault(r["photo_id"], set()).add(r["name"])
    return tagged


def _from_tag(sc: "np.ndarray", mine: list[int], s1: float) -> int | None:
    """The face looks somewhat like someone whose name is on the photo already: then it's them, without asking.
    ``mine``: the columns of the people tagged. Not when it looks clearly more like someone else, or when it
    could as well be another person tagged there."""
    mine = sorted((j for j in mine if sc[j] >= SUGGEST_SIM), key=lambda j: -sc[j])
    if not mine or s1 - sc[mine[0]] >= AUTO_MARGIN or len(mine) > 1 and sc[mine[0]] - sc[mine[1]] < AUTO_MARGIN:
        return None
    return mine[0]


class _Superseded(Exception):
    """The family changed another face while all of them were being checked."""


def _ruled_out(lib: Library, cands: "np.ndarray", refs: dict[str, "np.ndarray"], names: list[str], S: "np.ndarray") -> None:
    """Take a person out of the running (-1 in ``S``) for faces that look more like one the family said isn't them
    than like the person's own faces: a "no" counts for the same stranger in the next photo too. A close match
    needs a clearly closer "no"."""
    for name, R in _no_faces(lib, names).items():
        j = names.index(name)
        near = np.flatnonzero(S[:, j] >= SUGGEST_SIM)
        for s in range(0, len(near), 20000):
            part = near[s:s + 20000]
            yes = (cands[part] @ refs[name].T).max(axis=1)
            closest = (cands[part] @ R.T).max(axis=1)
            bar = np.where(S[part, j] >= AUTO_SIM, yes + 0.10, yes)
            S[part[closest >= np.maximum(bar, NO_AGAIN_SIM)], j] = -1.0


def _strangers(lib: Library, familiar: bool = False) -> "np.ndarray | None":
    """The faces somebody called strangers, the latest first (or the ones they said are no strangers)."""
    which = "status='ok' AND familiar=1" if familiar else "status='stranger' AND match IS NULL"
    rows = lib.conn().execute(f"SELECT embedding FROM faces WHERE {which} AND embedding IS NOT NULL"
                              " ORDER BY updated_at DESC, id DESC LIMIT ?", (MAX_STRANGERS,)).fetchall()
    return _matrix(rows) if rows else None


def _stranger_scores(lib: Library, M: "np.ndarray", tick=None) -> "np.ndarray":
    """How alike each face is to the closest stranger, -1 where it is as much like a face that is no stranger."""
    out = np.full(len(M), -1.0, dtype=np.float32)
    T = _strangers(lib)
    if T is None:
        return out
    known = _strangers(lib, familiar=True)
    for s in range(0, len(M), 20000):
        if tick:
            tick()
        part = M[s:s + 20000]
        out[s:s + 20000] = (part @ T.T).max(axis=1)
        if known is not None:
            out[s:s + 20000][(part @ known.T).max(axis=1) >= out[s:s + 20000]] = -1.0
    return out


def match_all(lib: Library, give_way: bool = False) -> dict:
    """Compare every face nobody named by hand with each person's confirmed faces.

    It takes seconds on a big library, so the page saves each change first (``match=False`` below) and asks for
    this once after the last one. The family can change more faces meanwhile: with ``give_way`` it then stops
    before writing anything (``superseded``), and a face they changed is never written over either way."""
    try:
        return _match_all(lib, give_way)
    except _Superseded:
        lib.conn().rollback()
        return {"auto": 0, "suggested": 0, "new_auto": 0, "new_suggested": 0, "new_strangers": 0, "dropped": 0, "from_tags": 0, "superseded": True}


def _match_all(lib: Library, give_way: bool) -> dict:
    nothing = {"auto": 0, "suggested": 0, "new_auto": 0, "new_suggested": 0, "new_strangers": 0, "dropped": 0, "from_tags": 0}
    if np is None:
        return nothing
    c = lib.conn()
    mark = _edit_marks.get(lib.db_path, 0)

    def tick() -> None:  # stops here, not at the end: the page is waiting to show the newer change
        if give_way and _edit_marks.get(lib.db_path, 0) != mark:
            raise _Superseded
        jobs.breathe()

    mark_background(lib)
    refs = _person_refs(lib)
    rows, M = _stream(
        c, f"SELECT id, photo_id, person, person_source, match, rejected, background, status, familiar, clear, {LIVE} AS live, embedding FROM faces f"
        " WHERE (status='ok' AND (person_source IS NULL OR person_source!='user') OR status='stranger' AND match IS NOT NULL)"
        " AND embedding IS NOT NULL"
    )
    # a People tag the family removed from a photo counts as "not this person" for its faces
    removed: dict[int, set[str]] = {}
    for r in c.execute(
        "SELECT pt.photo_id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        " WHERE t.grp='People' AND pt.source='user' AND pt.status='rejected'"
    ):
        removed.setdefault(r["photo_id"], set()).add(r["name"].lower())
    # people already confirmed in a photo can't also be another face in it
    confirmed_in: dict[int, set[str]] = {}
    for r in c.execute("SELECT photo_id, person FROM faces WHERE person_source='user' AND status='ok'"):
        confirmed_in.setdefault(r["photo_id"], set()).add(r["person"].lower())

    decided: dict[int, tuple] = {}
    alien = _stranger_scores(lib, M, tick) if rows else np.zeros(0, dtype=np.float32)
    top = np.full(len(rows), -1.0, dtype=np.float32)
    tagged: dict[int, set[str]] = {}
    if refs and rows:
        names, S = _scores(M, refs, tick)
        _ruled_out(lib, M, refs, names, S)
        col = {n.lower(): j for j, n in enumerate(names)}
        said_no = np.zeros(len(rows), dtype=bool)
        for i, r in enumerate(rows):
            no = _rejected(r) if r["rejected"] else ()
            said_no[i] = bool(no)
            for n in (*no, *removed.get(r["photo_id"], ()), *confirmed_in.get(r["photo_id"], ())):
                if n in col:
                    S[i, col[n]] = -1.0
        tick()
        at = np.arange(len(rows))
        firsts = S.argmax(axis=1)
        top = S[at, firsts]
        S[at, firsts] = -1.0
        second = S.max(axis=1)
        tagged = _tagged_people(c, "(person_source IS NULL OR person_source!='user')")
        for i in np.flatnonzero(top >= SUGGEST_SIM):
            r, best, s1, s2 = rows[i], int(firsts[i]), float(top[i]), float(second[i])
            if alien[i] >= max(s1 + 0.10 if s1 >= AUTO_SIM else s1, NO_AGAIN_SIM):
                continue  # more like a stranger than like them, as with a "no" (_ruled_out)
            poor = _unclear(r) and s1 < UNCLEAR_SIM  # only ever a question
            if s1 >= AUTO_SIM and s1 - s2 >= AUTO_MARGIN and not poor:
                decided[r["id"]] = (names[best], "auto", s1, r["photo_id"])
                continue
            mine = [col[n.lower()] for n in tagged.get(r["photo_id"], ()) if n.lower() in col]
            if mine and not poor:
                S[i, best] = top[i]
                j = _from_tag(S[i], mine, s1)
                if j is not None:
                    decided[r["id"]] = (names[j], "auto", float(S[i, j]), r["photo_id"])
                    continue
            if s1 >= (AUTO_SIM if said_no[i] else SUGGEST_SIM) and not r["background"]:
                decided[r["id"]] = (names[best], "suggested", s1, r["photo_id"])
    # The same stranger in another photo. Not while a name on the photo still waits for its face: that could be this one.
    strangers: dict[int, float] = {}
    same = np.flatnonzero(alien >= STRANGER_SIM)
    if len(same) and not tagged:
        tagged = _tagged_people(c, "(person_source IS NULL OR person_source!='user')")
    has_face = {k: set(v) for k, v in confirmed_in.items()}
    for name, src, _s, pid in decided.values():
        if src == "auto":
            has_face.setdefault(pid, set()).add(name.lower())
    for i in same:
        r = rows[i]
        if r["id"] in decided or r["familiar"] or alien[i] - top[i] < AUTO_MARGIN:
            continue
        if {n.lower() for n in tagged.get(r["photo_id"], ())} <= has_face.get(r["photo_id"], set()):
            strangers[r["id"]] = round(float(alien[i]), 4)
    # one person per photo: the closest face keeps the name, the others become suggestions
    best_in_photo: dict[tuple, tuple] = {}
    for fid, (name, src, s, pid) in decided.items():
        if src == "auto":
            k = (pid, name)
            if k not in best_in_photo or s > best_in_photo[k][1]:
                best_in_photo[k] = (fid, s)
    # what changed since the last match, so the family can see their corrections at work
    counts = {"auto": 0, "suggested": 0, "new_auto": 0, "new_suggested": 0, "new_strangers": 0, "dropped": 0}
    updates = []
    for r in rows:
        d = decided.get(r["id"])
        if d and d[1] == "auto" and best_in_photo[(d[3], d[0])][0] != r["id"]:
            d = None if r["background"] else (d[0], "suggested", *d[2:])
        if d:
            name, src, s, pid = d
            counts[src] += r["live"]  # faces on archived photos keep up, but nobody is told about them
            new = (name, src, round(s, 4))
        else:
            new = (None, None, strangers.get(r["id"]))
        status = "stranger" if r["id"] in strangers else "ok"
        counts["new_strangers"] += r["live"] and status != "ok" and r["status"] == "ok"
        # nearly every face matches just as it did before: writing those again would rewrite the whole catalog
        if (r["person"], r["person_source"], r["status"]) != (*new[:2], status) or new[2] is not None and abs((r["match"] or 0) - new[2]) >= SAME_MATCH:
            updates.append((*new, status, status, now(), r["id"], r["status"], r["person"], r["person_source"], r["rejected"]))
    c.commit()
    c.execute("BEGIN IMMEDIATE")
    if give_way and _edit_marks.get(lib.db_path, 0) != mark:
        c.rollback()
        return {**nothing, "superseded": True}
    c.executemany("UPDATE faces SET person=?, person_source=?, match=?, status=?, cluster_id=CASE WHEN ?='ok' THEN cluster_id END, updated_at=?"
                  " WHERE id=? AND status=? AND person IS ? AND person_source IS ? AND rejected IS ?", updates)
    c.commit()
    counts["from_tags"] = resolve_from_tags(lib, refs)
    counts["auto"] += counts["from_tags"]
    before = {r["id"]: (r["person"], r["person_source"], r["live"], r["status"]) for r in rows}
    freed = []  # recognized before, not any more: they may belong to a group
    for r in c.execute("SELECT id, person, person_source FROM faces WHERE status='ok' AND embedding IS NOT NULL"
                       " AND (person_source IS NULL OR person_source!='user')"):
        old = before.get(r["id"])
        if old is None:
            continue
        name, src = r["person"], r["person_source"]
        if src and ((old[0] or "").lower() != name.lower() or src == "auto" and old[1] != "auto"):
            counts["new_" + src] += old[2]
        elif old[1] == "auto" and src != "auto":
            counts["dropped"] += old[2]
            freed.append(r["id"])
        elif old[3] == "stranger" and src != "auto":
            freed.append(r["id"])
    # named faces leave the look-alike groups (a mere guess stays in its group)
    c.execute("UPDATE faces SET cluster_id=NULL WHERE person_source IN ('user','auto') AND cluster_id IS NOT NULL")
    c.commit()
    sync_tags(lib)
    _settle_groups(lib, refs, freed, mark)
    if _edit_marks.get(lib.db_path, 0) == mark:
        lib.meta_set(MATCH_DUE, 0)
    return counts


FROM_TAG_MIN = 0.20         # a face named from the photo's tag must look at least this much like that person


def resolve_from_tags(lib: Library, refs: dict | None = None) -> int:
    """A photo tagged with people whose faces aren't named yet: when exactly one tagged person and exactly
    one unnamed face are left over (three people tagged, two faces named, one to go), that face is them.

    The face is named automatically (``auto``), never confirmed, so it can be corrected like any match.
    It is skipped when the family said the face isn't that person, or when the person has confirmed faces
    and this one looks nothing like them (a poster, a stranger)."""
    if np is None:
        return 0
    c = lib.conn()
    refs = refs if refs is not None else _person_refs(lib)
    tagged = _tagged_people(c, "(person IS NULL OR person_source='suggested')")
    if not tagged:
        return 0
    named: dict[int, set[str]] = {}
    loose: dict[int, list] = {}
    pids = list(tagged)
    for s in range(0, len(pids), 500):
        part = pids[s:s + 500]
        for r in c.execute(
            f"SELECT id, photo_id, person, person_source, rejected, background, clear, {LIVE} AS live, embedding FROM faces f"
            f" WHERE status='ok' AND photo_id IN ({_in(part)})", part
        ):
            if r["person"] and r["person_source"] in ("user", "auto"):
                named.setdefault(r["photo_id"], set()).add(r["person"].lower())
            elif not r["person"] or r["person_source"] == "suggested":
                loose.setdefault(r["photo_id"], []).append(r)
    by_lower = {k.lower(): k for k in refs}
    n = 0
    for pid, names in tagged.items():
        left = [x for x in names if x.lower() not in named.get(pid, set())]
        faces_left = loose.get(pid, [])
        faces_left = [f for f in faces_left if not f["background"]] or faces_left  # strangers behind them don't count
        if len(left) != 1 or len(faces_left) != 1:
            continue
        who, f = left[0], faces_left[0]
        if who.lower() in _rejected(f) or several_names(who) or _unclear(f):
            continue
        sim = 0.5
        R = refs.get(by_lower.get(who.lower(), ""))
        if R is not None and len(R) and f["embedding"] is not None:
            sims = R @ _vec(f["embedding"])
            k = min(TOP_K, len(sims))
            sim = float(np.sort(sims)[-k:].mean())
            if sim < FROM_TAG_MIN:
                continue
        c.execute("UPDATE faces SET person=?, person_source='auto', match=?, cluster_id=NULL, unknown=0, updated_at=?"
                  " WHERE id=? AND status='ok' AND person IS ? AND person_source IS ? AND rejected IS ?",
                  (who, round(max(sim, 0.0), 4), now(), f["id"], f["person"], f["person_source"], f["rejected"]))
        n += f["live"]
    c.commit()
    return n


def several_names(name: str) -> bool:
    from .people import several_people

    return bool(several_people(name))


def sync_tags(lib: Library, photo_ids=None) -> dict:
    """Make People tags from faces match the faces: add new ones, drop ones no face supports.
    With ``photo_ids`` only for those photos (quick, right after the family changed a face in them)."""
    c = lib.conn()
    if photo_ids is None:
        parts = [("", "", [])]
    else:
        pids = sorted({int(p) for p in photo_ids})
        parts = [(f" AND photo_id IN ({_in(x)})", f" AND pt.photo_id IN ({_in(x)})", x)
                 for x in (pids[s:s + 500] for s in range(0, len(pids), 500))]
    want: dict[tuple, float] = {}
    have: dict[tuple, tuple] = {}  # (photo, name) -> (tag id, source, status, confidence, note) for every People tag
    for in_faces, in_tags, args in parts:
        for r in c.execute(
            "SELECT photo_id, person, person_source, match FROM faces"
            " WHERE status='ok' AND person IS NOT NULL AND person_source IN ('user','auto')" + in_faces, args
        ):
            conf = 1.0 if r["person_source"] == "user" else float(r["match"] or 0)
            k = (r["photo_id"], r["person"])
            want[k] = max(want.get(k, 0.0), conf)
        for r in c.execute(
            "SELECT pt.photo_id, pt.tag_id, pt.source, pt.status, pt.confidence, pt.note, t.name"
            " FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.grp='People'" + in_tags, args
        ):
            have[(r["photo_id"], r["name"].lower())] = (r["tag_id"], r["source"], r["status"], r["confidence"], r["note"])
    added = removed = 0
    want_l = {(pid, name.lower()) for pid, name in want}
    for k, old in have.items():
        if old[1] == "face" and k not in want_l:
            c.execute("DELETE FROM photo_tags WHERE photo_id=? AND tag_id=? AND source='face'", (k[0], old[0]))
            removed += 1
    tag_ids: dict[str, int] = {}
    for (pid, name), conf in want.items():
        old = have.get((pid, name.lower()))
        if old and old[1] != "face":
            continue  # the file, Claude or the family already tagged this person here: leave theirs
        new = ("ok", round(min(conf, 1.0), 3), "Recognized by the app" if conf < 1 else "Named by family")
        if old and old[2:] == new:
            continue  # already right: on a big library that is nearly all of them
        if name not in tag_ids:
            tag_ids[name] = lib.tag_id("People", name)
        if not old:
            added += 1
        c.execute(
            "INSERT OR REPLACE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
            " VALUES (?,?,'face',?,?,?,?)",
            (pid, tag_ids[name], new[1], new[0], new[2], now()),
        )
    c.commit()
    return {"added": added, "removed": removed}


# --------------------------------------------------------------------------- grouping
def cluster_all(lib: Library, cancel: threading.Event | None = None) -> int:
    """Group unnamed faces by look. Best-quality faces seed the groups. Returns the group count."""
    if np is None:
        return 0
    mark_background(lib)
    c = lib.conn()
    rows, X = _stream(
        c, f"SELECT id, embedding FROM faces f WHERE status='ok' AND {UNNAMED} AND solo=0 AND unknown=0 AND background=0"
        " AND embedding IS NOT NULL ORDER BY score DESC, id"
    )
    if not rows:
        c.execute("UPDATE faces SET cluster_id=NULL WHERE cluster_id IS NOT NULL")
        c.commit()
        return 0
    n = len(X)
    cap = 1024
    sums = np.zeros((cap, X.shape[1]), dtype=np.float32)
    cents = np.zeros((cap, X.shape[1]), dtype=np.float32)
    k = 0
    for i in range(n):
        if cancel is not None and i % 2000 == 0 and cancel.is_set():
            return 0
        v = X[i]
        if k:
            sims = cents[:k] @ v
            j = int(np.argmax(sims))
            if sims[j] >= GROUP_SIM:
                sums[j] += v
                cents[j] = sums[j] / np.linalg.norm(sums[j])
                continue
        if k == cap:
            cap *= 2
            sums = np.resize(sums, (cap, X.shape[1]))
            cents = np.resize(cents, (cap, X.shape[1]))
        sums[k] = v
        cents[k] = v
        k += 1
    # second pass: each face joins the group whose final centre it is closest to
    assign = np.full(n, -1, dtype=np.int64)
    for s in range(0, n, 20000):
        sims = X[s:s + 20000] @ cents[:k].T
        best = np.argmax(sims, axis=1)
        ok = sims[np.arange(len(best)), best] >= GROUP_SIM
        assign[s:s + 20000] = np.where(ok, best, -1)
    members: dict[int, list[int]] = {}
    for i, g in enumerate(assign):
        if g >= 0:
            members.setdefault(int(g), []).append(rows[i]["id"])
    groups = 0
    updates = []
    for ids in members.values():
        if len(ids) < 2:
            continue
        gid = min(ids)  # stable id: the group's oldest face
        updates.extend((gid, fid) for fid in ids)
        groups += 1
    # the groups are worked out first and written in one short transaction, so the catalog isn't locked
    # while the numbers are crunched
    c.execute("UPDATE faces SET cluster_id=NULL WHERE cluster_id IS NOT NULL")
    c.executemany("UPDATE faces SET cluster_id=? WHERE id=?", updates)
    c.commit()
    _settle_groups(lib, _person_refs(lib))
    return _group_count(c) if groups else 0


_GROUPABLE = f"f.status='ok' AND {UNNAMED} AND f.solo=0 AND f.unknown=0 AND f.background=0 AND f.embedding IS NOT NULL"


def _settle_groups(lib: Library, refs: dict[str, "np.ndarray"], freed=(), mark: int | None = None) -> None:
    """Keep the groups right after names and corrections, without grouping everything again (that takes half a minute
    on a big library). A face somebody said isn't Alex leaves a group that looks like Alex and joins the one it does
    look like; so do ``freed`` faces, which just lost a name. A group with one face left is no group."""
    c = lib.conn()
    loose = {int(i) for i in freed}
    cands = [r for r in c.execute(f"SELECT f.id, f.cluster_id, f.rejected, f.embedding FROM faces f WHERE {_GROUPABLE}"
                                  " AND f.rejected IS NOT NULL AND f.rejected!=''")]
    had = {r["id"] for r in cands}
    ids = sorted(loose - had)
    for s in range(0, len(ids), 500):
        part = ids[s:s + 500]
        cands += c.execute("SELECT f.id, f.cluster_id, f.rejected, f.embedding FROM faces f"
                           f" WHERE {_GROUPABLE} AND f.id IN ({_in(part)})", part).fetchall()
    updates = []
    if cands:
        meta, X = _stream(c, f"SELECT f.cluster_id, f.embedding FROM faces f WHERE {_GROUPABLE} AND f.cluster_id IS NOT NULL")
        if len(X):
            gids, at = np.unique(np.array([m["cluster_id"] for m in meta], dtype=np.int64), return_inverse=True)
            order = np.argsort(at, kind="stable")
            cents = np.add.reduceat(X[order], np.searchsorted(at[order], np.arange(len(gids))), axis=0)
            cents /= np.maximum(np.linalg.norm(cents, axis=1, keepdims=True), 1e-9)
            said = set().union(*(_rejected(r) for r in cands))
            names, G = _scores(cents, {n: R for n, R in refs.items() if n.lower() in said})
            like = {n.lower(): G[:, j] >= SUGGEST_SIM for j, n in enumerate(names)}
            where = {int(g): i for i, g in enumerate(gids)}
            for s in range(0, len(cands), 2000):
                jobs.breathe()
                part = cands[s:s + 2000]
                sims = _matrix(part) @ cents.T
                for r, sim in zip(part, sims):
                    for n in _rejected(r):
                        if n in like:
                            sim[like[n]] = -1.0
                    now_in = where.get(r["cluster_id"])
                    if now_in is not None and sim[now_in] > -1.0:
                        continue
                    j = int(np.argmax(sim))
                    to = int(gids[j]) if sim[j] >= GROUP_SIM else None
                    if to != r["cluster_id"]:
                        updates.append((to, r["id"], r["cluster_id"]))
    c.commit()
    c.execute("BEGIN IMMEDIATE")
    if mark is not None and _edit_marks.get(lib.db_path, 0) != mark:
        c.rollback()  # the family changed a face meanwhile: the check after that one does this
        return
    c.executemany(f"UPDATE faces AS f SET cluster_id=? WHERE id=? AND cluster_id IS ? AND {_GROUPABLE}", updates)
    _drop_lone_groups(c)
    c.commit()


# --------------------------------------------------------------------------- the job
def _set_wanted(db_path: str, value: str) -> None:
    """Remember whether face finding should carry on (running / paused) the next time the app opens, so a
    pause, closing the app or an update never loses its place. The photos already checked are kept anyway
    (face_scans), so it carries on with the next photo rather than starting over."""
    try:
        c = sqlite3.connect(db_path, timeout=30)
        try:
            with c:
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('faces_state', ?)", (value,))
        finally:
            c.close()
    except sqlite3.Error:
        pass


# after the last photo there is still a while to go, with hardly any processor use on a computer with many cores: said in words
MATCHING = "Almost done: looking for everyone you named"
GROUPING = "Almost done: putting the ones that look alike together"


class _FaceCtl(jobs.Job):
    def __init__(self, db_path: str, stop):
        super().__init__("faces", "Finding Family and Friends", stop=stop, unit="photos")
        self.db_path = db_path

    def pause(self) -> None:
        super().pause()
        _set_wanted(self.db_path, "paused")

    def resume(self) -> None:
        super().resume()
        _set_wanted(self.db_path, "running")

    def cancel(self) -> None:
        """The family pressed Stop (not the app closing, which keeps the state for next time)."""
        super().cancel()
        _set_wanted(self.db_path, "stopped")


# photos to look at: never checked, or changed since. And once more where no face was found before the app also looked at photos turned
_NEW = "(s.photo_id IS NULL OR COALESCE(s.quick_hash,'') != COALESCE(p.quick_hash,''))"
_TO_CHECK = (" FROM photos p LEFT JOIN face_scans s ON s.photo_id=p.id"
             " WHERE p.status='ok' AND (p.kind='photo' OR (p.kind='video' AND p.thumb IS NOT NULL))"
             f" AND ({_NEW} OR (s.turned=0 AND s.faces=0))")


def turned_due(lib: Library) -> bool:
    """Are there photos without a face that were never looked at lying on their side?"""
    return lib.conn().execute(f"SELECT 1{_TO_CHECK} AND NOT {_NEW} LIMIT 1").fetchone() is not None


class FaceJob:
    """Find faces in photos not checked yet, then name matches and regroup the rest."""

    ACTIVE = ("starting", "downloading", "finding", "matching", "grouping")

    def __init__(self, lib: Library, engine_factory=None, redo_all: bool = False, start_paused: bool = False,
                 refresh_only: bool = False):
        self.lib = lib
        self.refresh_only = refresh_only
        self.engine_factory = engine_factory or Engine
        self.redo_all = redo_all
        self.state = "starting"
        self.total = 0
        self.done = 0
        self.faces = 0
        self.errors = 0
        self.current = ""
        self.message = ""
        self.result: dict | None = None
        self.started = time.time()
        self.finished: float | None = None
        self._cancel = threading.Event()
        self.ctl = _FaceCtl(lib.db_path, stop=self._cancel)
        if start_paused:
            self.ctl.pause()
        self._thread = threading.Thread(target=self._work, daemon=True)

    def start(self) -> "FaceJob":
        if not self.refresh_only:  # a quick refresh isn't something to carry on after a restart
            _set_wanted(self.lib.db_path, "paused" if self.ctl.paused else "running")
        jobs.register(self.ctl)
        self._thread.start()
        return self

    def cancel(self) -> None:
        self.ctl.cancel()

    @property
    def active(self) -> bool:
        return self.state in self.ACTIVE

    def status(self) -> dict:
        return {
            "state": self.state, "total": self.total, "done": self.done, "faces": self.faces,
            "errors": self.errors, "current": self.current, "message": self.message,
            "memory_note": self.ctl.memory_note if self.active else "",
            "paused": self.ctl.paused, "eta_seconds": self.ctl.status()["eta_seconds"] if self.state == "finding" else None,
            "elapsed": round((self.finished or time.time()) - self.started, 1),
            "error_id": getattr(self, "error_id", None), "refresh_only": self.refresh_only, "result": self.result,
        }

    def _todo(self) -> list:
        c = self.lib.conn()
        return c.execute(
            "SELECT p.id, p.path, p.kind, p.thumb, p.view_turns, p.quick_hash, s.quick_hash AS scanned_hash, s.photo_id AS scanned,"
            f" NOT {_NEW} AS again{_TO_CHECK}"
            " ORDER BY p.taken_at DESC"
        ).fetchall()

    def _work(self) -> None:
        try:
            self._run()
        finally:
            self.lib.close()  # this thread's connection: an open file keeps the drive busy

    def _run(self) -> None:
        lib = self.lib
        c = lib.conn()
        try:
            if self.refresh_only:  # names and groups again, without opening a single photo
                groups_before = _group_count(c)
                self.state = "matching"
                self.ctl.note = MATCHING
                m = match_all(lib)
                self.state = "grouping"
                self.ctl.note = GROUPING
                g = cluster_all(lib, self._cancel)
                lib.meta_set(EDITS_KEY, 0)
                self.result = {"new_auto": m["new_auto"], "new_suggested": m["new_suggested"], "dropped": m["dropped"],
                               "auto": m["auto"], "groups_before": groups_before, "groups": g}
                self.message = rematch_message(m)
                self.state = "done"  # last: a page that hears it asks no more, so the result has to be there
                return
            if self.engine_factory is Engine and not all(find_model(k) for k in MODELS):
                self.state = "downloading"
                self.message = self.ctl.note = "Downloading what finds family and friends, only this once"

                def prog(name, got, total):
                    self.current = f"{got // 1_000_000} of {max(total, 1) // 1_000_000} MB"

                download_models(progress=prog)
            mark_background(lib)
            self.state = "finding"
            self.message = self.ctl.note = ""
            if self.redo_all:
                c.execute("DELETE FROM face_scans")
                c.commit()
            todo = self._todo()
            self.total = len(todo)
            lib.meta_set("faces_enabled", "1")
            engine = self.engine_factory()
            store = crop_store(lib)
            crops: list = []

            def load(r):
                if not self.ctl.wait_while_paused():
                    return r, None, None
                if r["again"] and r["thumb"]:  # no face the right way up: its preview says whether the photo has to be opened again
                    try:
                        return r, _preview(lib, r), "quick"
                    except Exception:
                        pass
                img, src = load_for_faces(lib, r)
                return r, img, src

            # reading files overlaps with finding faces; the detector itself runs on this thread. At most
            # READ_AHEAD decoded pictures wait in memory (none while memory is tight), each about 4 MB.
            pending = 0
            last_commit = time.monotonic()
            for r, img, src in jobs.prefetch(load, todo, self.ctl, workers=LOAD_WORKERS, ahead=READ_AHEAD):
                if not self.ctl.checkpoint():
                    break
                self.current = r["path"]
                found: list[Face] = []
                if src == "quick":
                    try:
                        maybe = engine.maybe_turned(img)
                    except Exception:
                        maybe = True
                    img, src = load_for_faces(lib, r) if maybe else (None, src)
                if src == "quick":
                    c.execute("UPDATE face_scans SET turned=1 WHERE photo_id=?", (r["id"],))
                elif img is not None:
                    try:
                        found = engine.analyze(img, r["path"])
                    except Exception:
                        self.errors += 1
                    finally:
                        img.close()
                else:
                    self.errors += 1
                img = None
                try:
                    if src != "quick":
                        crops.extend(self._save(r, found, src))
                except sqlite3.IntegrityError:
                    # the photo was deleted from the app while it waited its turn here: nothing to save
                    c.rollback()
                    found = []
                self.faces += len(found)
                found = []
                self.done += 1
                self.ctl.progress(self.done, self.total)
                # commit after every photo: until it does, this job holds the catalog's write lock, and anything
                # the family changes meanwhile (removing a tag, naming a face) would wait, also through a pause
                c.commit()
                pending += 1
                if pending >= 100 or time.monotonic() - last_commit >= COMMIT_EVERY:
                    last_commit = time.monotonic()
                    store.put_many(crops)  # face crops go to their own file, a few at a time
                    crops, pending = [], 0
            c.commit()
            store.put_many(crops)
            if not self._cancel.is_set():
                self._look_again(engine, store)
            if self._cancel.is_set():
                self.message, self.state = "Stopped. Start it again to carry on where it left off.", "cancelled"
                return
            self.current = ""
            self.state = "matching"
            self.ctl.note = MATCHING
            match_all(lib)
            self.state = "grouping"
            self.ctl.note = GROUPING
            cluster_all(lib, self._cancel)
            lib.meta_set(EDITS_KEY, 0)
            from . import progress

            progress.note(lib, face_groups=_group_count(lib.conn()))
            self.message = f"Checked {diag.n_of(self.done, 'photo')} and found {diag.n_of(self.faces, 'new picture')}."
            self.state = "done"
        except Exception as e:
            self.error_id = diag.record("Face finding", e)
            self.message = f"Stopped. {diag.plain(e)}"
            self.state = "error"
        finally:
            if self.state == "done" and not self.refresh_only:
                _set_wanted(self.lib.db_path, "done")
            self.current = ""
            self.finished = time.time()
            self.ctl.finish({"done": "done", "cancelled": "stopped"}.get(self.state, "failed"))

    def _look_again(self, engine, store) -> None:
        """Faces found by a version that didn't take a second look: the ones that weren't sure get it now. What isn't a face goes,
        unless somebody named it, and a face the finder sees now and didn't then is added."""
        c = self.lib.conn()
        todo = c.execute(f"SELECT p.id, p.path, p.kind, p.thumb, p.view_turns, p.quick_hash FROM photos p WHERE p.id IN (SELECT f.photo_id{_DOUBTS})"
                         " ORDER BY p.taken_at DESC").fetchall()
        if not todo:
            return
        self.ctl.note = self.message = "Taking a second look at everyone found earlier"
        self.total += len(todo)

        def load(r):
            return (r, *(load_for_faces(self.lib, r) if self.ctl.wait_while_paused() else (None, None)))

        for r, img, _src in jobs.prefetch(load, todo, self.ctl, workers=LOAD_WORKERS, ahead=READ_AHEAD):
            if not self.ctl.checkpoint():
                break
            self.current = r["path"]
            if img is not None:
                try:
                    found = engine.analyze(img, r["path"])
                except Exception:
                    self.errors += 1
                else:
                    try:
                        crops = self._second_look(r["id"], found)
                        c.commit()
                        store.put_many(crops)
                    except sqlite3.IntegrityError:  # the photo was deleted meanwhile
                        c.rollback()
                finally:
                    img.close()
            self.done += 1
            self.ctl.progress(self.done, self.total)
            c.commit()
        self.message = self.ctl.note = ""

    def _second_look(self, photo_id: int, found: list[Face]) -> list[tuple[str, bytes]]:
        c = self.lib.conn()
        old = c.execute("SELECT * FROM faces WHERE photo_id=?", (photo_id,)).fetchall()
        crops, gone = [], False
        for o in old:
            if o["by_hand"] or o["status"] == "ignored" or o["clear"] is not None or (o["score"] or 0) >= SURE_FACE:
                continue
            f = _same_spot(old=[{"x": f.box[0], "y": f.box[1], "w": f.box[2], "h": f.box[3], "face": f} for f in found],
                           box=(o["x"], o["y"], o["w"], o["h"]))
            f = f and f["face"]
            clear = (NOT_A_FACE + CLEAR) / 2 if f is None else 2.0 if f.clear is None else f.clear  # not seen now: stays, but only as a question
            if clear < NOT_A_FACE and o["person_source"] != "user" and o["status"] == "ok" and not (
                    o["person_source"] == "auto" and (o["match"] or 0) >= UNCLEAR_SIM):
                gone = True
                # not kept as "ignored": when it was a face after all, somebody can still add it
                c.execute("DELETE FROM faces WHERE id=? AND person_source IS NOT 'user' AND status='ok'", (o["id"],))
            elif f is not None and f.turns != o["turns"]:  # it was seen lying on its side: the right way up is the better look
                c.execute("UPDATE faces SET x=?, y=?, w=?, h=?, score=?, embedding=?, turns=?, clear=?, updated_at=? WHERE id=?",
                          (*f.box, f.score, f.embedding.astype(np.float32).tobytes(), f.turns, clear, now(), o["id"]))
                crops.append((str(o["id"]), f.crop))
            else:
                c.execute("UPDATE faces SET clear=? WHERE id=?", (clear, o["id"]))
        for f in found:
            if not f.poor and not any(_covers(o, f.box) for o in old):
                crops.append((str(self._insert(photo_id, f, None)), f.crop))
                self.faces += 1
        c.execute("UPDATE face_scans SET turned=1, faces=(SELECT COUNT(*) FROM faces WHERE photo_id=?) WHERE photo_id=?", (photo_id, photo_id))
        if gone or crops:
            mark_background(self.lib, [photo_id])
        return crops

    def _save(self, r, found: list[Face], src: str) -> list[tuple[str, bytes]]:
        c = self.lib.conn()
        # looked at before (the file changed, or everything is looked at again): names stay by position
        old = c.execute("SELECT * FROM faces WHERE photo_id=?", (r["id"],)).fetchall()
        pairs = [(f, _same_spot(old, f.box) or _same_turned(old, f)) for f in found]
        pairs = [(f, keep) for f, keep in pairs if not f.poor or keep and keep["person_source"] == "user"]
        kept = [keep for _, keep in pairs if keep]
        # a face the family added is one the app doesn't find by itself: it stays, unless it was cropped off
        stay = {o["id"] for o in old if o["by_hand"] and o not in kept and 0 < o["x"] + o["w"] / 2 < 1 and 0 < o["y"] + o["h"] / 2 < 1}
        c.executemany("DELETE FROM faces WHERE id=?", [(o["id"],) for o in old if o["id"] not in stay])
        out = []
        for f, keep in pairs:
            fid = self._insert(r["id"], f, keep)
            out.append((str(fid), f.crop))
        c.execute(
            "INSERT OR REPLACE INTO face_scans(photo_id, quick_hash, faces, source, scanned_at, turned) VALUES (?,?,?,?,?,1)",
            (r["id"], r["quick_hash"], len(out), src, now()),
        )
        if found:
            mark_background(self.lib, [r["id"]])
        return out


    def _insert(self, photo_id: int, f: Face, keep) -> int:
        """`keep`: the face that was at this spot, whose name and answers go on."""
        return self.lib.conn().execute(
            "INSERT INTO faces(photo_id, x, y, w, h, score, embedding, person, person_source, rejected, status,"
            " unknown, solo, match, familiar, clear, updated_at, turns) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (photo_id, *f.box, f.score, f.embedding.astype(np.float32).tobytes(),
             keep["person"] if keep and keep["person_source"] == "user" else None,
             "user" if keep and keep["person_source"] == "user" else None,
             keep["rejected"] if keep else None, keep["status"] if keep else "ok",
             keep["unknown"] if keep else 0, keep["solo"] if keep else 0,
             keep["match"] if keep and keep["status"] == "stranger" else None, keep["familiar"] if keep else 0, f.clear, now(), f.turns),
        ).lastrowid


# faces found before there was a second look, that weren't sure
_DOUBTS = (f" FROM faces f JOIN photos fp ON fp.id=f.photo_id AND fp.status='ok' WHERE f.status IN ('ok','stranger') AND f.clear IS NULL"
           f" AND f.score<{SURE_FACE} AND f.embedding IS NOT NULL AND f.by_hand=0")


def doubts_due(lib: Library) -> bool:
    """Are there faces from an older version that may not be faces?"""
    return lib.conn().execute(f"SELECT 1{_DOUBTS} LIMIT 1").fetchone() is not None


def _covers(o, box) -> bool:
    """Is there a face (a row) about here already? Also a much smaller or bigger one."""
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    ox, oy = o["x"] + o["w"] / 2, o["y"] + o["h"] / 2
    return o["x"] < cx < o["x"] + o["w"] and o["y"] < cy < o["y"] + o["h"] or box[0] < ox < box[0] + box[2] and box[1] < oy < box[1] + box[3]


def _group_count(c) -> int:
    return c.execute(f"SELECT COUNT(DISTINCT cluster_id) FROM faces f WHERE status='ok' AND {UNNAMED}"
                     f" AND cluster_id IS NOT NULL AND {LIVE}").fetchone()[0]


def rematch_message(m: dict) -> str:
    """What a re-match changed, in plain words."""
    parts = []
    if m["new_auto"]:
        parts.append(f"{diag.n_of(m['new_auto'], 'more picture')} recognized")
    if m["new_suggested"]:
        parts.append(f"{diag.n_of(m['new_suggested'], 'new guess', 'new guesses')} to check")
    if m["new_strangers"]:
        parts.append(f"{diag.n_of(m['new_strangers'], 'more picture')} set aside as strangers")
    if m["dropped"]:
        parts.append(f"{diag.n_of(m['dropped'], 'picture')} lost a name that no longer fit")
    return "Checked everyone again: " + (", ".join(parts) + "." if parts else "no names changed.")


def _same_spot(old, box):
    best, best_iou = None, 0.5
    for o in old:
        iou = _overlap((o["x"], o["y"], o["w"], o["h"]), box)
        if iou > best_iou:
            best, best_iou = o, iou
    return best


def _same_turned(old, face: Face):
    """The same face when the photo was turned since: at the spot it went to, and it has to look the same too."""
    for o in old:
        if o["embedding"] and float(_vec(o["embedding"]) @ face.embedding) >= GROUP_SIM and any(
                _overlap(turn_box((o["x"], o["y"], o["w"], o["h"]), t), face.box) > 0.5 for t in (1, 2, 3)):
            return o
    return None


def file_turned(lib: Library, photo_id: int, turns: int, before: str | None) -> None:
    """The photo's file was turned clockwise by so many quarters: its faces turn with it and keep their names, and it isn't
    checked again. `before`: what the file's quick_hash was."""
    c = lib.conn()
    for r in c.execute("SELECT id, x, y, w, h, turns FROM faces WHERE photo_id=?", (photo_id,)).fetchall():
        c.execute("UPDATE faces SET x=?, y=?, w=?, h=?, turns=? WHERE id=?",
                  (*turn_box((r["x"], r["y"], r["w"], r["h"]), turns), (r["turns"] - turns) % 4, r["id"]))
    c.execute("UPDATE face_scans SET quick_hash=(SELECT quick_hash FROM photos WHERE id=photo_id) WHERE photo_id=?"
              " AND COALESCE(quick_hash,'')=COALESCE(?,'')", (photo_id, before))
    c.commit()


def file_cropped(lib: Library, photo_id: int, box, undo: bool = False) -> None:
    """The photo's file was cropped to `box` (left, top, right, bottom as fractions), or that was undone: its faces are at another
    place in it now. One that was cropped off lies outside the photo, until its faces are looked for again."""
    x0, x1 = sorted((box[0], box[2]))
    y0, y1 = sorted((box[1], box[3]))
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return
    sql = ("UPDATE faces SET x=x*:w+:x, y=y*:h+:y, w=w*:w, h=h*:h WHERE photo_id=:id" if undo else
           "UPDATE faces SET x=(x-:x)/:w, y=(y-:y)/:h, w=w/:w, h=h/:h WHERE photo_id=:id")
    c = lib.conn()
    c.execute(sql, {"x": x0, "y": y0, "w": w, "h": h, "id": photo_id})
    c.commit()


EDITS_KEY = "faces_edits_since_rematch"


def _note_edits(lib: Library, n: int) -> None:
    """Count the faces the family named or corrected since the last full re-match (shown on the People page)."""
    try:
        lib.meta_set(EDITS_KEY, int(lib.meta_get(EDITS_KEY, "0") or 0) + n)
    except (ValueError, sqlite3.Error):
        pass


def _saved(lib: Library, ids: list[int], n: int) -> None:
    """The family's change is in the catalog: their photos' tags follow at once, the other faces are due a check."""
    c = lib.conn()
    photos = [r[0] for s in range(0, len(ids), 500)
              for r in c.execute(f"SELECT photo_id FROM faces WHERE id IN ({_in(ids[s:s + 500])})", ids[s:s + 500])]
    sync_tags(lib, photos)
    _note_edits(lib, n)
    lib.meta_set(MATCH_DUE, 1)
    _edited(lib)


def _learned(m: dict) -> dict:
    return {k: m[k] for k in ("auto", "suggested", "new_auto", "new_suggested", "new_strangers", "dropped")}


def _ids(face_ids) -> list[int]:
    return [int(i) for i in face_ids]


def _in(ids: list[int]) -> str:
    return ",".join("?" * len(ids))


def name_faces(lib: Library, face_ids, name: str, match: bool = True) -> dict:
    """"These faces are <name>." Confirms them, then looks for that person everywhere else
    (``match=False`` leaves that for later: see ``match_all``)."""
    ids = _ids(face_ids)
    name = (name or "").strip()
    if not ids or not name:
        raise ValueError("Select some pictures and type a name.")
    from .people import several_people

    if several_people(name):
        raise ValueError(f'"{name}" looks like several names. Type one name for each picture.')
    _edited(lib)
    c = lib.conn()
    existing = c.execute("SELECT name FROM tags WHERE grp='People' AND name=? COLLATE NOCASE", (name,)).fetchone()
    if existing:
        name = existing[0]  # "mom" joins "Mom"
    else:
        lib.tag_id("People", name)
    c.execute("INSERT OR IGNORE INTO people(name) VALUES (?)", (name,))
    for fid in ids:
        r = c.execute("SELECT person, person_source, rejected FROM faces WHERE id=?", (fid,)).fetchone()
        if not r:
            continue
        rej = [x for x in (r["rejected"] or "").split("\n") if x and x.lower() != name.lower()]
        # moved from someone else: it isn't them, so matching never gives it back to them
        if r["person"] and r["person"].lower() != name.lower() and r["person_source"] in ("user", "auto"):
            if r["person"].lower() not in {x.lower() for x in rej}:
                rej.append(r["person"])
        c.execute(
            "UPDATE faces SET person=?, person_source='user', match=NULL, cluster_id=NULL, solo=0, status='ok',"
            " unknown=0, rejected=?, updated_at=? WHERE id=?",
            (name, "\n".join(rej) or None, now(), fid),
        )
    # a People tag the family removed earlier from these photos comes back: they've now said it's them
    tag = lib.tag_id("People", name)
    for s in range(0, len(ids), 500):
        c.execute(
            "DELETE FROM photo_tags WHERE source='user' AND status='rejected' AND tag_id=? AND photo_id IN"
            f" (SELECT photo_id FROM faces WHERE id IN ({_in(ids[s:s + 500])}))",
            [tag] + ids[s:s + 500],
        )
    c.commit()
    _saved(lib, ids, len(ids))
    learned = _learned(match_all(lib)) if match else {}
    return {"name": name, "named": len(ids), **learned, "photos": person_photo_count(lib, name)}


def name_group(lib: Library, seen, rest, out, name: str, match: bool = True) -> dict:
    """"These are all <name>, apart from the ones I clicked." ``seen``: the faces that were on screen and left in,
    ``rest``: the others in the group, ``out``: the ones clicked away.

    What was seen is confirmed. Of the rest, only the faces that clearly belong are: one that is far from the middle of
    the group, more like a face clicked away, or a second face in the same photo stays without a name (``left``),
    so matching can judge it by all the others and the family can check it."""
    seen, out = list(dict.fromkeys(_ids(seen))), set(_ids(out))
    seen = [i for i in seen if i not in out]
    name = (name or "").strip()
    if not seen or not name:
        raise ValueError("Select some pictures and type a name.")
    from .people import several_people

    if several_people(name):
        raise ValueError(f'"{name}" looks like several names. Type one name for each picture.')
    c = lib.conn()

    def rows(ids) -> list:  # as they are now: one that got a name meanwhile isn't part of the group any more
        ids = list(ids)
        return [r for s in range(0, len(ids), 500) for r in c.execute(
            "SELECT f.id, f.photo_id, f.rejected, f.embedding FROM faces f WHERE f.status='ok' AND f.unknown=0"
            f" AND {UNNAMED} AND f.id IN ({_in(ids[s:s + 500])})", ids[s:s + 500])]

    gone = rows(out)
    known = set(seen) | out
    others = [r for r in rows(dict.fromkeys(i for i in _ids(rest) if i not in known))]
    sure = []
    if others and np is not None:
        shown = [r for r in rows(seen) if r["embedding"] is not None]
        judged = [r for r in others if r["embedding"] is not None and name.lower() not in _rejected(r)]
        if judged:
            X = _matrix(judged)
            S = _matrix(shown)
            centre = X.sum(axis=0) + S.sum(axis=0)
            fit = X @ (centre / (np.linalg.norm(centre) or 1))
            ok = fit >= SURE_FIT
            away = [r for r in gone if r["embedding"] is not None]
            if away and shown:
                no = (X @ _matrix(away).T).max(axis=1)
                ok &= ~((no >= NO_AGAIN_SIM) & (no >= (X @ S.T).max(axis=1)))
            photos = {r["photo_id"] for r in rows(seen)}
            photos |= {r[0] for r in c.execute("SELECT photo_id FROM faces WHERE person=? COLLATE NOCASE"
                                               " AND person_source='user' AND status='ok'", (name,))}
            for i in np.argsort(-fit):
                if ok[i] and judged[i]["photo_id"] not in photos:
                    photos.add(judged[i]["photo_id"])
                    sure.append(judged[i]["id"])
    if gone:
        not_person(lib, [r["id"] for r in gone], name, match=False)
    r = name_faces(lib, seen + sure, name, match)
    return {**r, "left": len(others) - len(sure), "out": len(gone)}


def not_person(lib: Library, face_ids, name: str | None = None, match: bool = True) -> dict:
    """"These faces aren't <name>" (or, for an unnamed group, "these don't belong here"). With a name, the face can
    join the group of whoever it is."""
    ids = _ids(face_ids)
    if not ids:
        raise ValueError("Select some pictures first.")
    _edited(lib)
    c = lib.conn()
    for fid in ids:
        r = c.execute("SELECT person, rejected FROM faces WHERE id=?", (fid,)).fetchone()
        if not r:
            continue
        who = name or r["person"]
        if who:
            rej = [x for x in (r["rejected"] or "").split("\n") if x]
            if who.lower() not in {x.lower() for x in rej}:
                rej.append(who)
            c.execute(
                "UPDATE faces SET person=NULL, person_source=NULL, match=NULL, rejected=?, cluster_id=NULL, solo=?,"
                " updated_at=? WHERE id=?",
                ("\n".join(rej), 0 if name else 1, now(), fid),
            )
        else:
            c.execute("UPDATE faces SET cluster_id=NULL, solo=1, updated_at=? WHERE id=?", (now(), fid))
    c.commit()
    _saved(lib, ids, len(ids))
    return {"changed": len(ids), **(_learned(match_all(lib)) if match else {})}


def confirm(lib: Library, face_ids, match: bool = True) -> dict:
    """"Yes, that's them": turn suggestions or automatic matches into confirmed faces."""
    ids = _ids(face_ids)
    _edited(lib)
    c = lib.conn()
    c.execute(
        f"UPDATE faces SET person_source='user', match=NULL, updated_at=? WHERE person IS NOT NULL AND id IN ({_in(ids)})",
        [now()] + ids,
    )
    c.commit()
    _saved(lib, ids, len(ids))
    return {"confirmed": len(ids), **(_learned(match_all(lib)) if match else {})}


def ignore(lib: Library, face_ids) -> dict:
    """Not a face at all, such as a pattern or a statue. Somebody nobody needs to name is a stranger (`set_stranger`)."""
    ids = _ids(face_ids)
    _edited(lib)
    c = lib.conn()
    c.execute(
        f"UPDATE faces SET status='ignored', person=NULL, person_source=NULL, match=NULL, cluster_id=NULL,"
        f" updated_at=? WHERE id IN ({_in(ids)})",
        [now()] + ids,
    )
    c.commit()
    # the others in the photo may have looked small only beside this one
    mark_background(lib, [r[0] for s in range(0, len(ids), 500) for r in c.execute(
        f"SELECT photo_id FROM faces WHERE id IN ({_in(ids[s:s + 500])})", ids[s:s + 500])])
    _saved(lib, ids, len(ids))
    return {"ignored": len(ids)}


def not_ignored(lib: Library, face_ids) -> dict:
    """Undo of "Not a face": back to the faces without a name, and the matching may name it again."""
    ids = _ids(face_ids)
    _edited(lib)
    c = lib.conn()
    back = [i for i in ids if c.execute("UPDATE faces SET status='ok', updated_at=? WHERE id=? AND status='ignored'", (now(), i)).rowcount]
    c.commit()
    mark_background(lib, [r[0] for i in back for r in c.execute("SELECT photo_id FROM faces WHERE id=?", (i,))])
    _saved(lib, back, len(back))
    return {"back": len(back)}


def set_unknown(lib: Library, face_ids) -> dict:
    """"Don't know them": out of the groups and the unsorted pile, into "Don't know yet", where anyone can
    still name them later. Nothing is hidden or thrown away."""
    ids = _ids(face_ids)
    if not ids:
        raise ValueError("Select some pictures first.")
    _edited(lib)
    c = lib.conn()
    c.execute(
        f"UPDATE faces SET unknown=1, cluster_id=NULL, solo=1, person=CASE WHEN person_source='suggested' THEN NULL"
        f" ELSE person END, person_source=CASE WHEN person_source='suggested' THEN NULL ELSE person_source END,"
        f" updated_at=? WHERE id IN ({_in(ids)}) AND (person IS NULL OR person_source='suggested')",
        [now()] + ids,
    )
    c.commit()
    _note_edits(lib, len(ids))
    _edited(lib)
    return {"unknown": len(ids)}


def set_stranger(lib: Library, face_ids, rest=()) -> dict:
    """"A stranger": nobody asks who this is again, and the matching sets the same stranger aside in other photos.

    ``rest``: the faces of a group nobody had on screen. The ones like those that were seen go along, but teach nothing, and
    what doesn't clearly belong stays (``left``). A face somebody named stays named."""
    ids = _ids(face_ids)
    if not ids:
        raise ValueError("Select some pictures first.")
    _edited(lib)
    c = lib.conn()
    free = f"status IN ('ok','stranger') AND {UNNAMED.replace('f.', '')}"
    changed = []
    for fid in ids:
        if c.execute(f"UPDATE faces SET status='stranger', person=NULL, person_source=NULL, match=NULL, cluster_id=NULL, familiar=0,"
                     f" updated_at=? WHERE id=? AND {free}", (now(), fid)).rowcount:
            changed.append(fid)
    more = sorted(set(_ids(rest)) - set(ids))
    others = [r for s in range(0, len(more), 500) for r in c.execute(
        f"SELECT id, embedding FROM faces WHERE status='ok' AND {UNNAMED.replace('f.', '')} AND familiar=0 AND embedding IS NOT NULL"
        f" AND id IN ({_in(more[s:s + 500])})", more[s:s + 500])]
    if others and np is not None:
        shown = [r for s in range(0, len(changed), 500) for r in c.execute(
            f"SELECT embedding FROM faces WHERE embedding IS NOT NULL AND id IN ({_in(changed[s:s + 500])})", changed[s:s + 500])]
        if shown:
            sims = (_matrix(others) @ _matrix(shown).T).max(axis=1)
            for r, sim in zip(others, sims):
                if sim >= STRANGER_SIM:
                    c.execute("UPDATE faces SET status='stranger', person=NULL, person_source=NULL, match=?, cluster_id=NULL, updated_at=? WHERE id=?",
                              (round(float(sim), 4), now(), r["id"]))
                    changed.append(r["id"])
    _drop_lone_groups(c)
    c.commit()
    _saved(lib, changed, len(changed))
    return {"strangers": len(changed), "left": len(set(ids) | set(more)) - len(changed), "ids": changed}


def not_stranger(lib: Library, face_ids) -> dict:
    """"No stranger after all", or Undo: back to the faces without a name, in a group again where they look alike."""
    ids = _ids(face_ids)
    if not ids:
        raise ValueError("Select some pictures first.")
    _edited(lib)
    c = lib.conn()
    back = []
    for fid in ids:
        if c.execute("UPDATE faces SET status='ok', match=NULL, familiar=1, updated_at=? WHERE id=? AND status='stranger'", (now(), fid)).rowcount:
            back.append(fid)
    c.commit()
    if np is not None and back:
        _settle_groups(lib, {}, back)
        _group_again(lib, back)
    _saved(lib, back, len(back))
    return {"back": len(back)}


def _group_again(lib: Library, ids: list[int]) -> None:
    """Put these faces in groups of their own by look, when no group there now took them (`cluster_all` takes half a minute)."""
    c = lib.conn()
    rows = [r for s in range(0, len(ids), 500) for r in c.execute(
        f"SELECT f.id, f.embedding FROM faces f WHERE {_GROUPABLE} AND f.cluster_id IS NULL AND f.id IN ({_in(ids[s:s + 500])})"
        " ORDER BY f.score DESC, f.id", ids[s:s + 500])]
    sums: list = []
    members: list[list[int]] = []
    for r in rows:
        v = _vec(r["embedding"])
        sims = [float(t @ v) / (float(np.linalg.norm(t)) or 1) for t in sums]
        j = int(np.argmax(sims)) if sims else -1
        if j >= 0 and sims[j] >= GROUP_SIM:
            sums[j] = sums[j] + v
            members[j].append(r["id"])
        else:
            sums.append(v)
            members.append([r["id"]])
    top = c.execute("SELECT COALESCE(MAX(cluster_id), 0) FROM faces").fetchone()[0]
    for group in members:
        if len(group) > 1:
            top += 1
            c.executemany("UPDATE faces SET cluster_id=? WHERE id=?", [(top, i) for i in group])
    c.commit()


def tag_removed(lib: Library, photo_ids, name: str, match: bool = True) -> int:
    """The family took People/<name> off these photos: the faces named <name> there aren't them either.
    They go back to the unsorted pile, remember "not <name>", and matching runs again so the faces that were
    recognized from them are checked again too. Returns how many faces changed."""
    pids = [int(p) for p in photo_ids]
    if not pids or not name:
        return 0
    c = lib.conn()
    rows = c.execute(
        f"SELECT id FROM faces WHERE person=? COLLATE NOCASE AND photo_id IN ({_in(pids)})", [name] + pids
    ).fetchall()
    if not rows:
        return 0
    not_person(lib, [r["id"] for r in rows], name, match)
    return len(rows)


def refresh(lib: Library) -> dict:
    """Name matches and regroup, without looking at any photo again (quick; the full run isn't needed)."""
    m = match_all(lib)
    g = cluster_all(lib)
    lib.meta_set(EDITS_KEY, 0)
    return {"auto": m["auto"], "suggested": m["suggested"], "from_tags": m.get("from_tags", 0), "groups": g,
            "new_auto": m["new_auto"], "new_suggested": m["new_suggested"], "new_strangers": m["new_strangers"], "dropped": m["dropped"]}


def rename_person(lib: Library, old: str, new: str) -> None:
    c = lib.conn()
    _edited(lib)
    c.execute("UPDATE faces SET person=? WHERE person=? COLLATE NOCASE", (new, old))
    c.execute("UPDATE person_refs SET person=? WHERE person=? COLLATE NOCASE", (new, old))
    for r in c.execute("SELECT id, rejected FROM faces WHERE rejected IS NOT NULL").fetchall():
        parts = [new if x.lower() == old.lower() else x for x in r["rejected"].split("\n") if x]
        c.execute("UPDATE faces SET rejected=? WHERE id=?", ("\n".join(dict.fromkeys(parts)), r["id"]))


# --------------------------------------------------------------------------- may the app look for faces, and forgetting them
ANSWER = "faces_answer"  # "yes" or "no" to "Look for faces in your photos?"; nothing until somebody answered


def agreed(lib: Library) -> bool:
    """Nobody's face is measured before somebody said yes. A library that has faces already said so by starting it."""
    return lib.meta_get("faces_enabled", "0") == "1" or lib.meta_get(ANSWER, "") == "yes"


def answer(lib: Library, yes: bool) -> None:
    lib.meta_set(ANSWER, "yes" if yes else "no")


def has_data(lib: Library) -> bool:
    c = lib.conn()
    return any(c.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("faces", "face_scans", "person_refs"))


def delete_all(lib: Library) -> dict:
    """Forget every face: the faceprints, where faces are, their small pictures, the groups and what the app recognized by
    itself. Names somebody gave stay on their photos, as tags set by hand. The caller has stopped the face finder.

    The catalog's spare copies hold the faceprints too, so they go as they do when a photo is hidden (snapshots.py)."""
    from . import snapshots

    c = lib.conn()
    _edited(lib)
    sync_tags(lib)
    c.execute("PRAGMA secure_delete = ON")
    c.execute("BEGIN IMMEDIATE")
    try:
        n = c.execute("SELECT COUNT(*) FROM faces").fetchone()[0]
        kept = c.execute("UPDATE photo_tags SET source='user', note=NULL, updated_at=? WHERE source='face' AND confidence>=1 AND status='ok'"
                         " AND EXISTS (SELECT 1 FROM faces f JOIN tags t ON t.id=photo_tags.tag_id WHERE f.photo_id=photo_tags.photo_id"
                         " AND f.person_source='user' AND f.status='ok' AND t.name=f.person COLLATE NOCASE)", (now(),)).rowcount
        gone = c.execute("DELETE FROM photo_tags WHERE source='face'").rowcount
        c.execute("DELETE FROM faces")
        c.execute("DELETE FROM face_scans")
        c.execute("DELETE FROM person_refs")
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "merge_undo" in have:  # what a merge noted about faces, to take them back
            c.execute("DELETE FROM merge_undo WHERE op IN ('face','new_face','scan','refs')")
        if "merge_differs" in have:
            c.execute("DELETE FROM merge_differs WHERE kind='face'")
        c.executemany("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)",
                      [("faces_enabled", "0"), (ANSWER, "no"), ("faces_state", ""), (MATCH_DUE, "0"), (EDITS_KEY, "0")])
        c.execute("DELETE FROM meta WHERE key=?", (BG_DONE,))
        mark = snapshots.new_mark(c)
        c.commit()
    except BaseException:
        c.rollback()
        raise
    st = crop_store(lib)
    with st.lock:
        sc = st.conn()
        sc.execute("PRAGMA secure_delete = ON")
        sc.execute("DELETE FROM tiles")
        sc.commit()
        sc.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    snapshots.drop(lib, mark)
    snapshots.drop_aside(lib.lib_dir)  # damaged catalogs hold faceprints as well, and a repair could bring them back
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # nothing of it stays behind in the catalog's second file
    return {"faces": n, "names_kept": kept, "names_gone": gone}


# --------------------------------------------------------------------------- reading
def person_photo_count(lib: Library, name: str) -> int:
    return lib.conn().execute(
        "SELECT COUNT(DISTINCT pt.photo_id) FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        " WHERE t.grp='People' AND t.name=? COLLATE NOCASE AND pt.status!='rejected'"
        " AND NOT EXISTS (SELECT 1 FROM photos lp WHERE lp.id=pt.photo_id AND lp.status IN ('missing','archived'))", (name,)
    ).fetchone()[0]


def summary(lib: Library) -> dict:
    c = lib.conn()
    r = c.execute(
        "SELECT COUNT(*) faces, SUM(person_source='user') confirmed, SUM(person_source='auto') auto,"
        f" SUM(person_source='suggested') suggested, SUM({UNNAMED} AND cluster_id IS NOT NULL) grouped,"
        f" COUNT(DISTINCT cluster_id) groups, SUM({UNNAMED} AND cluster_id IS NULL AND unknown=0 AND background=0) unsorted,"
        f" SUM({UNNAMED} AND unknown=1) unknown, SUM({UNNAMED} AND unknown=0 AND background=1) background"
        f" FROM faces f WHERE status='ok' AND {LIVE}"
    ).fetchone()
    out = {k: (r[k] or 0) for k in r.keys()}
    out["strangers"] = c.execute(f"SELECT COUNT(*) FROM faces f WHERE status='stranger' AND {LIVE}").fetchone()[0]
    out["photos_checked"] = c.execute("SELECT COUNT(*) FROM face_scans").fetchone()[0]
    out["photos_to_check"] = c.execute(f"SELECT COUNT(*){_TO_CHECK}").fetchone()[0]
    out["show_background"] = show_background(lib)
    out["enabled"] = lib.meta_get("faces_enabled", "0") == "1"
    out["agreed"] = agreed(lib)
    out["has_data"] = has_data(lib)
    from . import snapshots
    out["damaged_files"] = len(snapshots.aside_files(lib.lib_dir))
    try:
        out["edits_since_rematch"] = int(lib.meta_get(EDITS_KEY, "0") or 0)
    except ValueError:
        out["edits_since_rematch"] = 0
    return out


def _face_row(r, fit: float | None = None) -> dict:
    out = {"id": r["id"], "photo_id": r["photo_id"], "person": r["person"], "source": r["person_source"],
           "match": r["match"], "taken_at": r["taken_at"], "path": r["path"]}
    if fit is not None:
        out["fit"] = round(float(fit), 3)
    return out


def _fits(rows, centre=None) -> list[float]:
    """How alike each face is to the middle of the list (or to ``centre``): 1 = the same, under ~0.35 = someone else."""
    if np is None or not rows:
        return [None] * len(rows)
    M = _matrix(rows)
    if centre is None:
        centre = M.mean(axis=0)
    centre = centre / (np.linalg.norm(centre) or 1)
    return [float(x) for x in (M @ centre)]


def _to_show(rows) -> tuple[list, list]:
    """The faces for a group's card: clear, typical ones spread over the years, and the few most likely to be somebody
    else (least like the rest, or a second face in the same photo), so a mistake is seen before the group is named."""
    fits = _fits([r for r in rows if r["embedding"] is not None])
    fit = dict(zip((r["id"] for r in rows if r["embedding"] is not None), fits))
    rows = sorted(rows, key=lambda r: -(fit.get(r["id"]) or 0))
    if len(rows) <= SAMPLE:
        return rows, []
    seen: set[int] = set()
    odd = []
    for r in rows:
        if r["photo_id"] in seen or (fit.get(r["id"]) or 0) < SURE_FIT:
            odd.append(r)
        seen.add(r["photo_id"])
    doubts = odd[::-1][:min(DOUBTS, len(rows) - SAMPLE)]
    out = {r["id"] for r in doubts}
    good = [r for r in rows if r["id"] not in out]
    typical = good[:max(SAMPLE, len(good) // 2)]
    clear = sorted(typical, key=lambda r: (-(r["score"] or 0), r["id"]))[:SAMPLE * 5]
    clear.sort(key=lambda r: (r["taken_at"] or "9", r["id"]))
    return [clear[i * len(clear) // SAMPLE] for i in range(SAMPLE)], doubts


def group_ids(lib: Library, cluster_id: int) -> list[int]:
    """Every face in a group, however big it is."""
    return [r[0] for r in lib.conn().execute(
        f"SELECT f.id FROM faces f WHERE f.cluster_id=? AND {UNNAMED} AND f.status='ok' AND {LIVE} ORDER BY f.id", (cluster_id,))]


def groups(lib: Library, offset: int = 0, limit: int = 40) -> dict:
    """Unnamed look-alike groups, biggest first, each with a guess at who it might be, the faces to show (``sample``)
    and the ones to check (``doubts``)."""
    c = lib.conn()
    total = c.execute(
        f"SELECT COUNT(DISTINCT cluster_id) FROM faces f WHERE status='ok' AND {UNNAMED} AND cluster_id IS NOT NULL"
        f" AND {LIVE}"
    ).fetchone()[0]
    rows = c.execute(
        "SELECT cluster_id, COUNT(*) n, COUNT(DISTINCT photo_id) photos, MIN(p.taken_at) first, MAX(p.taken_at) last"
        " FROM faces f JOIN photos p ON p.id=f.photo_id"
        f" WHERE f.status='ok' AND {UNNAMED} AND f.cluster_id IS NOT NULL AND p.status NOT IN ('missing','archived')"
        " GROUP BY cluster_id ORDER BY n DESC, cluster_id LIMIT ? OFFSET ?",
        (limit, offset),
    ).fetchall()
    refs = _person_refs(lib) if np is not None else {}
    out = []
    for g in rows:
        faces = c.execute(
            "SELECT f.id, f.photo_id, f.person, f.person_source, f.match, f.embedding, f.score, p.taken_at, p.path"
            " FROM faces f JOIN photos p ON p.id=f.photo_id"
            f" WHERE f.cluster_id=? AND {UNNAMED} AND f.status='ok' AND p.status NOT IN ('missing','archived')"
            " ORDER BY f.score DESC",
            (g["cluster_id"],),
        ).fetchall()
        guess = None
        if refs and faces:
            cent = _matrix(faces).mean(axis=0)
            cent = cent / (np.linalg.norm(cent) or 1)
            names, S = _scores(cent[None, :], refs)
            j = int(np.argmax(S[0]))
            if S[0][j] >= SUGGEST_SIM:
                guess = {"name": names[j], "match": round(float(S[0][j]), 3)}
        sample, doubts = _to_show(faces)
        out.append({"id": g["cluster_id"], "faces": g["n"], "photos": g["photos"], "first": g["first"],
                    "last": g["last"], "guess": guess, "sample": [_face_row(f) for f in sample],
                    "doubts": [_face_row(f) for f in doubts]})
    return {"total": total, "offset": offset, "groups": out}


def group_faces(lib: Library, cluster_id: int) -> list[dict]:
    """A group's faces, the most alike first: the ones that don't belong gather at the end."""
    rows = lib.conn().execute(
        "SELECT f.id, f.photo_id, f.person, f.person_source, f.match, p.taken_at, p.path, f.embedding"
        " FROM faces f JOIN photos p ON p.id=f.photo_id"
        f" WHERE f.cluster_id=? AND {UNNAMED} AND f.status='ok' AND p.status NOT IN ('missing','archived')"
        " ORDER BY p.taken_at, f.id LIMIT 3000",
        (cluster_id,),
    ).fetchall()
    fits = _fits(rows)
    out = [_face_row(r, fit) for r, fit in zip(rows, fits)]
    out.sort(key=lambda f: -(f.get("fit") or 0))
    return out


ALIKE_SIM = 0.45            # "looks like" for counting and picking look-alikes among unnamed faces
ALIKE_POOL = 30000          # unnamed faces compared when counting look-alikes


def _tag_hints(c, photo_ids) -> dict[int, list[str]]:
    """People a photo is tagged with whose face there isn't named yet: a hint for whose face this is."""
    pids = sorted(set(photo_ids))
    out: dict[int, list[str]] = {}
    for s in range(0, len(pids), 500):
        part = pids[s:s + 500]
        for r in c.execute(
            "SELECT pt.photo_id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
            f" WHERE t.grp='People' AND pt.status!='rejected' AND pt.photo_id IN ({_in(part)})"
            " AND NOT EXISTS (SELECT 1 FROM faces f WHERE f.photo_id=pt.photo_id AND f.status='ok'"
            " AND f.person=t.name COLLATE NOCASE AND f.person_source IN ('user','auto'))", part
        ):
            out.setdefault(r["photo_id"], []).append(r["name"])
    return out


def unsorted_faces(lib: Library, offset: int = 0, limit: int = 200, unknown: bool = False,
                   background: bool = False, strangers: bool = False) -> dict:
    """Faces that belong to no group and no name yet, the ones with the most look-alikes first (the people
    who turn up most often), then the clearest. ``unknown`` lists the "Don't know yet" pile instead, ``background`` the people in the background,
    ``strangers`` the ones set aside as strangers, by hand or because they look like one (``auto``)."""
    c = lib.conn()
    where = (f"f.status='stranger' AND {LIVE}" if strangers
             else f"f.status='ok' AND {UNNAMED} AND f.unknown=1 AND {LIVE}" if unknown
             else f"f.status='ok' AND {UNNAMED} AND f.cluster_id IS NULL AND f.unknown=0"
             f" AND f.background={int(background)} AND {LIVE}")
    rows, M = _stream(
        c, f"SELECT f.id, f.photo_id, f.person, f.person_source, f.match, f.score, p.taken_at, p.path, f.embedding"
        f" FROM faces f JOIN photos p ON p.id=f.photo_id WHERE {where} AND f.embedding IS NOT NULL"
        f" ORDER BY f.score DESC, f.id LIMIT {ALIKE_POOL}"
    )
    total = c.execute(f"SELECT COUNT(*) FROM faces f WHERE {where}").fetchone()[0]
    alike = np.zeros(len(rows), dtype=np.int64) if np is not None else [0] * len(rows)
    if np is not None and len(rows) > 1:
        for s in range(0, len(rows), 1000):
            alike[s:s + 1000] = ((M[s:s + 1000] @ M.T) >= ALIKE_SIM).sum(axis=1) - 1
    order = sorted(range(len(rows)), key=lambda i: (-int(alike[i]), -(rows[i]["score"] or 0), rows[i]["id"]))
    page = order[offset:offset + limit]
    hints = _tag_hints(c, [rows[i]["photo_id"] for i in page])
    out = []
    for i in page:
        f = _face_row(rows[i])
        f["tagged"] = hints.get(rows[i]["photo_id"], [])
        if strangers:
            f["auto"] = f["match"] is not None
        else:  # `alike` lists faces still without a name
            f["alike"] = int(alike[i])
        out.append(f)
    return {"total": total, "offset": offset, "faces": out}


def alike(lib: Library, face_id: int, limit: int = 300) -> list[int]:
    """Unnamed faces (unsorted or "don't know yet") that look like this one, the most alike first."""
    if np is None:
        return []
    c = lib.conn()
    me = c.execute("SELECT embedding, background FROM faces WHERE id=?", (int(face_id),)).fetchone()
    if not me or me["embedding"] is None:
        return []
    rows, M = _stream(c, f"SELECT f.id, f.embedding FROM faces f WHERE f.status='ok' AND {UNNAMED}"
                         f" AND f.cluster_id IS NULL AND f.embedding IS NOT NULL"
                         f" AND (f.background=0 OR f.background={int(me['background'])}) AND {LIVE}")
    if not rows:
        return []
    sims = M @ _vec(me["embedding"])
    idx = [int(i) for i in np.argsort(-sims) if sims[i] >= ALIKE_SIM][:limit]
    return [rows[i]["id"] for i in idx]


def alike_faces(lib: Library, face_id: int, limit: int = 300) -> list[dict]:
    """The clicked face and the unnamed faces that look like it, to check them one by one (the ×96 on a face).
    ``fit`` is how alike each one is to the clicked face."""
    ids = alike(lib, face_id, limit)
    if int(face_id) not in ids:
        ids = [int(face_id)] + ids
    c = lib.conn()
    rows = c.execute(
        "SELECT f.id, f.photo_id, f.person, f.person_source, f.match, p.taken_at, p.path, f.embedding"
        f" FROM faces f JOIN photos p ON p.id=f.photo_id WHERE f.id IN ({_in(ids)})", ids
    ).fetchall()
    me = next((r for r in rows if r["id"] == int(face_id)), None)
    hints = _tag_hints(c, [r["photo_id"] for r in rows])
    out = []
    for r in rows:
        fit = None
        if np is not None and me is not None and r["embedding"] is not None and me["embedding"] is not None:
            fit = float(_vec(r["embedding"]) @ _vec(me["embedding"]))
        f = _face_row(r, fit)
        f["tagged"] = hints.get(r["photo_id"], [])
        out.append(f)
    out.sort(key=lambda f: -(f.get("fit") if f.get("fit") is not None else -2))
    return out


def person_faces(lib: Library, name: str, limit: int = 1500) -> dict:
    """A person's faces: guesses to check first, then automatic matches, then confirmed. Each has ``fit``,
    how alike it is to the person's faces overall, so the mistakes can be sorted to the top."""
    c = lib.conn()
    out = {}
    lists = {}
    for src, order in (("suggested", "f.match DESC"), ("auto", "f.match ASC"), ("user", "p.taken_at")):
        lists[src] = c.execute(
            "SELECT f.id, f.photo_id, f.person, f.person_source, f.match, p.taken_at, p.path, f.embedding"
            " FROM faces f JOIN photos p ON p.id=f.photo_id"
            f" WHERE f.person=? COLLATE NOCASE AND f.person_source=? AND f.status='ok'"
            f" AND p.status NOT IN ('missing','archived') ORDER BY {order} LIMIT ?",
            (name, src, limit),
        ).fetchall()
    centre = None
    if np is not None:
        base = lists["user"] or lists["auto"]
        if base:
            centre = _matrix(base).mean(axis=0)
    for src, rows in lists.items():
        fits = _fits(rows, centre) if centre is not None else [None] * len(rows)
        out[src] = [_face_row(r, fit) for r, fit in zip(rows, fits)]
    return out


def people_faces(lib: Library) -> dict[str, dict]:
    """Per person: a face to show, and how many faces are confirmed / automatic / to check."""
    c = lib.conn()
    out: dict[str, dict] = {}
    for r in c.execute(
        "SELECT person, SUM(person_source='user') confirmed, SUM(person_source='auto') auto,"
        f" SUM(person_source='suggested') suggested FROM faces f WHERE status='ok' AND person IS NOT NULL AND {LIVE}"
        " GROUP BY person"
    ):
        out[r["person"].lower()] = {"confirmed": r["confirmed"] or 0, "auto": r["auto"] or 0,
                                    "suggested": r["suggested"] or 0, "face_id": None}
    for r in c.execute(
        f"SELECT person, id FROM faces f WHERE status='ok' AND person_source='user' AND {LIVE} ORDER BY score DESC, id"
    ):
        p = out.get(r["person"].lower())
        if p is not None and p["face_id"] is None:
            p["face_id"] = r["id"]
    return out


def photo_faces(lib: Library, photo_id: int) -> list[dict]:
    """The faces in a photo from left to right, with their places in it the way it is shown."""
    rows = lib.conn().execute(
        "SELECT f.id, f.x, f.y, f.w, f.h, f.person, f.person_source, f.match, f.unknown, f.background, f.status='stranger' AS stranger, p.view_turns"
        " FROM faces f JOIN photos p ON p.id=f.photo_id WHERE f.photo_id=? AND f.status IN ('ok','stranger')",
        (photo_id,),
    ).fetchall()
    out = []
    for r in rows:
        f = dict(r)
        f["x"], f["y"], f["w"], f["h"] = turn_box((r["x"], r["y"], r["w"], r["h"]), f.pop("view_turns") or 0)
        out.append(f)
    return sorted(out, key=lambda f: f["x"])


# --------------------------------------------------------------------------- "Find face": somebody is tagged, but the app found no face
def without_face(lib: Library, photo_id: int) -> list[str]:
    """People tagged on a photo that was looked at, whose face the app didn't find in it."""
    c = lib.conn()
    if np is None or not agreed(lib) or not c.execute("SELECT 1 FROM face_scans WHERE photo_id=?", (photo_id,)).fetchone():
        return []
    have = {r[0].lower() for r in c.execute("SELECT person FROM faces WHERE photo_id=? AND status='ok' AND person IS NOT NULL", (photo_id,))}
    return [r[0] for r in c.execute("SELECT t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=? AND t.grp='People'"
                                    " AND pt.status='ok' ORDER BY t.name", (photo_id,)) if r[0].lower() not in have and not several_names(r[0])]


def _to_look_at(lib: Library, photo_id: int):
    if not agreed(lib) or not all(find_model(k) for k in MODELS):
        raise ValueError("Press Find family and friends on the Family and friends page first.")
    r = lib.conn().execute("SELECT id, path, kind, thumb, view_turns, width, height FROM photos WHERE id=? AND kind='photo'"
                           " AND status!='missing'", (photo_id,)).fetchone()
    img = load_for_faces(lib, r, CLOSER_SIDE)[0] if r else None
    if img is None:
        raise ValueError("This photo couldn't be opened. Is the drive connected?")
    return r, img


def _row_box(r) -> tuple:
    return r["x"], r["y"], r["w"], r["h"]


def look_closer(lib: Library, photo_id: int, name: str, engine=None) -> dict:
    """Where `name`'s face may be in this photo, to ask about: `boxes` as the photo is shown, the likeliest first. `likely`: the
    first one looks like them. Nothing is saved."""
    r, img = _to_look_at(lib, photo_id)
    c = lib.conn()
    found = [(f.box, f.embedding) for f in (engine or Engine()).look_closer(img)]
    for o in c.execute("SELECT * FROM faces WHERE photo_id=?", (photo_id,)).fetchall():
        found = [f for f in found if _overlap(f[0], _row_box(o)) <= 0.3]
        if o["status"] == "ok" and (not o["person"] or o["person_source"] == "suggested") and name.lower() not in _rejected(o):
            found.insert(0, (_row_box(o), _vec(o["embedding"]) if o["embedding"] else None))  # found before, nobody said who it is
    refs = c.execute("SELECT embedding FROM faces WHERE person=? COLLATE NOCASE AND person_source='user' AND status='ok'"
                     " AND embedding IS NOT NULL ORDER BY id DESC LIMIT ?", (name, MAX_REFS)).fetchall()
    likely = False
    if refs and found:
        R = _matrix(refs)
        like = [float(np.sort(R @ e)[-TOP_K:].mean()) if e is not None else -1.0 for _, e in found]
        order = sorted(range(len(found)), key=lambda i: -like[i])
        likely = like[order[0]] >= SUGGEST_SIM
        if likely:
            found = [found[i] for i in order]
    return {"boxes": [dict(zip("xywh", turn_box(b, r["view_turns"] or 0))) for b, _ in found[:8]], "likely": likely}


def add_face(lib: Library, photo_id: int, name: str, box, engine=None) -> dict:
    """"Here is `name`'s face": the box they said yes to or drew, as the photo is shown. The app learns from it when it can make
    the face out there too; otherwise it's only kept with the photo."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Type a name.")
    if several_names(name):
        raise ValueError(f'"{name}" looks like several names. Type one name for each picture.')
    try:
        x, y, w, h = (float(box[k]) for k in "xywh")
    except (TypeError, KeyError, ValueError):
        raise ValueError("Draw a box around their head first.")
    if not np.isfinite((x, y, w, h)).all():
        raise ValueError("Draw a box around their head first.")
    x0, y0, x1, y1 = max(0.0, x), max(0.0, y), min(1.0, x + w), min(1.0, y + h)
    if not (x1 - x0 >= 0.004 and y1 - y0 >= 0.004):
        raise ValueError("Draw a box around their head first.")
    r, img = _to_look_at(lib, photo_id)
    shown = r["view_turns"] or 0
    want = turn_box((x0, y0, x1 - x0, y1 - y0), -shown)
    c = lib.conn()
    rows = c.execute("SELECT * FROM faces WHERE photo_id=?", (photo_id,)).fetchall()
    here = _same_spot(rows, want)
    if here and here["status"] == "ok" and here["person_source"] == "user" and here["person"].lower() != name.lower():
        raise ValueError(f"That's already named {here['person']}.")
    if here:
        return {**name_faces(lib, [here["id"]], name, match=False), "face_id": here["id"], "added": False}
    inside = [f for f in (engine or Engine()).look_closer(img) if _overlap(f.box, want) > 0.3
              or want[0] < f.box[0] + f.box[2] / 2 < want[0] + want[2] and want[1] < f.box[1] + f.box[3] / 2 < want[1] + want[3]]
    inside = [f for f in inside if not any(_overlap(f.box, _row_box(o)) > 0.3 for o in rows)]
    if inside:
        f = max(inside, key=lambda f: (_overlap(f.box, want), f.score))
        W, H = img.size
        if min(f.box[2] * W, f.box[3] * H) < MIN_FACE_PX:
            f.embedding = None  # too small to know somebody by
    else:
        up = turn_image(img, shown)
        W, H = up.size
        f = Face(want, None, None, crop_jpeg(up, x0 * W, y0 * H, (x1 - x0) * W, (y1 - y0) * H), shown)
    fid = c.execute("INSERT INTO faces(photo_id, x, y, w, h, score, embedding, turns, by_hand, updated_at) VALUES (?,?,?,?,?,?,?,?,1,?)",
                    (photo_id, *f.box, f.score, None if f.embedding is None else f.embedding.astype(np.float32).tobytes(), f.turns, now())).lastrowid
    c.commit()
    crop_store(lib).put(str(fid), f.crop)
    out = name_faces(lib, [fid], name, match=False)
    mark_background(lib, [photo_id])
    return {**out, "face_id": fid, "added": True}


def remove_added(lib: Library, face_id: int) -> dict:
    """Undo for `add_face`: only a face the family added goes. Their name tag stays if it was there before."""
    c = lib.conn()
    r = c.execute("SELECT photo_id FROM faces WHERE id=? AND by_hand=1", (face_id,)).fetchone()
    if not r:
        raise ValueError("That picture isn't there any more.")
    _edited(lib)
    # an empty row stays: a number used again for another face would show this one's picture, which the page keeps for days
    c.execute("UPDATE faces SET status='ignored', by_hand=0, person=NULL, person_source=NULL, embedding=NULL, x=0, y=0, w=0, h=0,"
              " updated_at=? WHERE id=?", (now(), face_id))
    c.commit()
    st = crop_store(lib)
    with st.lock:
        st.conn().execute("DELETE FROM tiles WHERE key=?", (str(face_id),))
        st.conn().commit()
    sync_tags(lib, [r["photo_id"]])
    mark_background(lib, [r["photo_id"]])
    _note_edits(lib, 1)
    lib.meta_set(MATCH_DUE, 1)
    _edited(lib)
    return {"removed": True}
