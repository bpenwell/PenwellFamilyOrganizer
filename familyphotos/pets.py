"""Pets: find the dogs and cats, put the ones that look alike together, and spread a name the family gives.

The face finder (faces.py) was made for people: it catches a dog's face only by accident. Pets have models of their own,
downloaded once when somebody first asks for it:

1. **Find.** A very quick look (NanoDet, about 10 ms) at each photo's 512 px preview throws out the photos without a pet. The rest get a
   careful look (YOLOX), which says where the dog or cat is. Only photos with a pet are opened whole, to look at that spot twice more
   from closer up (`Engine._sure`): somebody's hair, a face in the crowd or an ultrasound picture looks like a pet only from afar.
   A photo that may have a pet but shows none is looked at lying on its side and upside down too.
2. **Describe.** The pet, cut out of the photo, becomes a list of 512 numbers (`Engine.describe`); the same animal gives similar numbers.
3. **Group and name.** As with faces: look-alikes form groups, the family names a group, and the other pets are compared
   with the named ones. Close matches get the name (``Pets/<name>``, ``photo_tags.source = 'pet'``), near misses become guesses to check.

Two animals of one breed and colour look the same to it far more often than two people do, so it guesses more and names less.

Rules kept here: a pet the family named (``source = 'user'``) is never renamed by matching; "not this pet" is remembered; a tag the
family set or took off is never replaced. Photos are only read. Everything it knows is in the catalog, the small pictures too, so
hiding a photo, handing down a copy and leaving folders out take the pets along like every other table with a ``photo_id``.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
import urllib.request

from PIL import Image

from . import diag, downloads, faces, jobs, paths
from .catalog import Library, add_column, now

np, cv2 = faces.np, faces.cv2

# --------------------------------------------------------------------------- tuning (measured: docs/pets.md)
GATE_SCORE = 0.20           # the quick look: under this there is no pet, and the careful look is skipped
MIN_SCORE = 0.50            # the careful look
ZOOMS = (1.5, 2.5)          # then the spot alone, cut out this many times as big as the pet...
SURE = 0.65                 # ...and the three looks together have to be this sure (the average), and see no person there instead
TURNED_SURE = 0.80          # stricter in a photo that was turned: three more chances to be wrong
TURNED_GATE = 0.35          # and turned only when the quick look sees about as much of a pet that way up
LOOK = 2                    # which way of looking a photo had; raise it and every photo is looked at again
MIN_SIDE = 0.06             # a pet smaller than this share of the photo's longest side can't be told from another
GROUP_SIM = 0.50            # two pets this alike go in the same group (cosine similarity)
AUTO_SIM = 0.50             # named by the app when this alike a pet's named pictures...
AUTO_MARGIN = 0.06          # ...and clearly more alike it than any other pet
SUGGEST_SIM = 0.35          # shown as a guess
MAX_REFS = 200              # named pictures compared per pet
SAMPLE = 12
PAGE = 200
SHORT_LIST = 20             # up to this many names and groups together, "Automatic" lists them all...
FEW_PHOTOS = 5              # ...and in a longer list only the ones in this many photos
SPECIES = {15: "cat", 16: "dog"}  # their numbers among the 80 things the finders know (COCO)
PERSON = 0

_ZOO = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
MODELS = {
    "gate": ("object_detection_nanodet_2022nov.onnx", "4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186",
             _ZOO + "object_detection_nanodet/object_detection_nanodet_2022nov.onnx"),
    "finder": ("object_detection_yolox_2022nov.onnx", "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063",
               _ZOO + "object_detection_yolox/object_detection_yolox_2022nov.onnx"),
    "teller": ("pet_recognition_small.onnx", "6a5e2373ab348bed588cef4072f3914ca9c8bacde3e8d0651019e8dad86b24ba",
               "https://huggingface.co/open-noodle/pet-recognition-small/resolve/9dd4c915be29a81b116b3e30eb996c59d0e7ede0/recognition/model.onnx"),
}

DOWNLOAD_MB = 129

SCHEMA = """
CREATE TABLE IF NOT EXISTS pets (
    id INTEGER PRIMARY KEY,
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    x REAL, y REAL, w REAL, h REAL,     -- box as a fraction of the (upright) picture
    score REAL,
    species TEXT,                       -- dog | cat
    embedding BLOB,                     -- float32, unit length
    crop BLOB,                          -- small JPEG for the Pets page
    cluster_id INTEGER,                 -- look-alike group while it has no name
    name TEXT,                          -- Pets tag name
    source TEXT,                        -- user | auto | suggested
    match REAL,
    rejected TEXT,                      -- names the family said it is not, one per line
    solo INTEGER NOT NULL DEFAULT 0,    -- taken out of a group by hand
    status TEXT NOT NULL DEFAULT 'ok',  -- ok | ignored (not a pet, or not one of theirs)
    updated_at TEXT,
    turns INTEGER NOT NULL DEFAULT 0    -- quarter turns clockwise that put this pet the right way up (the box is in the photo as it is)
);
CREATE INDEX IF NOT EXISTS ix_pets_photo ON pets(photo_id);
CREATE INDEX IF NOT EXISTS ix_pets_cluster ON pets(cluster_id);
CREATE INDEX IF NOT EXISTS ix_pets_name ON pets(name);
CREATE TABLE IF NOT EXISTS pet_scans (
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
    quick_hash TEXT,
    pets INTEGER,
    scanned_at TEXT,
    look INTEGER NOT NULL DEFAULT 1     -- the LOOK it had
);
"""
UNNAMED = "(x.name IS NULL OR x.source='suggested')"
LIVE = "p.status NOT IN ('missing','archived')"
FROM = " FROM pets x JOIN photos p ON p.id=x.photo_id"
COLS = "x.id, x.photo_id, x.species, x.name, x.source, x.match, p.taken_at, p.path"

STATE_KEY = "pets_state"    # "" never asked for | running | paused | stopped | done
_changes = threading.RLock()  # naming, matching and grouping, one at a time


def ensure_schema(c) -> None:
    c.executescript(SCHEMA)
    if "turns" not in {r[1] for r in c.execute("PRAGMA table_info(pets)")}:
        add_column(c, "pets", "turns INTEGER NOT NULL DEFAULT 0")
    if "look" not in {r[1] for r in c.execute("PRAGMA table_info(pet_scans)")}:
        add_column(c, "pet_scans", "look INTEGER NOT NULL DEFAULT 1")
    c.commit()


# --------------------------------------------------------------------------- models
def find_model(kind: str) -> str | None:
    for d in (*faces.model_dirs(), downloads.on_drive()):
        p = os.path.join(d or "", MODELS[kind][0])
        if d and os.path.isfile(p) and os.path.getsize(p) > 100_000:
            return p
    return None


def _settle() -> None:
    """Before a task: one on the drive that got damaged goes (and is downloaded again), and the drive gets what only this computer has."""
    have = [(p, MODELS[k][1]) for k in MODELS if (p := find_model(k))]
    downloads.carry([(p, sha) for p, sha in have if downloads.sound(p, sha) and p.startswith(paths.app_data_dir())])


def support() -> dict:
    if np is None or cv2 is None or not hasattr(cv2, "dnn"):
        return {"ok": False, "reason": "Finding pets isn't included in this copy of the app."}
    return {"ok": True, "models_ready": all(find_model(k) for k in MODELS), "download_mb": DOWNLOAD_MB}


def download_models(progress=None, stop=None) -> bool:
    """Fetch the pet models once, checked against known fingerprints. False: stopped halfway."""
    dest = downloads.home(os.path.join(paths.app_data_dir(), "models"), DOWNLOAD_MB * 1_000_000)
    got = 0
    for kind, (name, sha, url) in MODELS.items():
        if find_model(kind):
            continue
        out = os.path.join(dest, name)
        tmp = out + downloads.PART
        req = urllib.request.Request(url, headers={"User-Agent": "FamilyPhotos"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
                while chunk := r.read(1 << 16):
                    if stop is not None and stop.is_set():
                        return False
                    f.write(chunk)
                    got += len(chunk)
                    if progress:
                        progress(got)
            if faces._sha256(tmp) != sha:
                raise RuntimeError("The pet finder didn't download properly. Try again later.")
            downloads.keep(tmp, out)
        finally:
            downloads.drop(tmp)
    return True


# --------------------------------------------------------------------------- engine
class Pet:
    __slots__ = ("box", "score", "species", "embedding", "crop", "turns")

    def __init__(self, box, score, species, embedding=None, crop=b"", turns=0):
        self.box, self.score, self.species, self.embedding, self.crop, self.turns = box, score, species, embedding, crop, turns


def _square(img: "np.ndarray", side: int, fill: int) -> tuple["np.ndarray", float]:
    """The picture in the top left of a side x side square, and how much it was scaled."""
    h, w = img.shape[:2]
    s = side / max(h, w)
    small = cv2.resize(img, (max(1, round(w * s)), max(1, round(h * s))), interpolation=cv2.INTER_LINEAR)
    out = np.full((side, side, 3), fill, dtype=np.uint8)
    out[:small.shape[0], :small.shape[1]] = small
    return out, s


class Engine:
    GATE, FIND = 416, 640

    def __init__(self):
        got = {k: find_model(k) for k in MODELS}
        if not all(p and downloads.sound(p, MODELS[k][1]) for k, p in got.items()):
            raise RuntimeError("The pet finder isn't downloaded yet.")
        self.gate_net = cv2.dnn.readNet(got["gate"])
        self.find_net = cv2.dnn.readNet(got["finder"])
        self.tell_net = cv2.dnn.readNet(got["teller"])
        self.gate_out = self.gate_net.getUnconnectedOutLayersNames()
        grid, stride = [], []
        for s in (8, 16, 32):
            n = self.FIND // s
            xv, yv = np.meshgrid(np.arange(n), np.arange(n))
            grid.append(np.stack((xv, yv), 2).reshape(-1, 2))
            stride.append(np.full((n * n, 1), s))
        self.grid, self.stride = np.concatenate(grid).astype(np.float32), np.concatenate(stride).astype(np.float32)

    def gate(self, rgb: "np.ndarray") -> float:
        """How sure the quick look is that there is a cat or dog somewhere."""
        sq, _ = _square(rgb, self.GATE, 114)
        x = (sq[:, :, ::-1].astype(np.float32) - (103.53, 116.28, 123.675)) / (57.375, 57.12, 58.395)
        self.gate_net.setInput(x.astype(np.float32).transpose(2, 0, 1)[None])
        return max(float(o[..., min(SPECIES):max(SPECIES) + 1].max()) for o in self.gate_net.forward(self.gate_out) if o.shape[-1] == 80)

    def _see(self, rgb: "np.ndarray", floor: float) -> list[tuple]:
        """The careful look: (what, score, box) for every person, cat and dog, the box as fractions of the picture."""
        sq, s = _square(rgb, self.FIND, 114)
        self.find_net.setInput(sq.astype(np.float32).transpose(2, 0, 1)[None])
        d = self.find_net.forward()[0]
        H, W = rgb.shape[:2]
        out = []
        for kinds in ([PERSON], list(SPECIES)):  # a dog that also looks like a cat is one pet
            each = d[:, 4:5] * d[:, [5 + k for k in kinds]]
            score = each.max(axis=1)
            keep = np.flatnonzero(score >= floor)
            if not len(keep):
                continue
            mid = (d[keep, :2] + self.grid[keep]) * self.stride[keep]
            size = np.exp(d[keep, 2:4]) * self.stride[keep]
            lo = np.clip((mid - size / 2) / s, 0, (W, H))
            hi = np.clip((mid + size / 2) / s, 0, (W, H))
            boxes = np.concatenate([lo, hi - lo], axis=1)
            for i in np.asarray(cv2.dnn.NMSBoxes(boxes.tolist(), score[keep].tolist(), floor, 0.5)).reshape(-1):
                x, y, w, h = (float(v) for v in boxes[i])
                if min(w, h) > 0:
                    out.append((kinds[int(each[keep[i]].argmax())], float(score[keep[i]]), (x / W, y / H, w / W, h / H)))
        return out

    def find(self, rgb: "np.ndarray") -> list[Pet]:
        """Where there may be cats and dogs."""
        H, W = rgb.shape[:2]
        return [Pet(box, score, SPECIES[k]) for k, score, box in self._see(rgb, MIN_SCORE)
                if k in SPECIES and max(box[2] * W, box[3] * H) >= MIN_SIDE * max(W, H)]

    def _spot(self, big: "np.ndarray", box) -> tuple[list[float], float]:
        """That spot of the whole photo from closer up: how sure it is of a pet there each time, and of a person at most."""
        H, W = big.shape[:2]
        x, y, w, h = box[0] * W, box[1] * H, box[2] * W, box[3] * H
        pet, person = [], 0.0
        for zoom in ZOOMS:
            half = max(w, h) * zoom / 2
            x0, y0 = max(0, int(x + w / 2 - half)), max(0, int(y + h / 2 - half))
            part = big[y0:max(y0 + 1, min(H, int(y + h / 2 + half))), x0:max(x0 + 1, min(W, int(x + w / 2 + half)))]
            ph, pw = part.shape[:2]
            here = ((x - x0) / pw, (y - y0) / ph, w / pw, h / ph)
            seen = [(k, s, faces._overlap(b, here)) for k, s, b in self._see(part, 0.15)]
            pet.append(max((s for k, s, o in seen if k in SPECIES and o > 0.4), default=0.0))
            person = max([person] + [s for k, s, o in seen if k == PERSON and o > 0.5])
        return pet, person

    def _sure(self, big: "np.ndarray", p: Pet, turns: int = 0, as_is: "np.ndarray | None" = None) -> float:
        """How sure it is of this pet after the closer looks; 0 when it's more of a person. `big` is the whole photo, turned by `turns`,
        `as_is` the photo before that: people lying on their side look like dogs, so in a turned photo both have to say it's no person."""
        pet, person = self._spot(big, p.box)
        if turns and max(pet) > person:
            person = self._spot(as_is, faces.turn_box(p.box, -turns))[1]
        return (p.score + sum(pet)) / (1 + len(pet)) if max(pet) > person else 0.0

    def describe(self, crops: list["np.ndarray"]) -> "np.ndarray":
        """One row of numbers for each cut-out pet, unit length."""
        x = np.stack([cv2.resize(c, (224, 224), interpolation=cv2.INTER_AREA if min(c.shape[:2]) > 224 else cv2.INTER_CUBIC) for c in crops])
        x = (x.astype(np.float32) / 255 - np.float32((0.485, 0.456, 0.406))) / np.float32((0.229, 0.224, 0.225))
        self.tell_net.setInput(x.transpose(0, 3, 1, 2))
        v = self.tell_net.forward().astype(np.float32)
        return v / np.linalg.norm(v, axis=1, keepdims=True)

    def analyze(self, small: Image.Image, whole, hint: str = "") -> list[Pet]:
        """The pets in a photo. `whole()` opens it at a good size, asked for only when there may be a pet in it."""
        small = small.convert("RGB")
        first = self.gate(np.asarray(small))
        if first < GATE_SCORE:
            return []
        img = None
        for turns in (0, 1, 3, 2):  # lying on its side a pet is missed more often than upright, upside down even more
            view = np.asarray(faces.turn_image(small, turns))
            if turns and self.gate(view) < max(TURNED_GATE, first - 0.05):
                continue
            maybe = self.find(view)
            if not maybe:
                continue
            img = img or (whole() or small).convert("RGB")
            up = faces.turn_image(img, turns)
            big, as_is = np.asarray(up), np.asarray(img)
            found = [p for p in maybe if self._sure(big, p, turns, as_is) >= (TURNED_SURE if turns else SURE)]
            if found:
                return self._cut_out(up, big, found, turns)
        return []

    def _cut_out(self, img: Image.Image, big: "np.ndarray", found: list[Pet], turns: int) -> list[Pet]:
        """The small picture and the numbers of each pet, taken the right way up; the box goes back to the photo as it is."""
        W, H = img.size
        cut = []
        for p in found:
            x, y, w, h = p.box
            cut.append(big[int(y * H):max(int(y * H) + 1, round((y + h) * H)), int(x * W):max(int(x * W) + 1, round((x + w) * W))])
            p.crop = faces.crop_jpeg(img, x * W, y * H, w * W / 1.4, h * H / 1.4)  # a pet's box is the whole animal: less room around it
            p.box, p.turns = faces.turn_box(p.box, -turns), turns
        for p, v in zip(found, self.describe(cut)):
            p.embedding = v
        return found


