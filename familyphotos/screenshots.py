"""Screenshots: pictures of a phone or computer screen, for Manage › Clear screenshots.

A picture is only listed for a reason the page can show (`shot_why`):

  surely (shot = 2)  note    the phone wrote "Screenshot" inside the file (iPhones do, in PNG, HEIC and JPG)
                     name    its name starts the way phones and computers name them, and no camera took it
                     folder  it is, or first was, in a folder called Screenshots, and no camera took it
  maybe (shot = 1)   size    a PNG with exactly the size of a known phone or tablet screen, no camera and no place

Never on weaker signs: scans and texted photos have no camera note either, chat apps save real photos as 1080x1920
JPGs, and a PNG as big as a computer screen could be a wallpaper or a still from a film.

It only makes a list. The app's own sorting and date writes change folders and names, so the first ones count too
(`lineage.origins`). The note is read once per file (`shot_note`), so better rules (RULES) never open the files again,
and what somebody kept (`shot_ok`) is never overwritten.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import unicodedata

from . import jobs, lineage
from .catalog import Library

RULES = 1  # photos.shot_v: pictures judged by older rules are judged again when the drive opens
SURE, MAYBE = 2, 1
WHY = {
    "note": "Marked by the phone",
    "name": "Named as a screenshot",
    "folder": "From a Screenshots folder",
    "size": "Same size as a phone screen",
}
LIVE = "p.status NOT IN ('missing','archived') AND p.kind='photo'"
NOTE_EXTS = (".png", ".heic", ".heif", ".jpg", ".jpeg", ".jpe")

_WORDS = (r"screen[ _-]?shots?|screen[ _-]?capture|screencap|scrnshot|bildschirmfotos?|bildschirmaufnahmen?|"
          r"captures? d.?[ée]cran|capturas? de pantalla|capturas? de tela|schermata|schermafbeelding(?:en)?")
_NAME = re.compile(rf"(?:{_WORDS})(?![^\W\d_])", re.I)
_FOLDER = re.compile(rf"(?:{_WORDS})", re.I)

# Phone and tablet screens in pixels, short side first. A new phone is one more pair here.
SCREENS = {
    # iPhone
    (320, 480), (640, 960), (640, 1136), (750, 1334), (828, 1792), (1125, 2436), (1170, 2532), (1179, 2556), (1206, 2622),
    (1242, 2208), (1242, 2688), (1260, 2736), (1284, 2778), (1290, 2796), (1320, 2868),
    # iPad
    (1488, 2266), (1536, 2048), (1620, 2160), (1640, 2360), (1668, 2224), (1668, 2388), (1668, 2420), (2048, 2732), (2064, 2752),
    # Android phones and tablets
    (720, 1520), (720, 1560), (720, 1600), (720, 1612), (1080, 2160), (1080, 2220), (1080, 2280), (1080, 2310), (1080, 2316),
    (1080, 2340), (1080, 2400), (1080, 2408), (1080, 2412), (1080, 2424), (1220, 2712), (1344, 2992), (1440, 2880), (1440, 2960),
    (1440, 3040), (1440, 3088), (1440, 3120), (1440, 3200), (1600, 2560),
}


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)  # a Mac writes "é" as two letters


def says_so(comment) -> bool:
    """Is this the note phones write into a screenshot (EXIF UserComment)?"""
    if isinstance(comment, bytes):
        head, text = comment[:8], comment[8:]
        if head.startswith(b"UNICODE"):
            comment = text.decode("utf-16-le" if text[1:2] == b"\0" else "utf-16-be", "ignore")
        else:
            comment = (text if head.rstrip(b"\0") in (b"ASCII", b"") else comment).decode("latin-1")
    return str(comment or "").strip("\0 \r\n\t").lower() == "screenshot"


_XMP_NOTE = re.compile(r"exif:UserComment\b(?:(?!</exif:UserComment>).){0,200}?[>\"]\s*screenshot\s*[<\"]", re.I | re.S)


def note_in(exif_comment, xmp: str | None) -> bool:
    return says_so(exif_comment) or bool(xmp and _XMP_NOTE.search(xmp))


def read_note(path: str) -> bool:
    """Opens the start of a picture for its note. OSError when the file can't be opened."""
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(path) as im:
            comment = im.getexif().get_ifd(0x8769).get(37510)
            xmp = im.info.get("xmp") or im.info.get("XML:com.adobe.xmp")
    except UnidentifiedImageError:
        return False
    except (FileNotFoundError, PermissionError):
        raise
    except Exception as e:  # noqa: BLE001 - damaged files fail in many ways; a drive that's gone is another matter
        if isinstance(e, OSError) and e.errno:
            raise
        return False
    return note_in(comment, xmp.decode("utf-8", "replace") if isinstance(xmp, bytes) else xmp)


