"""Videos (and photos) with nothing in them that can be shown: the page "Damaged files" in Duplicates.

Files that a copy cut short or a worn-out drive left behind are often empty, or hold nothing but zeros. Two of those with the
same size are the same file, byte for byte, so they used to fill the list of exact copies as one big set, and one of them was
"the one to keep". They are in no set now (`dupes.find_groups`), and are listed here with what is wrong.

`photos.broken`: NULL not looked at yet, '' nothing wrong, else a key of WHY. The scan looks at a video when no preview could be
made of it (`scanner.read_file`), and `posters.Posters` at the ones from before this existed. Only a video that gives neither one
picture nor any sound is called unreadable. When the drive was the trouble, or it took too long, nothing is said about the file.

Nothing goes by itself: somebody picks what goes to the Archive, or says "Leave them alone" (`broken_ok`).
"""
from __future__ import annotations

import json
import os
import re
import struct
import tempfile

from . import drives, jobs, safety
from .catalog import Library, add_column

WHY = {
    "empty": "The file is empty",
    "blank": "Nothing but blanks inside",
    "cut": "Cut off before the end",
    "unreadable": "Can't be read",
}
BLOCK = 65536
LOOKS = 48  # places looked at in a big file before it is called blank
DISC_FILE = re.compile(r"(video_ts|vts_\d\d_\d)\.vob", re.I)  # also of a DVD copied without its VIDEO_TS folder (discs._loose)
MP4 = (".mp4", ".m4v", ".mov", ".3gp", ".3g2")
LISTED = "p.broken>'' AND p.status NOT IN ('missing','archived')"
FINE = "IFNULL(broken,'')=''"  # for the lists these files have no place in


def ensure_schema(c) -> None:
    cols = {r[1] for r in c.execute("PRAGMA table_info(photos)")}
    if "broken" not in cols:
        add_column(c, "photos", "broken TEXT")
    if "broken_ok" not in cols:
        add_column(c, "photos", "broken_ok INTEGER NOT NULL DEFAULT 0")
    c.execute("CREATE INDEX IF NOT EXISTS ix_photos_broken ON photos(broken) WHERE broken>''")
    c.commit()