# --------------------------------------------------------------------------- comparing
def _vectors(rows) -> "np.ndarray":
    return np.vstack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])


def _refs(c) -> dict[str, "np.ndarray"]:
    by: dict[str, list] = {}
    for r in c.execute("SELECT x.name, x.embedding" + FROM + " WHERE x.source='user' AND x.status='ok' ORDER BY p.taken_at"):
        by.setdefault(r["name"], []).append(r)
    return {n: _vectors([rs[int(i * len(rs) / MAX_REFS)] for i in range(MAX_REFS)] if len(rs) > MAX_REFS else rs) for n, rs in by.items()}


def match_all(lib: Library) -> dict:
    """Compare every pet nobody named by hand with the named ones. Even thousands of pets take well under a second."""
    out = {"auto": 0, "suggested": 0, "new_auto": 0}
    if np is None:
        return out
    with _changes:
        c = lib.conn()
        rows = c.execute("SELECT id, photo_id, name, source, match, rejected, embedding FROM pets"
                         " WHERE status='ok' AND COALESCE(source,'')!='user'").fetchall()
        refs = _refs(c)
        no: dict[int, set[str]] = {}  # not that pet: its tag was taken off the photo, or it is another animal in it
        for r in c.execute("SELECT pt.photo_id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                           " WHERE t.grp='Pets' AND pt.source='user' AND pt.status='rejected'"
                           " UNION ALL SELECT photo_id, name FROM pets WHERE source='user' AND status='ok'"):
            no.setdefault(r[0], set()).add(r[1].lower())
        said: dict[int, tuple] = {}
        if refs and rows:
            names, S = faces._scores(_vectors(rows), refs)
            best: dict[tuple, tuple] = {}
            for r, s in zip(rows, S):
                bad = faces._rejected(r) | no.get(r["photo_id"], set())
                s = np.where([n.lower() in bad for n in names], -1.0, s)
                j = int(s.argmax())
                top, second = float(s[j]), float(np.partition(s, -2)[-2]) if len(s) > 1 else -1.0
                if top < SUGGEST_SIM:
                    continue
                sure = top >= AUTO_SIM and top - second >= AUTO_MARGIN
                said[r["id"]] = (names[j], "auto" if sure else "suggested", round(top, 4))
                k = (r["photo_id"], names[j])
                if sure and top > best.get(k, (0, -1.0))[1]:
                    best[k] = (r["id"], top)
            for r in rows:  # one of each pet per photo: the closest keeps the name
                d = said.get(r["id"])
                if d and d[1] == "auto" and best[(r["photo_id"], d[0])][0] != r["id"]:
                    said[r["id"]] = (d[0], "suggested", d[2])
        changed = []
        for r in rows:
            d = said.get(r["id"], (None, None, None))
            if d[1]:
                out[d[1]] += 1
                out["new_auto"] += d[1] == "auto" and (r["name"], r["source"]) != d[:2]
            if (r["name"], r["source"], r["match"]) != d:
                changed.append((*d, now(), r["id"]))
        c.executemany("UPDATE pets SET name=?, source=?, match=?, updated_at=? WHERE id=? AND COALESCE(source,'')!='user'", changed)
        c.execute("UPDATE pets SET cluster_id=NULL WHERE source IN ('user','auto') AND cluster_id IS NOT NULL")
        c.commit()
        sync_tags(lib)
    return out