def judge(path: str, first: str | None, width, height, camera: bool, place: bool, note) -> tuple[int, str | None]:
    """(0 no, 1 maybe, 2 surely; why). `first`: where the app first saw it. `camera`: a make or model is in the file."""
    if note:
        return SURE, "note"
    if camera:
        return 0, None
    paths = [_nfc(p) for p in (path, first) if p]
    if any(_NAME.match(p.rpartition("/")[2]) for p in paths):
        return SURE, "name"
    if any(_FOLDER.fullmatch(part.strip()) for p in paths for part in p.split("/")[:-1]):
        return SURE, "folder"
    if path.lower().endswith(".png") and not place and width and height and (min(width, height), max(width, height)) in SCREENS:
        return MAYBE, "size"
    return 0, None


def ensure_schema(c) -> None:
    cols = {r[1] for r in c.execute("PRAGMA table_info(photos)")}
    for name, kind in (("shot", "INTEGER"), ("shot_why", "TEXT"), ("shot_ok", "INTEGER NOT NULL DEFAULT 0"),
                       ("shot_v", "INTEGER"), ("shot_note", "INTEGER")):  # shot_note: NULL = the file wasn't asked yet
        if name not in cols:
            c.execute(f"ALTER TABLE photos ADD COLUMN {name} {kind}")
    c.execute("CREATE INDEX IF NOT EXISTS ix_photos_shot ON photos(shot) WHERE shot > 0")
    c.commit()


def listed_sql(alias: str = "p") -> str:
    return f"({alias}.shot > 0 AND {alias}.shot_ok = 0)"


def sure_sql(alias: str = "p") -> str:
    """For searches: every sure one, also those somebody kept."""
    return f"({alias}.shot = {SURE})"


def judge_all(lib: Library, check=lambda: True) -> int:
    """Everything the current rules haven't looked at yet, from the catalog alone: no file is opened."""
    c = lib.conn()
    ensure_schema(c)
    lineage.ensure_schema(c)
    n = last = 0
    while check():  # each round goes on where the last one ended: from the start again, it would pass every photo once per round
        rows = c.execute(
            "SELECT p.id, p.path, p.width, p.height, p.camera_make, p.camera_model, p.lat, p.shot_note, o.orig_path"
            " FROM photos p LEFT JOIN origins o ON o.photo_id=p.id WHERE p.kind='photo' AND (p.shot_v IS NULL OR p.shot_v!=?)"
            " AND p.id>? ORDER BY p.id LIMIT 5000", (RULES, last)).fetchall()
        if not rows:
            break
        c.executemany("UPDATE photos SET shot=?, shot_why=?, shot_v=? WHERE id=?", [
            (*judge(r["path"], r["orig_path"], r["width"], r["height"], bool(r["camera_make"] or r["camera_model"]), r["lat"] is not None,
                    r["shot_note"]), RULES, r["id"]) for r in rows])
        c.commit()
        n += len(rows)
        last = rows[-1]["id"]
    return n


def set_ok(lib: Library, ids: list[int], ok: bool = True) -> dict:
    c = lib.conn()
    ensure_schema(c)
    c.executemany("UPDATE photos SET shot_ok=? WHERE id=?", [(1 if ok else 0, int(i)) for i in ids])
    c.commit()
    return {"updated": len(ids), "screenshots": count(lib)}


def count(lib: Library) -> int:
    c = lib.conn()
    ensure_schema(c)
    return c.execute(f"SELECT COUNT(*) FROM photos p WHERE {LIVE} AND {listed_sql()}").fetchone()[0]


# what somebody did with a picture themselves: "Archive all" leaves these on the list and says why
HELD = (
    ("story", "Has a story", "EXISTS (SELECT 1 FROM stories s WHERE s.target='photo' AND s.target_key=p.path)"),
    ("favorite", "A favorite", "p.priority > 0"),
    ("person", "Someone is named in it", "EXISTS (SELECT 1 FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=p.id"
                                         " AND t.grp='People' AND pt.status!='rejected')"),
    ("tag", "You tagged it", "EXISTS (SELECT 1 FROM photo_tags pt WHERE pt.photo_id=p.id AND pt.source='user' AND pt.status!='rejected')"),
    ("date", "You set its date", "p.date_source='user'"),
)
HELD_SQL = "CASE " + " ".join(f"WHEN {q} THEN '{k}'" for k, _, q in HELD) + " END"


