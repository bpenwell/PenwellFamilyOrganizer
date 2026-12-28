"""Is another drive that's plugged in a copy of this one (or this one a copy of it)?

These are hints, never proof: they only choose what the question before a big change says (`copycheck.guard`). Only a check
that read every file makes a photo count as safe. How sure each hint is, the surest first:

* the same library on another drive: the whole drive was copied by hand, the app's own folder included
* one of the two was handed down from the other (`cloned_from`)
* the photos of this drive are at the same place there, or inside one folder there, with the same size (`secondcheck._guess`)
* its library knows at least half of a sample of this drive's photos

A pair that was checked is also kept in the app data folder of this computer, so a drive that *is* somebody's second copy is
recognised while the first one is in a drawer.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time

from . import drives, paths
from .catalog import Library, now

KEEP = 60.0  # seconds an answer is good for: a drive that is plugged in shows up within a minute
SAMPLE = 200
_FILE = "second-copies.json"
_seen: dict = {}
_lock = threading.Lock()


def _file() -> str:
    return os.path.join(paths.app_data_dir(), _FILE)


def remember(lib: Library, drive: str, target: dict) -> None:
    """`target` was checked, or made, as the second copy of the drive that's open."""
    other = str(target.get("volume_id") or "")
    if not drive or not other or drive == other:
        return
    pairs = [p for p in paths.read_json(_file(), []) or [] if isinstance(p, dict) and (p.get("drive"), p.get("copy")) != (drive, other)]
    pairs.append({"drive": drive, "library": (lib.info or {}).get("id"), "name": (lib.info or {}).get("name") or "your photo drive", "copy": other, "at": now()})
    try:
        paths.write_json(_file(), pairs[-50:])
    except OSError:
        pass  # only a hint


def copy_of(drive: str) -> dict | None:
    """The drive this one was checked as the second copy of."""
    for p in reversed(paths.read_json(_file(), []) or []):
        if isinstance(p, dict) and p.get("copy") == drive:
            return {"volume_id": str(p.get("drive")), "name": str(p.get("name") or "your photo drive"), "letter": "", "folder": "", "how": "copy of"}
    return None


def related(lib: Library, drive: str) -> list[dict]:
    """[{volume_id, name, letter, folder, how}] for each drive that is plugged in and seems to be a copy, the surest hint for each."""
    key = (lib.lib_dir, drive)
    with _lock:
        got = _seen.get(key)
        if got and time.monotonic() - got[0] < KEEP:
            return got[1]
    out = _look(lib, drive)
    with _lock:
        _seen.clear()
        _seen[key] = (time.monotonic(), out)
    return out


def forget() -> None:
    with _lock:
        _seen.clear()


def _look(lib: Library, drive: str) -> list[dict]:
    from . import clone, secondcheck

    out, sample = [], None
    mine, info = drives.disk_number(lib.drive_root), lib.info or {}
    there = drives.list_drives()
    copies = {clone._norm(d["root"]) for d in there if d.get("in_folder")}
    for d in there:
        if clone._inside(d["root"], lib.drive_root) or clone._inside(lib.drive_root, d["root"]) or (mine is not None and drives.disk_number(d["root"]) == mine):
            continue
        theirs = d.get("library_info") or {} if d.get("library_on") == "drive" else {}
        how, folder = None, ""
        if theirs.get("id") and theirs.get("id") == info.get("id"):
            how = "same library"
        elif theirs.get("id") and (theirs.get("cloned_from") == info.get("id") or info.get("cloned_from") == theirs["id"]):
            how = "handed down"
        else:
            sample = secondcheck._sample(lib) if sample is None else sample
            at = secondcheck._guess(d["root"], sample)
            if at and clone._norm(os.path.join(d["root"], at)) in copies:
                continue  # listed by itself
            if at is not None:
                how, folder = "same places", at
            elif theirs and _same_photos(lib, os.path.join(d["library"], "catalog.sqlite")):
                how = "same photos"
        if how:
            out.append({"volume_id": d["volume_id"], "name": d.get("label") or d["letter"], "letter": d["letter"], "folder": folder, "how": how})
    return out


def _same_photos(lib: Library, catalog: str) -> bool:
    """Does the library there know half of a sample of the photos here? It's opened so that nothing is written beside it,
    which leaves out what an app that didn't close properly was still saving: at worst the hint isn't given."""
    rows = lib.conn().execute("SELECT size, quick_hash FROM photos WHERE status NOT IN ('missing','archived') AND quick_hash IS NOT NULL ORDER BY id").fetchall()
    rows = rows[::max(1, len(rows) // SAMPLE)][:SAMPLE]
    if not rows:
        return False
    uri = "file:" + catalog.replace(os.sep, "/").replace("%", "%25").replace("?", "%3f").replace("#", "%23") + "?mode=ro&immutable=1"
    try:
        c = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            n = sum(c.execute("SELECT 1 FROM photos WHERE quick_hash=? AND size=? AND status!='missing' LIMIT 1", (r["quick_hash"], r["size"])).fetchone() is not None for r in rows)
        finally:
            c.close()
    except sqlite3.Error:
        return False
    return n * 2 >= len(rows)