def sync_tags(lib: Library) -> None:
    """The Pets tags that came from here follow the pets; a tag somebody set or took off stays as it is."""
    c = lib.conn()
    want: dict[tuple, tuple] = {}
    for r in c.execute("SELECT photo_id, name, MAX(CASE source WHEN 'user' THEN 1.0 ELSE MIN(match, 0.99) END) sure FROM pets"
                       " WHERE status='ok' AND source IN ('user','auto') GROUP BY photo_id, name"):
        want[(r["photo_id"], r["name"].lower())] = (r["name"], round(r["sure"], 3))
    have = {(r["photo_id"], r["name"].lower()): r for r in c.execute(
        "SELECT pt.photo_id, pt.tag_id, pt.source, pt.confidence, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.grp='Pets'")}
    for k, r in have.items():
        if r["source"] == "pet" and k not in want:
            c.execute("DELETE FROM photo_tags WHERE photo_id=? AND tag_id=?", (k[0], r["tag_id"]))
    for k, (name, sure) in want.items():
        r = have.get(k)
        if r is None or r["source"] == "pet" and r["confidence"] != sure:
            lib.set_tag(k[0], "Pets", name, "pet", sure, "ok", "Pet named by family" if sure == 1 else "Recognized pet")
    c.execute("DELETE FROM tags WHERE grp='Pets' AND id NOT IN (SELECT tag_id FROM photo_tags)")
    c.commit()


