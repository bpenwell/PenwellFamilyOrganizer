"""Faces: find them, group look-alikes, and spread a name the family gives to every photo.

How it works

1. **Find.** A background job opens each photo (the original, decoded at about 1280 px; the
   512 px preview for videos and when the original can't be read), finds faces with OpenCV's
   YuNet detector and turns each face into a 128-number "faceprint" with SFace. A small crop
   of every face is kept in ``_PhotoLibrary/faces.sqlite`` for the People tab.
2. **Group.** Faces nobody has named yet are grouped by how alike their faceprints are. Groups
   will have mistakes; the family removes the wrong faces when they name a group.
3. **Name.** Naming a group (or single faces) marks those faces as confirmed for that person.
4. **Spread.** Every other face in the library is compared with each person's confirmed faces.
   Close matches are named automatically and tagged ``People/<name>`` (``photo_tags.source =
   'face'``), so search finds them. Near misses become suggestions to confirm on the People tab.

Rules kept here

* A face the family named (``person_source = 'user'``) is never renamed by matching.
* "Not this person" is remembered per face (``rejected``), and removing a People tag from a photo
  by hand stops faces in that photo from being matched to that person again.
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
from .catalog import Library, now

try:  # optional: the app still runs without face support
    import numpy as np
except Exception:  # pragma: no cover - depends on the install
    np = None
try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None


# --------------------------------------------------------------------------- tuning
DETECT_SIDE = 1280          # longest side the detector sees
MIN_FACE_PX = 28            # smaller faces make poor faceprints
MIN_SCORE = 0.82            # detector confidence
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
SAMPLE = 12                 # faces shown on each group card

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
    solo INTEGER NOT NULL DEFAULT 0,    -- taken out of a group by hand; not regrouped
    status TEXT NOT NULL DEFAULT 'ok',  -- ok | ignored (not a face)
    unknown INTEGER NOT NULL DEFAULT 0, -- "don't know them" yet: out of the groups, still nameable later
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_faces_photo ON faces(photo_id);
CREATE INDEX IF NOT EXISTS ix_faces_cluster ON faces(cluster_id);
CREATE INDEX IF NOT EXISTS ix_faces_person ON faces(person);
CREATE TABLE IF NOT EXISTS face_scans (
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
    quick_hash TEXT,
    faces INTEGER,
    source TEXT,                        -- original | preview | none
    scanned_at TEXT
);
"""


def ensure_schema(c) -> None:
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(faces)")}
    if "unknown" not in cols:  # "Don't know them" pile (v2.3)
        c.execute("ALTER TABLE faces ADD COLUMN unknown INTEGER NOT NULL DEFAULT 0")
    c.commit()


def support() -> dict:
    """Can this install find faces? Missing models can be fetched; missing libraries can't."""
    if np is None or cv2 is None:
        return {"ok": False, "reason": "Face finding isn't included in this copy of the app."}
    if not (hasattr(cv2, "FaceDetectorYN") and hasattr(cv2, "FaceRecognizerSF")):
        return {"ok": False, "reason": "This copy of the app can't find faces."}
    missing = [k for k in MODELS if not find_model(k)]
    return {"ok": True, "models_ready": not missing}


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


def download_models(dest: str | None = None, progress=None) -> None:
    """Fetch the two face models (about 39 MB) once. They're checked against known fingerprints."""
    explicit = dest is not None
    dest = dest or os.path.join(paths.app_data_dir(), "models")
    os.makedirs(dest, exist_ok=True)
    for kind, (name, sha, url) in MODELS.items():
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
            raise RuntimeError("The face finder didn't download properly. Try again later.")
        os.replace(tmp, out)


