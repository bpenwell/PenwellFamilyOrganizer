"""Manage › Names and tags: add what another drive's library knows (names, faces, tags, events, dates, stories,
speech to text) to the library that is open.

One person named everyone on their drive, and a relative scans their own. Photos are matched by what is in the files
(`match_photos`), so the folders may differ. Photos only the other drive has come in with Import first.

* **The other drive is only read.** Its catalog is copied to this computer first (`Source`), and that copy is opened.
* **What the family here set is never replaced.** Theirs fills gaps and replaces guesses (`photo_tags.source`,
  `faces.person_source`, `photos.date_source` tell which is which).
* **People are matched with care.** "Dad" there may be someone else here. `people_plan` compares the names, the faces, the
  same face named on both drives and the birth dates; whatever isn't clear is asked, and nothing starts before it is answered.
* **It can be undone, also halfway.** Each change and the row that takes it back (`merge_undo`) are saved together, one
  photo at a time. Undo leaves what the family changed since. The rows go when their photo is deleted or hidden.
* No photo file is touched.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from collections import Counter
from datetime import datetime

from . import claude_tags, clone, datefix, diag, dupes, faces, jobs, lineage, paths, people, tagkinds, transcribe
from .catalog import Library, now
from .metadata import UNCERTAIN_SOURCES

SAME_LOOKS = 0.50       # their faces are this alike: the same person
OTHER_LOOKS = 0.30      # less alike than this: probably somebody else with the same name
OTHER_NAME = 0.55       # another name here, but the faces are this alike: ask
SAME_LOOK = 0.985       # two photos are the same picture when their small pictures are this alike (of 1)
SAME_COLOUR = 18        # and their average colours at most this far apart (red + green + blue, 0-255 each)
SAMPLE = 60             # faces per person that are compared
# names that mean somebody else on every drive: never kept as a nickname
FAMILY_WORDS = {"dad", "daddy", "papa", "father", "mom", "mum", "mommy", "mama", "mother", "grandma", "grandpa", "granny",
                "grandmother", "grandfather", "nana", "me", "brother", "sister", "uncle", "aunt", "son", "daughter"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS merge_runs (run TEXT PRIMARY KEY, source_id TEXT, name TEXT, at TEXT, state TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS merge_undo (id INTEGER PRIMARY KEY, run TEXT NOT NULL,
    photo_id INTEGER REFERENCES photos(id) ON DELETE CASCADE, op TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_merge_undo_photo ON merge_undo(photo_id);
CREATE INDEX IF NOT EXISTS ix_merge_undo_run ON merge_undo(run, id);
"""
LIVE = "status NOT IN ('missing','archived')"


class CantMerge(Exception):
    pass


# where the family here had said something else than the family there: theirs stayed, and they can look at each one
DIFFERS = """
CREATE TABLE IF NOT EXISTS merge_differs(
    id INTEGER PRIMARY KEY, run TEXT NOT NULL, photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, what TEXT NOT NULL, data TEXT NOT NULL, label TEXT NOT NULL, answered INTEGER NOT NULL DEFAULT 0,
    UNIQUE(photo_id, kind, what));
"""


def ensure_schema(c) -> None:
    for name, sql in (("merge_undo", SCHEMA), ("merge_differs", DIFFERS)):
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone():
            c.executescript(sql)
            c.commit()


# --------------------------------------------------------------------------- the other drive
def _work_dir() -> str:
    return os.path.join(paths.app_data_dir(), "merge-tmp")


def _copy_db(db: str, to_dir: str) -> None:
    """A database and its second file (-wal), copied as they belong together. A program closing it folds the second file
    into the first and removes it: copied halfway through that, the newest names would be missing, so it's copied again."""
    def state():
        out = []
        for x in ("", "-wal"):
            try:
                st = os.stat(db + x)
                out.append((st.st_size, st.st_mtime_ns))
            except FileNotFoundError:
                out.append(None)
        return out

    to = os.path.join(to_dir, os.path.basename(db))
    for _ in range(5):
        before = state()
        for x in ("", "-wal"):
            if os.path.exists(to + x):
                os.remove(to + x)
        try:
            shutil.copyfile(db, to)
            if before[1]:
                shutil.copyfile(db + "-wal", to + "-wal")
        except FileNotFoundError:
            if not os.path.exists(db):
                raise
            continue
        if state() == before:
            return
        time.sleep(0.2)
    raise CantMerge("The other drive's library is being changed right now. Close Hand-Down Drive wherever that drive is open, then try again.")


class Source:
    """The other drive's library, opened from a copy on this computer: nothing is ever written to that drive."""

    shared = False  # a file somebody sent (sharefile.py)

    def extra(self) -> dict[str, int | None]:
        """People to ask about although they're in no photo on both."""
        return {}

    def __init__(self, root: str, lib_dir: str, label: str = ""):
        self.dir = os.path.join(_work_dir(), uuid.uuid4().hex)
        self.lib = None
        db = os.path.join(lib_dir, "catalog.sqlite")
        try:
            os.makedirs(self.dir, exist_ok=True)
            need = sum(os.path.getsize(db + x) for x in ("", "-wal") if os.path.exists(db + x))
            if shutil.disk_usage(self.dir).free < need + 200_000_000:
                raise CantMerge("There isn't enough free space on this computer to read the other drive's names. Make some room, then try again.")
            _copy_db(db, self.dir)
            for name in ("library.json", "known-places.json"):
                p = os.path.join(lib_dir, name)
                if os.path.exists(p):
                    shutil.copyfile(p, os.path.join(self.dir, name))
            self.lib = Library(root, self.dir)
            c = self.lib.conn()
            if c.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise CantMerge("The other drive's library couldn't be read properly. Open that drive in Hand-Down Drive once, close it, then try again.")
            lineage.ensure_schema(c)
            transcribe.ensure_schema(c)
            c.commit()
        except sqlite3.DatabaseError as e:
            self.close()
            raise CantMerge("The other drive's library couldn't be read. Open that drive in Hand-Down Drive once, close it, then try again.") from e
        except BaseException:
            self.close()
            raise
        self.id = (self.lib.info or {}).get("id") or ""
        self.label = label or (self.lib.info or {}).get("name") or "the other drive"
        self.crops_db = os.path.join(lib_dir, "faces.sqlite")
        try:
            size, wal = os.path.getsize(self.crops_db), os.path.getsize(self.crops_db + "-wal")
            if wal and size + wal + 200_000_000 < shutil.disk_usage(self.dir).free:
                # that drive was unplugged with the app open: its last pictures are in a second file
                _copy_db(self.crops_db, self.dir)
                self.crops_db = os.path.join(self.dir, "faces.sqlite")
        except (OSError, CantMerge):
            pass  # no second file (any more), or it's being changed: the pictures are read from the drive
        self._local = threading.local()

    def crop(self, face_id: int) -> bytes | None:
        """A small picture of a face there. Read without leaving anything on that drive."""
        c = getattr(self._local, "c", None)
        try:
            if c is None:
                if not os.path.isfile(self.crops_db):
                    return None
                from urllib.request import pathname2url

                mode = "mode=rw" if self.crops_db.startswith(self.dir) else "immutable=1"
                c = self._local.c = sqlite3.connect(f"file:{pathname2url(self.crops_db)}?{mode}", uri=True)
            r = c.execute("SELECT data FROM tiles WHERE key=?", (str(face_id),)).fetchone()
            return bytes(r[0]) if r else None
        except sqlite3.Error:
            return None

    def done(self) -> None:
        """This thread is finished with it."""
        c = getattr(getattr(self, "_local", None), "c", None)
        if c is not None:
            c.close()
            self._local.c = None
        if self.lib is not None:
            self.lib.close()

    def close(self) -> None:
        self.done()
        shutil.rmtree(self.dir, ignore_errors=True)


def clean_up() -> None:
    """Copies left from a time the app was closed in the middle."""
    shutil.rmtree(_work_dir(), ignore_errors=True)


# --------------------------------------------------------------------------- which photo is which
def _cleared_out(d) -> dict[str, dict[str, list[int]]]:
    """Copies the family here cleared out (deleted or archived) and kept another photo for: fingerprint -> the photo kept."""
    out: dict[str, dict[str, list[int]]] = {"quick_hash": {}, "content_key": {}}
    if not d.execute("SELECT 1 FROM sqlite_master WHERE name='file_changes'").fetchone():
        return out
    live = {r[0] for r in d.execute(f"SELECT id FROM photos WHERE {LIVE}")}
    kept: dict[int, int] = {}
    for pid, reason in d.execute("SELECT photo_id, reason FROM file_changes WHERE reason LIKE 'delete (kept %' OR reason LIKE 'archive (kept %' ORDER BY id"):
        m = re.search(r"\(kept (\d+)\)$", reason)
        if m:
            kept[pid] = int(m.group(1))
    for r in d.execute("SELECT photo_id, quick_hash, content_key FROM origins"):
        pid, seen = r["photo_id"], set()
        while pid in kept and pid not in live and pid not in seen:  # the one kept may have been cleared out for a better one later
            seen.add(pid)
            pid = kept[pid]
        if seen and pid in live:
            for k, m in out.items():
                if r[k] and pid not in m.setdefault(r[k], []):
                    m[r[k]].append(pid)
    return out