def group_all(lib: Library) -> int:
    """Put the pets without a name that look alike together. Returns how many groups there are."""
    if np is None:
        return 0
    with _changes:
        c = lib.conn()
        rows = c.execute(f"SELECT x.id, x.embedding{FROM} WHERE x.status='ok' AND {UNNAMED} AND x.solo=0 AND {LIVE}"
                         " ORDER BY x.score DESC, x.id").fetchall()
        updates = []
        n = 0
        if rows:
            for ids in _look_groups(_vectors(rows)):
                if len(ids) > 1:
                    n += 1
                    gid = min(rows[i]["id"] for i in ids)
                    updates += [(gid, rows[i]["id"]) for i in ids]
        c.execute("UPDATE pets SET cluster_id=NULL WHERE cluster_id IS NOT NULL")
        c.executemany("UPDATE pets SET cluster_id=? WHERE id=?", updates)
        c.commit()
    return n


def _look_groups(X: "np.ndarray", sim: float | None = None) -> list[list[int]]:
    """Each one joins the group whose middle it is closest to, or starts one; then all choose again between the final groups."""
    sim = GROUP_SIM if sim is None else sim
    sums = np.zeros((256, X.shape[1]), dtype=np.float32)
    mids = np.zeros_like(sums)
    k = 0
    for i, v in enumerate(X):
        if i % 500 == 499:
            jobs.breathe()
        if k:
            s = mids[:k] @ v
            j = int(s.argmax())
            if s[j] >= sim:
                sums[j] += v
                mids[j] = sums[j] / np.linalg.norm(sums[j])
                continue
        if k == len(sums):
            sums, mids = np.vstack([sums, np.zeros_like(sums)]), np.vstack([mids, np.zeros_like(mids)])
        sums[k] = mids[k] = v
        k += 1
    out: dict[int, list[int]] = {}
    for a in range(0, len(X), 5000):
        s = X[a:a + 5000] @ mids[:k].T
        for i, j in enumerate(s.argmax(axis=1)):
            if s[i, j] >= sim:
                out.setdefault(int(j), []).append(a + i)
    return list(out.values())