# --------------------------------------------------------------------------- engine
class Face:
    __slots__ = ("box", "score", "embedding", "crop")

    def __init__(self, box, score, embedding, crop):
        self.box = box              # (x, y, w, h) fractions
        self.score = score
        self.embedding = embedding  # np.float32[128], unit length
        self.crop = crop            # JPEG bytes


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
            raise RuntimeError("The face finder isn't downloaded yet.")
        self.det = cv2.FaceDetectorYN.create(det, "", (320, 320), MIN_SCORE, 0.3, 5000)
        self.rec = cv2.FaceRecognizerSF.create(rec, "")

    def analyze(self, img: Image.Image, hint: str = "") -> list[Face]:
        img = img.convert("RGB")
        scale = 1.0
        if max(img.size) > DETECT_SIDE:
            scale = DETECT_SIDE / max(img.size)
            img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                             Image.Resampling.BILINEAR)
        W, H = img.size
        bgr = np.ascontiguousarray(np.asarray(img)[:, :, ::-1])
        self.det.setInputSize((W, H))
        _, found = self.det.detect(bgr)
        out: list[Face] = []
        if found is None:
            return out
        for row in found:
            x, y, w, h = (float(v) for v in row[:4])
            if min(w, h) < MIN_FACE_PX or float(row[-1]) < MIN_SCORE:
                continue
            aligned = self.rec.alignCrop(bgr, row)
            feat = self.rec.feature(aligned).reshape(-1).astype(np.float32)
            n = float(np.linalg.norm(feat))
            if n <= 0:
                continue
            x0, y0 = max(0.0, x), max(0.0, y)
            box = (x0 / W, y0 / H, min(w, W - x0) / W, min(h, H - y0) / H)
            out.append(Face(box, float(row[-1]), feat / n, crop_jpeg(img, x, y, w, h)))
        return out


def _cap_opencv_threads():
    def cap(_pct=None) -> None:
        if cv2 is not None:
            try:
                cv2.setNumThreads(jobs.threads_for_program())
            except Exception:
                pass

    cap._faces = True
    cap()
    return cap


def load_for_faces(lib: Library, row) -> tuple[Image.Image | None, str]:
    """The photo, upright, at about detector size. Falls back to the 512 px preview."""
    if row["kind"] == "photo":
        try:
            with Image.open(lib.abs_path(row["path"])) as im:
                try:
                    im.draft("RGB", (DETECT_SIDE, DETECT_SIDE))
                except Exception:
                    pass
                im = ImageOps.exif_transpose(im)
                im.thumbnail((DETECT_SIDE, DETECT_SIDE), Image.Resampling.BILINEAR)
                return im.convert("RGB"), "original"
        except Exception:
            pass
    if row["thumb"]:
        try:
            with Image.open(os.path.join(lib.lib_dir, *row["thumb"].split("/"))) as im:
                return im.convert("RGB"), "preview"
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
        "SELECT f.x, f.y, f.w, f.h, p.thumb FROM faces f JOIN photos p ON p.id=f.photo_id WHERE f.id=?", (face_id,)
    ).fetchone()
    if not r or not r["thumb"]:
        return None
    try:
        with Image.open(os.path.join(lib.lib_dir, *r["thumb"].split("/"))) as im:
            W, H = im.size
            data = crop_jpeg(im.convert("RGB"), r["x"] * W, r["y"] * H, r["w"] * W, r["h"] * H)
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


def _person_refs(lib: Library) -> dict[str, "np.ndarray"]:
    """Each person's confirmed faceprints, at most MAX_REFS spread evenly over the years."""
    rows = lib.conn().execute(
        "SELECT f.person, f.embedding FROM faces f JOIN photos p ON p.id=f.photo_id"
        " WHERE f.person_source='user' AND f.status='ok' AND f.embedding IS NOT NULL"
        " ORDER BY f.person, p.taken_at"
    ).fetchall()
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r["person"], []).append(r)
    out = {}
    for name, lst in by.items():
        if len(lst) > MAX_REFS:
            step = len(lst) / MAX_REFS
            lst = [lst[int(i * step)] for i in range(MAX_REFS)]
        out[name] = _matrix(lst)
    return out


def _scores(cands: "np.ndarray", refs: dict[str, "np.ndarray"]) -> tuple[list[str], "np.ndarray"]:
    """cands x people: mean similarity to each person's TOP_K closest confirmed faces."""
    names = sorted(refs)
    out = np.full((len(cands), len(names)), -1.0, dtype=np.float32)
    for j, name in enumerate(names):
        R = refs[name]
        k = min(TOP_K, len(R))
        for s in range(0, len(cands), 20000):
            sims = cands[s:s + 20000] @ R.T
            if k < sims.shape[1]:
                sims = np.partition(sims, -k, axis=1)[:, -k:]
            out[s:s + 20000, j] = sims.mean(axis=1)
    return names, out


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
    return lib.meta_get(MATCH_DUE, "0") == "1"