def _taken(r) -> datetime | None:
    """When the camera says it was taken; None for a guess."""
    try:
        return datetime.fromisoformat(r["taken_at"][:19]) if r["date_source"] in ("exif", "xmp") and r["taken_at"] else None
    except ValueError:
        return None


def _resized(s, d, left: list[int]) -> dict[int, list[int]]:
    """Smaller or re-saved copies (texted, from Facebook): {photo there: photos here that show the same picture}, for the
    ones there (`left`) without a match by file. Two shots of a burst look nearly the same too, and may have other people in
    them: the camera's times must agree, and without a time it must be the only photo it can be."""
    if faces.np is None or not left:
        return {}
    cols = f"SELECT id, dhash, look, width, height, taken_at, date_source FROM photos WHERE kind='photo' AND length(dhash)>=22 AND length(look)=256 AND {LIVE}"
    want = set(left)
    theirs, ours = [r for r in s.execute(cols) if r["id"] in want], d.execute(cols).fetchall()
    bands: dict[tuple[int, int], list] = {}
    for r in ours:
        v = int(r["dhash"][:16], 16)
        if min(r["look"]) != max(r["look"]) and 6 <= v.bit_count() <= 58:  # plain pictures (a black one, the sky) look like everything
            for b in range(4):
                bands.setdefault((b, (v >> b * 16) & 0xFFFF), []).append((v, r))
    out: dict[int, list[int]] = {}
    unsure: dict[int, list[int]] = {}  # photo here -> the ones there that may be it, going by looks alone
    for r in theirs:
        if min(r["look"]) == max(r["look"]):
            continue
        v, t, col = int(r["dhash"][:16], 16), _taken(r), dupes._colour(r["dhash"])
        near = {o["id"]: o for b in range(4) for w, o in bands.get((b, (v >> b * 16) & 0xFFFF), ()) if (v ^ w).bit_count() <= dupes.NEAR_BITS}
        sure, maybe = [], []
        for o in near.values():
            if sum(abs(x - y) for x, y in zip(col, dupes._colour(o["dhash"]))) > SAME_COLOUR or not _same_shape(r, o):
                continue
            if _alike(r["look"], o["look"]) < SAME_LOOK:
                continue
            u = _taken(o)
            if not (t and u):
                maybe.append(o)
            elif abs((t - u).total_seconds()) <= 1:
                sure.append(o)
        if sure:
            out[r["id"]] = [o["id"] for o in sure]
        elif len(maybe) == 1 or maybe and _taken(maybe[0]) and len({_taken(o) for o in maybe}) == 1:
            out[r["id"]] = [o["id"] for o in maybe]
            for o in maybe:
                unsure.setdefault(o["id"], []).append(r["id"])
    for many in unsure.values():
        if len(many) > 1:
            for i in many:
                out.pop(i, None)
    return out


def _alike(a: bytes, b: bytes) -> float:
    """How alike two photos' small pictures are (their correlation, up to 1)."""
    x, y = (faces.np.frombuffer(v, dtype="uint8").astype("float32") for v in (a, b))
    x, y = x - x.mean(), y - y.mean()
    return float(x @ y / (faces.np.linalg.norm(x) * faces.np.linalg.norm(y)))


def _same_shape(a, b) -> bool:
    if not (a["width"] and a["height"] and b["width"] and b["height"]):
        return False
    x, y = a["width"] / a["height"], b["width"] / b["height"]
    return abs(x - y) / max(x, y) <= 0.02


def match_photos(s, d) -> tuple[dict[int, list[tuple[int, bool]]], dict]:
    """{photo there: [(photo here, is it the same picture?)]}, and counts. A cropped photo there also matches the untouched
    one here (its first fingerprint), a copy that was cleared out here matches the photo it was cleared out for, and a smaller or
    re-saved copy the picture it shows (`_resized`), but then the places of the faces don't."""
    by: dict[str, dict[str, list[int]]] = {"sha1": {}, "quick_hash": {}, "content_key": {}}
    sha_of = {}
    for r in d.execute(f"SELECT id, sha1, quick_hash, content_key FROM photos WHERE {LIVE}"):
        sha_of[r["id"]] = r["sha1"]
        for k, m in by.items():
            if r[k]:
                m.setdefault(r[k], []).append(r["id"])
    first = {r["photo_id"]: r for r in s.execute("SELECT photo_id, quick_hash, content_key FROM origins")}
    cleared = _cleared_out(d)
    out: dict[int, list[tuple[int, bool]]] = {}
    n = {"both": 0, "resized": 0, "only_there": 0}
    left = []
    for r in s.execute(f"SELECT id, kind, sha1, quick_hash, content_key FROM photos WHERE {LIVE}"):
        hit = by["sha1"].get(r["sha1"] or "")
        if not hit:
            hit = [i for i in by["quick_hash"].get(r["quick_hash"] or "", []) if not (r["sha1"] and sha_of[i])]
        hit = hit or by["content_key"].get(r["content_key"] or "")
        if hit:
            out[r["id"]] = [(i, True) for i in hit]
            n["both"] += 1
            continue
        hit = cleared["quick_hash"].get(r["quick_hash"] or "") or cleared["content_key"].get(r["content_key"] or "")
        if hit:  # an import doesn't bring it back either
            out[r["id"]] = [(i, False) for i in hit]
            n["both"] += 1
            continue
        n["only_there"] += r["kind"] in ("photo", "video")
        o = first.get(r["id"])
        if o:
            hit = by["quick_hash"].get(o["quick_hash"] or "") or by["content_key"].get(o["content_key"] or "")
            if hit:
                out[r["id"]] = [(i, False) for i in hit]
                continue
        left.append(r["id"])
    for i, hit in _resized(s, d, left).items():
        out[i] = [(x, False) for x in hit]
        n["resized"] += 1
        n["only_there"] -= 1
    return out, n


# --------------------------------------------------------------------------- who is who
def _counts(c) -> dict[str, int]:
    return {r[0]: r[1] for r in c.execute(
        "SELECT t.name, COUNT(pt.photo_id) FROM tags t LEFT JOIN photo_tags pt ON pt.tag_id=t.id AND pt.status!='rejected'"
        " WHERE t.grp='People' GROUP BY t.id")}


def _box(r) -> tuple:
    return r["x"], r["y"], r["w"], r["h"]


def _named_together(s, d, pairs) -> dict[str, Counter]:
    """The same face in the same photo, named by hand on both drives: {name there: {name here: times}}."""
    sql = "SELECT photo_id, x, y, w, h, person FROM faces WHERE person_source='user' AND status='ok'"
    here: dict[int, list] = {}
    for r in d.execute(sql):
        here.setdefault(r["photo_id"], []).append(r)
    out: dict[str, Counter] = {}
    for r in s.execute(sql):
        for pid, same in pairs.get(r["photo_id"], ()):
            hit = faces._same_spot(here.get(pid, ()), _box(r)) if same else None
            if hit is not None:
                out.setdefault(r["person"], Counter())[hit["person"]] += 1
    return out


def _born_apart(a: str | None, b: str | None) -> bool:
    a, b = (a or "").strip(), (b or "").strip()
    n = min(len(a), len(b))
    return n >= 4 and a[:n] != b[:n]