# --------------------------------------------------------------------------- the job
def _remember(db_path: str, value: str) -> None:
    """So it carries on by itself the next time the app opens."""
    try:
        c = sqlite3.connect(db_path, timeout=30)
        try:
            with c:
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (STATE_KEY, value))
        finally:
            c.close()
    except sqlite3.Error:
        pass


class _Ctl(jobs.Job):
    def __init__(self, db_path: str, stop, busy):
        super().__init__("pets", "Finding Pets", stop=stop, unit="photos", busy=busy)
        self.db_path = db_path

    def pause(self) -> None:
        super().pause()
        _remember(self.db_path, "paused")

    def resume(self) -> None:
        super().resume()
        _remember(self.db_path, "running")

    def cancel(self) -> None:
        super().cancel()
        _remember(self.db_path, "stopped")


TODO = (" FROM photos p LEFT JOIN pet_scans s ON s.photo_id=p.id WHERE p.status='ok' AND p.thumb IS NOT NULL AND p.kind IN ('photo','video')"
        f" AND (s.photo_id IS NULL OR s.look<{LOOK} OR COALESCE(s.quick_hash,'')!=COALESCE(p.quick_hash,''))")


def to_check(lib: Library) -> int:
    return lib.conn().execute("SELECT COUNT(*)" + TODO).fetchone()[0]


def wanted(lib: Library) -> bool:
    """Somebody asked for pets on this drive and didn't stop it, and there are photos left to look at."""
    return lib.meta_get(STATE_KEY, "") in ("running", "done") and bool(support().get("models_ready")) and to_check(lib) > 0