def page(lib: Library, group: str = "sure", kept: bool = False, limit: int = 60, offset: int = 0) -> dict:
    """One page of the list, newest first. `kept`: the ones somebody took off it, to put back."""
    c = lib.conn()
    ensure_schema(c)
    level = MAYBE if group == "maybe" else SURE
    where = f"{LIVE} AND p.shot > 0 AND p.shot_ok=1" if kept else f"{LIVE} AND {listed_sql()} AND p.shot={level}"
    words = {k: w for k, w, _ in HELD}
    rows = c.execute(
        f"SELECT p.id, p.path, p.folder, p.filename, p.kind, p.taken_at, p.date_source, p.width, p.height, p.size, p.thumb, p.status,"
        f" p.shot_why, {HELD_SQL} AS held FROM photos p WHERE {where} ORDER BY p.taken_at IS NULL, p.taken_at DESC, p.id LIMIT ? OFFSET ?",
        (max(1, min(limit, 1000)), max(0, offset))).fetchall()
    n = {r[0]: r[1] for r in c.execute(f"SELECT p.shot, COUNT(*) FROM photos p WHERE {LIVE} AND {listed_sql()} GROUP BY p.shot")}
    n_kept = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {LIVE} AND p.shot > 0 AND p.shot_ok=1").fetchone()[0]
    return {"items": [{**dict(r), "why": WHY.get(r["shot_why"], ""), "held": words.get(r["held"])} for r in rows],
            "total": n_kept if kept else n.get(level, 0), "sure": n.get(SURE, 0), "maybe": n.get(MAYBE, 0), "kept": n_kept,
            "all": len(archivable(lib)) if not kept and level == SURE else 0}


def archivable(lib: Library) -> list[int]:
    """Every sure one nobody did anything with: what "Archive all" is about."""
    c = lib.conn()
    ensure_schema(c)
    return [r[0] for r in c.execute(f"SELECT p.id FROM photos p WHERE {LIVE} AND p.shot={SURE} AND p.shot_ok=0 AND {HELD_SQL} IS NULL ORDER BY p.id")]


class Finder:
    """Background: judges what an older version scanned, from the catalog, then asks the files without a camera for their note.
    The list can be used before it ends, and it goes on where it was after a restart."""

    TODO = (f"FROM photos p WHERE {LIVE} AND p.shot_note IS NULL AND COALESCE(p.shot, 0) < {SURE} AND p.camera_make IS NULL"
            f" AND p.camera_model IS NULL AND lower(p.ext) IN ({','.join(repr(e) for e in NOTE_EXTS)})")

    def __init__(self, lib: Library, busy=lambda: False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.stop = threading.Event()
        self.total = self.done = 0
        self.state = "starting"
        self.judged = threading.Event()  # names, folders and sizes are done: the count means something
        self.ctl = jobs.Job("screenshots", "Looking for screenshots", stop=self.stop, busy=busy)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Finder":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def status(self) -> dict:
        return {"state": self.state, "total": self.total, "done": self.done}

    def _run(self) -> None:
        try:
            judge_all(self.lib, check=lambda: not self.stop.is_set())
            self.judged.set()
            c = self.lib.conn()
            rows = c.execute(f"SELECT p.id, p.path {self.TODO} ORDER BY p.id").fetchall()
            self.total = len(rows)
            self.state = "working" if rows else "done"

            def ask(r):
                try:
                    return r["id"], read_note(self.lib.abs_path(r["path"]))
                except OSError:
                    return r["id"], None

            for pid, note in jobs.prefetch(ask, rows, self.ctl, workers=2, ahead=4):
                if not self.ctl.checkpoint():
                    break
                if note is None and not os.path.isdir(self.lib.drive_root):
                    break  # unplugged: they're asked the next time
                if note:
                    c.execute("UPDATE photos SET shot_note=1, shot=?, shot_why='note', shot_v=? WHERE id=?", (SURE, RULES, pid))
                elif note is not None:
                    c.execute("UPDATE photos SET shot_note=0 WHERE id=?", (pid,))
                c.commit()
                self.done += 1
                if self.done % 20 == 0:
                    self.ctl.progress(self.done, self.total)
            self.state = "stopped" if self.stop.is_set() else "done"
        except sqlite3.Error:
            self.state = "failed"
        finally:
            self.ctl.finish(self.state if self.state in ("done", "stopped", "failed") else "done")
            self.lib.close()