def people_plan(src: Library, dst: Library, pairs, extra: dict | None = None) -> list[dict]:
    """Everyone named there in a photo that is here too, and who that is here: `kind` is "same" (sure), "new" (nobody here), or "ask" with `here` as
    the possible person and `why`. "same" is only said on evidence: a name alone is not enough."""
    s, d = src.conn(), dst.conn()
    theirs, ours = _counts(s), _counts(d)
    info = {people._key(r["name"]): r for r in s.execute("SELECT * FROM people")}
    mine = {people._key(r["name"]): r for r in d.execute("SELECT * FROM people")}
    in_both: dict[str, set[int]] = {}
    for pid, name in list(s.execute("SELECT pt.photo_id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.grp='People' AND pt.status!='rejected'")) \
            + list(s.execute("SELECT photo_id, person FROM faces WHERE person_source IN ('user','auto') AND status='ok'")):
        if pid in pairs:
            in_both.setdefault(name, set()).add(pid)
    for name in extra or ():
        in_both.setdefault(name, set())
    here = {people._key(n): n for n in [r["name"] for r in mine.values()] + list(ours)}
    together = _named_together(s, d, pairs)
    # a name written in the photo's own file is the same person on both drives
    in_file = "SELECT pt.photo_id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.grp='People' AND pt.source='file' AND pt.status='ok'"
    filed = {(r[0], people._key(r[1])) for r in d.execute(in_file)}
    filed = Counter(people._key(r[1]) for r in s.execute(in_file) for pid, _ in pairs.get(r[0], ()) if (pid, people._key(r[1])) in filed)
    face_there, face_here = faces.people_faces(src), faces.people_faces(dst)
    refs_there = faces._person_refs(src) if faces.np is not None else {}
    refs_here = faces._person_refs(dst) if faces.np is not None else {}
    looks: dict[str, dict[str, float]] = {}
    if refs_there and refs_here:
        for n, R in refs_there.items():
            cols, S = faces._scores(R[:: max(1, len(R) // SAMPLE)], refs_here)
            looks[people._key(n)] = {people._key(m): float(v) for m, v in zip(cols, S.mean(axis=0))}
    out = []
    for n in sorted(in_both, key=lambda x: (-len(in_both[x]), x.lower())):
        k = people._key(n)
        same = together.get(n, Counter())
        look = looks.get(k, {})
        t = here.get(k)
        e = {"name": n, "photos": len(in_both[n]), "face": (face_there.get(n.lower()) or {}).get("face_id") or (extra or {}).get(n), "here": t, "why": ""}
        if t:
            tk = people._key(t)
            agree = sum(v for m, v in same.items() if people._key(m) == tk)
            differ = sum(same.values()) - agree
            agree += filed[k]
            like = look.get(tk)
            a, b = info.get(k), mine.get(tk)
            born = (a and a["birth_date"]) or "", (b and b["birth_date"]) or ""
            if _born_apart(*born):
                e.update(kind="ask", why="The birth dates are different.")
            elif differ and differ >= agree:
                e.update(kind="ask", why="The same face has another name here.")
            elif like is not None and like < OTHER_LOOKS and not agree:
                e.update(kind="ask", why="Their faces don't look alike.")
            elif agree or (like is not None and like >= SAME_LOOKS) or (len(born[0]) == 10 and born[0] == born[1]):
                e["kind"] = "same"
            elif not ours.get(t):
                e["kind"] = "same"  # only a name here, on no photo at all
            else:
                e.update(kind="ask", why="The name is the same, but the app can't tell if the person is.")
        else:
            maybe, why = None, ""
            if same:
                maybe, why = same.most_common(1)[0][0], "The same face has this name here."
            else:
                nick = lambda r: {people._key(x) for x in ((r and r["aliases"]) or "").split(",") if x.strip()}  # noqa: E731
                maybe = next((m["name"] for mk, m in mine.items() if k in nick(m) or mk in nick(info.get(k))), None)
                why = "It's a nickname."
                if not maybe and look:
                    mk = max(look, key=look.get)
                    if look[mk] >= OTHER_NAME and mk not in {people._key(x) for x in theirs}:
                        maybe, why = here.get(mk), "Their faces look alike."
            e.update({"kind": "ask", "here": maybe, "why": why} if maybe else {"kind": "new"})
        if e["here"]:
            e["here_photos"] = ours.get(e["here"], 0)
            e["here_face"] = (face_here.get(e["here"].lower()) or {}).get("face_id")
        out.append(e)
    return out


def free_name(dst: Library, name: str, label: str) -> str:
    """A name for somebody who isn't the person with that name here."""
    label = re.sub(r"[,;&+/()]|\band\b", " ", label, flags=re.I)
    base = f"{name} ({re.sub(r'\s+', ' ', label).strip() or 'other drive'})"
    out, n = base, 2
    while people.find(dst, out):
        out, n = f"{base} {n}", n + 1
    return out


def _saved_answers(dst: Library, source_id: str) -> dict:
    try:
        return json.loads(dst.meta_get(f"merge_people:{source_id}") or "{}")
    except (ValueError, TypeError):
        return {}


def decide(dst: Library, plan: list[dict], answers: dict, label: str = "") -> dict[str, str | None]:
    """{name there: name here, or None to leave them out}. Raises when somebody hasn't been answered about.
    An answer is {"as": "same" | "new" | "skip", "name": the new name}."""
    out: dict[str, str | None] = {}
    taken: set[str] = set()
    for e in plan:
        a = answers.get(e["name"]) or {}
        how = a.get("as") or {"same": "same", "new": "new"}.get(e["kind"])
        if how == "skip":
            out[e["name"]] = None
        elif how == "same" and e["here"]:
            out[e["name"]] = e["here"]
        elif how == "new":
            name = re.sub(r"\s+", " ", str(a.get("name") or "").strip())
            if not name:
                name = free_name(dst, e["name"], label) if people.find(dst, e["name"]) else e["name"]
            if name != e["name"] and people.several_people(name):
                raise CantMerge(f'"{name}" looks like several people. Use one name per person.')
            # a name given in an earlier run is that same person again
            if people.find(dst, name) and name != a.get("known") or people._key(name) in taken:
                raise CantMerge(f'There is already somebody called "{name}" here. Give {e["name"]} another name.')
            taken.add(people._key(name))
            out[e["name"]] = name
        else:
            raise CantMerge(f'Say first who "{e["name"]}" is.')
    return out


# --------------------------------------------------------------------------- bringing it over
def _row(r) -> dict | None:
    return {k: r[k] for k in r.keys()} if r is not None else None


TAG = ("source", "confidence", "status", "note", "updated_at")
FACE = ("person", "person_source", "rejected", "status")


def _other_date(s, p) -> bool:
    return p["date_source"] == "user" and s["date_source"] == "user" and s["taken_at"] != p["taken_at"]


def _better_date(s, p) -> bool:
    if not s["taken_at"] or (s["taken_at"], s["date_source"]) == (p["taken_at"], p["date_source"]) or p["date_source"] == "user":
        return False
    guess = p["date_source"] in UNCERTAIN_SOURCES or not p["date_source"]
    return not (s["date_source"] in UNCERTAIN_SOURCES or not s["date_source"] or (not guess and (s["date_source"] != "user" or s["taken_at"] == p["taken_at"])))


def speech_to_add(s, d, pairs) -> set[int]:
    """The videos there with their speech written down that have none here."""
    heard = {r[0] for r in s.execute("SELECT t.photo_id FROM transcript_progress t JOIN photos p ON p.id=t.photo_id WHERE t.state='done' AND p.kind='video'")}
    here = {r[0] for r in d.execute("SELECT photo_id FROM transcript_segments UNION SELECT photo_id FROM transcript_progress")} if heard else set()
    ours = {r[0] for r in d.execute(f"SELECT id FROM photos WHERE {LIVE}")} - here if heard else set()
    return {sid for sid in heard if any(same and pid in ours for pid, same in pairs.get(sid, ()))}


def pets_to_add(s, d, pairs) -> set[int]:
    """The photos there with a pet's name that isn't on them here."""
    return _tags_to_add(s, d, pairs, lambda n: n, "t.grp='Pets'")


def _tags_to_add(s, d, pairs, person, which: str, but: set[int] | frozenset = frozenset()) -> set[int]:
    sql = f"SELECT pt.photo_id, t.grp, t.name, pt.source, pt.status, pt.confidence FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE {which}"
    here = {pid for v in pairs.values() for pid, _ in v}
    tags = {(r[0], r[1], r[2].lower()): (r[3], r[4]) for r in d.execute(sql) if r[0] in here}
    out: set[int] = set()
    for sid, grp, name, source, status, sure in s.execute(sql):
        if sid in but or sid in out or sid not in pairs:
            continue
        name = person(name) if grp == "People" else name
        for pid, same in pairs[sid] if name else ():
            if source in ("face", "pet") and (same and source == "face" or sure < 1):
                continue
            by_hand = source in ("user", "face", "pet")
            old = tags.get((pid, grp, name.lower()))
            if old is None or by_hand and (old[0] != "user" or old[1] != status):
                out.add(sid)
    return out


def something_to_add(s, d, pairs, person, keep: list[str] | tuple = ()) -> set[int]:
    """The photos there that know something their photo here doesn't: a name, a tag, a date, a story. Only these are gone through;
    most photos of a big drive have nothing to add. Reads each table once. `person`: their name for somebody -> the name here.
    `keep`: what isn't wanted (clone.KEEPABLE)."""
    out: set[int] = set()
    here = {pid for v in pairs.values() for pid, _ in v}
    FIELDS = "id, path, kind, taken_at, date_source, priority"
    ours = {r["id"]: r for r in d.execute(f"SELECT {FIELDS} FROM photos WHERE {LIVE}") if r["id"] in here}
    told: dict[str, set[str]] = {}
    for path, body in s.execute("SELECT target_key, body FROM stories WHERE target='photo'"):
        told.setdefault(path, set()).add(body)
    told_here = {(r[0].lower(), r[1]) for r in d.execute("SELECT target_key, body FROM stories WHERE target='photo'")} if told else set()
    scanned, scanned_here = ({r[0] for r in c.execute("SELECT photo_id FROM face_scans")} for c in (s, d))
    for r in s.execute(f"SELECT {FIELDS} FROM photos"):
        for pid, same in pairs.get(r["id"], ()):
            p = ours.get(pid)
            if p is not None and (any((p["path"].lower(), x) not in told_here for x in told.get(r["path"], ())) or r["priority"] == 1 and p["priority"] == 0 or _better_date(r, p) or _other_date(r, p) or same and r["id"] in scanned and pid not in scanned_here):
                out.add(r["id"])
    if "speech" not in keep:
        out |= speech_to_add(s, d, pairs)
    out |= _tags_to_add(s, d, pairs, person, "t.grp!='Pets'" if "pets" in keep else "1", out)
    faces_here: dict[int, list] = {}
    for f in d.execute("SELECT photo_id, x, y, w, h, person, person_source, status, match, rejected FROM faces"):
        if f["photo_id"] in here:
            faces_here.setdefault(f["photo_id"], []).append(f)
    for f in s.execute("SELECT photo_id, x, y, w, h, person, person_source, status, rejected FROM faces"
                       " WHERE person_source='user' OR status!='ok' OR rejected IS NOT NULL"):
        sid = f["photo_id"]
        if sid in out or sid not in pairs:
            continue
        name = person(f["person"]) if f["person"] and f["person_source"] == "user" and f["status"] == "ok" else None
        no = {x.lower() for x in (person(x) for x in (f["rejected"] or "").split("\n") if x) if x}
        for pid, same in pairs[sid]:
            if not same:
                continue
            old = faces._same_spot(faces_here.get(pid, []), _box(f))
            if old is None:
                add = bool(name)
            elif _settled(old):
                add = bool(name) and (old["person"] or "").lower() != name.lower()
            else:
                add = bool(name) or f["status"] == "ignored" or bool(no - faces._rejected(old))
            if add:
                out.add(sid)
    return out


class _Writer:
    """Makes the changes and notes how to take each one back. The caller commits, so both are saved or neither."""

    def __init__(self, src: Library, dst: Library, who: dict[str, str | None], label: str, run: str, crop=None, careful: bool = False, keep: list[str] | tuple = ()):
        self.keep = keep  # what isn't wanted (clone.KEEPABLE)
        self.src, self.dst, self.who, self.label, self.run = src, dst, who, label, run
        self.s, self.d = src.conn(), dst.conn()
        self.crop = crop or (lambda fid: None)
        # a shared file: where the app here knows somebody well and is sure, another name from outside is only a question
        self.sure_here = faces.known_well(dst) if careful else set()
        self.lower = {k.lower(): v for k, v in who.items()}
        self.crops: list[tuple[str, bytes]] = []
        self.srt: list[int] = []
        self.n = Counter({k: 0 for k in ("faces", "tags", "dates", "stories", "people", "places", "event_names", "favorites",
                                         "transcripts", "kept", "photos")})

    def undo(self, op: str, pid: int | None = None, **data) -> None:
        self.d.execute("INSERT INTO merge_undo(run, photo_id, op, data) VALUES (?,?,?,?)", (self.run, pid, op, json.dumps(data)))

    def differs(self, pid: int, kind: str, what: str, **data) -> None:
        """Said one way here and another way there: it stays as it is here, and is kept to be looked at (`differences`)."""
        self.n["kept"] += 1
        self.d.execute("INSERT OR IGNORE INTO merge_differs(run, photo_id, kind, what, data, label) VALUES (?,?,?,?,?,?)",
                       (self.run, pid, kind, what.lower(), json.dumps(data), self.label))

    def person(self, name: str) -> str | None:
        return self.lower.get((name or "").lower())

    def tag_id(self, grp: str, name: str) -> int:
        tid = self.dst.tag_id(grp, name, create=False)
        if tid is None:
            tid = self.dst.tag_id(grp, name)
            self.undo("new_tag", tag=tid)
        if grp == "People" and self.d.execute("INSERT OR IGNORE INTO people(name) SELECT ? WHERE NOT EXISTS"
                                              " (SELECT 1 FROM people WHERE name=? COLLATE NOCASE)", (name, name)).rowcount > 0:
            self.undo("person", before=None, after=_row(self._person_row(name)))
        return tid

    def _person_row(self, name: str):
        return self.d.execute("SELECT * FROM people WHERE name=? COLLATE NOCASE", (name,)).fetchone()

    # ---- one photo
    def photo(self, sid: int, pid: int, same: bool) -> None:
        before = sum(v for k, v in self.n.items() if k != "kept")
        s = self.s.execute("SELECT * FROM photos WHERE id=?", (sid,)).fetchone()
        p = self.d.execute(f"SELECT * FROM photos WHERE id=? AND {LIVE}", (pid,)).fetchone()
        if s is None or p is None:
            return
        self._tags(sid, pid, same)
        if same:
            self._faces(sid, s, pid, p)
        self._date(s, p)
        if s["priority"] == 1 and p["priority"] == 0:
            self.d.execute("UPDATE photos SET priority=1 WHERE id=?", (pid,))
            self.undo("favorite", pid)
            self.n["favorites"] += 1
        for st in self.s.execute("SELECT * FROM stories WHERE target='photo' AND target_key=?", (s["path"],)).fetchall():
            self.story(st, "photo", p["path"], pid)
        if s["kind"] == "video" and same and "speech" not in self.keep:
            self._speech(sid, pid)
        self.n["photos"] += sum(v for k, v in self.n.items() if k != "kept") > before

    def set_tag(self, pid: int, grp: str, name: str, source: str, confidence, status: str, note) -> None:
        tid = self.dst.tag_id(grp, name, create=False)
        old = self.d.execute("SELECT * FROM photo_tags WHERE photo_id=? AND tag_id=?", (pid, tid)).fetchone() if tid else None
        if old is not None:
            if old["source"] == "user":
                if source == "user" and old["status"] != status:
                    self.differs(pid, "tag", f"{grp}/{name}/{status}", grp=grp, name=name, status=status)
                return
            if source != "user":
                return
        elif status == "rejected" and tid is None:
            return  # a tag nobody uses here needs no "not this"
        tid = tid or self.tag_id(grp, name)
        if grp == "People":
            self.tag_id(grp, name)  # their row in `people` too
        new = (source, confidence, status, note, now())
        self.d.execute("INSERT OR REPLACE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                       " VALUES (?,?,?,?,?,?,?)", (pid, tid, *new))
        self.undo("tag", pid, tag=tid, before=[old[k] for k in TAG] if old is not None else None, after=list(new))
        self.n["tags"] += 1

    def _tags(self, sid: int, pid: int, same: bool) -> None:
        for r in self.s.execute("SELECT t.grp, t.name, pt.* FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=?", (sid,)).fetchall():
            name, source = r["name"], r["source"]
            if r["grp"] == "Pets" and "pets" in self.keep:
                continue
            if source in ("face", "pet"):  # a face's name comes with its face (pets are looked for again here); without one only what somebody named by hand
                if same and source == "face" or r["confidence"] < 1:
                    continue
                source = "user"
            if r["grp"] == "People":
                name = self.person(name)
                if not name:
                    continue
            self.set_tag(pid, r["grp"], name, source, r["confidence"], r["status"], r["note"])

    def _faces(self, sid: int, s, pid: int, p) -> None:
        d = self.d
        scan = self.s.execute("SELECT * FROM face_scans WHERE photo_id=?", (sid,)).fetchone()
        theirs = self.s.execute("SELECT * FROM faces WHERE photo_id=?", (sid,)).fetchall()
        if scan is None and not theirs:
            return
        fresh = d.execute("SELECT 1 FROM face_scans WHERE photo_id=?", (pid,)).fetchone() is None
        ours = d.execute("SELECT * FROM faces WHERE photo_id=?", (pid,)).fetchall()
        # somebody here took this person off this photo, or has them on another face in it
        off = {r[0].lower() for r in d.execute("SELECT t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=?"
                                               " AND t.grp='People' AND pt.source='user' AND pt.status='rejected'", (pid,))}
        for f in theirs:
            name = self.person(f["person"]) if f["person"] and f["person_source"] in ("user", "auto") else None
            by_hand = bool(name) and f["person_source"] == "user" and f["status"] == "ok"
            no = {x for x in (self.person(x) for x in (f["rejected"] or "").split("\n") if x) if x}
            old = faces._same_spot(ours, _box(f))
            if old is None:
                if not (fresh or by_hand):
                    continue
                clash = by_hand and (name.lower() in off or any(o["person_source"] == "user" and o["person"].lower() == name.lower() for o in ours))
                if clash:
                    self.n["kept"] += 1
                    if not fresh:
                        continue
                    name = None
                if name:
                    self.tag_id("People", name)
                # a stranger to them can be family here: that face is still open
                vals = {"photo_id": pid, **{k: f[k] for k in ("x", "y", "w", "h", "score", "embedding", "solo", "turns", "by_hand")},
                        "status": "ignored" if f["status"] == "ignored" else "ok", "person": name,
                        "person_source": f["person_source"] if name else None, "match": f["match"] if name else None,
                        "rejected": "\n".join(sorted(no)) or None, "updated_at": now()}
                fid = d.execute(f"INSERT INTO faces({', '.join(vals)}) VALUES ({', '.join('?' * len(vals))})", list(vals.values())).lastrowid
                self.undo("new_face", pid, face=fid, after=[vals[k] for k in FACE])
                self.n["faces"] += 1
                pic = self.crop(f["id"])
                if pic:
                    self.crops.append((str(fid), pic))
                continue
            if _settled(old):
                if by_hand and (old["person"] or "").lower() != name.lower():
                    self.differs(pid, "face", f"{old['id']}/{name}", face=old["id"], name=name)
                continue
            said_no = faces._rejected(old)
            new = {k: old[k] for k in FACE}
            if by_hand:
                if name.lower() in said_no | off or any(o["id"] != old["id"] and o["person_source"] == "user" and o["person"].lower() == name.lower() for o in ours) \
                        or old["person_source"] == "auto" and old["person"].lower() != name.lower() and old["person"].lower() in self.sure_here:
                    self.differs(pid, "face", f"{old['id']}/{name}", face=old["id"], name=name)
                else:
                    self.tag_id("People", name)
                    new.update(person=name, person_source="user", status="ok")
            elif f["status"] == "ignored" and old["person_source"] != "auto":
                new["status"] = "ignored"
            no = {x for x in no if x.lower() not in said_no and x.lower() != (new["person"] or "").lower()}
            if no:
                new["rejected"] = "\n".join([x for x in (old["rejected"] or "").split("\n") if x] + sorted(no))
            if all(new[k] == old[k] for k in FACE):
                continue
            named = new["person_source"] == "user"
            d.execute("UPDATE faces SET person=?, person_source=?, rejected=?, status=?, match=?, unknown=?, cluster_id=?, updated_at=? WHERE id=?",
                      (*(new[k] for k in FACE), None if named else old["match"], 0 if named else old["unknown"],
                       None if named or new["status"] != "ok" else old["cluster_id"], now(), old["id"]))
            self.undo("face", pid, face=old["id"], before=[*(old[k] for k in FACE[:3]), "ignored" if old["status"] == "ignored" else "ok"], after=[new[k] for k in FACE], unknown=old["unknown"])
            self.n["faces"] += named
        if fresh:  # looked at on the other drive already; if that was an earlier version of the file it's looked at again here
            up_to_date = scan is not None and (scan["quick_hash"] or "") == (s["quick_hash"] or "")
            d.execute("INSERT INTO face_scans(photo_id, quick_hash, faces, source, scanned_at) VALUES (?,?,?,?,?)",
                      (pid, p["quick_hash"] if up_to_date else "-", len(theirs), scan["source"] if scan else "none", now()))
            self.undo("scan", pid)

    def _date(self, s, p) -> None:
        if not _better_date(s, p):
            if _other_date(s, p):
                self.differs(p["id"], "date", s["taken_at"] or "", taken_at=s["taken_at"])
            return
        old = [p["taken_at"], p["date_source"]]
        self.d.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=?", (s["taken_at"], s["date_source"], p["id"]))
        if s["date_source"] == "user":
            datefix.remember(self.dst, [p["id"]], {p["id"]: tuple(old)})  # waits for Manage › Dates, like one fixed here
        self.undo("date", p["id"], before=old, after=[s["taken_at"], s["date_source"]])
        if p["event_id"]:
            from .scanner import _event_span

            _event_span(self.d, p["event_id"])
        self.n["dates"] += 1

    def _speech(self, sid: int, pid: int) -> None:
        if self.d.execute("SELECT 1 FROM transcript_segments WHERE photo_id=? UNION SELECT 1 FROM transcript_progress WHERE photo_id=?", (pid, pid)).fetchone():
            return
        done = self.s.execute("SELECT * FROM transcript_progress WHERE photo_id=? AND state='done'", (sid,)).fetchone()
        if done is None:
            return
        rows = self.s.execute("SELECT start_ms, end_ms, text FROM transcript_segments WHERE photo_id=?", (sid,)).fetchall()
        self.d.executemany("INSERT INTO transcript_segments VALUES (?,?,?,?)", [(pid, *tuple(r)) for r in rows])
        vals = {**_row(done), "photo_id": pid}
        self.d.execute(f"INSERT INTO transcript_progress({', '.join(vals)}) VALUES ({', '.join('?' * len(vals))})", list(vals.values()))
        self.undo("speech", pid)
        self.srt.append(pid)
        self.n["transcripts"] += 1

    def story(self, st, target: str, key: str, pid: int | None = None) -> None:
        if self.d.execute("SELECT 1 FROM stories WHERE target=? AND target_key=? COLLATE NOCASE AND body=?", (target, key, st["body"])).fetchone():
            return
        at = now()
        sid = self.d.execute("INSERT INTO stories(target, target_key, title, body, author, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                             (target, key, st["title"], st["body"], st["author"], st["created_at"], at)).lastrowid
        self.undo("story", pid, story=sid, at=at)
        self.n["stories"] += 1

    def pictures(self) -> None:
        """Pictures of people from a shared file, to look for them by."""
        n = 0
        for r in self.s.execute("SELECT person, embedding, picture FROM person_refs ORDER BY id").fetchall():
            name = self.person(r["person"])
            if name and faces.add_ref(self.d, name, bytes(r["embedding"]), r["picture"], self.run):
                self.tag_id("People", name)
                n += 1
        if n:
            self.undo("refs", run=self.run)
            self.n["pictures"] += n
        self.d.commit()

    # ---- what isn't about one photo
    def events(self, pairs) -> None:
        """An event named there names the event here that holds the same photos (at least half of it). Where the event here has
        a name of its own, or holds more than that, the name goes on the photos as a tag."""
        for ev in self.s.execute("SELECT * FROM events WHERE status IN ('confirmed','tagged') AND (name IS NOT NULL OR place IS NOT NULL)").fetchall():
            ids = [pid for (sid,) in self.s.execute("SELECT id FROM photos WHERE event_id=?", (ev["id"],)).fetchall() for pid, _ in pairs.get(sid, ())]
            inside: dict[int | None, list[int]] = {}
            for pid in ids:
                r = self.d.execute(f"SELECT event_id FROM photos WHERE id=? AND {LIVE}", (pid,)).fetchone()
                if r:
                    inside.setdefault(r[0], []).append(pid)
            best = None
            for eid, pids in sorted(inside.items(), key=lambda x: -len(x[1])):
                here = self.d.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone() if eid else None
                size = self.d.execute(f"SELECT COUNT(*) FROM photos WHERE event_id=? AND {LIVE}", (eid,)).fetchone()[0] if here else 0
                most = here is not None and 2 * len(pids) >= size
                best = best or (str(eid) if most else None)
                named = here is not None and (here["name"] or "").lower() == (ev["name"] or "").lower() and here["status"] in ("confirmed", "tagged")
                if named:
                    continue
                rank = {"confirmed": 2, "tagged": 1}
                if most and rank.get(ev["status"], 0) > rank.get(here["status"], 0):
                    after = [ev["name"] or here["name"], ev["place"] or here["place"], ev["status"], ev["source"]]
                    self.d.execute("UPDATE events SET name=?, place=?, status=?, source=? WHERE id=?", (*after, eid))
                    self.undo("event", event=eid, before=[here[k] for k in ("name", "place", "status", "source")], after=after)
                    self.n["event_names"] += 1
                elif ev["name"] and ev["status"] == "confirmed":
                    for pid in pids:
                        self.set_tag(pid, "Events", ev["name"].replace("/", " "), "user", 1.0, "ok", None)
            for st in self.s.execute("SELECT * FROM stories WHERE target='event' AND target_key=?", (str(ev["id"]),)).fetchall():
                if best:
                    self.story(st, "event", best)
                elif ids:
                    r = self.d.execute("SELECT path FROM photos WHERE id=?", (ids[0],)).fetchone()
                    if r:
                        self.story(st, "photo", r[0], ids[0])
            self.d.commit()

    def shared_places(self, pairs) -> set[str]:
        """The places there (lower case, their own name without the town) that a photo on both drives was taken at. The others are none of
        this family's business: where a house is, or a story about it."""
        at = "SELECT pt.photo_id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.grp='Places' AND pt.status!='rejected'"
        return {x.strip().lower() for pid, name in self.s.execute(at) if pairs.get(pid) for x in (name, *name.split("/"))}

    def people(self, places: set[str] = frozenset()) -> None:
        """Birth dates, nicknames, details and links; only gaps are filled. How someone is related ("my brother") is left out:
        that depends on whose drive it is. `places`: the ones whose stories come along (`shared_places`)."""
        for n, name in self.who.items():
            if not name:
                continue
            a = self.s.execute("SELECT * FROM people WHERE name=? COLLATE NOCASE", (n,)).fetchone()
            if self.dst.tag_id("People", name, create=False) is None:
                continue  # none of their photos is here yet
            self.tag_id("People", name)
            b = _row(self._person_row(name))
            new = dict(b)
            if a is not None:
                for k in ("birth_date", "notes", "location", "work_school", "description"):
                    new[k] = b[k] or a[k]
            nick = [x.strip() for x in (b["aliases"] or "").split(",") if x.strip()]
            for x in ((a and a["aliases"]) or "").split(",") + ([n] if people._key(n) != people._key(name) and not name.lower().startswith(n.lower() + " (") else []):
                x = x.strip()
                if x and people._key(x) not in FAMILY_WORDS and people._key(x) not in {people._key(y) for y in nick + [name]} and not people.find(self.dst, x):
                    nick.append(x)
            if nick:
                new["aliases"] = b["aliases"] if nick == [x.strip() for x in (b["aliases"] or "").split(",")] else ",".join(nick)
            if new != b:
                self.d.execute(f"UPDATE people SET {', '.join(k + '=?' for k in new if k != 'name')} WHERE name=?", (*(v for k, v in new.items() if k != "name"), b["name"]))
                self.undo("person", before=b, after=new)
                self.n["people"] += 1
            self.d.commit()
        for r in self.s.execute("SELECT a, b, kind, note FROM person_links").fetchall():
            a, b = self.person(r["a"]), self.person(r["b"])
            if a and b and people._key(a) != people._key(b) and all(self.dst.tag_id("People", x, create=False) for x in (a, b)) and not self.d.execute(
                    "SELECT 1 FROM person_links WHERE (a=? COLLATE NOCASE AND b=? COLLATE NOCASE) OR (a=? COLLATE NOCASE AND b=? COLLATE NOCASE)", (a, b, b, a)).fetchone():
                self.d.execute("INSERT INTO person_links(a, b, kind, note) VALUES (?,?,?,?)", (a, b, r["kind"], r["note"]))
                self.undo("link", a=a, b=b, kind=r["kind"])
        for st in self.s.execute("SELECT * FROM stories WHERE target IN ('person','place')").fetchall():
            key = self.person(st["target_key"]) if st["target"] == "person" else st["target_key"]
            if key and (key.lower() in places if st["target"] == "place" else self.dst.tag_id("People", key, create=False)):
                self.story(st, st["target"], key)
        self.d.commit()

    def places(self, by_path: dict[str, list[int]], shared: set[str]) -> None:
        theirs = [p for p in claude_tags.load_known_places(self.src)["places"]
                  if p["name"].lower() in shared or any(by_path.get(q) for q in p.get("confirmed_photos") or [])]
        if not theirs:
            return
        data = claude_tags.load_known_places(self.dst)
        changed = False
        for sp in theirs:
            tp = next((p for p in data["places"] if p["name"].lower() == sp["name"].lower()), None)
            if tp is None:
                tp = dict(sp, confirmed_photos=[])
                data["places"].append(tp)
                self.undo("place", name=tp["name"])
                self.n["places"] += 1
                changed = True
            have = tp.setdefault("confirmed_photos", [])
            for pid in [i for q in sp.get("confirmed_photos", []) for i in by_path.get(q, [])]:
                r = self.d.execute("SELECT path FROM photos WHERE id=?", (pid,)).fetchone()
                if r and r[0] not in have:
                    have.append(r[0])
                    self.undo("place_photo", pid, name=tp["name"])
                    changed = True
        self.d.commit()
        if changed:
            paths.write_json(claude_tags.known_places_path(self.dst), data)

    def settle(self) -> None:
        """What goes in files of its own, after the catalog has it."""
        if self.crops:
            faces.crop_store(self.dst).put_many(self.crops)
            self.crops = []
        for pid in self.srt:
            transcribe.write_srt(self.dst, pid)
        self.srt = []


def _bring(src: Library, dst: Library, pairs, who, label: str, run: str, job: jobs.Job | None = None, crop=None, careful: bool = False,
           keep: list[str] | tuple = ()) -> tuple[Counter, bool]:
    """Everything, photo by photo. Returns what was done and whether it got to the end."""
    d = dst.conn()
    for fn in (ensure_schema, lineage.ensure_schema, transcribe.ensure_schema, datefix.ensure_schema):
        fn(d)
    source_id = (src.info or {}).get("id") or ""
    d.execute("INSERT INTO merge_runs(run, source_id, name, at, state) VALUES (?,?,?,?,'working')", (run, source_id, label, now()))
    # the page never asks twice about the same person
    known = {n: ({"as": "skip"} if v is None else {"as": "new", "name": v, "known": v} if people.find(dst, v) is None else None) for n, v in who.items()}
    before = _saved_answers(dst, source_id)
    d.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (f"merge_people:{source_id}", json.dumps(
        {**before, **{n: a or (before.get(n) if (before.get(n) or {}).get("name") == who[n] else {"as": "same", "here": who[n]}) for n, a in known.items()}})))
    d.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,'1')", (faces.MATCH_DUE,))  # also when the app is closed halfway
    d.execute("DELETE FROM meta WHERE key=?", (faces.BG_DONE,))  # who is in the background is worked out again
    d.commit()
    faces._edited(dst)
    w = _Writer(src, dst, who, label, run, crop, careful, keep)
    whole = True
    try:
        todo = something_to_add(src.conn(), d, pairs, w.person, keep)
        if job is not None:
            job.total = len(todo)
        for i, (sid, here) in enumerate(((k, v) for k, v in pairs.items() if k in todo), 1):
            if job is not None and not job.checkpoint():
                whole = False
                break
            for pid, same in here:
                w.photo(sid, pid, same)
            d.commit()
            if len(w.crops) >= 100:
                w.settle()
            if job is not None:
                job.progress(i, len(todo))
        if whole:
            w.pictures()
            w.events(pairs)
            shared = w.shared_places(pairs)
            w.people(shared)
            w.places({r["path"]: [pid for pid, _ in pairs[r["id"]]] for r in src.conn().execute("SELECT id, path FROM photos") if r["id"] in pairs}, shared)
    except BaseException:
        d.rollback()
        d.execute("UPDATE merge_runs SET state='stopped' WHERE run=?", (run,))
        d.commit()
        raise
    finally:
        w.settle()
    _after(dst, w.n["stories"])
    w.n["people_named"] = sum(1 for v in who.values() if v)
    if not d.execute("SELECT 1 FROM merge_undo WHERE run=? LIMIT 1", (run,)).fetchone():
        d.execute("DELETE FROM merge_runs WHERE run=?", (run,))  # nothing new: nothing to undo
    else:
        d.execute("UPDATE merge_runs SET state=?, summary=? WHERE run=?", ("done" if whole else "stopped", json.dumps(w.n), run))
    d.commit()
    return w.n, whole


def _after(dst: Library, stories: bool) -> None:
    faces._edited(dst)
    faces.match_all(dst)
    if faces.np is None:
        faces.sync_tags(dst)
    if stories:
        dst.export_stories()


def merge_library(src: Library, dst: Library, answers: dict | None = None, label: str = "") -> dict:
    """The whole of it at once, for scripts and tests. `src` is opened as it is: the app goes through `Source`."""
    for fn in (lineage.ensure_schema, transcribe.ensure_schema):
        fn(src.conn())
    pairs, counts = match_photos(src.conn(), dst.conn())
    label = label or (src.info or {}).get("name") or "other drive"
    who = decide(dst, people_plan(src, dst, pairs), {**recall(dst, (src.info or {}).get("id") or ""), **(answers or {})}, label)
    n, _ = _bring(src, dst, pairs, who, label, uuid.uuid4().hex[:12])
    return {**counts, **n}


def recall(dst: Library, source_id: str) -> dict:
    """Answers given before that still hold."""
    out = {}
    for n, a in _saved_answers(dst, source_id).items():
        if a and a.get("as") == "same" and not (a.get("here") and people.find(dst, a["here"])):
            continue
        out[n] = a
    return out


# --------------------------------------------------------------------------- undo
def runs(lib: Library) -> list[dict]:
    c = lib.conn()
    ensure_schema(c)
    return [{**dict(r), "summary": json.loads(r["summary"] or "{}")} for r in
            c.execute("SELECT * FROM merge_runs ORDER BY at DESC, rowid DESC")]


def undo(lib: Library, run: str, job: jobs.Job | None = None) -> dict:
    """Take back what this run brought in, newest change first. What the family changed since stays as it is now."""
    c = lib.conn()
    ensure_schema(c)
    total = c.execute("SELECT COUNT(*) FROM merge_undo WHERE run=?", (run,)).fetchone()[0]
    done = stories = kept = 0
    gone_faces: list[int] = []
    drop_places: set[str] = set()
    place_photos: list[tuple[str, str]] = []
    source_id = (c.execute("SELECT source_id FROM merge_runs WHERE run=?", (run,)).fetchone() or [""])[0]
    c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,'1')", (faces.MATCH_DUE,))
    c.execute("DELETE FROM meta WHERE key=?", (faces.BG_DONE,))  # who is in the background is worked out again
    c.commit()
    # places are in a file of their own: that goes first, and is the same if it's done twice
    for r in c.execute("SELECT u.op, u.data, p.path FROM merge_undo u LEFT JOIN photos p ON p.id=u.photo_id WHERE u.run=? AND u.op IN ('place','place_photo')", (run,)):
        name = json.loads(r["data"])["name"]
        if r["op"] == "place":
            drop_places.add(name.lower())
        elif r["path"]:
            place_photos.append((name.lower(), r["path"]))
    if drop_places or place_photos:
        data = claude_tags.load_known_places(lib)
        for p in data["places"]:
            mine = {x for n, x in place_photos if n == p["name"].lower()}
            p["confirmed_photos"] = [x for x in p.get("confirmed_photos") or [] if x not in mine]
        data["places"] = [p for p in data["places"] if p["name"].lower() not in drop_places or p["confirmed_photos"]]
        paths.write_json(claude_tags.known_places_path(lib), data)
    last, stopped = None, False
    while True:
        rows = c.execute("SELECT * FROM merge_undo WHERE run=? ORDER BY id DESC LIMIT 200", (run,)).fetchall()
        if not rows:
            break
        for r in rows:
            if job is not None and r["photo_id"] != last and not job.checkpoint():
                stopped = True
                break
            last = r["photo_id"]
            kept += not _undo_one(lib, c, r["op"], r["photo_id"], json.loads(r["data"]), gone_faces)
            stories += r["op"] == "story"
            c.execute("DELETE FROM merge_undo WHERE id=?", (r["id"],))
            c.commit()
            done += 1
            if job is not None:
                job.progress(done, total)
        if stopped:
            break
    if not stopped:
        c.execute("DELETE FROM merge_runs WHERE run=?", (run,))
        c.execute("DELETE FROM merge_differs WHERE run=?", (run,))
        c.execute("DELETE FROM meta WHERE key=?", (f"merge_people:{source_id}",))  # asked afresh next time
        c.commit()
    if gone_faces:
        sc = faces.crop_store(lib).conn()
        sc.executemany("DELETE FROM tiles WHERE key=?", [(str(i),) for i in gone_faces])
        sc.commit()
    _after(lib, bool(stories))
    return {"undone": done, "kept": kept, "whole": not stopped}


def _undo_one(lib: Library, c, op: str, pid: int | None, x: dict, gone_faces: list[int]) -> bool:
    """False: the family changed it since, so it stays."""
    if op == "tag":
        r = c.execute("SELECT * FROM photo_tags WHERE photo_id=? AND tag_id=?", (pid, x["tag"])).fetchone()
        if r is None or [r[k] for k in TAG] != x["after"]:
            return False
        if x["before"] is None:
            c.execute("DELETE FROM photo_tags WHERE photo_id=? AND tag_id=?", (pid, x["tag"]))
        else:
            c.execute("UPDATE photo_tags SET source=?, confidence=?, status=?, note=?, updated_at=? WHERE photo_id=? AND tag_id=?", (*x["before"], pid, x["tag"]))
    elif op in ("face", "new_face"):
        r = c.execute("SELECT * FROM faces WHERE id=? AND photo_id=?", (x["face"], pid)).fetchone()
        if r is None:
            return False
        if op == "new_face":
            # one the app named or left open is free to go; one the family named or marked here since is theirs now
            if [r[k] for k in FACE] != x["after"] and (r["person_source"] == "user" or r["rejected"] != x["after"][2] or r["status"] != x["after"][3]):
                # the photo is looked at again, which keeps this one by its place
                c.execute("INSERT OR IGNORE INTO face_scans(photo_id, quick_hash, faces, source, scanned_at) VALUES (?,'-',1,'none',?)", (pid, now()))
                return False
            c.execute("DELETE FROM faces WHERE id=?", (x["face"],))
            gone_faces.append(x["face"])
        else:
            was_name = x["after"][1] == "user"
            if [r["rejected"], r["status"]] != x["after"][2:] or (was_name and [r["person"], r["person_source"]] != x["after"][:2]) \
                    or (not was_name and r["person_source"] == "user"):
                return False
            c.execute("UPDATE faces SET person=?, person_source=?, rejected=?, status=?, unknown=?, updated_at=? WHERE id=?", (*x["before"], x["unknown"], now(), x["face"]))
    elif op == "refs":
        c.execute("DELETE FROM person_refs WHERE run=?", (x["run"],))
    elif op == "scan":
        c.execute("DELETE FROM face_scans WHERE photo_id=?", (pid,))
    elif op == "date":
        if c.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=? AND taken_at IS ? AND date_source IS ?", (*x["before"], pid, *x["after"])).rowcount < 1:
            return False
        c.execute("DELETE FROM date_fixes WHERE photo_id=? AND taken_at IS ?", (pid, x["after"][0]))
        e = c.execute("SELECT event_id FROM photos WHERE id=?", (pid,)).fetchone()[0]
        if e:
            from .scanner import _event_span

            _event_span(c, e)
    elif op == "favorite":
        c.execute("UPDATE photos SET priority=0 WHERE id=? AND priority=1", (pid,))
    elif op == "also_in":
        c.execute("DELETE FROM file_changes WHERE id=? AND photo_id=?", (x["change"], pid))
    elif op == "speech":
        c.execute("DELETE FROM transcript_segments WHERE photo_id=?", (pid,))
        c.execute("DELETE FROM transcript_progress WHERE photo_id=?", (pid,))
    elif op == "story":
        return c.execute("DELETE FROM stories WHERE id=? AND updated_at=?", (x["story"], x["at"])).rowcount > 0
    elif op == "event":
        return c.execute("UPDATE events SET name=?, place=?, status=?, source=? WHERE id=? AND name IS ? AND place IS ? AND status IS ? AND source IS ?",
                         (*x["before"], x["event"], *x["after"])).rowcount > 0
    elif op == "link":
        c.execute("DELETE FROM person_links WHERE a=? AND b=? AND kind=?", (x["a"], x["b"], x["kind"]))
    elif op == "person":
        name = x["after"]["name"]
        r = _row(c.execute("SELECT * FROM people WHERE name=?", (name,)).fetchone())
        if r is None or any(r.get(k) != v for k, v in x["after"].items()):
            return False
        if x["before"] is not None:
            c.execute(f"UPDATE people SET {', '.join(k + '=?' for k in x['before'])} WHERE name=?", (*x["before"].values(), name))
        elif not _in_use(c, name):
            c.execute("DELETE FROM people WHERE name=?", (name,))
    elif op == "new_tag":
        r = c.execute("SELECT grp, name FROM tags WHERE id=?", (x["tag"],)).fetchone()
        if r is not None and not (r["grp"] == "People" and _in_use(c, r["name"])):
            c.execute("DELETE FROM photo_tags WHERE tag_id=? AND source='face'", (x["tag"],))
            if not c.execute("SELECT 1 FROM photo_tags WHERE tag_id=?", (x["tag"],)).fetchone():
                c.execute("DELETE FROM tags WHERE id=?", (x["tag"],))
    return True


def _settled(f) -> bool:
    """Did somebody here say who this face is, or that nobody needs to name it? A stranger the app found by look is still open."""
    return f["person_source"] == "user" or f["status"] == "ignored" or f["status"] == "stranger" and f["match"] is None


def _in_use(c, name: str) -> bool:
    """Has somebody here named a face or a photo like this?"""
    return bool(c.execute("SELECT 1 FROM faces WHERE person=? COLLATE NOCASE AND person_source='user' UNION ALL SELECT 1 FROM photo_tags pt"
                          " JOIN tags t ON t.id=pt.tag_id WHERE t.grp='People' AND t.name=? COLLATE NOCASE AND pt.source!='face' LIMIT 1", (name, name)).fetchone())


# --------------------------------------------------------------------------- where the two drives disagree
def differences(lib: Library, limit: int = 60) -> dict:
    """What the family here and the family there said differently and nobody has looked at yet: {"total", "items"}. An item has
    `mine` and `theirs` in words. One that was settled some other way since (the name was changed, the face is gone) is left out."""
    c = lib.conn()
    ensure_schema(c)
    items = []
    for r in c.execute(f"SELECT m.*, p.taken_at, p.thumb, p.kind AS file_kind, p.filename, p.date_source FROM merge_differs m JOIN photos p ON p.id=m.photo_id"
                       f" WHERE m.answered=0 AND p.{LIVE} ORDER BY m.kind='face' DESC, m.kind, m.id"):
        x = json.loads(r["data"])
        e = {"id": r["id"], "kind": r["kind"], "photo_id": r["photo_id"], "thumb": r["thumb"], "file_kind": r["file_kind"], "filename": r["filename"],
             "taken_at": r["taken_at"], "from": r["label"]}
        if r["kind"] == "face":
            f = c.execute("SELECT person, person_source, status FROM faces WHERE id=? AND photo_id=?", (x["face"], r["photo_id"])).fetchone()
            if f is None or f["person_source"] == "user" and (f["person"] or "").lower() == x["name"].lower():
                continue
            mine = f["person"] if f["person_source"] in ("user", "auto") else f"Not {x['name']}" if f["status"] == "ok" else "A stranger" if f["status"] == "stranger" else "Nobody to name"
            e.update(face=x["face"], mine=mine, theirs=x["name"])
        elif r["kind"] == "date":
            if r["date_source"] != "user" or r["taken_at"] == x["taken_at"]:
                continue
            e.update(mine=r["taken_at"], theirs=x["taken_at"])
        else:
            t = c.execute("SELECT pt.status FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=? AND t.grp=? AND t.name=? COLLATE NOCASE"
                          " AND pt.source='user'", (r["photo_id"], tagkinds.kind(x["grp"]), x["name"])).fetchone()
            if t is None or t["status"] == x["status"]:
                continue
            words = (x["name"], f"Not {x['name']}")
            e.update(mine=words[t["status"] == "rejected"], theirs=words[x["status"] == "rejected"])
        items.append(e)
    return {"total": len(items), "items": items[:limit]}


def settle_difference(lib: Library, ids: list[int], take: bool) -> list[int]:
    """Keep what is here, or take what the other drive says: then it's saved like anything the family does by hand, so
    undoing the run leaves it. Answers the photos that got another date."""
    c = lib.conn()
    ensure_schema(c)
    dated = []
    for i in ids:
        r = c.execute("SELECT * FROM merge_differs WHERE id=?", (int(i),)).fetchone()
        if r is None:
            continue
        x, pid = json.loads(r["data"]), r["photo_id"]
        if take and r["kind"] == "face":
            if c.execute("SELECT 1 FROM faces WHERE id=? AND photo_id=?", (x["face"], pid)).fetchone():
                faces.name_faces(lib, [x["face"]], x["name"], match=False)
        elif take and r["kind"] == "date":
            prev = datefix.before(lib, [pid])
            c.execute("UPDATE photos SET taken_at=?, date_source='user' WHERE id=?", (x["taken_at"], pid))
            datefix.remember(lib, [pid], prev)
            dated.append(pid)
        elif take:
            lib.set_tag(pid, x["grp"], x["name"], "user", status=x["status"])
        c.execute("UPDATE merge_differs SET answered=1 WHERE id=?", (r["id"],))
        c.commit()
    return dated


# --------------------------------------------------------------------------- the page: look, then the job
class Look:
    """Read the other drive's library and work out who is who. Nothing is changed."""

    def __init__(self, lib: Library, drive: dict):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.drive = drive
        self.volume_id = drive["volume_id"]
        self.state, self.error, self.error_id = "looking", "", None
        self.source: Source | None = None
        self.pairs: dict = {}
        self.counts: dict = {}
        self.plan: list[dict] = []
        self.closed = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Look":
        self.thread.start()
        return self

    def _source(self) -> Source:
        info = self.drive.get("library_info") or {}
        return Source(self.drive["root"], self.drive["library"], self.drive.get("label") or info.get("name") or "")

    def _run(self) -> None:
        try:
            self.source = self._source()
            s, d = self.source.lib.conn(), self.lib.conn()
            self.pairs, self.counts = match_photos(s, d)
            self.plan = people_plan(self.source.lib, self.lib, self.pairs, self.source.extra())
            here = {e["name"].lower(): e["here"] for e in self.plan if e["kind"] == "same"}
            # speech and pets by themselves, so the page can leave either out without asking again
            rest = something_to_add(s, d, self.pairs, lambda n: here.get(n.lower(), n), clone.KEEPABLE)
            speech, pets = speech_to_add(s, d, self.pairs), pets_to_add(s, d, self.pairs)
            self.counts.update(to_add=len(rest | speech | pets), to_add_rest=len(rest), to_add_speech=len(rest | speech), to_add_pets=len(rest | pets),
                               speech=len(speech), pets=len(pets))
            before = recall(self.lib, self.source.id)
            for e in self.plan:
                e["new_name"] = free_name(self.lib, e["name"], self.source.label) if people.find(self.lib, e["name"]) else e["name"]
                a = before.get(e["name"])
                if a and a["as"] == "same":
                    e.update(kind="same", here=people.find(self.lib, a["here"]))
                elif a:
                    e["answer"] = a
                    e["kind"] = "new" if a["as"] == "new" else e["kind"]
            self.state = "ready"
        except Exception as e:  # noqa: BLE001
            if not self.closed:
                self.error_id = None if isinstance(e, CantMerge) else diag.record("Looking at another drive's names", e)
                self.error = diag.plain(e)
            self.state = "error"
        finally:
            self.lib.close()
            if self.source is not None:
                self.source.done()
            if self.closed:
                self.close()

    def close(self) -> None:
        self.closed = True
        if self.source is not None and not (self.thread.is_alive() and threading.current_thread() is not self.thread):
            self.source.close()

    def status(self) -> dict:
        return {"state": self.state, "error": self.error, "error_id": self.error_id, "volume_id": self.volume_id,
                "label": self.source.label if self.source and self.state == "ready" else self.drive.get("label") or "", **self.counts,
                "people": self.plan if self.state == "ready" else []}


class Merger:
    """The job ("merge"): bring it over, or (`undo_run`) take a run back."""

    def __init__(self, lib: Library, look: Look | None = None, answers: dict | None = None, undo_run: str | None = None, keep: list[str] | None = None):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.look, self.undo_run, self.keep = look, undo_run, clone.kept_back(keep)
        self.run = undo_run or uuid.uuid4().hex[:12]
        if look is not None:
            self.who = decide(self.lib, look.plan, {**{e["name"]: e["answer"] for e in look.plan if e.get("answer")}, **(answers or {})}, look.source.label)
            self.lib.close()  # this thread's connection
        self.stop = threading.Event()
        self.ctl = jobs.Job("merge", "Taking the names and tags back out" if undo_run else f"Bringing in names and tags from {look.source.label}", stop=self.stop,
                            unit="changes" if undo_run else "photos")
        self.result: dict = {}
        self.error, self.error_id = "", None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Merger":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.ctl.finished_at is None

    def status(self) -> dict:
        return {**self.ctl.status(), "undo": bool(self.undo_run), "run": self.run, "result": self.result, "error": self.error, "error_id": self.error_id,
                "from": self.look.source.label if self.look else "", "kept_back": self.keep,
                "shared": bool(self.look and self.look.source.shared)}

    def _run(self) -> None:
        state = "failed"
        try:
            if self.undo_run:
                self.result = undo(self.lib, self.undo_run, self.ctl)
                state = "done" if self.result["whole"] else "stopped"
            else:
                src = self.look.source
                n, whole = _bring(src.lib, self.lib, self.look.pairs, self.who, src.label, self.run, self.ctl, None if src.shared else src.crop, careful=src.shared, keep=self.keep)
                self.result = {**self.look.counts, **n}
                state = "done" if whole else "stopped"
        except Exception as e:  # noqa: BLE001
            self.error_id, self.error = diag.record("Bringing in names and tags", e), diag.plain(e)
        finally:
            if self.look is not None:
                self.look.source.done()
                self.look.close()
            self.lib.close()
            self.ctl.finish(state, self.error or None)


def wait(job, seconds: float = 60) -> None:  # tests
    t = time.time() + seconds
    while job.thread.is_alive() and time.time() < t:
        time.sleep(0.02)