class PetJob:
    """Look for pets in the photos not looked at yet. It gives way to every other task (`busy`)."""

    def __init__(self, lib: Library, engine_factory=None, busy=lambda: False, redo_all: bool = False, start_paused: bool = False):
        self.lib, self.engine_factory, self.redo_all = lib, engine_factory, redo_all
        self.state, self.message, self.error_id = "starting", "", None
        self.total = self.done = self.found = 0
        self.stop = threading.Event()
        self.ctl = _Ctl(lib.db_path, self.stop, busy)
        if start_paused:
            self.ctl.pause()
        self.thread = threading.Thread(target=self._work, name="pets", daemon=True)

    def start(self) -> "PetJob":
        _remember(self.lib.db_path, "paused" if self.ctl.paused else "running")
        jobs.register(self.ctl)
        self.thread.start()
        return self

    @property
    def active(self) -> bool:
        return self.state in ("starting", "downloading", "finding", "grouping")

    def status(self) -> dict:
        s = self.ctl.status()
        return {"state": self.state, "total": self.total, "done": self.done, "found": self.found, "message": self.message,
                "paused": self.ctl.paused, "waiting": s["state"] == "waiting", "eta_seconds": s["eta_seconds"], "error_id": self.error_id}

    def _work(self) -> None:
        end = "failed"
        try:
            end = self._run()
            self.state = {"done": "done", "stopped": "cancelled"}[end]
        except Exception as e:  # noqa: BLE001
            self.error_id = diag.record("Looking for pets", e)
            self.message = f"Stopped. {diag.plain(e)}"
            self.state = "error"
        finally:
            self.ctl.finish(end)
            self.lib.close()

    def _run(self) -> str:
        c = self.lib.conn()
        if self.engine_factory is None and support()["ok"]:
            _settle()
        if self.engine_factory is None and not support()["models_ready"]:
            self.state = "downloading"

            def said(got):
                self.message = f"Downloading the pet finder: {got // 1_000_000} of {DOWNLOAD_MB} MB, only this once"
                self.ctl.note = self.message

            if not download_models(said, self.stop):
                return self._stopped()
            self.message = self.ctl.note = ""
        self.state = "finding"
        if self.redo_all:
            c.execute("UPDATE pet_scans SET look=-ABS(look)")
            c.commit()
        if not self.ctl.checkpoint():
            return self._stopped()
        engine = (self.engine_factory or Engine)()
        tried: set[int] = set()
        while True:  # photos that came in meanwhile are looked at too
            todo = [r for r in c.execute("SELECT p.id, p.path, p.kind, p.thumb, p.view_turns, p.quick_hash, s.look, s.quick_hash AS was"
                                         + TODO + " ORDER BY COALESCE(s.pets,0)>0 DESC, p.taken_at DESC").fetchall() if r["id"] not in tried]
            if not todo:
                break
            tried |= {r["id"] for r in todo}
            self.total += len(todo)
            for r, img in jobs.prefetch(self._open, todo, self.ctl, workers=2, ahead=4):
                if not self.ctl.checkpoint():
                    return self._stopped()
                if img is not None:
                    self._look(c, engine, r, img)
                self.done += 1
                self.ctl.progress(self.done, self.total)
            if self.stop.is_set():
                return self._stopped()
        self.state = "grouping"
        match_all(self.lib)
        group_all(self.lib)
        _remember(self.lib.db_path, "done")
        self.message = f"Looked at {diag.n_of(self.done, 'photo')} and found {diag.n_of(self.found, 'pet picture')}."
        return "done"

    def _stopped(self) -> str:
        self.message = "Stopped. Start it again to carry on where it left off."
        return "stopped"

    def _open(self, r):
        if not self.ctl.wait_while_paused():
            return r, None
        try:
            return r, faces._preview(self.lib, r)
        except Exception:  # noqa: BLE001 - no preview: looked at when it has one again
            return r, None

    def _look(self, c, engine, r, img) -> None:
        try:
            found = engine.analyze(img, lambda: faces.load_for_faces(self.lib, r)[0], r["path"])
        except (cv2.error, OSError, ValueError) as e:
            diag.record("Looking for pets in one photo", e)
            found = []
        try:
            old = c.execute("SELECT * FROM pets WHERE photo_id=?", (r["id"],)).fetchall()
            if abs(r["look"] or 0) == 1 and r["view_turns"]:  # the first way of looking kept the place in the photo as it was turned for viewing
                old = [{**dict(o), **dict(zip("xywh", faces.turn_box((o["x"], o["y"], o["w"], o["h"]), -r["view_turns"])))} for o in old]
            # the file changed, or it's looked at again: names stay with the pet in the same spot
            pairs = [(p, faces._same_spot(old, p.box) or faces._same_turned(old, p)) for p in found]
            again = {was["id"] for _, was in pairs if was}
            # what somebody said of a pet in this very file is true, also when it isn't found this time
            keep = [o for o in old if o["id"] not in again and r["was"] == r["quick_hash"] and (o["source"] == "user" or o["status"] == "ignored")]
            c.executemany("DELETE FROM pets WHERE id=?", [(o["id"],) for o in old if o not in keep])
            c.executemany("UPDATE pets SET x=?, y=?, w=?, h=? WHERE id=?", [(o["x"], o["y"], o["w"], o["h"], o["id"]) for o in keep])
            for p, was in pairs:
                mine = was is not None and was["source"] == "user"
                c.execute("INSERT INTO pets(photo_id, x, y, w, h, score, species, embedding, crop, name, source, rejected, solo, status, updated_at, turns)"
                          " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (r["id"], *p.box, p.score, p.species, p.embedding.astype(np.float32).tobytes(), p.crop,
                           was["name"] if mine else None, "user" if mine else None, was["rejected"] if was else None,
                           was["solo"] if was else 0, was["status"] if was else "ok", now(), p.turns))
            c.execute("INSERT OR REPLACE INTO pet_scans(photo_id, quick_hash, pets, scanned_at, look) VALUES (?,?,?,?,?)",
                      (r["id"], r["quick_hash"], len(found), now(), LOOK))
            c.commit()  # after every photo: the family's own changes never wait for this
            self.found += len(found)
        except sqlite3.IntegrityError:  # deleted or hidden while it was being looked at
            c.rollback()


# --------------------------------------------------------------------------- what the family does
def _ids(ids) -> list[int]:
    out = [int(i) for i in ids or []]
    if not out:
        raise ValueError("Select some pets first.")
    return out


def _clean(name: str) -> str:
    name = " ".join((name or "").replace("/", " ").split())
    if not name:
        raise ValueError("Type a name first.")
    return name


def _known(c, name: str) -> str:
    """"rex" joins "Rex"."""
    r = c.execute("SELECT name FROM pets WHERE source='user' AND name=? COLLATE NOCASE UNION ALL"
                  " SELECT name FROM tags WHERE grp='Pets' AND name=? COLLATE NOCASE LIMIT 1", (name, name)).fetchone()
    return r[0] if r else name


def _not(r, who: str | None, but: str = "") -> str | None:
    """The names it is not, with `who` added and `but` taken out."""
    said = [x for x in (r["rejected"] or "").split("\n") + [who or ""] if x and x.lower() != but.lower()]
    return "\n".join(dict.fromkeys(said)) or None


def _after(lib: Library, regroup: bool = False) -> dict:
    m = match_all(lib)
    if regroup:
        group_all(lib)
    return {"new_auto": m["new_auto"]}


def name_pets(lib: Library, ids, name: str) -> dict:
    ids, name = _ids(ids), _clean(name)
    with _changes:
        c = lib.conn()
        name = _known(c, name)
        named = 0
        for i in ids:
            r = c.execute("SELECT photo_id, name, source, rejected FROM pets WHERE id=?", (i,)).fetchone()
            if not r:
                continue
            moved = r["name"] if r["source"] in ("user", "auto") and r["name"].lower() != name.lower() else None
            c.execute("UPDATE pets SET name=?, source='user', match=NULL, cluster_id=NULL, solo=0, status='ok', rejected=?, updated_at=? WHERE id=?",
                      (name, _not(r, moved, name), now(), i))
            # they took this name off the photo before, and now say it's right
            c.execute("DELETE FROM photo_tags WHERE photo_id=? AND source='user' AND status='rejected' AND tag_id IN"
                      " (SELECT id FROM tags WHERE grp='Pets' AND name=? COLLATE NOCASE)", (r["photo_id"], name))
            named += 1
        c.commit()
        out = _after(lib)
        photos = c.execute("SELECT COUNT(DISTINCT x.photo_id)" + FROM + f" WHERE x.name=? AND x.source!='suggested' AND x.status='ok' AND {LIVE}",
                           (name,)).fetchone()[0]
    return {"name": name, "named": named, "photos": photos, **out}