def match_all(lib: Library, give_way: bool = False) -> dict:
    """Compare every face nobody named by hand with each person's confirmed faces.

    It takes seconds on a big library, so the page saves each change first (``match=False`` below) and asks for
    this once after the last one. The family can change more faces meanwhile: with ``give_way`` it then stops
    before writing anything (``superseded``), and a face they changed is never written over either way."""
    nothing = {"auto": 0, "suggested": 0, "new_auto": 0, "new_suggested": 0, "dropped": 0, "from_tags": 0}
    if np is None:
        return nothing
    c = lib.conn()
    mark = _edit_marks.get(lib.db_path, 0)
    refs = _person_refs(lib)
    rows, M = _stream(
        c, "SELECT id, photo_id, person, person_source, match, rejected, embedding FROM faces"
        " WHERE status='ok' AND embedding IS NOT NULL AND (person_source IS NULL OR person_source!='user')"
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
    if refs and rows:
        names, S = _scores(M, refs)
        lower = [n.lower() for n in names]
        for i, r in enumerate(rows):
            no = _rejected(r) | removed.get(r["photo_id"], set()) | confirmed_in.get(r["photo_id"], set())
            sc = S[i].copy()
            for j, n in enumerate(lower):
                if n in no:
                    sc[j] = -1.0
            order = np.argsort(-sc)
            best = int(order[0])
            s1 = float(sc[best])
            s2 = float(sc[order[1]]) if len(order) > 1 else -1.0
            if s1 >= AUTO_SIM and s1 - s2 >= AUTO_MARGIN:
                decided[r["id"]] = (names[best], "auto", s1, r["photo_id"])
            elif s1 >= SUGGEST_SIM:
                decided[r["id"]] = (names[best], "suggested", s1, r["photo_id"])
    # one person per photo: the closest face keeps the name, the others become suggestions
    best_in_photo: dict[tuple, tuple] = {}
    for fid, (name, src, s, pid) in decided.items():
        if src == "auto":
            k = (pid, name)
            if k not in best_in_photo or s > best_in_photo[k][1]:
                best_in_photo[k] = (fid, s)
    # what changed since the last match, so the family can see their corrections at work
    counts = {"auto": 0, "suggested": 0, "new_auto": 0, "new_suggested": 0, "dropped": 0}
    updates = []
    for r in rows:
        d = decided.get(r["id"])
        if d:
            name, src, s, pid = d
            if src == "auto" and best_in_photo[(pid, name)][0] != r["id"]:
                src = "suggested"
            counts[src] += 1
            new = (name, src, round(s, 4))
        else:
            new = (None, None, None)
        # nearly every face matches just as it did before: writing those again would rewrite the whole catalog
        if (r["person"], r["person_source"]) != new[:2] or d and abs((r["match"] or 0) - new[2]) >= SAME_MATCH:
            updates.append(new + (now(), r["id"], r["person"], r["person_source"], r["rejected"]))
    c.commit()
    c.execute("BEGIN IMMEDIATE")
    if give_way and _edit_marks.get(lib.db_path, 0) != mark:
        c.rollback()
        return {**nothing, "superseded": True}
    c.executemany("UPDATE faces SET person=?, person_source=?, match=?, updated_at=? WHERE id=?"
                  " AND status='ok' AND person IS ? AND person_source IS ? AND rejected IS ?", updates)
    c.commit()
    counts["from_tags"] = resolve_from_tags(lib, refs)
    counts["auto"] += counts["from_tags"]
    before = {r["id"]: (r["person"], r["person_source"]) for r in rows}
    for r in c.execute("SELECT id, person, person_source FROM faces WHERE status='ok' AND embedding IS NOT NULL"
                       " AND (person_source IS NULL OR person_source!='user')"):
        old = before.get(r["id"])
        if old is None:
            continue
        name, src = r["person"], r["person_source"]
        if src and ((old[0] or "").lower() != name.lower() or src == "auto" and old[1] != "auto"):
            counts["new_" + src] += 1
        elif old[1] == "auto" and src != "auto":
            counts["dropped"] += 1
    # named faces leave the look-alike groups (a mere guess stays in its group)
    c.execute("UPDATE faces SET cluster_id=NULL WHERE person_source IN ('user','auto') AND cluster_id IS NOT NULL")
    c.commit()
    sync_tags(lib)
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
    tagged: dict[int, set[str]] = {}
    for r in c.execute(
        "SELECT pt.photo_id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        " WHERE t.grp='People' AND pt.status='ok' AND pt.source!='face'"
        " AND pt.photo_id IN (SELECT photo_id FROM faces WHERE status='ok'"
        " AND (person IS NULL OR person_source='suggested'))"
    ):
        tagged.setdefault(r["photo_id"], set()).add(r["name"])
    if not tagged:
        return 0
    named: dict[int, set[str]] = {}
    loose: dict[int, list] = {}
    pids = list(tagged)
    for s in range(0, len(pids), 500):
        part = pids[s:s + 500]
        for r in c.execute(
            "SELECT id, photo_id, person, person_source, rejected, embedding FROM faces"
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
        if len(left) != 1 or len(faces_left) != 1:
            continue
        who, f = left[0], faces_left[0]
        if who.lower() in _rejected(f) or several_names(who):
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
        n += 1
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
        new = ("ok", round(min(conf, 1.0), 3), "Recognized face" if conf < 1 else "Face named by family")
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
    c = lib.conn()
    rows, X = _stream(
        c, f"SELECT id, embedding FROM faces f WHERE status='ok' AND {UNNAMED} AND solo=0 AND unknown=0"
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
    return groups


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


class _FaceCtl(jobs.Job):
    def __init__(self, db_path: str, stop):
        super().__init__("faces", "Finding faces", stop=stop, unit="photos")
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
            "SELECT p.id, p.path, p.kind, p.thumb, p.quick_hash, s.quick_hash AS scanned_hash, s.photo_id AS scanned"
            " FROM photos p LEFT JOIN face_scans s ON s.photo_id=p.id"
            " WHERE p.status='ok' AND (p.kind='photo' OR (p.kind='video' AND p.thumb IS NOT NULL))"
            " AND (s.photo_id IS NULL OR COALESCE(s.quick_hash,'') != COALESCE(p.quick_hash,''))"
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
                m = match_all(lib)
                self.state = "grouping"
                g = cluster_all(lib, self._cancel)
                lib.meta_set(EDITS_KEY, 0)
                self.result = {"new_auto": m["new_auto"], "new_suggested": m["new_suggested"], "dropped": m["dropped"],
                               "auto": m["auto"], "groups_before": groups_before, "groups": g}
                self.message = rematch_message(m, groups_before, g)
                self.state = "done"  # last: a page that sees it stops asking, so the result has to be there
                return
            if self.engine_factory is Engine and not all(find_model(k) for k in MODELS):
                self.state = "downloading"
                self.message = "Downloading the face finder (about 39 MB, once)…"

                def prog(name, got, total):
                    self.current = f"{got // 1_000_000} of {max(total, 1) // 1_000_000} MB"

                download_models(progress=prog)
            self.state = "finding"
            self.message = ""
            if self.redo_all:
                c.execute("DELETE FROM face_scans")
                c.commit()
            todo = self._todo()
            self.total = len(todo)
            lib.meta_set("faces_enabled", "1")
            # OpenCV spreads the detector over every processor thread unless told otherwise, which went
            # straight past the processor limit: give it only the threads the limit allows, live
            cap_threads = _cap_opencv_threads()
            jobs._listeners.append(cap_threads)
            engine = self.engine_factory()
            store = crop_store(lib)
            crops: list = []

            def load(r):
                if not self.ctl.wait_while_paused():
                    return r, None, None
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
                if img is not None:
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
            if self._cancel.is_set():
                self.state, self.message = "cancelled", "Stopped. Start it again to carry on where it left off."
                return
            self.current = ""
            self.state = "matching"
            m = match_all(lib)
            self.state = "grouping"
            g = cluster_all(lib, self._cancel)
            lib.meta_set(EDITS_KEY, 0)
            self.message = (f"Checked {diag.n_of(self.done, 'photo')} and found {diag.n_of(self.faces, 'new face')}. "
                            f"{diag.n_of(m['auto'], 'face')} matched to people you've named, {diag.n_of(g, 'group')} to name.")
            self.state = "done"  # after its message, see above
        except Exception as e:
            self.error_id = diag.record("Face finding", e)
            self.message = f"Stopped. {diag.plain(e)}"
            self.state = "error"
        finally:
            if self.state == "done" and not self.refresh_only:
                _set_wanted(self.lib.db_path, "done")
            for fn in list(jobs._listeners):
                if getattr(fn, "_faces", False):
                    jobs._listeners.remove(fn)
            self.current = ""
            self.finished = time.time()
            self.ctl.finish({"done": "done", "cancelled": "stopped"}.get(self.state, "failed"))

    def _save(self, r, found: list[Face], src: str) -> list[tuple[str, bytes]]:
        c = self.lib.conn()
        old = []
        if r["scanned"] is not None:  # the file changed: find its faces again, keep names by position
            old = c.execute("SELECT * FROM faces WHERE photo_id=?", (r["id"],)).fetchall()
            c.execute("DELETE FROM faces WHERE photo_id=?", (r["id"],))
        out = []
        for f in found:
            keep = _same_spot(old, f.box)
            fid = c.execute(
                "INSERT INTO faces(photo_id, x, y, w, h, score, embedding, person, person_source, rejected, status,"
                " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["id"], *f.box, f.score, f.embedding.astype(np.float32).tobytes(),
                 keep["person"] if keep and keep["person_source"] == "user" else None,
                 "user" if keep and keep["person_source"] == "user" else None,
                 keep["rejected"] if keep else None, keep["status"] if keep else "ok", now()),
            ).lastrowid
            out.append((str(fid), f.crop))
        c.execute(
            "INSERT OR REPLACE INTO face_scans(photo_id, quick_hash, faces, source, scanned_at) VALUES (?,?,?,?,?)",
            (r["id"], r["quick_hash"], len(found), src, now()),
        )
        return out


def _group_count(c) -> int:
    return c.execute(f"SELECT COUNT(DISTINCT cluster_id) FROM faces f WHERE status='ok' AND {UNNAMED}"
                     f" AND cluster_id IS NOT NULL AND {LIVE}").fetchone()[0]


def rematch_message(m: dict, groups_before: int, groups: int) -> str:
    """What a re-match changed, in plain words."""
    parts = []
    if m["new_auto"]:
        tagged = m.get("from_tags", 0)
        extra = f" ({tagged:,} from the photos' People tags)" if tagged else ""
        parts.append(f"{m['new_auto']:,} more faces now recognized{extra}")
    if m["new_suggested"]:
        parts.append(f"{m['new_suggested']:,} new guesses to check")
    if m["dropped"]:
        parts.append(f"{m['dropped']:,} matches taken back because of your corrections")
    head = "Re-matched with your corrections: " + ("; ".join(parts) + "." if parts else "no faces changed name.")
    if groups != groups_before:
        head += f" Groups to name went from {groups_before:,} to {groups:,}."
    else:
        head += f" {groups:,} groups to name."
    return f"{head} {m['auto']:,} faces are recognized in all."


def _same_spot(old, box):
    best, best_iou = None, 0.5
    for o in old:
        ax0, ay0, ax1, ay1 = o["x"], o["y"], o["x"] + o["w"], o["y"] + o["h"]
        bx0, by0, bx1, by1 = box[0], box[1], box[0] + box[2], box[1] + box[3]
        iw, ih = max(0, min(ax1, bx1) - max(ax0, bx0)), max(0, min(ay1, by1) - max(ay0, by0))
        inter = iw * ih
        union = o["w"] * o["h"] + box[2] * box[3] - inter
        iou = inter / union if union > 0 else 0
        if iou > best_iou:
            best, best_iou = o, iou
    return best


# --------------------------------------------------------------------------- family actions
EDITS_KEY = "faces_edits_since_rematch"


def _note_edits(lib: Library, n: int) -> None:
    """Count the faces the family named or corrected since the last full re-match (shown on Find faces)."""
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
    return {k: m[k] for k in ("auto", "suggested", "new_auto", "new_suggested", "dropped")}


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
        raise ValueError("Pick some faces and type a name.")
    from .people import several_people

    if several_people(name):
        raise ValueError(f'"{name}" looks like several people. A face is one person: type one name.')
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
    c.execute(
        "DELETE FROM photo_tags WHERE source='user' AND status='rejected' AND tag_id=? AND photo_id IN"
        f" (SELECT photo_id FROM faces WHERE id IN ({_in(ids)}))",
        [lib.tag_id("People", name)] + ids,
    )
    c.commit()
    _saved(lib, ids, len(ids))
    learned = _learned(match_all(lib)) if match else {}
    return {"name": name, "named": len(ids), **learned, "photos": person_photo_count(lib, name)}


def not_person(lib: Library, face_ids, name: str | None = None, match: bool = True) -> dict:
    """"These faces aren't <name>" (or, for an unnamed group, "these don't belong here")."""
    ids = _ids(face_ids)
    if not ids:
        raise ValueError("Pick some faces first.")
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
                "UPDATE faces SET person=NULL, person_source=NULL, match=NULL, rejected=?, cluster_id=NULL, solo=1,"
                " updated_at=? WHERE id=?",
                ("\n".join(rej), now(), fid),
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
    """Not a face, or someone the family doesn't care to name (a stranger in the background)."""
    ids = _ids(face_ids)
    _edited(lib)
    c = lib.conn()
    c.execute(
        f"UPDATE faces SET status='ignored', person=NULL, person_source=NULL, match=NULL, cluster_id=NULL,"
        f" updated_at=? WHERE id IN ({_in(ids)})",
        [now()] + ids,
    )
    c.commit()
    _saved(lib, ids, len(ids))
    return {"ignored": len(ids)}


def set_unknown(lib: Library, face_ids) -> dict:
    """"Don't know them": out of the groups and the unsorted pile, into "Don't know yet", where anyone can
    still name them later. Nothing is hidden or thrown away."""
    ids = _ids(face_ids)
    if not ids:
        raise ValueError("Pick some faces first.")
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
            "new_auto": m["new_auto"], "new_suggested": m["new_suggested"], "dropped": m["dropped"]}


def rename_person(lib: Library, old: str, new: str) -> None:
    c = lib.conn()
    _edited(lib)
    c.execute("UPDATE faces SET person=? WHERE person=? COLLATE NOCASE", (new, old))
    for r in c.execute("SELECT id, rejected FROM faces WHERE rejected IS NOT NULL").fetchall():
        parts = [new if x.lower() == old.lower() else x for x in r["rejected"].split("\n") if x]
        c.execute("UPDATE faces SET rejected=? WHERE id=?", ("\n".join(dict.fromkeys(parts)), r["id"]))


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
        f" COUNT(DISTINCT cluster_id) groups, SUM({UNNAMED} AND cluster_id IS NULL AND unknown=0) unsorted,"
        f" SUM({UNNAMED} AND unknown=1) unknown"
        f" FROM faces f WHERE status='ok' AND {LIVE}"
    ).fetchone()
    out = {k: (r[k] or 0) for k in r.keys()}
    out["photos_checked"] = c.execute("SELECT COUNT(*) FROM face_scans").fetchone()[0]
    out["photos_to_check"] = c.execute(
        "SELECT COUNT(*) FROM photos p LEFT JOIN face_scans s ON s.photo_id=p.id"
        " WHERE p.status='ok' AND (p.kind='photo' OR (p.kind='video' AND p.thumb IS NOT NULL))"
        " AND (s.photo_id IS NULL OR COALESCE(s.quick_hash,'') != COALESCE(p.quick_hash,''))"
    ).fetchone()[0]
    out["enabled"] = lib.meta_get("faces_enabled", "0") == "1"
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