def _blank(f, size: int) -> bool:
    """Only zeros, from start to end? A big file is looked at in many places instead of read whole."""
    last = max(0, size - BLOCK)
    places = range(0, size, BLOCK) if size <= BLOCK * LOOKS else sorted({last * n // (LOOKS - 1) for n in range(LOOKS)})
    for at in places:
        f.seek(at)
        if f.read(BLOCK).strip(b"\0"):
            return False
    return True


def _no_index(f, size: int) -> bool:
    """An MP4 or MOV that ends before the part that says where everything is: a recording or a copy that was cut off."""
    at, parts = 0, set()
    while at + 8 <= size and len(parts) < 100:
        f.seek(at)
        n, name = struct.unpack(">I4s", f.read(8))
        if n == 1:
            n = struct.unpack(">Q", f.read(8).ljust(8, b"\0"))[0]
        parts.add(name)
        if n == 0:
            break
        if n < 8:
            return False
        at += n
    return b"mdat" in parts and b"moov" not in parts


def _gives(ffmpeg: str, path: str, what: list[str], ending: str) -> bool:
    """Does ffmpeg get anything out of the file? Written on this computer, never on the drive."""
    with tempfile.TemporaryDirectory(prefix="hdd-look-") as tmp:
        out = os.path.join(tmp, "out" + ending)
        jobs.run_small([ffmpeg, "-v", "error", "-y", "-threads", "2", "-i", path, *what, out], timeout=90)
        return os.path.isfile(out) and os.path.getsize(out) > 100


def look(rel: str, path: str, kind: str, ffmpeg: str | None) -> str | None:
    """What is wrong with a file no picture could be made of: a key of WHY, '' for nothing, None when it can't be told now.
    One file of a DVD, a phone's backup or a program is never judged alone, and a DVD's video outside of one may only be locked."""
    if safety.breaks(rel.rpartition("/")[0]) or DISC_FILE.fullmatch(os.path.basename(rel)):
        return ""
    try:
        size = os.path.getsize(path)
        if not size:
            return "empty"
        with open(path, "rb") as f:
            if _blank(f, size):
                return "blank"
            if kind != "video" or rel.lower().endswith(".vob"):
                return ""
            cut = path.lower().endswith(MP4) and _no_index(f, size)
        if not ffmpeg:
            return None
        if _gives(ffmpeg, path, ["-map", "0:v:0", "-frames:v", "1"], ".jpg") or _gives(ffmpeg, path, ["-map", "0:a:0", "-t", "2"], ".wav"):
            return ""
        with open(path, "rb") as f:  # ffmpeg doesn't say whether it was the drive
            f.read(BLOCK)
        return "cut" if cut else "unreadable"
    except OSError as e:
        return None if drives.is_trouble(e) or not os.path.exists(path) else ""
    except Exception:  # noqa: BLE001 - it took too long, or ffmpeg wouldn't start: that isn't the file's fault
        return ""


def count(lib: Library, leaving=frozenset()) -> dict:
    n, size = lib.conn().execute(
        f"SELECT COUNT(*), COALESCE(SUM(p.size), 0) FROM photos p WHERE {LISTED} AND p.broken_ok=0 AND p.id NOT IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(leaving)),)).fetchone()
    left = lib.conn().execute(f"SELECT COUNT(*) FROM photos p WHERE {LISTED} AND p.broken_ok=1").fetchone()[0]
    return {"files": n, "bytes": size, "left_alone": left}


def page(lib: Library, kept: bool = False, limit: int = 60, offset: int = 0, leaving=frozenset()) -> dict:
    """The files on the list, each with what is wrong and where a video with the same name is that does play."""
    c = lib.conn()
    here = f"{LISTED} AND p.broken_ok=? AND p.id NOT IN (SELECT value FROM json_each(?))"
    args = (int(kept), json.dumps(sorted(leaving)))
    total = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {here}", args).fetchone()[0]
    items = [dict(r) for r in c.execute(
        f"SELECT p.id, p.path, p.folder, p.filename, p.kind, p.size, p.width, p.height, p.taken_at, p.date_source, p.thumb, p.broken"
        f" FROM photos p WHERE {here} ORDER BY p.folder, p.filename LIMIT ? OFFSET ?", (*args, max(1, min(limit, 500)), max(0, offset)))]
    names = json.dumps(sorted({i["filename"].lower() for i in items}))
    good = {}
    for r in c.execute(
            "SELECT id, folder, filename, kind, thumb, path FROM photos WHERE status='ok' AND kind IN ('photo','video') AND thumb IS NOT NULL AND thumb!=''"
            f" AND {FINE} AND lower(filename) IN (SELECT value FROM json_each(?)) ORDER BY id DESC", (names,)):
        good[(r["kind"], r["filename"].lower())] = dict(r)
    for i in items:
        i["why"] = WHY.get(i.pop("broken"), WHY["unreadable"])
        i["good"] = good.get((i["kind"], i["filename"].lower()))
    return {"items": items, "total": total, **count(lib, leaving)}


def everything(lib: Library, leaving=frozenset()) -> list[int]:
    return [r[0] for r in lib.conn().execute(f"SELECT p.id FROM photos p WHERE {LISTED} AND p.broken_ok=0 ORDER BY p.id") if r[0] not in leaving]


def set_ok(lib: Library, ids: list[int], ok: bool = True) -> dict:
    c = lib.conn()
    c.executemany("UPDATE photos SET broken_ok=? WHERE id=? AND broken>''", [(int(ok), i) for i in ids])
    c.commit()
    return {"updated": len(ids), **count(lib)}