def not_pet(lib: Library, ids, name: str | None = None) -> dict:
    """These aren't <name>; or, in a group without a name, these don't belong with the others."""
    ids = _ids(ids)
    with _changes:
        c = lib.conn()
        for i in ids:
            r = c.execute("SELECT name, rejected FROM pets WHERE id=?", (i,)).fetchone()
            if r:
                c.execute("UPDATE pets SET name=NULL, source=NULL, match=NULL, cluster_id=NULL, solo=1, rejected=?, updated_at=? WHERE id=?",
                          (_not(r, name or r["name"]), now(), i))
        c.commit()
        return {"changed": len(ids), **_after(lib)}


def confirm(lib: Library, ids) -> dict:
    ids = _ids(ids)
    with _changes:
        c = lib.conn()
        c.executemany("UPDATE pets SET source='user', match=NULL, cluster_id=NULL, updated_at=? WHERE id=? AND name IS NOT NULL", [(now(), i) for i in ids])
        c.commit()
        return {"changed": len(ids), **_after(lib)}


def ignore(lib: Library, ids) -> dict:
    """Not a pet at all (a statue, a toy), or somebody else's."""
    ids = _ids(ids)
    with _changes:
        c = lib.conn()
        c.executemany("UPDATE pets SET status='ignored', name=NULL, source=NULL, match=NULL, cluster_id=NULL, updated_at=? WHERE id=?",
                      [(now(), i) for i in ids])
        c.commit()
        return {"changed": len(ids), **_after(lib)}


def rename(lib: Library, old: str, new: str) -> dict:
    """Another name for a pet. The name of another pet makes them one."""
    new = _clean(new)
    with _changes:
        c = lib.conn()
        if new.lower() != old.lower():
            new = _known(c, new)
        c.execute("UPDATE pets SET name=? WHERE name=? COLLATE NOCASE", (new, old))
        for r in c.execute("SELECT id, rejected FROM pets WHERE rejected IS NOT NULL").fetchall():
            if old.lower() in faces._rejected(r):
                c.execute("UPDATE pets SET rejected=? WHERE id=?", (_not(r, new, old), r["id"]))
        t = c.execute("SELECT id, name FROM tags WHERE grp='Pets' AND name=? COLLATE NOCASE", (old,)).fetchone()
        if t:  # the tags somebody set by hand get the new name too
            to = c.execute("SELECT id FROM tags WHERE grp='Pets' AND name=? COLLATE NOCASE AND id!=?", (new, t["id"])).fetchone()
            if to:
                c.execute("UPDATE OR IGNORE photo_tags SET tag_id=? WHERE tag_id=?", (to[0], t["id"]))
                c.execute("DELETE FROM photo_tags WHERE tag_id=?", (t["id"],))
                c.execute("DELETE FROM tags WHERE id=?", (t["id"],))
            else:
                c.execute("UPDATE tags SET name=? WHERE id=?", (new, t["id"]))
        c.commit()
        return {"name": new, **_after(lib)}


def delete(lib: Library, name: str) -> dict:
    """Take a pet's name off every photo. The photos stay, and its pictures can be named again."""
    with _changes:
        c = lib.conn()
        c.execute("UPDATE pets SET name=NULL, source=NULL, match=NULL WHERE name=? COLLATE NOCASE", (name,))
        c.execute("DELETE FROM photo_tags WHERE tag_id IN (SELECT id FROM tags WHERE grp='Pets' AND name=? COLLATE NOCASE)", (name,))
        c.commit()
        return {"name": name, **_after(lib, regroup=True)}


def tag_removed(lib: Library, photo_ids, name: str) -> None:
    """Somebody took Pets/<name> off these photos: the pets named so in them aren't that pet either."""
    c = lib.conn()
    ids = [r[0] for pid in photo_ids for r in c.execute("SELECT id FROM pets WHERE photo_id=? AND name=? COLLATE NOCASE", (int(pid), name))]
    if ids:
        not_pet(lib, ids, name)


# --------------------------------------------------------------------------- reading
def _row(r) -> dict:
    return {k: r[k] for k in ("id", "photo_id", "species", "name", "source", "match", "taken_at", "path")}


def read_crop(lib: Library, pet_id: int) -> bytes | None:
    r = lib.conn().execute("SELECT x.crop, x.x, x.y, x.w, x.h, x.turns, p.thumb, p.view_turns" + FROM + " WHERE x.id=?", (pet_id,)).fetchone()
    if not r or r["crop"] or not r["thumb"]:
        return r["crop"] if r else None
    try:  # left out with its folder and back again: cut out of the preview
        im = faces.turn_image(faces._preview(lib, r), r["turns"])
        W, H = im.size
        x, y, w, h = faces.turn_box((r["x"], r["y"], r["w"], r["h"]), r["turns"])
        return faces.crop_jpeg(im, x * W, y * H, w * W / 1.4, h * H / 1.4)
    except Exception:  # noqa: BLE001
        return None


def names(lib: Library) -> list[str]:
    return [r[0] for r in lib.conn().execute("SELECT DISTINCT name FROM pets WHERE source='user' AND status='ok' ORDER BY name COLLATE NOCASE")]