def groups(lib: Library, offset: int = 0, limit: int = 40) -> dict:
    """Unnamed look-alike groups, biggest first, each with a guess at who it might be."""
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
            "SELECT f.id, f.photo_id, f.person, f.person_source, f.match, f.embedding, p.taken_at, p.path"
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
        out.append({"id": g["cluster_id"], "faces": g["n"], "photos": g["photos"], "first": g["first"],
                    "last": g["last"], "guess": guess, "sample": [_face_row(f) for f in faces[:SAMPLE]]})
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


def unsorted_faces(lib: Library, offset: int = 0, limit: int = 200, unknown: bool = False) -> dict:
    """Faces that belong to no group and no name yet, the ones with the most look-alikes first (the people
    who turn up most often), then the clearest. ``unknown`` lists the "Don't know yet" pile instead."""
    c = lib.conn()
    where = (f"f.status='ok' AND {UNNAMED} AND f.unknown=1 AND {LIVE}" if unknown
             else f"f.status='ok' AND {UNNAMED} AND f.cluster_id IS NULL AND f.unknown=0 AND {LIVE}")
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
        f["alike"] = int(alike[i])
        f["tagged"] = hints.get(rows[i]["photo_id"], [])
        out.append(f)
    return {"total": total, "offset": offset, "faces": out}


def alike(lib: Library, face_id: int, limit: int = 300) -> list[int]:
    """Unnamed faces (unsorted or "don't know yet") that look like this one, the most alike first."""
    if np is None:
        return []
    c = lib.conn()
    me = c.execute("SELECT embedding FROM faces WHERE id=?", (int(face_id),)).fetchone()
    if not me or me["embedding"] is None:
        return []
    rows, M = _stream(c, f"SELECT f.id, f.embedding FROM faces f WHERE f.status='ok' AND {UNNAMED}"
                         f" AND f.cluster_id IS NULL AND f.embedding IS NOT NULL AND {LIVE}")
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
    rows = lib.conn().execute(
        "SELECT id, x, y, w, h, person, person_source, match, unknown FROM faces WHERE photo_id=? AND status='ok'"
        " ORDER BY x",
        (photo_id,),
    ).fetchall()
    return [dict(r) for r in rows]