def photo_pets(lib: Library, photo_id: int) -> list[dict]:
    """The pets in a photo from left to right, with their places in it the way it is shown."""
    out = []
    for r in lib.conn().execute("SELECT x.id, x.x, x.y, x.w, x.h, x.species, x.name, x.source, p.view_turns" + FROM
                                + " WHERE x.photo_id=? AND x.status='ok'", (photo_id,)):
        p = dict(r)
        p["x"], p["y"], p["w"], p["h"] = faces.turn_box((r["x"], r["y"], r["w"], r["h"]), p.pop("view_turns") or 0)
        out.append(p)
    return sorted(out, key=lambda p: p["x"])


def summary(lib: Library) -> dict:
    c = lib.conn()
    r = c.execute(f"SELECT COUNT(*) pets, SUM(x.source='user') named, SUM(x.source='auto') auto, SUM(x.source='suggested') suggested,"
                  f" COUNT(DISTINCT CASE WHEN {UNNAMED} THEN x.cluster_id END) groups, SUM({UNNAMED} AND x.cluster_id IS NULL) loose"
                  f"{FROM} WHERE x.status='ok' AND {LIVE}").fetchone()
    out = {k: r[k] or 0 for k in r.keys()}
    out["photos_checked"] = c.execute("SELECT COUNT(*) FROM pet_scans").fetchone()[0]
    out["photos_to_check"] = to_check(lib)
    return out


def pets(lib: Library) -> list[dict]:
    """The pets with a name, most photos first, each with its clearest picture."""
    c = lib.conn()
    out = [dict(r) for r in c.execute(
        "SELECT x.name, COUNT(DISTINCT CASE WHEN x.source!='suggested' THEN x.photo_id END) photos, SUM(x.source!='suggested') pictures,"
        f" SUM(x.source='suggested') suggested, MIN(p.taken_at) first, MAX(p.taken_at) last{FROM} WHERE x.status='ok' AND x.name IS NOT NULL AND {LIVE}"
        " GROUP BY x.name COLLATE NOCASE ORDER BY photos DESC, x.name")]
    for p in out:
        r = c.execute(f"SELECT x.id, x.species{FROM} WHERE x.name=? COLLATE NOCASE AND x.status='ok' AND {LIVE}"
                      " ORDER BY x.source='user' DESC, x.score DESC LIMIT 1", (p["name"],)).fetchone()
        p.update(pet_id=r["id"], species=r["species"])
    return out


def least(lib: Library, choice: str = "auto") -> int:
    """How many photos a pet has to be in to be listed: the number somebody selected, or what "Automatic" means here."""
    if choice.isdigit():
        return int(choice)
    n = lib.conn().execute(f"SELECT COUNT(DISTINCT lower(x.name)) + COUNT(DISTINCT CASE WHEN {UNNAMED} THEN x.cluster_id END)"
                           f"{FROM} WHERE x.status='ok' AND {LIVE}").fetchone()[0]
    return FEW_PHOTOS if n > SHORT_LIST else 0


def groups(lib: Library, offset: int = 0, limit: int = 40, min_photos: int = 0) -> dict:
    """The groups without a name that are in at least `min_photos` photos, biggest first."""
    c = lib.conn()
    where = f"{FROM} WHERE x.status='ok' AND {UNNAMED} AND x.cluster_id IS NOT NULL AND {LIVE}"
    enough = " GROUP BY x.cluster_id HAVING COUNT(DISTINCT x.photo_id)>=?"
    out = []
    for g in c.execute(f"SELECT x.cluster_id id, COUNT(*) pictures, COUNT(DISTINCT x.photo_id) photos, MIN(p.taken_at) first, MAX(p.taken_at) last{where}"
                       f"{enough} ORDER BY pictures DESC, x.cluster_id LIMIT ? OFFSET ?", (min_photos, limit, offset)).fetchall():
        rows = c.execute(f"SELECT {COLS}{where} AND x.cluster_id=? ORDER BY x.score DESC", (g["id"],)).fetchall()
        guesses = [r["name"] for r in rows if r["name"]]
        guess = max(set(guesses), key=guesses.count) if guesses else None
        species = [r["species"] for r in rows]
        out.append({**dict(g), "species": max(set(species), key=species.count), "sample": [_row(r) for r in rows[:SAMPLE]],
                    "guess": guess if guess and guesses.count(guess) * 2 > len(rows) else None})
    return {"total": c.execute(f"SELECT COUNT(*) FROM (SELECT 1{where}{enough})", (min_photos,)).fetchone()[0], "groups": out}


def pictures(lib: Library, group: int | None = None, name: str | None = None, offset: int = 0) -> dict:
    """Every picture in a group, of a pet with a name (guesses first, then the least sure), or without either."""
    c = lib.conn()
    if group is not None:
        where, args, order = f"x.cluster_id=? AND {UNNAMED}", [group], "p.taken_at, x.id"
    elif name:
        where, args, order = "x.name=? COLLATE NOCASE", [name], "x.source='user', x.source='auto', x.match, p.taken_at, x.id"
    else:
        where, args, order = f"x.cluster_id IS NULL AND {UNNAMED}", [], "x.score DESC, x.id"
    where = f"{FROM} WHERE x.status='ok' AND {LIVE} AND {where}"
    limit = -1 if group is not None else PAGE
    return {"total": c.execute("SELECT COUNT(*)" + where, args).fetchone()[0],
            "pets": [_row(r) for r in c.execute(f"SELECT {COLS}{where} ORDER BY {order} LIMIT ? OFFSET ?", [*args, limit, offset])]}
