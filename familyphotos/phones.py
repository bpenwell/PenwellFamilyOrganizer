"""Import from phone: bring new photos and videos from a phone, camera or memory card onto the library's drive.

The family asked for this (2.9): before, they dragged DCIM folders off the phone in File Explorer, lost track of
what was already copied, and ended up with piles of duplicates. Here:

* **From a phone** (`WifiReceiver`): a second, tiny web server on the home network, only while there is something to
  receive. A phone sends whole albums with the free Immich app (immich.py) or picked photos with the free LocalSend app (localsend.py), both inside the receiver; the phone page its code
  opens says how, and can send from the browser where the app can't be used. See its docstring for the safety rules.
* **From a memory card or camera** (`FolderSource`): anything with a DCIM folder that has a drive letter or folder.
  Also what the tests use (FAMILYPHOTOS_ROOTS).
* **What's new**: every item is checked against a per-phone ledger in the catalog (`phone_imports`), then
  against the library (same file name and size, or the same fingerprint `scanner.quick_hash` where the
  file can be read before copying). After copying, the fingerprint is checked again, so a photo already on
  the drive under another name is never added twice.
* **Copying** (`Importer`, a `jobs.Job`): into `<drive>/<folder>/<phone name>/<YYYY-MM>/` (default folder
  "From phones"), always to a hidden staging file first, size checked, then renamed into place. Nothing is
  ever overwritten (a name that's taken gets " (2)") and nothing is ever deleted from the phone.
  Live Photo pairs (IMG_1234.HEIC + IMG_1234.MOV) and iPhone edit files (IMG_1234.AAE) stay together.
* **Afterwards**, without anyone asking, the app reads the new photos and sorts them into the family's folders
  (filing.py, `server._settle`). `Settling` is how far that is.
"""
from __future__ import annotations

import errno
import filecmp
import hashlib
import hmac
import html
import io
import json
import math
import os
import re
import secrets
import selectors
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, unquote, urlparse

from PIL import Image

from . import ahead, diag, filing, importclock, jobs, lineage, metadata, originals, reorganize, platforms
from .catalog import Library, now
from .finishing import Finisher
from .safety import move_new

DEFAULT_DEST = "From phones"
DOC_DEST = "Imported documents"  # their documents, when somebody ticked "Include documents". Never beside the photos: a folder that holds
#                                  documents is somebody's filing, and the photos in it would stay unsorted (safety.WorkFolders)
DRIVE_DEST = "From other drives"  # photos from folders picked on another drive, in the folders they had there
STAGING = ".kinshelf-incoming"   # hidden folder inside the destination, on the same drive (renames, not copies)
SIDECARS = {".aae", ".xmp", ".moi"}  # iPhone edit notes, edit sidecars and a camcorder's note of the date: copied with their photo
SPARE_BYTES = 300 * 1024 * 1024  # leave this much free on the drive
NO_ROOM = 20 * 1024 * 1024       # less than this and nothing at all fits any more
SAME_LOOK = 8                    # mean colour difference (0-255) up to which a JPG is the same picture as the HEIC
GOOD_DATES = {"exif", "xmp", "video", "filename"}
CHUNK = 4 * 1024 * 1024
MAX_UPLOAD = 64 * 1024 ** 3      # one file over Wi-Fi (long 4K videos are a few GB)


class CantImport(Exception):
    pass


# ------------------------------------------------------------------ small helpers
def wanted(name: str) -> bool:
    """A file worth importing: a photo, a video, or an edit file that belongs to one."""
    low = name.lower()
    if low.startswith(".") or low in ("thumbs.db", "desktop.ini"):
        return False
    ext = os.path.splitext(low)[1]
    return metadata.kind_for(low) in ("photo", "video") or ext in SIDECARS


def clean_name(name: str, fallback: str = "photo") -> str:
    from .reorganize import clean

    base = re.split(r"[\\/]", str(name or ""))[-1]
    return clean(base, fallback, limit=120)


def stem_of(name: str) -> str:
    """The shared part of a Live Photo pair and its edit file: IMG_1234 for IMG_1234.HEIC/.MOV/.AAE.
    iPhone also writes IMG_O1234.AAE for the original's edit notes."""
    s = os.path.splitext(name)[0].lower()
    m = re.match(r"^img_o(\d+)$", s)
    return f"img_{m.group(1)}" if m else s


def _iso(value) -> str | None:
    """An ISO date from a phone's list of files (ISO text, or seconds / milliseconds since 1970)."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r"\d{9,13}", str(value)):
            v = float(value)
            if v > 1e11:
                v /= 1000
            return datetime.fromtimestamp(v).isoformat(timespec="seconds")
        s = str(value).strip()
        zone = re.search(r"(?:Z|[+-]\d\d:?\d\d)$", s[19:])  # LocalSend gives the time in UTC: make it this computer's
        d = datetime.fromisoformat(s[:19] + (zone.group().replace("Z", "+00:00") if zone else ""))
        return (d.astimezone().replace(tzinfo=None) if zone else d).isoformat(timespec="seconds")
    except (ValueError, OSError, OverflowError):
        return None


def first_date(*values) -> str | None:
    """The earliest of the dates a phone gives for a file. When photos were put on a new phone, one of them can be that day."""
    good = [(d, v) for v in values if (d := _iso(v)) and d >= "1990"]
    return min(good)[1] if good else None


def _month(iso: str | None) -> str | None:
    if iso and re.match(r"^(19[7-9]\d|20\d\d)-(0[1-9]|1[0-2])", iso):
        return iso[:7]
    return None


class Item:
    """One file on a phone or card."""

    __slots__ = ("key", "name", "size", "date", "folder", "ref", "status", "qh", "beside", "sum", "here")

    def __init__(self, key: str, name: str, size: int, date: str | None = None, folder: str = "", ref=None):
        self.key, self.name, self.size, self.date, self.folder, self.ref = key, name, int(size or 0), date, folder, ref
        self.sum: bytes | None = None  # fingerprint of every byte that was copied (`check_saved`)
        self.status = "new"  # new | ledger | library | removed
        self.qh: str | None = None
        self.here: str | None = None    # the same photo in the library, where that's known
        self.beside: str | None = None  # the photo it belongs to, where an earlier import put it

    @property
    def group(self) -> str:
        return f"{self.folder.lower()}/{stem_of(self.name)}"

    @property
    def kind(self) -> str:
        return metadata.kind_for(self.name) or ("sidecar" if os.path.splitext(self.name)[1].lower() in SIDECARS else "")

    def public(self) -> dict:
        return {"key": self.key, "name": self.name, "size": self.size, "date": self.date, "kind": self.kind,
                "status": self.status}


# ------------------------------------------------------------------ the ledger (what each phone already gave us)
_SCHEMA_DONE: set[str] = set()


def ensure_schema(c, db_path: str = "") -> None:
    if db_path and db_path in _SCHEMA_DONE:
        return
    c.execute("CREATE TABLE IF NOT EXISTS phone_imports (device TEXT NOT NULL, item_key TEXT NOT NULL, name TEXT,"
              " size INTEGER, path TEXT, outcome TEXT, at TEXT, PRIMARY KEY (device, item_key))")
    c.commit()
    if db_path:
        _SCHEMA_DONE.add(db_path)


def ledger(lib: Library, device: str) -> dict[str, str | None]:
    """What this phone gave before: item key -> where it is on the drive (or was then)."""
    c = lib.conn()
    ensure_schema(c, lib.db_path)
    return {r[0]: r[1] for r in c.execute("SELECT item_key, path FROM phone_imports WHERE device=?", (device,))}


def _photos_placed(lib: Library, device: str, items: list[Item]) -> dict[str, str]:
    """group -> path of the photos an earlier import copied from this phone and that are still where it put them."""
    keys = {i.key: i.group for i in items if i.kind == "photo" and i.status == "ledger"}
    out = {}
    c = lib.conn()
    lineage.ensure_schema(c)
    # sorting moved them since: their own folder is where the clip belongs
    for r in c.execute("SELECT i.item_key, COALESCE(p.path, i.path) FROM phone_imports i LEFT JOIN origins o ON o.orig_path=i.path"
                       " AND o.size=i.size LEFT JOIN photos p ON p.id=o.photo_id WHERE i.device=? AND i.outcome='added'", (device,)):
        if r[0] in keys and r[1] and os.path.isfile(lib.abs_path(r[1])):
            out[keys[r[0]]] = r[1]
    return out


def remember(lib: Library, device: str, item: Item, path: str | None, outcome: str) -> None:
    c = lib.conn()
    ensure_schema(c, lib.db_path)
    filing.ensure_schema(c, lib.db_path)
    c.execute("INSERT OR REPLACE INTO phone_imports(device, item_key, name, size, path, outcome, at) VALUES (?,?,?,?,?,?,?)",
              (device, item.key, item.name, item.size, path, outcome, now()))
    if outcome == "added" and path:
        filing.queue(c, path)  # sorted and shown under its year next, even if the app is closed before that
    c.commit()  # after every file: never hold the catalog's write lock across a batch


class Known:
    """What the library already has, for telling new photos from old ones. Two kinds of "don't bring it in":
    * it's here (`HERE`): photos on the drive, archived ones too (the family set those aside; they don't want them
      back), and hidden photos while Hidden photos is unlocked (their details are sealed otherwise: `vault_locked`).
      The file itself is looked for each time: someone may delete the photo from the phone because we say it's here;
    * it was weeded out (`REMOVED`): photos the family deleted for good (`lineage` keeps their name, size and
      fingerprint). A phone doesn't bring those back, and nobody is told that they are on the drive.
    An iPhone photo a cable import turned into a JPG is only recognised once it's here (`Placer._cable_copy`).
    A name and size match is trusted on its own only where the phone's file can't be read before copying
    (Wi-Fi); every copy is checked by fingerprint again before it's kept (`Placer`)."""

    def __init__(self, lib: Library):
        self.lib = lib
        c = lib.conn()
        self.names: dict[tuple[str, int], list[str]] = {}
        for r in c.execute("SELECT lower(filename), size, path FROM photos WHERE status != 'missing'"
                           " AND kind IN ('photo','video')"):
            self.names.setdefault((r[0], r[1]), []).append(r[2])
        self.hidden_names: set[tuple[str, int]] = set()
        self.hidden_hashes: set[str] = set()
        self.removed_names: set[tuple[str, int]] = set()
        self.removed_hashes: set[str] = set()
        self.moved: dict[str, list[tuple[int, str | None]]] = {}  # first path -> (size then, path now; None: deleted)
        try:
            for r in c.execute("SELECT lower(o.orig_filename), o.size, o.quick_hash, o.orig_path, p.id, p.path"
                               " FROM origins o LEFT JOIN photos p ON p.id = o.photo_id"):
                if r[3]:
                    self.moved.setdefault(r[3], []).append((r[1], r[5]))
                if r[4] is not None:
                    continue
                if r[0] and r[1]:
                    self.removed_names.add((r[0], r[1]))
                if r[2]:
                    self.removed_hashes.add(r[2])
        except Exception:  # noqa: BLE001 - no lineage table yet
            pass
        self.vault_locked = False
        try:
            from . import vault

            if vault.entry_count(lib):
                key = vault.SESSION.get(lib)
                if key is None:
                    self.vault_locked = True
                else:
                    for e in vault._entry_dirs(lib):
                        try:
                            ph = vault.meta(lib, key, e).get("photo") or {}
                        except Exception:  # noqa: BLE001 - a damaged entry
                            continue
                        if ph.get("filename") and ph.get("size"):
                            self.hidden_names.add((str(ph["filename"]).lower(), int(ph["size"])))
                        if isinstance(ph.get("quick_hash"), str):
                            self.hidden_hashes.add(ph["quick_hash"])
        except Exception:  # noqa: BLE001 - Hidden photos never stops an import
            pass

    HERE, REMOVED = "library", "removed"

    def _file(self, path: str | None) -> bool:
        return bool(path) and os.path.isfile(self.lib.abs_path(path))

    def by_name(self, name: str, size: int) -> str | None:
        k = (name.lower(), int(size or 0))
        if k in self.hidden_names or any(self._file(p) for p in self.names.get(k, ())):
            return self.HERE
        return self.REMOVED if k in self.removed_names else None

    def by_hash(self, qh: str | None) -> tuple[str | None, str | None]:
        """(`HERE`, `REMOVED` or None, the path of the copy that's here)."""
        if not qh:
            return None, None
        for r in self.lib.conn().execute("SELECT path FROM photos WHERE quick_hash=? AND status != 'missing'", (qh,)):
            if self._file(r[0]):
                return self.HERE, r[0]
        return (self.HERE if qh in self.hidden_hashes else self.REMOVED if qh in self.removed_hashes else None), None

    def came_before(self, item: Item, path: str | None) -> str | None:
        """An earlier import had this file and left it at `path`: is it still on the drive? None: it's gone and nobody
        deleted it in the app, so it comes in again."""
        then = [p for size, p in self.moved.get(path or "", ()) if size == item.size]
        if any(self._file(p) for p in then):  # moved, renamed, cropped or archived since
            return "ledger"
        if then and all(p is None for p in then):
            return self.REMOVED
        if self._file(path):
            return "ledger"
        seen = self.by_name(item.name, item.size)
        if seen is None and self.vault_locked:
            return self.REMOVED  # perhaps it was hidden: it neither comes back nor counts as here
        return "ledger" if seen == self.HERE else seen


def classify(lib: Library, device: str, items: list[Item], fingerprint=None) -> dict:
    """Mark each item new / ledger (this phone gave it before, and it's still here) / library (already on the drive) /
    removed (it was here and the family deleted it, or it may be hidden: left out, but never called "here").
    `fingerprint(item)` may return scanner.quick_hash of the file on the phone (a card can be read):
    then a name and size match is confirmed by it, so a different IMG_0001.JPG of the same size from another
    camera is never skipped."""
    known_keys = ledger(lib, device)
    known = Known(lib)
    for it in items:
        if it.kind not in ("photo", "video"):
            continue
        seen = known.came_before(it, known_keys[it.key]) if it.key in known_keys else None
        if seen is None and fingerprint is not None:
            it.qh = fingerprint(it)
            seen, it.here = known.by_hash(it.qh)
        elif seen is None:
            seen = known.by_name(it.name, it.size)
        it.status = seen or "new"
    # a Live Photo's clip (IMG_1.MOV next to IMG_1.HEIC) isn't in the catalog on its own (livephotos.py):
    # it goes with its photo, so it's only new when the photo is
    photo_seen = {i.group: i.status for i in items if i.kind == "photo"}
    # ... unless an import was cut off (Stop, card pulled out) between the photo and its clip or edit file
    cut = [i for i in items if i.kind in ("video", "sidecar") and i.key not in known_keys and photo_seen.get(i.group) == "ledger"]
    placed = _photos_placed(lib, device, items) if cut else {}
    for it in cut:
        it.beside = placed.get(it.group)
    for it in items:
        if it.kind == "video" and it.status == "new" and photo_seen.get(it.group, "new") != "new" and not it.beside:
            it.status = photo_seen[it.group]
    # edit files go with their photo: new if any photo or video of the same name is new
    groups_new = {i.group for i in items if i.kind in ("photo", "video") and i.status == "new"}
    for it in items:
        if it.kind == "sidecar":
            again = photo_seen.get(it.group) == "new"  # its photo is gone from the drive and comes in again
            it.status = "ledger" if it.key in known_keys and not again else "new" if it.group in groups_new or it.beside else "library"
    new = [i for i in items if i.status == "new"]
    media_new = [i for i in new if i.kind in ("photo", "video")]
    months: dict[str, int] = {}
    for i in media_new:
        m = _month(i.date) or "Date unknown"
        months[m] = months.get(m, 0) + 1
    media = [i for i in items if i.kind in ("photo", "video")]
    return {"total": len(media), "new": len(media_new), "new_files": len(new),
            "already": sum(1 for i in media if i.status in ("ledger", "library")),
            "removed": sum(1 for i in media if i.status == "removed"),
            "photos": sum(1 for i in media_new if i.kind == "photo"), "videos": sum(1 for i in media_new if i.kind == "video"),
            "bytes": sum(i.size for i in new), "vault_locked": known.vault_locked,
            "months": [{"month": k, "count": v} for k, v in sorted(months.items(), reverse=True)]}


def new_documents(lib: Library, device: str, docs: list[Item]) -> list[Item]:
    """The documents on another drive that this library doesn't have. A guess, to say how many there are: only files with the
    name and size of one that's here are read. `Placer` compares every one before it's kept."""
    from .scanner import quick_hash

    if not docs:
        return []
    known_keys = ledger(lib, device)
    here: dict[tuple[str, int], list[str]] = {}
    for r in lib.conn().execute("SELECT lower(filename), size, path FROM photos WHERE kind='document' AND status!='missing'"):
        here.setdefault((r[0], r[1]), []).append(r[2])
    known = None
    out = []
    for it in docs:
        same = here.get((it.name.lower(), it.size))
        if same:
            qh = quick_hash(it.ref, it.size)
            if qh and any(quick_hash(lib.abs_path(p), it.size) == qh for p in same):
                continue
        if it.key in known_keys:
            known = known or Known(lib)
            if known.came_before(it, known_keys[it.key]):
                continue
        out.append(it)
    return out


def unlisted_documents(lib: Library) -> list[str]:
    """Folders with documents an import saved that aren't in the library yet: the app was closed before they were read."""
    c = lib.conn()
    ensure_schema(c, lib.db_path)
    return sorted({r[0].rpartition("/")[0] for r in c.execute(
        "SELECT i.path FROM phone_imports i LEFT JOIN photos p ON p.path=i.path WHERE i.outcome='added' AND p.id IS NULL"
        " AND i.path>? AND i.path<?", (DOC_DEST + "/", DOC_DEST + "0")) if os.path.isfile(lib.abs_path(r[0]))})


# ------------------------------------------------------------------ sources
class Source:
    kind = "folder"
    keep_folders = False  # its folders are the family's own: photos keep them until they're sorted
    id = ""
    name = ""
    device_key = ""

    def list_items(self, on_found=None) -> list[Item]:
        raise NotImplementedError

    def fetch(self, items: list[Item], staging: str, job: jobs.Job):
        """Copy each item into `staging` (on the destination drive). Yields (item, staged_path or None, error)."""
        raise NotImplementedError

    def fingerprint(self, item: Item) -> str | None:
        return None

    def gone(self) -> bool:
        """Pulled out? (Only where that can be told apart from one unreadable file.)"""
        return False

    def public(self) -> dict:
        return {"id": self.id, "kind": self.kind, "name": self.name, "state": "ready", "message": ""}


class FolderSource(Source):
    """A camera or memory card with a drive letter (or a mounted folder): files under DCIM."""

    kind = "folder"

    def __init__(self, root: str, label: str, volume_id: str):
        self.root = root
        self.dcim = os.path.join(root, "DCIM")
        self.name = label or os.path.basename(root.rstrip("\\/")) or root
        self.id = f"folder:{volume_id}"
        self.device_key = f"card:{volume_id}:{self.name}"
        self.letter = root

    def list_items(self, on_found=None) -> list[Item]:
        out: list[Item] = []
        for d, dirs, files in os.walk(self.dcim):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            rel = os.path.relpath(d, self.dcim).replace(os.sep, "/")
            rel = "" if rel == "." else rel
            for f in sorted(files):
                if not wanted(f):
                    continue
                p = os.path.join(d, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                key = f"{rel}/{f}|{st.st_size}"
                out.append(Item(key, f, st.st_size, datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"), rel, p))
                if on_found and len(out) % 50 == 0:
                    on_found(len(out))
        return out

    def gone(self) -> bool:
        return not os.path.isdir(self.dcim)

    def fingerprint(self, item: Item) -> str | None:
        from .scanner import quick_hash

        return quick_hash(item.ref, item.size)

    def fetch(self, items, staging, job):
        for n, it in enumerate(items):
            if not job.checkpoint():
                return
            dst = os.path.join(staging, f"{n:06d}-{clean_name(it.name)}")
            part = dst + ".part"
            try:
                h = new_digest()
                with open(it.ref, "rb") as src, open(part, "wb") as out:
                    while True:
                        if not job.wait_while_paused():
                            break
                        buf = src.read(CHUNK)
                        if not buf:
                            break
                        out.write(buf)
                        h.update(buf)
                        job.progress(job.done + len(buf))
                    out.flush()
                    platforms.to_drive(out.fileno())
                if job.stopping:
                    _rm(part)
                    return
                os.replace(part, dst)
                it.sum = h.digest()
                yield it, dst, None
            except OSError as e:
                _rm(part)
                yield it, None, _os_error(e)


class DriveSource(FolderSource):
    """Folders the family picked on another drive (`take`, without the ones in `skip`; "" is the whole drive). The photos keep
    their folders on the way in, so names, dates and events come from them (foldernames.py) and the old path stays known."""

    keep_folders = True

    def __init__(self, root: str, label: str, volume_id: str, take: list[str], skip: list[str]):
        super().__init__(root, label, volume_id)
        self.take, self.skip = list(take), {s.lower() for s in skip}
        self.id = f"pick:{volume_id}"
        self.device_key = f"drive:{volume_id}"
        self.closed: list[str] = []  # folders that wouldn't open
        self.docs: list[Item] = []   # documents in them: only brought in when somebody asks

    def list_items(self, on_found=None) -> list[Item]:
        from .documents import worth_bringing
        from .safety import PROGRAM_EXTS, in_set
        from .scanner import MIN_PHOTO_BYTES, SKIP_DIRS

        self.docs = []
        out: list[Item] = []
        seen: set[str] = set()
        stack = [t.strip("/") for t in reversed(self.take)]
        self.closed = []
        while stack:
            rel = stack.pop()
            if rel.lower() in seen or rel.lower() in self.skip:
                continue
            seen.add(rel.lower())
            try:
                with os.scandir(os.path.join(self.root, *rel.split("/")) if rel else self.root) as it:
                    entries = sorted(it, key=lambda e: e.name.lower())
            except OSError:
                self.closed.append(rel)
                continue
            down = []
            program = any(os.path.splitext(e.name)[1].lower() in PROGRAM_EXTS for e in entries)
            for e in entries:
                p = f"{rel}/{e.name}" if rel else e.name
                try:
                    if e.is_dir(follow_symlinks=False):
                        if e.name.lower() not in SKIP_DIRS and not e.name.startswith((".", "$")) \
                                and not getattr(e, "is_junction", lambda: False)():
                            down.append(p)
                        continue
                    if not e.is_file(follow_symlinks=False) or e.name.startswith("._"):
                        continue
                    doc = worth_bringing(e.name, program) and not in_set(rel)
                    if not doc and (not wanted(e.name) or metadata.kind_for(e.name) == "video" and metadata.not_a_video(e.path)):
                        continue
                    st = e.stat()
                except OSError:
                    continue
                if metadata.kind_for(e.name) == "photo" and st.st_size < MIN_PHOTO_BYTES:
                    continue
                if doc and not st.st_size:
                    continue
                (self.docs if doc else out).append(Item(f"{p}|{st.st_size}", e.name, st.st_size,
                                                        datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"), rel, e.path))
                if on_found and len(out) % 50 == 0:
                    on_found(len(out))
            stack += reversed(down)
        return out

    def gone(self) -> bool:
        return not os.path.isdir(self.root)

    def public(self) -> dict:
        return {**super().public(), "picked": True, "closed": self.closed[:20], "take": self.take, "skip": sorted(self.skip)}


def _rm(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _os_error(e: OSError) -> str:
    if getattr(e, "errno", None) == 28 or getattr(e, "winerror", None) in (39, 112):
        return "The drive is full."
    if isinstance(e, FileNotFoundError):
        return "The file isn't on the card any more (or the card was taken out)."
    if isinstance(e, PermissionError):
        return "This computer wouldn't let Hand-Down Drive read or write it."
    return "It couldn't be read or copied."


# what the family reads when the photo drive itself can't take anything more (the whole import waits for it)
DRIVE_TROUBLE = {
    "gone": "The photo drive isn't connected to the computer any more. Plug it back in, then try again.",
    "full": "The computer's photo drive is full. Make some room on it, then try again.",
    "locked": "The computer isn't allowed to save on the photo drive. Check that the drive isn't write-protected, then try again.",
}


def drive_trouble(lib: Library, folder: str) -> str | None:
    """Why nothing at all can be saved in `folder` (the staging folder) now: a key of DRIVE_TROUBLE, or None."""
    if not os.path.isdir(lib.drive_root) or not os.path.isdir(lib.lib_dir):
        return "gone"
    try:
        if shutil.disk_usage(lib.drive_root).free < NO_ROOM:
            return "full"
    except OSError:
        return "gone"
    probe = os.path.join(folder, f"try-{uuid.uuid4().hex[:8]}.part")
    try:
        os.makedirs(folder, exist_ok=True)
        with open(probe, "wb") as f:
            f.write(b"ok")
    except OSError as e:
        return "full" if _is_full(e) else "locked"
    finally:
        _rm(probe)
    return None


def _is_full(e: OSError) -> bool:
    return getattr(e, "errno", None) in (errno.ENOSPC, errno.EDQUOT) or getattr(e, "winerror", None) in (39, 112)


def _save_error(e: Exception) -> str:
    """One file couldn't be saved on the photo drive (the drive itself is fine)."""
    if isinstance(e, CantImport):
        return str(e)
    if isinstance(e, OSError) and _is_full(e):
        return "There isn't enough room on the photo drive for this file."
    if isinstance(e, PermissionError):
        return "This computer wouldn't let Hand-Down Drive save this file."
    return "The computer couldn't save this file. It's still on the phone or card."


def _remember(lib: Library, device: str, item: Item, path: str | None, outcome: str) -> None:
    """The file is safely on the drive already: a catalog that can't be written now must not fail it (it would
    be sent again)."""
    try:
        remember(lib, device, item, path, outcome)
    except Exception as e:  # noqa: BLE001
        diag.record("Import from phone (remembering a file)", e)


def folder_sources(lib: Library | None) -> list[FolderSource]:
    from . import drives

    out = []
    lib_root = os.path.normcase(os.path.abspath(lib.drive_root)) if lib else None
    for d in drives.list_drives():
        root = d["root"]
        if d.get("in_folder"):
            continue  # a copy of a photo drive, not a camera's card
        if lib_root and os.path.normcase(os.path.abspath(root)) == lib_root:
            continue  # the library's own drive: its DCIM folders are already in the library
        if os.path.isdir(os.path.join(root, "DCIM")):
            out.append(FolderSource(root, d.get("label") or "", d["volume_id"]))
    return out


# ------------------------------------------------------------------ where things go
def can_import(lib: Library) -> str | None:
    if (lib.info or {}).get("stored_on") == "computer":
        return ("This drive was set up so nothing on it is ever changed, "
                "so Hand-Down Drive can't copy photos onto it.")
    if not os.access(lib.drive_root, os.W_OK):
        return "The photos' drive is locked against changes, so nothing can be copied onto it."
    return None


def clean_dest(lib: Library, dest: str | None) -> str:
    from .reorganize import CantReorganize, clean_dest as _clean

    try:
        return _clean(lib, dest or DEFAULT_DEST)
    except CantReorganize as e:
        raise CantImport(str(e)) from None


def device_folder(name: str) -> str:
    from .reorganize import clean

    return clean(name, "Phone", limit=50)


def phone_names(lib: Library) -> dict:
    try:
        return json.loads(lib.meta_get("phone_names") or "{}")
    except (ValueError, TypeError):
        return {}


def set_phone_name(lib: Library, device_key: str, name: str) -> None:
    names = phone_names(lib)
    names[device_key] = name
    lib.meta_set("phone_names", json.dumps(names))


def options(lib: Library) -> dict:
    try:
        o = json.loads(lib.meta_get("phone_import") or "{}")
    except (ValueError, TypeError):
        o = {}
    return {"dest": o.get("dest") or DEFAULT_DEST}


def save_options(lib: Library, dest: str) -> None:
    lib.meta_set("phone_import", json.dumps({"dest": dest}))


def _uncached(path: str) -> None:
    """Ask the system to forget its own copy of a file, so that reading it back reads the drive. Best effort."""
    try:
        if sys.platform == "win32":
            import ctypes

            k32 = ctypes.WinDLL("kernel32")
            k32.CreateFileW.restype = ctypes.c_void_p
            k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            # opening it unbuffered (FILE_FLAG_NO_BUFFERING) empties the cached pages of a file nobody else has open
            fh = k32.CreateFileW(path, 0x80000000, 7, None, 3, 0x20000000, None)
            if fh and fh != ctypes.c_void_p(-1).value:
                k32.CloseHandle(fh)
        elif sys.platform == "darwin":
            platforms.forget_cached(path)
        elif hasattr(os, "posix_fadvise"):
            with open(path, "rb") as f:
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    except Exception:  # noqa: BLE001 - then it may be read from memory
        pass


def _settle(path: str) -> None:
    """Have the drive write down a file's name and place now, in case it's unplugged next (what's in it was written
    and checked before)."""
    try:
        with open(path, "r+b") as f:
            platforms.to_drive(f.fileno())
    except OSError:
        pass  # a virus scanner may hold a new file for a moment


def check_saved(path: str, name: str, size: int, digest: bytes, alive=None) -> None:
    """Read a file that was just written back from the drive and compare all of it with what was sent. Nothing counts
    as saved before this. `alive()` is called as it goes; False gives up."""
    _uncached(path)
    h, n = new_digest(), 0
    with open(path, "rb") as f:
        while buf := f.read(CHUNK):
            h.update(buf)
            n += len(buf)
            if alive is not None and not alive():
                raise CantImport(f"The import stopped before {name} was checked. Send it again.")
    if n != size or h.digest() != digest:
        raise CantImport(f"{name} didn't save correctly on the drive. Send it again.")


new_digest = hashlib.blake2b


class Placer:
    """Moves copied files from the staging folder into <dest>/<phone>/<YYYY-MM>/, never over another file, and
    skips copies of photos already in the library. One per import; safe to call from several threads."""

    def __init__(self, lib: Library, dest_rel: str, device_label: str, keep_folders: bool = False):
        self.lib = lib
        self.keep_folders = keep_folders
        self.base_rel = f"{dest_rel}/{self._folder(dest_rel, device_folder(device_label))}"
        self.docs_rel = f"{DOC_DEST}/{device_folder(device_label)}"
        self.groups: dict[str, tuple[str, str]] = {}  # group -> (folder rel, final stem)
        self.hashes: dict[str, str] = {}              # fingerprints added by this import -> where they are
        self.folders: set[str] = set()
        self.known: Known | None = None
        self.jpgs: dict[str, list[int]] = {}          # the library's JPGs by name, without ending or " (2)" ...
        self.jpgs_to = 0                              # ... up to this photo id
        self.lock = threading.Lock()

    def _folder(self, dest_rel: str, name: str) -> str:
        """A folder that is there and differs only in capitals ("mom's phone") is this one: Windows and Macs don't tell the two apart, the catalog does."""
        try:
            there = os.listdir(self.lib.abs_path(dest_rel))
        except OSError:
            return name
        return name if name in there else next((d for d in sorted(there) if d.casefold() == name.casefold()), name)

    def look_again(self) -> None:
        """Photos may have been deleted, hidden or renamed since the last ones came in."""
        with self.lock:
            self.known, self.jpgs, self.jpgs_to = None, {}, 0

    def _seen(self, qh: str | None, size: int) -> tuple[str | None, str | None]:
        """Is this very file here already? As `Known.by_hash`."""
        if not qh:
            return None, None
        if qh in self.hashes and os.path.isfile(self.lib.abs_path(self.hashes[qh])):
            return Known.HERE, self.hashes[qh]
        if self.known is None:
            self.known = Known(self.lib)
        seen, path = self.known.by_hash(qh)
        if seen != Known.HERE:
            from .scanner import not_read_yet

            before = self._placed_before(qh, size) or not_read_yet(self.lib, qh, size)
            if before:
                return Known.HERE, before
        return seen, path

    def _placed_before(self, qh: str, size: int) -> str | None:
        """An earlier import put this very file on the drive, but it isn't in the catalog yet (its scan is waiting
        or was cut off): the phone page was closed and opened again, or another phone has the same photo."""
        from .scanner import quick_hash

        c = self.lib.conn()
        ensure_schema(c, self.lib.db_path)
        rows = c.execute("SELECT DISTINCT path FROM phone_imports WHERE size=? AND outcome='added' AND path IS NOT NULL",
                         (size,)).fetchall()
        return next((r[0] for r in rows if quick_hash(self.lib.abs_path(r[0]), size) == qh), None)

    def _cable_copy(self, staged: str, name: str) -> str | None:
        """Where the JPG is, if the library already has this iPhone photo as one: a cable import with the iPhone on
        Automatic (or Windows asking for JPGs) converts every HEIC, so the bytes never match. The same photo means the same number in its name,
        the same second, camera and size in pixels, and the same picture; an edited copy counts as a different photo."""
        stem, ext = os.path.splitext(name)
        if ext.lower() not in (".heic", ".heif"):
            return None
        c = self.lib.conn()
        rows = [r for i in self._jpgs_named(stem) for r in c.execute(
            "SELECT path, filename, date_source, camera_model, width, height FROM photos WHERE id=? AND status != 'missing'", (i,))
            if re.fullmatch(re.escape(stem) + r"(?: \(\d+\))?", os.path.splitext(r[1])[0], re.I)]
        if not rows:
            return None
        try:
            mine = metadata.read_metadata(staged, name)
            if mine.get("date_source") != "exif" or not mine.get("camera_model"):
                return None
            for path, _, source, *known in rows:
                # phones use a number again and again: only a photo that may be the same one is read from the drive
                if source == "exif" and all(known) and known != [mine[k] for k in ("camera_model", "width", "height")]:
                    continue
                other = metadata.read_metadata(self.lib.abs_path(path), path)
                if other.get("date_source") == "exif" and all(
                        mine[k] == other[k] for k in ("taken_at", "camera_model", "width", "height")) \
                        and _same_look(staged, self.lib.abs_path(path)):
                    return path
        except Exception:  # noqa: BLE001 - can't tell, so it comes in as a new photo
            pass
        return None

    def _jpgs_named(self, stem: str) -> list[int]:
        """The JPGs of that name. Asked for every HEIC, and looking in the catalog itself reads all of it."""
        c = self.lib.conn()
        top = c.execute("SELECT MAX(id) FROM photos").fetchone()[0] or 0
        if top > self.jpgs_to:
            for r in c.execute("SELECT id, filename FROM photos WHERE id > ? AND id <= ? AND lower(ext) IN ('.jpg','.jpeg')", (self.jpgs_to, top)):
                self.jpgs.setdefault(re.sub(r" \(\d+\)$", "", os.path.splitext(r[1])[0]).lower(), []).append(r[0])
            self.jpgs_to = top
        return self.jpgs.get(re.sub(r" \(\d+\)$", "", stem).lower(), [])

    def _date(self, staged: str, name: str, fallback: str | None) -> str | None:
        if metadata.kind_for(name) in ("photo", "video"):
            try:
                md = metadata.read_metadata(staged, name)
                if md.get("taken_at") and md.get("date_source") in GOOD_DATES:
                    return md["taken_at"]
                when, _, doubt = md.get("embedded") or (None, None, "clock")
                if doubt != "clock" and (not fallback or when < fallback):  # not sure, but it was there before the phone's date
                    return when
            except Exception:  # noqa: BLE001 - a picture the reader can't open still gets copied
                pass
        return fallback

    def place(self, staged: str, item: Item, expect_size: int | None = None) -> dict:
        """Returns {"outcome": "added", "path": rel}, {"outcome": "dupe", "path": rel of the copy that's here, None if
        it's hidden} or {"outcome": "dupe", "removed": True} (the family deleted it). Raises OSError / CantImport."""
        from .scanner import quick_hash

        size = os.path.getsize(staged)
        name = clean_name(item.name)
        ext = os.path.splitext(name)[1]
        if expect_size is not None and size != expect_size:
            raise CantImport(f"{item.name} didn't copy completely. Import it again.")
        if size == 0:
            raise CantImport(f"{item.name} came across empty. Import it again.")
        doc = item.kind == "document"  # (no item is one unless documents were asked for)
        media = metadata.kind_for(name) in ("photo", "video")
        qh = quick_hash(staged, size) if media or doc else None
        importclock.step("placewait")
        with self.lock:
            importclock.step("place")
            seen, there = self._seen(qh, size) if media or doc else (None, None)
            if doc and seen and there and size > 131072 and not filecmp.cmp(staged, self.lib.abs_path(there), shallow=False):
                seen = there = None  # two versions of one form: they start and end the same (all `quick_hash` reads)
            if media and not seen:
                there = self._cable_copy(staged, name)
            if seen or there:
                _rm(staged)
                return {"outcome": "dupe", "removed": True} if seen == Known.REMOVED else {"outcome": "dupe", "path": there}
            g = None if doc else self.groups.get(item.group)  # report.pdf has nothing to do with report.jpg
            if not g and item.beside:  # its photo came with an earlier import
                g = self.groups[item.group] = (item.beside.rpartition("/")[0], os.path.splitext(item.beside.rpartition("/")[2])[0])
            if g:
                folder, stem = g
            else:
                if doc:
                    folder = f"{self.docs_rel}/{item.folder}".rstrip("/")
                elif self.keep_folders:
                    folder = f"{self.base_rel}/{item.folder}".rstrip("/")
                else:
                    taken = self._date(staged, name, item.date)
                    folder = f"{self.base_rel}/{_month(taken) or 'Date unknown'}"
                stem = os.path.splitext(name)[0]
            final_rel = self._free(folder, stem, ext)
            if not g and not doc:
                self.groups[item.group] = (folder, os.path.splitext(final_rel.rsplit("/", 1)[1])[0])
            dst = self.lib.abs_path(final_rel)
            with reorganize.GATE:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                move_new(staged, dst)
            if item.date:
                try:  # the phone's date on the file (an upload gives it today's date)
                    t = datetime.fromisoformat(item.date).timestamp()
                    os.utime(dst, (t, t))
                except (ValueError, OSError, OverflowError):
                    pass
            if qh:
                self.hashes[qh] = final_rel
            self.folders.add(folder)
        importclock.step("settle")
        _settle(dst)
        try:
            whole = os.path.getsize(dst) == size
        except OSError:  # the drive was pulled out this very moment
            self.hashes.pop(qh, None)
            raise
        if not whole:
            self.hashes.pop(qh, None)
            raise CantImport(f"{item.name} didn't save correctly on the drive. Send it again.")
        return {"outcome": "added", "path": final_rel}

    def _free(self, folder: str, stem: str, ext: str) -> str:
        n = 1
        while True:
            cand = f"{folder}/{stem}{ext}" if n == 1 else f"{folder}/{stem} ({n}){ext}"
            if not os.path.lexists(self.lib.abs_path(cand)):
                return cand
            n += 1


def _same_look(a: str, b: str) -> bool:
    """The same picture saved twice: turned upright and made small, every spot has nearly the same colour."""
    small = []
    for p in (a, b):
        jpeg = metadata.render_jpeg(p, 256)
        if not jpeg:
            return False
        with Image.open(io.BytesIO(jpeg)) as im:
            small.append(im.convert("RGB").resize((32, 32), Image.Resampling.BOX).tobytes())
    return sum(abs(x - y) for x, y in zip(*small)) / len(small[0]) <= SAME_LOOK


def clean_staging(path: str) -> None:
    """Leftovers of an import that was stopped or cut off (our own temporary copies, never family files).
    `path` is one import's folder inside the staging folder; the staging folder goes too once it's empty."""
    parent = os.path.dirname(path)
    if os.path.basename(parent) != STAGING:
        return
    shutil.rmtree(path, ignore_errors=True)
    try:
        os.rmdir(parent)
    except OSError:
        pass  # a Wi-Fi import is using it too


# ------------------------------------------------------------------ listing (a card with thousands of photos takes a while)
class Lister:
    """Lists one source in the background and works out what's new."""

    def __init__(self, lib: Library, source: Source):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.source = source
        self.state = "listing"
        self.found = 0
        self.items: list[Item] = []
        self.docs: list[Item] = []  # new documents, on another drive
        self.summary: dict = {}
        self.error = ""
        self.error_id = None
        self.at = time.time()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Lister":
        self.thread.start()
        return self

    def _run(self) -> None:
        try:
            items = self.source.list_items(on_found=lambda n: setattr(self, "found", n))
            self.found = len(items)
            self.state = "checking"
            self.summary = classify(self.lib, self.source.device_key, items, self.source.fingerprint)
            self.docs = new_documents(self.lib, self.source.device_key, getattr(self.source, "docs", []))
            self.summary |= {"documents": len(self.docs), "doc_bytes": sum(d.size for d in self.docs)}
            self.items = items
            self.state = "ready"
        except CantImport as e:
            self.state, self.error = "error", str(e)
        except Exception as e:  # noqa: BLE001
            self.state, self.error = "error", (
                f"Hand-Down Drive couldn't read the photos on {self.source.name}. Check that it's still connected, then try again.")
            self.error_id = diag.record("Import from phone (listing)", e)
        finally:
            self.lib.close()

    def status(self, sample: int = 60) -> dict:
        out = {"state": self.state, "found": self.found, "error": self.error, "error_id": self.error_id,
               "source": self.source.public()}
        if self.state == "ready":
            new = [i for i in self.items if i.status == "new" and i.kind in ("photo", "video")]
            new.sort(key=lambda i: i.date or "", reverse=True)
            out.update(self.summary)
            out["sample"] = [i.public() for i in new[:sample]]
            out["thumbs"] = True
        return out


def keep_context(lib: Library, source: Source, base_rel: str, items: list[Item], moved: dict[str, str] | None = None) -> int:
    """Photos on the other drive that are here already aren't copied, but the folder they were in there still says something."""
    from . import foldernames

    n = 0
    for it in items if source.keep_folders else ():
        if it.here and it.kind in ("photo", "video") and it.status != "removed":
            try:
                n += foldernames.also_in(lib, (moved or {}).get(it.here, it.here), f"{base_rel}/{it.folder}/{it.name}".replace("//", "/"))
            except Exception as e:  # noqa: BLE001 - the photos themselves are what counts
                diag.record("Keeping a folder's name", e)
                break
    return n


def thumb(source: FolderSource, item: Item, size: int = 240) -> bytes | None:
    """A small preview of a photo on a card (for the preview grid)."""
    return small_picture(item.ref, size) if metadata.kind_for(item.name) == "photo" else None


def small_picture(path: str, size: int = 240) -> bytes | None:
    from io import BytesIO

    from PIL import Image, ImageOps

    try:
        with Image.open(path) as im:
            im.draft("RGB", (size * 2, size * 2))
            im = ImageOps.exif_transpose(im)
            im.thumbnail((size, size))
            buf = BytesIO()
            im.convert("RGB").save(buf, "JPEG", quality=78)
            return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ the import job
ACTIVE = ("working", "paused", "waiting", "stopping")


class Settling:
    """What happens to photos once they're saved (server._settle), for the page and the bottom bar: `step` is
    "" (waiting for its turn), "reading" (dates and previews) or "sorting" (into the family's folders)."""

    NOTES = {"": "saved on the drive, adding them to your library", "reading": "reading dates and making thumbnails", "sorting": "sorting them into your folders"}

    def __init__(self):
        self.step = ""
        self.scan = None              # scanner.ScanJob
        self.sort = None              # reorganize.Reorganizer
        self.moved: dict[str, str] = {}  # where a photo was saved -> where it was sorted to
        self.took: dict[str, float] = {}  # seconds in each step, this time round
        self._since = time.monotonic()
        self.on_change = None

    def at(self, step: str, scan=None, sort=None) -> None:
        t = time.monotonic()
        if not step:
            self.took = {}
        elif self.step:
            self.took[self.step] = self.took.get(self.step, 0.0) + t - self._since
        self._since = t
        self.step, self.scan, self.sort = step, scan or self.scan, sort
        self.look()

    def look(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def status(self) -> dict:
        done = total = 0
        if self.step == "reading" and self.scan is not None:
            done, total = min(self.scan.done, self.scan.found), self.scan.found
        elif self.step == "sorting" and self.sort is not None:
            done, total = self.sort.ctl.done, self.sort.ctl.total
        return {"step": self.step, "note": self.NOTES[self.step], "done": int(done), "total": int(total)}


class Importer:
    """Copy the new items of one source onto the drive (job key "phone_import"), then scan the new folders."""

    def __init__(self, lib: Library, source: Source, items: list[Item], dest_rel: str, device_label: str, settle=None):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.source = source
        self.items = self._ordered(items)
        self.dest_rel = dest_rel
        self.placer = Placer(self.lib, dest_rel, device_label, keep_folders=source.keep_folders)
        self.settle = settle   # called with (folders, settling): shows them in the library and sorts them (the app)
        self.no_scan = False  # set when the app is closing or updating: the next start does that instead
        self.stop = threading.Event()
        total = sum(i.size for i in self.items)
        self.ctl = jobs.Job("phone_import", f"Importing from {source.name}", stop=self.stop, unit="bytes")
        self.ctl.total = total
        self.ctl.note = "getting the first files"
        self.settling = Settling()
        self.saved: list[str] = []  # where each new photo and video is
        self.result = {"added": 0, "docs_added": 0, "docs": sum(i.kind == "document" for i in self.items), "docs_folder": self.placer.docs_rel, "dupes": 0, "removed": 0, "errors": [], "phase": "copying", "folder": self.placer.base_rel,
                       "folders": [], "files": len(self.items),
                       "media": sum(i.kind in ("photo", "video") for i in self.items), "bytes": total, "source": source.name,
                       "scan": None, "error_id": None}
        # "cable" is its old name: what an older version left there is cleared too
        self.staging = os.path.join(self.lib.abs_path(dest_rel), STAGING, "cable")
        self.thread = threading.Thread(target=self._run, daemon=True)

    @staticmethod
    def _ordered(items: list[Item]) -> list[Item]:
        """Photo first in each group (its date picks the folder), then its video, then its edit file. Documents after everything."""
        rank = {"photo": 0, "video": 1, "sidecar": 2}
        return sorted(items, key=lambda i: (i.kind == "document", i.folder.lower(), stem_of(i.name), rank.get(i.kind, 3), i.name.lower()))

    def start(self) -> "Importer":
        need = sum(i.size for i in self.items) + SPARE_BYTES
        try:
            free = shutil.disk_usage(self.lib.drive_root).free
        except OSError:
            free = None
        if free is not None and free < need:
            raise CantImport(f"There isn't enough room on the drive: these need {_gb(need)} and {_gb(free)} is free. "
                             "Make some room on it, then try again.")
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.ctl.state in ACTIVE or self.result["phase"] == "adding"

    def status(self) -> dict:
        st = {**self.ctl.status(), **self.result}
        st["folders"] = sorted(self.placer.folders)
        st["settling"] = self.settling.status()
        if self.result["phase"] == "adding" and self.settling.scan is not None:
            st["scan"] = self.settling.scan.status()
        return st

    def _fail(self, item: Item | None, msg: str) -> None:
        if len(self.result["errors"]) < 200:
            self.result["errors"].append({"name": item.name if item else "", "error": msg})

    def _record(self, e: Exception) -> None:
        self.result["error_id"] = diag.record("Import from phone", e)

    def _cut_off(self, seen: int | None) -> bool:
        """Is the card or the photo drive gone (or full)? Then the rest can't copy either: one plain message
        instead of an error for each of them. `seen`: how many photos and videos were dealt with before."""
        why = drive_trouble(self.lib, self.staging)
        if why:
            msg = DRIVE_TROUBLE[why]
            self.no_scan = self.no_scan or why == "gone"  # nothing to read there now
        elif self.source.gone():
            msg = f"{self.source.name} was taken out before everything was copied. Put it back in, then try again."
        else:
            return False
        left = 0 if seen is None else sum(1 for i in self.items if i.kind in ("photo", "video")) - seen
        self._fail(None, msg + (f" {left:,} {'is' if left == 1 else 'are'} left to copy." if left else ""))
        return True

    def _run(self) -> None:
        state = "done"
        dev = self.source.device_key
        try:
            clean_staging(self.staging)  # left from an import the app was closed in the middle of
            os.makedirs(self.staging, exist_ok=True)
            done_bytes = seen = 0
            for n, (it, staged, err) in enumerate(self.source.fetch(self.items, self.staging, self.ctl), 1):
                done_bytes += it.size
                self.ctl.note = f"{n:,} of {len(self.items):,} files"
                self.ctl.progress(max(done_bytes, self.ctl.done), detail=it.name)
                if err or not staged:
                    if self._cut_off(seen):
                        state = "failed"
                        break
                    seen += it.kind in ("photo", "video")
                    self._fail(it, err or "It didn't copy.")
                    continue
                try:
                    if it.sum is not None:
                        check_saved(staged, it.name, os.path.getsize(staged), it.sum)
                    r = self.placer.place(staged, it, expect_size=it.size)
                except Exception as e:  # noqa: BLE001 - this one file; the rest still copy
                    _rm(staged)
                    if self._cut_off(seen):
                        state = "failed"
                        break
                    seen += it.kind in ("photo", "video")
                    if not isinstance(e, CantImport):
                        self._record(e)
                    self._fail(it, _save_error(e))
                    continue
                seen += it.kind in ("photo", "video")
                if r["outcome"] == "dupe":
                    self.result["removed" if r.get("removed") else "dupes"] += it.kind in ("photo", "video")
                    _remember(self.lib, dev, it, r.get("path"), "dupe")
                    it.here = r.get("path")  # its folder's name goes on that one (`keep_context`)
                else:
                    self.result["added"] += it.kind in ("photo", "video")
                    self.result["docs_added"] += it.kind == "document"
                    if it.kind in ("photo", "video"):
                        self.saved.append(r["path"])
                    _remember(self.lib, dev, it, r["path"], "added")
                    if self.settle is not None and it.kind != "document":
                        ahead.add(self.lib, r["path"])
            if self.stop.is_set():
                state = "stopped"
        except Exception as e:  # noqa: BLE001
            self._record(e)
            if not self._cut_off(None):
                self._fail(None, "The import stopped because of a problem on the computer. Press Import again: what was "
                                 "copied is skipped.")
            state = "failed"
        finally:
            clean_staging(self.staging)
            self.result["folders"] = sorted(self.placer.folders)
        self._add_to_library(state)

    def _show_settling(self) -> None:
        """The bottom bar says what is being done with the photos that came in."""
        st = self.settling.status()
        self.ctl.note = st["note"]
        self.ctl.progress(st["done"], st["total"])

    def _add_to_library(self, state: str) -> None:
        """Have the app read and sort the new photos, then finish the job."""
        folders = sorted(self.placer.folders)
        if folders and self.settle is not None and not self.no_scan:
            self.result["phase"] = "adding"
            self.ctl.detail = "Adding them to the library"
            self.ctl.unit = "files"
            self.ctl._samples.clear()
            self.settling.on_change = self._show_settling
            self._show_settling()
            self.settle(folders, self.settling)
            self.saved = [self.settling.moved.get(p, p) for p in self.saved]
            if self.settling.scan is not None:
                self.result["scan"] = self.settling.scan.status()
            self.ctl.progress(self.ctl.total)
        self.result["phase"] = state
        r = self.result
        left = r["media"] - r["added"] - r["dupes"] - r["removed"]
        failed = min(left, sum(1 for e in r["errors"] if e["name"]))
        self.ctl.finish(state, tally(r["added"], r["dupes"], failed, r["docs_added"]))
        self.lib.close()


def tally(saved: int, there: int, failed: int, docs: int) -> str:
    """What an import did, in one line, the way the page says it (`phTally` in phones.js)."""
    n = saved + there + failed
    some = diag.n_of(n, "photo")
    papers = diag.n_of(docs, "document") if docs else ""
    if n == saved:
        return " and ".join(x for x in (some if saved or not docs else "", papers) if x) + " saved to your drive"
    if n == failed:
        return (f"{papers} saved to your drive, " if papers else "") + f"{some} didn't copy"
    if saved:
        out = f"{some} checked, {saved:,} new {'one' if saved == 1 else 'ones'}{f' and {papers}' if papers else ''} saved to your drive"
    else:
        out = f"{some} checked, " + (f"{there:,} " if failed else "all " if n > 1 else "") + "already on your drive" + (f", {papers} saved" if papers else "")
    return out + (f", {failed:,} didn't copy" if failed else "")


def _gb(n: float) -> str:
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"


# ------------------------------------------------------------------ Wi-Fi
def lan_ips() -> list[str]:
    """This computer's addresses on a home network, best first (no traffic is sent). A VPN, a virtual machine
    or WSL add addresses a phone can't reach, so home-router ranges come first; the page can switch."""
    import ipaddress

    forced = os.environ.get("FAMILYPHOTOS_LAN_IP")
    if forced:
        return [forced]
    routed: list[str] = []
    for probe in ("192.168.255.255", "10.255.255.255"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((probe, 9))  # picks the interface that network is on
            routed.append(s.getsockname()[0])
        except OSError:
            pass
        finally:
            s.close()
    found = list(routed)
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    out: list[str] = []
    for ip in found:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if a.version == 4 and not a.is_loopback and not a.is_link_local and not a.is_unspecified and ip not in out:
            out.append(ip)

    def rank(ip: str) -> tuple:
        if ip.startswith("192.168.") and not ip.startswith(("192.168.56.", "192.168.99.")):  # not VirtualBox
            r = 0
        elif ip.startswith("10."):
            r = 1
        elif _private(ip):
            r = 2   # 172.16-31: often Hyper-V, WSL or Docker
        else:
            r = 3
        return (r, ip not in routed)

    return sorted(out, key=rank)


def lan_ip() -> str | None:
    ips = lan_ips()
    return ips[0] if ips else None


# What Windows calls the network the phone should join, whether it's Wi-Fi, and whether Windows treats it as Public
# (then the firewall usually keeps phones out). `netsh wlan show interfaces` would name the Wi-Fi too, but Windows 11
# asks for the location permission for that; the connection profile doesn't need it. Windows adds a number to the
# name of a network it has met before ("Home 2"), so that is taken off when a saved Wi-Fi goes by the plain name.
PS_NETWORK = r"""
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch {}
$a = Get-NetIPAddress -AddressFamily IPv4 -IPAddress $ip | Select-Object -First 1
$p = $null  # Windows has none for a network it is still identifying: then only Wi-Fi or cable is known
try { $p = Get-NetConnectionProfile -InterfaceIndex $a.InterfaceIndex | Select-Object -First 1 } catch {}
$wifi = $null
try { $wifi = ([int](Get-NetAdapter -InterfaceIndex $a.InterfaceIndex).NdisPhysicalMedium -eq 9) } catch {}
$name = [string]$p.Name
if ($wifi -and $name -match '^(.+?) \d+$') {
  $plain = $Matches[1]
  try {
    $saved = @(netsh wlan show profiles | ForEach-Object { $x = $_ -split ' : ', 2; if ($x.Count -eq 2) { $x[1].Trim() } })
    if (($saved -ccontains $plain) -and -not ($saved -ccontains $name)) { $name = $plain }
  } catch {}
}
[Console]::Out.WriteLine((@{ name = $name; category = [string]$p.NetworkCategory; wifi = $wifi } | ConvertTo-Json -Compress))
"""


def _ask_windows(ip: str) -> list[str]:
    """What PS_NETWORK prints for this computer's address `ip`."""
    import base64

    enc = base64.b64encode(f"$ip = '{ip}'\n{PS_NETWORK}".encode("utf-16-le")).decode("ascii")
    p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=20,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return p.stdout.decode("utf-8", "replace").splitlines()


def parse_network(lines: list[str]) -> dict:
    for line in lines:
        line = line.strip().lstrip("\ufeff")
        if not line.startswith("{"):
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        return {"name": str(o.get("name") or "").strip()[:64], "wifi": o.get("wifi"),
                "public": o.get("category") == "Public"}
    return {}


class _NetLook:
    """The network's name for the import page, looked up in the background (the page never waits for PowerShell)."""

    FRESH = 20

    def __init__(self):
        self.lock = threading.Lock()
        self.ip = ""
        self.info: dict = {}
        self.at = 0.0
        self.looking = False

    def get(self, ip: str) -> dict:
        """What is known now ({} until the first look is done, and off Windows)."""
        if sys.platform != "win32" or os.environ.get("FAMILYPHOTOS_ROOTS"):
            return {}
        with self.lock:
            if ip != self.ip:
                self.ip, self.info, self.at = ip, {}, 0.0
            if not self.looking and time.time() - self.at > self.FRESH:
                self.looking = True
                threading.Thread(target=self._run, args=(ip,), daemon=True).start()
            return dict(self.info)

    def _run(self, ip: str) -> None:
        try:
            info = parse_network(_ask_windows(ip))
        except Exception:  # noqa: BLE001 - only a name for the page: it says "the same Wi-Fi" without it
            info = {}
        with self.lock:
            self.looking = False
            if ip == self.ip:
                self.info, self.at = info, time.time()


NET = _NetLook()


def _private(ip: str) -> bool:
    import ipaddress

    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private and not a.is_loopback


def device_from_agent(ua: str) -> str:
    ua = ua or ""
    if "iPad" in ua or "Macintosh" in ua:  # Safari on an iPad calls itself a Mac
        return "iPad"
    if "iPhone" in ua:
        return "iPhone"
    if "Android" in ua:
        return "Android phone"
    return "Phone"


class _PhoneServer(platforms.WebServer):
    daemon_threads = True
    # On Windows "reuse" lets two servers share one port, and the phone could reach the wrong one (another copy of
    # the app, or a receiver still closing). Without it a taken port is refused and the next one is tried.
    allow_reuse_address = os.name != "nt"


NOT_ANSWERING = "the photo drive isn't answering. Check its cable. What's on it is safe"


class WifiReceiver:
    """Receives photos from phones on the home network: a second, tiny web server.

    Safety rules (the main app server stays on 127.0.0.1 and never changes):
    * It runs only while there is something to receive. With the import page open: until 30 minutes pass without
      a phone, or the family presses Cancel, Finish or Stop. After the family leaves the page it carries on in the
      background only if a phone has connected, and stops by itself once the phone says it's finished or nothing
      new has happened for `BACKGROUND_IDLE` (about a minute after leaving if no phone ever connected).
      A phone in the middle of sending is told first (`GOODBYE`, a couple of seconds, no new files taken).
    * It listens on the home-network address only, and answers only on `/<token>/...`, where the token is
      a long random string that is only in the QR code. Every other address gets a plain 404.
    * It answers to its own address only (Host header), so a web page can't reach it by a trick name.
    * It serves the phone page, `check` (which of these files are already here), `looks` (is this the original or a
      smaller copy the iPhone made, see originals.py; nothing is kept), `state` (the phone says
      where it is, the computer answers with its side, so both show the same progress) and `upload` (one file,
      streamed straight to a staging file on the drive in small pieces, never held in memory; the phone
      sends a few at once). A file name
      is reduced to a plain name, only photos, videos and edit files are taken, and nothing is written
      outside the destination's staging folder until it is moved into the phone's folder by the Placer.
    """

    IDLE_STOP = 30 * 60
    PAGE_GONE = 75
    BACKGROUND_IDLE = 10 * 60  # page left, phone connected but not sending: how long to wait for more
    QUIET_PICK = 10 * 60       # a phone choosing or preparing that says nothing for this long closed its page
    FIREWALL_HINT_AFTER = 60
    QUIET_ADD = 6        # seconds without uploads before what came in is added to the library (page still open)
    GOODBYE = 2.5        # when it stops: how long to stay reachable so a phone that is sending hears it
    LAST_FILE = 20       # Finish waits for files on their way, as long as they got something in the last seconds
    SILENT = 120         # an upload that got nothing for this long lets go of its thread
    STALLED = 3          # a file sent again takes over from a connection that has been silent this long
    MANY = 200           # batches remembered: LocalSend's are one each, and 30,000 photos take over 30 of them
    NO_ANSWER = 45       # a file being checked that got nowhere for this long: the drive doesn't answer
    AWAKE = 10 * 60      # this long after a phone last sent something the computer doesn't go to sleep by itself (iCloud's gaps are 5 minutes)
    PHONE_STALE = 25     # a phone that was sending and hasn't said anything for this long has probably gone to sleep

    def __init__(self, lib: Library, dest_rel: str, port: int = 0, ip: str | None = None):
        why = can_import(lib)
        if why:
            raise CantImport(why)
        ip = ip if ip and ip in lan_ips() else lan_ip()
        if not ip:
            raise CantImport("This computer isn't on Wi-Fi or a home network right now. Your phone and computer need "
                             "to be on the same Wi-Fi: connect this computer, then try again.")
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.dest_rel = dest_rel
        self.ip = ip
        self.token = secrets.token_urlsafe(24)
        self.staging = os.path.join(self.lib.abs_path(dest_rel), STAGING, "wifi")
        self.placers: dict[str, Placer] = {}
        self.stop_event = threading.Event()
        self.ctl = jobs.Job("phone_wifi", "Receiving Photos over Wi-Fi", stop=self.stop_event, unit="files",
                            can_pause=False)
        self._left: float | None = None  # seconds left, the same number both screens show (`_sync_job`)
        self.ctl.eta = lambda: self._left if self.on else None
        self.started = time.time()
        self.phone_seen: float | None = None
        self.last_phone = time.time()
        self.last_pc = self.pc_since = time.time()  # the import page asked last, and since when it is open
        self.stopped_at = 0.0
        self.saved_at = 0.0      # a file was last saved
        self.active: dict[str, dict] = {}
        self.received: list[dict] = []
        self.prints: deque[dict] = deque(maxlen=8)  # the newest new ones of those: `received` may end in a long run of copies
        self.added = 0
        self.dupes = 0           # already on the drive
        self.removed = 0         # left out: the family deleted these from the drive before
        self.errors: list[dict] = []
        self.bad_requests = 0
        self.trouble: dict | None = None      # the photo drive can't take anything now (`_drive_stuck`)
        self._told: set[str] = set()          # phones that heard it stopped
        self._place_lock = threading.Lock()   # two phones with the same photo: one after the other
        self._look_lock = threading.Lock()    # one small preview at a time (`arrived`)
        self._hashes: dict[str, str] = {}
        self.finishing = Finisher()           # files from LocalSend that arrived: checked and put in place beside the receiving
        self._sums: dict[str, tuple[int, object]] = {}  # half-sent files: bytes so far and their running fingerprint
        self.timed: str | None = None         # the last batch in importclock
        self.stopped_reason = ""
        self.closing = False     # Finish pressed: taking no new files, finishing the ones on their way
        self.settling = Settling()  # how far that is
        self.adding = False      # what came in is being scanned into the library (set by the app)
        self.devices: set[str] = set()
        self.phones: dict[str, dict] = {}   # what each phone (its page, or LocalSend) is doing, by session
        self.waits_for = lambda: ""  # the task that keeps the photos out of the library for now, by its label (set by the app)
        self.on_stop = None  # called with the folders that got photos, once it stops (the app scans them)
        self.on_quiet = None  # called with the folders that got photos when the phone pauses (the app scans them)
        self.unscanned = 0    # photos placed since the last add to the library
        self.batch_waits = False  # a whole batch is in: added next, also while the phone sends another one
        self.in_library = 0   # photos already added to the library while the import was open
        self.last_upload = 0.0
        self.lock = threading.Lock()
        self.localsend = None  # what the LocalSend app sends to (localsend.py), once started
        self.list_known = None  # starts `knownsums.Listing`, which photos here a phone can skip (set by the app)
        self.listing = None
        self.immich = None     # what the Immich app sends to (immich.py), once the import page asked for it
        handler = type("PhoneHandler", (_PhoneHandler,), {"rx": self})
        for p in ([port] if port else [8766, 8767, 8768, 0]):
            try:
                self.server = _PhoneServer((ip, p), handler)
                break
            except OSError:
                continue
        else:
            raise CantImport("Hand-Down Drive couldn't open a connection for the phone. Close other copies of Hand-Down Drive and try again.")
        self.port = self.server.server_address[1]
        self.url = f"http://{ip}:{self.port}/{self.token}/"

    # -- life
    def start(self) -> "WifiReceiver":
        try:
            os.makedirs(self.staging, exist_ok=True)
        except OSError:
            self.server.server_close()
            raise CantImport(DRIVE_TROUBLE[drive_trouble(self.lib, self.staging) or "locked"]) from None
        self.lib.hold()  # every upload opens and closes its own connection: keep the -wal file in place meanwhile
        jobs.register(self.ctl)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()
        try:
            from .localsend import LocalSend

            self.localsend = LocalSend(self).start()
        except OSError:
            pass  # the phone page still works
        return self

    def use_immich(self) -> None:
        """Receive from the Immich app too, beside LocalSend: the import page asks for it as soon as it opens."""
        from .immich import Immich

        with self.lock:
            if self.immich is None and self.on and not self.closing:
                try:
                    self.immich = Immich(self).start()
                    if self.list_known:
                        self.listing = self.list_known(False)
                except (OSError, sqlite3.Error) as e:
                    diag.record("Import with Immich", e)
                    raise CantImport("Hand-Down Drive couldn't get ready for Immich. Choose Selected photos, or restart the app and try again.") from None

    def hello(self, device: str) -> None:
        """A phone reached this computer (its page, or LocalSend)."""
        self.last_phone = time.time()
        if self.phone_seen is None:
            self.phone_seen = time.time()
        self.devices.add(device)

    def renamed(self, old: str, new: str) -> None:
        """A phone has another name, maybe in the middle of sending (Immich). What came before stays where it is, and is added like the rest."""
        with self.lock:
            for p in [*self.phones.values(), *self.active.values()]:
                if p["device"] == old:
                    p["device"] = new
            if old in self.devices:
                self.devices.discard(old)
                self.devices.add(new)

    @property
    def on(self) -> bool:
        return not self.stop_event.is_set()

    def stop(self, reason: str = "closed", wait: bool = True) -> None:
        """Turn the phone server off. With `wait`, files already on their way are received first (new ones
        are turned away meanwhile), as long as they keep moving."""
        with self.lock:
            if self.stopped_reason or self.closing:
                return
            self.closing = True
        while wait and not self.stop_event.is_set() and self._moving(self.LAST_FILE):
            time.sleep(0.3)
        with self.lock:
            self.stopped_reason, self.stopped_at = reason, time.time()
        self.stop_event.set()
        self.finishing.close()
        self._say_goodbye()
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:  # noqa: BLE001
            pass
        if self.localsend is not None:
            self.localsend.stop()
        if self.immich is not None:
            self.immich.stop()
        self.finishing.wait(5)  # (whatever still waits there gives up at once)
        clean_staging(self.staging)  # half-sent files: the phone still has them
        with self.lock:  # the finished line in Activity: how many came in all together
            self.ctl.unit, self.ctl.note = "files", ""
            self.ctl.total = self.ctl.done = self.added + self.dupes + self.removed
        self.ctl.finish("done" if reason in ("finished", "closed", "idle") else "stopped",
                        tally(self.added, 0, 0, 0))
        self.lib.release()
        if self.on_stop is not None:
            try:
                self.on_stop(self.folders())
            except Exception:  # noqa: BLE001
                pass

    def _moving(self, secs: float) -> bool:
        """Is a file on its way that got bytes in the last `secs` seconds?"""
        with self.lock:
            return any(time.time() - a["at"] < secs for a in self.active.values())

    def _say_goodbye(self) -> None:
        """Files on their way end now (`receive` answers 503), and phones in the middle of something get a moment to
        hear it: otherwise their page only sees a lost connection and waits for the computer to come back."""
        t = time.time()
        with self.lock:
            ears = {k for k, p in self.phones.items() if p["phase"] in self.BUSY + self.STUCK
                    and t - p["at"] < 5}
        while time.time() - t < self.GOODBYE:
            with self.lock:
                if not self.active and not ears - self._told:
                    return
            time.sleep(0.1)

    def _drive_stuck(self) -> dict | None:
        """The photo drive is gone, full or read-only: kept in `trouble` for both screens until it's fine again."""
        why = drive_trouble(self.lib, self.staging)
        with self.lock:
            if why is None:
                self.trouble = None
            elif not self.trouble or self.trouble["code"] != why:
                eid = diag.record("Import over Wi-Fi", message=f"the photo drive can't take files: {why}")
                self.trouble = {"code": why, "error": DRIVE_TROUBLE[why], "error_id": eid}
                self.errors.append({"name": "", "error": DRIVE_TROUBLE[why], "error_id": eid})
            return dict(self.trouble) if self.trouble else None

    def _cant_save(self, e: Exception, name: str, key: str) -> "_Reply":
        """The answer for a file that couldn't be saved: 507 with `all` when no other file can be either."""
        stuck = self._drive_stuck()
        if stuck:
            return _Reply(507, {**stuck, "all": True})
        entry = {"name": name, "error": _save_error(e), "key": key}
        if not isinstance(e, CantImport):
            entry["error_id"] = diag.record("Import over Wi-Fi", e)
        with self.lock:
            self._forget_error(key)
            self.errors.append(entry)
        return _Reply(507 if isinstance(e, OSError) and _is_full(e) else 500,
                      {"error": entry["error"], "error_id": entry.get("error_id")})

    def _forget_error(self, key: str) -> None:
        """This file was sent again: only how that went counts (call with the lock held)."""
        self.errors = [e for e in self.errors if e.get("key") != key]

    def _watch(self) -> None:
        said, awake = "", None  # (`awake` in this thread: Windows remembers it per thread)
        while not self.stop_event.wait(2.0):
            if awake is None and self._sending_lately():
                awake = jobs.awake().__enter__()
            elif awake is not None and not self._sending_lately():
                awake.__exit__()
                awake = None
            try:
                self._look()
            except Exception as e:  # noqa: BLE001 - one bad look must not end them all: photos would still come in and never be added
                if str(e) != said:
                    diag.record("Import over Wi-Fi", e)
                said = str(e)
        if awake is not None:
            awake.__exit__()
        # the family pressed Stop in Activity
        if not self.stopped_reason:
            self.stop("stopped")

    def _sending_lately(self) -> bool:
        """Then the computer has to stay awake. While it only waits for a phone it may sleep."""
        return bool(self.active) or time.time() - self.last_upload < self.AWAKE

    def _look(self) -> None:
        t = time.time()
        if self.trouble:
            self._drive_stuck()  # plugged back in, or room made?
        if self.closing:
            return
        quiet = not self.active and t - self.last_upload > self.QUIET_ADD
        if self.unscanned and (quiet or self.batch_waits) and self.on_quiet is not None:
            if os.path.isdir(self.lib.lib_dir):
                self._add_now()
            else:
                self._drive_stuck()  # pulled out: say so, and add them once it's back
        if self.active:
            self._sync_job()  # a file that stands still: the bottom bar says so, too
            return
        if t - self.last_phone > self.IDLE_STOP:
            self.stop("idle")
        elif t - self.last_pc > self.PAGE_GONE and self._background_over(t):
            self.stop("closed")
        self._sync_job()

    BUSY = ("choosing", "preparing", "checking", "held", "sending")
    GO_ON = "open Immich on your phone to continue"
    WHY = {"away": "seems to be on mobile data, connect it to your Wi-Fi", "icloud": "waiting for photos kept in iCloud",
           "idle": "stopped, go to the phone's home screen and open Immich again"}  # (`Immich.why`)
    STUCK = ("picker_failed", "stopped")  # over for now, but not finished: someone has to do something

    def _background_over(self, t: float) -> bool:
        """The import page isn't open any more: is there nothing left to wait for?"""
        if self.phone_seen is None:
            return True
        if self.scanning_now or (self.unscanned and self.on_quiet is not None):
            return False
        with self.lock:
            phones = [dict(p) for p in self.phones.values() if not self._replaced(p, time.time())]
            busy = self._busy_phones(t)
        if busy or (self.immich is not None and self.immich.live.any()):  # (Immich on its screen, perhaps still getting its photos ready)
            return False  # IDLE_STOP ends it if that phone never comes back
        # LocalSend says "finished" after every batch, and the next one may be being picked: only the phone page's Done is one
        if phones and all(p["phase"] == "finished" and not p["session"].startswith(("localsend-", "immich-")) for p in phones):
            return True
        last = max([self.phone_seen, self.last_upload] + [p["since"] for p in phones])
        return t - last > self.BACKGROUND_IDLE

    def arriving(self) -> bool:
        """Is a file on its way right now, or being checked? The scan of the drive rests meanwhile."""
        return self._moving(10)

    def _stalled(self, t: float) -> bool:
        """Files that arrived wait to be checked, and the drive hasn't given a byte in a long time: a loose cable, or a drive
        that is wearing out (call with the lock held)."""
        waiting = [a for a in self.active.values() if a.get("saving")]
        return bool(waiting) and all(t - a["at"] > self.NO_ANSWER for a in waiting)

    def phone_at_work(self) -> bool:
        """Is a phone in the middle of sending? One that went quiet has gone to sleep. (An update waits for this. What came in
        already is read and sorted the next time the drive opens.)"""
        t = time.time()
        with self.lock:
            return self.on and bool(self.active or any(self._silent(p, t) < self.PHONE_STALE for p in self._busy_phones(t)))

    def receiving(self) -> bool:
        """Is a phone sending, or are photos it sent still waiting to be added?"""
        with self.lock:
            return bool(self.active or self.scanning_now or self._busy_phones(time.time())
                        or (self.unscanned and self.on_quiet is not None and not self.trouble))

    def _busy_phones(self, t: float) -> list[dict]:
        """Phones in the middle of something (call with the lock held)."""
        out = []
        for p in self.phones.values():
            quiet = t - p["at"]
            if p["phase"] not in self.BUSY or (p["phase"] != "sending" and quiet > self.QUIET_PICK):
                continue
            if self._replaced(p, t):
                continue
            out.append(dict(p))
        return out

    def _silent(self, p: dict, t: float) -> float:
        """Seconds since anything was heard from this phone: its page, or a long file still coming in
        (call with the lock held)."""
        busy = any(a["device"] == p["device"] for a in self.active.values())
        return t - (max(p["at"], self.last_upload) if busy else p["at"])

    @staticmethod
    def _batch(p: dict) -> tuple[int, int, int, int]:
        """The pick under way: files, files dealt with, bytes, bytes sent. The phone's other numbers cover
        everything since its page was opened."""
        if p.get("batch_total"):
            return p["batch_total"], p.get("batch_done", 0), p.get("batch_bytes", 0), p.get("batch_bytes_sent", 0)
        files = max(0, p.get("total", 0) - p.get("skipped", 0))
        done = p.get("sent", 0) + p.get("failed", 0)
        if not p.get("bytes_total"):
            return files, done + p.get("have", 0), 0, 0  # nothing to send: all of them are here already
        return max(0, files - p.get("have", 0)), done, p["bytes_total"], p.get("bytes_sent", 0)

    def _measure(self, p: dict, t: float) -> None:
        """How far one phone is and how long it still needs, steady enough to show (call with the lock held)."""
        files, done, size, sent = self._batch(p)
        part = sent / size if size else done / files if files else 0.0
        # a file that starts again sends some of it twice: the bar waits there instead of going back
        p["_part"] = max(p.get("_part", 0.0), min(1.0, part))
        dt = t - p["_t"]
        if dt < 2.0:
            return
        b = p.get("bytes_sent", 0)
        if not p["rate"] or dt <= self.PHONE_STALE:  # the time it was asleep says nothing about its speed
            now = max(0.0, (b - p["_b"]) / dt)
            # smoothed over a dozen seconds or so, whatever the time between two reports
            p["rate"] = p["rate"] + (now - p["rate"]) * (1 - math.exp(-dt / 12)) if p["rate"] else now
            p["_seen"] = p.get("_seen", 0.0) + dt
        p["_b"], p["_t"] = b, t
        if not size or p["rate"] <= 1000 or p.get("_seen", 0.0) < 4:
            p["_left"] = None
            return
        left = max(0, size - sent) / p["rate"]
        if p.get("_left") is not None:  # count down, and lean towards the new estimate rather than jump to it
            down = p["_left"] - min(dt, self.PHONE_STALE)
            left = down + (left - down) * 0.25
        p["_left"] = max(1.0, left)

    def _secs_left(self, p: dict, t: float) -> int | None:
        """Seconds left for one phone; None when it isn't known (call with the lock held)."""
        if p["phase"] != "sending" or p.get("_left") is None or self._silent(p, t) > self.PHONE_STALE:
            return None
        return max(1, round(p["_left"] - min(5.0, t - p["_t"])))

    def _replaced(self, p: dict, t: float) -> bool:
        """A page that was closed halfway and opened again (a new session from the same phone) doesn't count twice
        (call with the lock held)."""
        return t - p["at"] > self.PHONE_STALE and any(
            q["device"] == p["device"] and q["since"] > p["at"] for q in self.phones.values()
            if q["session"] != p["session"])

    def _sync_job(self) -> None:
        """Put what the phones are doing into the job, so the bottom bar shows it on every page."""
        if self.stop_event.is_set():
            return
        t = time.time()
        with self.lock:
            busy = self._busy_phones(t)
            active = len(self.active)
            stalled = self._stalled(t)
            here = {p["session"]: sum(a.get("saving", False) and a["device"] == p["device"] for a in self.active.values()) for p in busy}
            silent = {p["session"]: self._silent(p, t) for p in busy}
            left = [self._secs_left(p, t) for p in busy if p["phase"] == "sending"]
            over = [p for p in self.phones.values() if not self._replaced(p, t)]
            stuck = [p for p in over if p["phase"] in self.STUCK]
            cut = [p for p in over if p["phase"] == "finished" and p.get("cut")]
        names = sorted({p["device"] for p in busy or stuck or cut} or self.devices)
        who = names[0] if len(names) == 1 else f"{len(names)} phones" if names else "the phone"
        sending = [p for p in busy if p["phase"] == "sending"]
        done = total = 0
        unit = "files"
        if sending:
            batches = [self._batch(p) for p in sending]
            files, sent = sum(b[0] for b in batches), sum(b[1] for b in batches)
            k = 2 if all(b[2] for b in batches) else 0  # no sizes known: count files
            unit = "bytes" if k else "files"
            total = sum(b[k] for b in batches)
            open_end = any(p.get("open") for p in sending)
            done = sum(max(b[k + 1], round(b[k] * p.get("_part", 0.0))) for b, p in zip(batches, sending))
            quiet = all(silent[p["session"]] > self.PHONE_STALE for p in sending)
            note = f"{who} went quiet, unlock it to carry on" if quiet else f"{min(files, sent + sum(here[p['session']] for p in sending) + 1):,} of {files:,}"
            if open_end:
                unit, done, total = "files", 0, 0
                still = quiet or all(p.get("cut") for p in sending)
                note = (self._why(sending) or self.GO_ON) if still else f"{sent:,} so far"
        elif busy:
            phases = {p["phase"] for p in busy}
            note = ("waiting for an answer on the phone (originals or copies)" if "held" in phases else
                    "checking which are new" if "checking" in phases else
                    "the phone is getting the photos ready" if "preparing" in phases else "choosing photos on the phone")
        elif active:
            note = "receiving"
        elif self.scanning_now or (self.unscanned and self.on_quiet is not None):
            note = Settling.NOTES[""]
        elif stuck:
            note = ("the phone couldn't hand over the photos" if all(p["phase"] == "picker_failed" for p in stuck) else
                    "stopped before the end")
        else:
            note = (self._why(cut) or self.GO_ON) if cut else ""
        ask = self.localsend.status()["ask"] if self.localsend else None
        if note == Settling.NOTES[""]:
            st = self.settling.status()
            note, done, total = st["note"], st["done"], st["total"]
            why = self.waits_for() if not st["step"] else ""
            if why:
                note = f"saved on the drive, waiting for: {why}"
        if stalled:
            note = NOT_ANSWERING
        if ask and not sending:
            who, note = ask["device"], "wants to send photos, open the import to let it in"
        if self.trouble and not sending:
            note = {"gone": "the photo drive isn't connected", "full": "the photo drive is full"}.get(
                self.trouble["code"], "the photo drive can't be written to")
        with self.lock:
            if self.stop_event.is_set():
                return
            if self.ctl.unit != unit:
                self.ctl.unit = unit
                self.ctl._samples.clear()  # bytes and files don't make one speed
            self.ctl.label = f"Importing from {who}"
            self.ctl.note = note
            if not active:
                self.ctl.detail = ""  # the last file's name looked like one it was stuck on
            self._left = max(left) if left and None not in left else None
            self.ctl.progress(min(done, total), total)

    def _why(self, phones: list[dict]) -> str:
        """In the bottom bar: why these phones went quiet, when it is the same for all of them and can be told."""
        why = {self.immich.why(p["device"]) for p in phones} if self.immich else set()
        return self.WHY.get(why.pop(), "") if len(why) == 1 else ""

    def _add_now(self) -> None:
        """The phone paused: add what came in to the library now, so it shows up without pressing Finish."""
        with self.lock:
            n, self.unscanned = self.unscanned, 0
            waited, self.batch_waits = self.batch_waits, False
        try:
            started = self.on_quiet(self.folders(), n)
        except Exception:  # noqa: BLE001 - Finish adds them anyway
            started = False
        if not started:
            with self.lock:
                self.unscanned += n  # another scan is running (or the batch before): try again in a moment
                self.batch_waits = self.batch_waits or waited

    def library_done(self, n: int, moved: dict[str, str] | None = None) -> None:
        """Called by the app when an add to the library (started by `on_quiet`) is finished. `moved`: where sorting
        put the photos, so their previews are still found."""
        with self.lock:
            self.in_library += n
            for r in self.received if moved else ():
                r["path"] = moved.get(r["path"], r["path"])
        self._sync_job()

    def pc_poll(self) -> None:
        t = time.time()
        if t - self.last_pc > self.PAGE_GONE:
            self.pc_since = t
        self.last_pc = t

    # -- what the phone says it is doing
    PHASES = ("choosing", "preparing", "checking", "held", "sending", "done", "picker_failed", "cancelled", "stopped",
              "finished")
    # "have" are the ones not to send; "removed" says how many of those were deleted here, so aren't on the drive
    NUMS = ("total", "bytes_total", "sent", "bytes_sent", "have", "removed", "failed", "skipped",
            "batch_total", "batch_done", "batch_bytes", "batch_bytes_sent", "unsent")

    def phone_state(self, data: dict, device: str, again: dict[str, int] | None = None) -> dict:
        """The phone page reports where it is (`state`); the answer is the computer's side of it. `again`: how many of the
        ones that are here already were saved by which earlier batch of this import (LocalSend, `_relisted`)."""
        sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session") or ""))[:40] or "phone"
        t = time.time()
        with self.lock:
            cur = self.phones.get(sid)
            if cur is None:
                if len(self.phones) >= self.MANY:  # forget the oldest
                    self.phones.pop(min(self.phones, key=lambda k: self.phones[k]["at"]), None)
                # (a page that is only open says no phase: nothing was picked on it)
                cur = self.phones[sid] = {"session": sid, "device": device, "phase": "cancelled", "since": t,
                                          "rate": 0.0, "_b": 0, "_t": t}
            phase = str(data.get("phase") or cur["phase"])
            if phase in self.PHASES and phase != cur["phase"]:
                cur["phase"], cur["since"] = phase, t
                cur["_part"], cur["_left"], cur["_seen"], cur["_b"] = 0.0, None, 0.0, None  # a new batch, its own bar
                self.batch_waits = self.batch_waits or (phase in ("done", "finished", "stopped") and self.unscanned > 0)
            for k in self.NUMS:
                if k in data:
                    try:
                        cur[k] = max(0, min(int(data[k]), 10 ** 15))
                    except (TypeError, ValueError):
                        pass
            if again is not None:
                cur["again"] = dict(again)
            if "label" in data:
                cur["label"] = str(data.get("label") or "")[:80]
            cur["open"] = bool(data.get("open"))  # nobody knows how many are coming (Immich)
            cur["cut"] = bool(data.get("cut"))    # it broke off in the middle of a file, and nothing came since
            cur["at"] = t
            if cur["_b"] is None:  # what it starts with (half-sent files carry on) wasn't sent just now
                cur["_b"], cur["_t"] = cur.get("bytes_sent", 0), t
            if cur["phase"] == "sending":
                self._measure(cur, t)  # from the phone's own count: it knows what it has sent
            left = self._secs_left(cur, t)
            if cur["phase"] not in self.STUCK or cur["since"] == t:  # a page left open like that isn't a reason to stay on
                self.last_phone = t
            if self.stop_event.is_set():
                self._told.add(sid)
        self._sync_job()
        return {**self.phone_side(), "secs_left": left}  # the phone shows the same time left as the computer

    def phone_side(self) -> dict:
        """What the phone page shows about the computer."""
        with self.lock:
            return {"on": self.on, "closing": self.closing and self.on, "added": self.added, "dupes": self.dupes,
                    "errors": len(self.errors), "active": len(self.active),
                    "adding": self.adding or self.scanning_now, "library_added": self.in_library,
                    "stopped_reason": self.stopped_reason, "trouble": self.trouble}

    scanning_now = False  # set by the app while an add to the library (from `on_quiet`) runs

    def _phones_public(self) -> list[dict]:
        t = time.time()
        out = []
        with self.lock:
            items = [{**v, "_quiet": self._silent(v, t), "_secs": self._secs_left(v, t)} for v in self.phones.values()]
        # newest first, by when each began its step: by last report, two phones would keep swapping places
        for p in sorted(items, key=lambda v: v["since"], reverse=True):
            if p["phase"] == "cancelled" and t - p["at"] > 120:
                continue  # finished picks stay: the finish screen counts them, however late the family looks
            files, done, size, sent = self._batch(p)
            out.append({k: p.get(k, 0) for k in self.NUMS} | {
                "session": p["session"], "device": p["device"], "phase": p["phase"], "label": p.get("label", ""), "again": p.get("again", {}),
                "open": p.get("open", False), "cut": p.get("cut", False), "for_s": round(t - p["since"]), "quiet_s": round(p["_quiet"]), "secs_left": p["_secs"],
                "rate": round(p.get("rate", 0)), "pct": round(p.get("_part", 0.0) * 100, 1),
                "batch_total": files, "batch_done": done, "batch_bytes": size, "batch_bytes_sent": sent,
                "stale": p["phase"] in ("sending", "checking") and p["_quiet"] > self.PHONE_STALE})
        return out

    def placer_for(self, device: str) -> Placer:
        p = self.placers.get(device)
        if p is None:
            p = Placer(self.lib, self.dest_rel, device)
            p.lock, p.hashes = self._place_lock, self._hashes  # the same photo from two phones is added once
            p = self.placers.setdefault(device, p)  # (two files of one phone may get here together)
        return p

    def folders(self) -> list[str]:
        out: set[str] = set()
        for p in self.placers.values():
            out |= p.folders
        return sorted(out)

    def net_state(self, ips: list[str] | None = None) -> str:
        """`ok`, `none` (this computer has no network now) or `changed` (it moved to another one: the code is dead)."""
        ips = lan_ips() if ips is None else ips
        return "ok" if self.ip in ips else "changed" if ips else "none"

    def arrived(self, i: int) -> bytes | None:
        """A small preview of the i-th file of this import, for the prints on the "Sending" step. Only a photo this
        import added, read where it was placed; one at a time, so receiving always has the drive and processor first."""
        with self.lock:
            r = self.received[i] if 0 <= i < len(self.received) else None
        if not r or r["outcome"] != "added" or r["kind"] != "photo" or not r["path"]:
            return None
        with self._look_lock:
            return small_picture(self.lib.abs_path(r["path"]), 520)  # they're shown big

    def status(self) -> dict:
        t = time.time()
        ips = lan_ips()
        with self.lock:
            active = sorted((dict(v) for v in self.active.values()), key=lambda a: a.get("saving", False))  # arriving ones first
        folder = next(iter(self.placers.values())).base_rel if len(self.placers) == 1 else self.dest_rel
        return {"on": self.on, "url": self.url, "ip": self.ip, "port": self.port, "added": self.added,
                "dupes": self.dupes, "removed": self.removed, "errors": self.errors[-20:], "received": self.received[-40:][::-1], "prints": list(self.prints)[::-1],
                "active": active, "phone_seen": self.phone_seen is not None,
                "devices": sorted(self.devices),
                "firewall_hint": self.phone_seen is None and t - self.pc_since > self.FIREWALL_HINT_AFTER,
                "private": _private(self.ip), "stopped_reason": self.stopped_reason, "closing": self.closing and self.on,
                "adding": self.adding, "ips": ips, "net": self.net_state(ips), "network": NET.get(self.ip),
                "folders": self.folders(), "folder": folder, "phones": self._phones_public(),
                "in_library": self.in_library, "scanning": self.scanning_now, "batch_waits": self.batch_waits, "settling": self.settling.status(), "trouble": self.trouble,
                "localsend": self.localsend.status() if self.localsend else None,
                "immich": self.immich.status() if self.immich and self.on else None,
                "timing": importclock.words(importclock.find(self.timed)),
                "idle_minutes_left": max(0, round((self.IDLE_STOP - (t - self.last_phone)) / 60))}

    # -- uploads
    def check(self, files: list, device: str) -> list[dict]:
        key_dev = f"wifi:{device}"
        items = []
        for n, f in enumerate(files[:20000]):
            if not isinstance(f, dict):
                continue
            name = clean_name(str(f.get("name") or ""))
            try:
                size = int(f.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            it = Item(self._key(name, size, f.get("modified")), name, size, _iso(f.get("modified")))
            it.ref = n
            items.append(it)
        classify(self.lib, key_dev, items)
        out = []
        for it in items:
            part = self._part(it.key, it.name)
            offset = os.path.getsize(part) if os.path.isfile(part) else 0
            out.append({"i": it.ref, "have": it.status != "new" and it.kind in ("photo", "video"),
                        "removed": it.status == "removed", "offset": offset, "ok": wanted(it.name)})
        self.lib.close()
        return out

    def room(self) -> int | None:
        """Bytes the drive still takes (the phone asks when a file broke off, `check`)."""
        try:
            return max(0, shutil.disk_usage(self.lib.drive_root).free - SPARE_BYTES)
        except OSError:
            return None

    @staticmethod
    def _key(name: str, size: int, modified) -> str:
        return f"{name}|{size}|{_iso(modified) or ''}"

    def _part(self, key: str, name: str) -> str:
        h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        return os.path.join(self.staging, f"{h}-{name}.part")

    def receive(self, rfile, length: int, name: str, size: int, offset: int, modified, device: str, later=None, arrived=None) -> dict | None:
        """One file: saved, read back and put in its folder. With `later` that last part is done beside the receiving:
        `arrived()` is called and this returns None once the whole file is here, and `later(None)` or `later(the _Reply)` is called when it is
        really saved (or isn't)."""
        name = clean_name(name)
        if not wanted(name):
            raise _Reply(415, {"error": "Only photos and videos can be sent."})
        if self.closing or self.stop_event.is_set():
            raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
        if size > MAX_UPLOAD:
            raise _Reply(413, {"error": f"This file is bigger than {_gb(MAX_UPLOAD)}, which is too big to send."})
        if size == 0:
            raise _Reply(400, {"error": "The phone sent an empty file."})
        if size < 0 or offset < 0 or offset > size or length != size - offset:
            raise _Reply(400, {"error": "That file didn't arrive whole. Send it again."})
        key = self._key(name, size, modified)
        part = self._part(key, name)
        self._take_over(key)
        self._wait_saved(key)
        busy = {"error": "This file is already being sent.", "busy": True}
        with self.lock:
            if any(a["key"] == key for a in self.active.values()):
                raise _Reply(409, busy)
        have = os.path.getsize(part) if later is None and os.path.isfile(part) else 0  # (LocalSend starts at the beginning)
        if have != offset:
            raise _Reply(409, {"error": "Start again from here.", "offset": have})
        try:
            free = shutil.disk_usage(self.lib.drive_root).free
        except OSError:
            free = None
        if free is None or not os.path.isdir(self.lib.lib_dir):
            raise self._cant_save(OSError("the photo drive is gone"), name, key)
        if free < length + SPARE_BYTES:
            raise self._cant_save(OSError(errno.ENOSPC, "no room"), name, key)
        token = uuid.uuid4().hex
        with self.lock:
            if self.closing or self.stop_event.is_set():
                raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
            if any(a["key"] == key for a in self.active.values()):
                raise _Reply(409, busy)
            entry = self.active[token] = {"key": key, "name": name, "size": size, "done": offset, "device": device,
                                          "at": time.time(), "over": False, "saving": False}
            if later is not None:
                _rm(part)  # half of it from a try before; under the lock, so it's never one that somebody else is writing
        handed = False
        try:
            left = length
            try:
                os.makedirs(self.staging, exist_ok=True)
                n, h = self._sums.pop(key, (0, None))
                if h is None or n != offset:
                    h = new_digest()
                    if offset:  # the first half came before this computer kept count of it
                        with open(part, "rb") as first:
                            while buf := first.read(CHUNK):
                                h.update(buf)
                with open(part, "ab") as out:
                    while left > 0 and not self.stop_event.is_set() and not entry["over"]:
                        try:
                            importclock.step("wait" if left < length else "first")
                            if not rfile.wait(0.2):  # look up now and then: Stop, or the phone sending it again
                                if time.time() - entry["at"] > self.SILENT:
                                    break
                                continue
                            buf = rfile.read1(min(CHUNK, left))  # what's there: a cut keeps all that arrived
                        except OSError:  # the phone went away (not the drive)
                            break
                        if not buf:
                            break
                        importclock.step("write")
                        out.write(buf)
                        importclock.step("take")
                        importclock.got(len(buf))
                        h.update(buf)
                        left -= len(buf)
                        self.last_phone = self.last_upload = time.time()
                        entry.update(done=size - left, at=self.last_upload)
                    out.flush()
                    if left:
                        self._sums[key] = (size - left, h)
                    elif later is None:
                        platforms.to_drive(out.fileno())
                    else:
                        fd = os.dup(out.fileno())  # written out later. Not opened again: a virus scanner may hold a new file
            except OSError as e:  # the drive
                if _is_full(e):
                    _rm(part)  # half a file helps nobody on a full drive; the phone still has it
                raise self._cant_save(e, name, key) from None
            if left > 0 and self.stop_event.is_set():
                raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
            if left > 0:
                raise _Reply(400, {"error": "The connection dropped.", "offset": size - left})
            if later is None:
                return self._save(token, entry, part, h.digest(), modified)

            clock = importclock.current()

            def work():
                failed = None
                importclock.begin(clock, "writeout")
                try:
                    try:
                        platforms.to_drive(fd)
                    finally:
                        os.close(fd)
                    self._save(token, entry, part, h.digest(), modified)
                except _Reply as e:
                    failed = e
                except Exception as e:  # noqa: BLE001
                    _rm(part)
                    failed = self._cant_save(e, name, key)
                finally:
                    self._let_go(token)
                    importclock.end()
                    later(failed)

            entry["saving"] = handed = True
            if arrived:
                arrived()
            importclock.step("held")
            if not self.finishing.put(size, work):
                handed = False
                os.close(fd)
                raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
            return None
        finally:
            if not handed:
                self._let_go(token)

    def _let_go(self, token: str) -> None:
        with self.lock:
            self.active.pop(token, None)
        self.lib.close()
        self._sync_job()

    def _save(self, token: str, entry: dict, part: str, digest: bytes, modified) -> dict:
        """All of it arrived and was written out: read it back, then put it in its folder."""
        key, name, size, device = entry["key"], entry["name"], entry["size"], entry["device"]
        staged = part[:-5]
        # each file on its own: a phone's browser may call every photo "image.jpg", so a shared name
        # says nothing about Live Photo pairs here
        it = Item(key, name, size, _iso(modified), folder=f"wifi-{token}")

        def alive():  # reading a long video back takes a while: the phone isn't quiet meanwhile
            t = self.last_phone = self.last_upload = entry["at"] = time.time()
            with self.lock:
                for a in self.active.values():  # the ones waiting their turn aren't stuck either
                    if a.get("saving"):
                        a["at"] = t
            return not self.stop_event.is_set()

        try:
            if time.time() - self.saved_at > 60:
                for p in list(self.placers.values()):
                    p.look_again()
            placer = self.placer_for(device)
            os.replace(part, staged)
            importclock.step("readback")
            check_saved(staged, name, size, digest, alive)
            importclock.step("place")
            r = placer.place(staged, it, expect_size=size)
        except Exception as e:  # noqa: BLE001 - said in plain words, details kept (`_cant_save`)
            _rm(staged)
            raise self._cant_save(e, name, key) from None
        self.trouble = None
        media = it.kind in ("photo", "video")
        importclock.step("catalog")
        _remember(self.lib, f"wifi:{device}", it, r.get("path"), r["outcome"])
        with self.lock:
            self._forget_error(key)
            if r.get("removed"):
                self.removed += media
            elif r["outcome"] == "dupe":
                self.dupes += media
            else:
                self.added += media
                self.unscanned += 1
            self.received.append({"name": name, "outcome": r["outcome"], "path": r.get("path"), "size": size,
                                  "i": len(self.received), "kind": it.kind})
            if r["outcome"] == "added" and media:
                self.prints.append(self.received[-1])
            self.ctl.detail = name
        self.last_upload = self.saved_at = time.time()
        if r["outcome"] == "added" and self.on_stop is not None:  # (the app adds them to the library)
            ahead.add(self.lib, r["path"])
        return r

    def _wait_saved(self, key: str) -> None:
        """The very same file arrived a moment ago and is being checked: this one waits for it (then it's a copy)."""
        end = time.time() + 60
        while time.time() < end and not self.stop_event.is_set():
            with self.lock:
                if not any(a["key"] == key and a.get("saving") for a in self.active.values()):
                    return
            time.sleep(0.05)

    def _take_over(self, key: str) -> None:
        """The phone sends a file again after losing the connection, while this side still waits on the old one
        (Wi-Fi gone without a goodbye): let go of the old one if it has been silent, so the new one carries on."""
        end = time.time() + 3
        while time.time() < end:
            with self.lock:
                old = [a for a in self.active.values() if a["key"] == key and time.time() - a["at"] > self.STALLED]
                for a in old:
                    a["over"] = True
            if not old:
                return
            time.sleep(0.05)


# plain select can't take a socket numbered over 1023 where poll exists; Windows has only select, without that limit
_Selector = getattr(selectors, "PollSelector", selectors.SelectSelector)


class _Body:
    """An upload's body: never reads past its end, and knows what is still unread."""

    def __init__(self, rfile, length: int, sock: socket.socket):
        self.rfile, self.left, self.sock = rfile, length, sock
        self.drained = False  # nothing left in rfile's own buffer, where `select` can't see it

    def wait(self, secs: float) -> bool:
        """Is there something to read (or has the phone hung up) within `secs`? Closing a socket from another thread
        doesn't wake a read on Windows, so uploads never sit in one: they wait here and look up in between."""
        if not self.drained:
            before = self.sock.gettimeout()
            self.sock.settimeout(0)
            try:
                if self.rfile.peek(1):
                    return True
            finally:
                self.sock.settimeout(before)
            self.drained = True
        with _Selector() as sel:
            sel.register(self.sock, selectors.EVENT_READ)
            return bool(sel.select(secs))

    def read(self, n: int) -> bytes:
        self.drained = False
        buf = self.rfile.read(min(n, self.left))
        self.left -= len(buf)
        return buf

    def read1(self, n: int) -> bytes:
        n = min(n, self.left)
        buf = self.rfile.read1(n)
        self.drained = getattr(self.rfile, "dry", len(buf) < n)
        self.left -= len(buf)
        return buf


class _Reply(Exception):
    def __init__(self, status: int, body: dict):
        super().__init__(body.get("error", ""))
        self.status, self.body = status, body


class _PhoneHandler(BaseHTTPRequestHandler):
    rx: WifiReceiver
    protocol_version = "HTTP/1.1"
    server_version = "Hand-Down Drive"
    sys_version = ""
    timeout = 120  # a stalled upload lets go of its thread
    disable_nagle_algorithm = True  # see `immich._Handler`

    def log_message(self, fmt, *args):
        if os.environ.get("FAMILYPHOTOS_DEBUG"):
            super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; img-src data:; connect-src 'self'; form-action 'none'; "
                             "base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

    def _nope(self) -> None:
        self.rx.bad_requests += 1
        self.close_connection = True
        self._send(404, b"Not found", "text/plain; charset=utf-8")

    def _route(self) -> str | None:
        """The part after /<token>/, or None (after answering 404) if this request isn't for us."""
        rx = self.rx
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in (f"{rx.ip}:{rx.port}", rx.ip if rx.port == 80 else "\x00"):
            self._nope()
            return None
        raw = urlparse(self.path).path
        if "\\" in raw or "%2f" in raw.lower() or "%5c" in raw.lower() or ".." in raw:
            self._nope()
            return None
        parts = raw.split("/")
        if len(parts) < 2 or not hmac.compare_digest(parts[1].encode(), rx.token.encode()):
            self._nope()
            return None
        rest = "/".join(parts[2:]) if len(parts) > 2 else None
        if rest is None:  # /<token> without the slash
            self.send_response(301)
            self.send_header("Location", f"/{rx.token}/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if rest.startswith("in/"):  # one phone's sign-in for Immich (`login_page`)
            rx.last_phone = time.time()
            if rx.immich is not None:
                rx.immich.reached = rx.last_phone
            return rest
        if rest not in ("", "app", "check", "upload", "state", "looks"):
            self._nope()
            return None
        rx.hello(device_from_agent(self.headers.get("User-Agent", "")))
        if rx.localsend is not None:
            rx.localsend.let_in(self.client_address[0])  # it scanned the code: no need to ask again at the computer
        return rest

    def do_GET(self):
        r = self._route()
        if r == "":
            self._send(200, phone_page(*([self.rx.localsend.name] if self.rx.localsend else [])).encode("utf-8"), "text/html; charset=utf-8")
        elif r and r.startswith("in/"):
            self._send(200, login_page(self.rx, r[3:]).encode("utf-8"), "text/html; charset=utf-8")
        elif r == "app":  # is LocalSend on this phone? (it answered the computer's announcement)
            ls = self.rx.localsend
            self._json(200, {"app": bool(ls and ls.has_app(self.client_address[0]))})
        elif r is not None:
            self._nope()

    def do_HEAD(self):
        self._nope()

    def do_PUT(self):
        self._nope()

    def do_DELETE(self):
        self._nope()

    def do_POST(self):
        r = self._route()
        if r is None:
            return
        device = device_from_agent(self.headers.get("User-Agent", ""))
        try:
            n = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            n = -1
        upload = None
        if n < 0 or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return self._json(411, {"error": "Send the file size."})
        try:
            if r == "state":
                if n > 20_000:
                    raise _Reply(413, {"error": "Too big."})
                try:
                    data = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    raise _Reply(400, {"error": "Bad request."}) from None
                if not isinstance(data, dict):
                    raise _Reply(400, {"error": "Bad request."})
                return self._json(200, self.rx.phone_state(data, device))
            if r == "looks":  # the start of a picked photo (or a video's description): original or smaller copy?
                if n > originals.MOOV_MAX:
                    raise _Reply(413, {"error": "Too big."})
                return self._json(200, {"looks": originals.looks(self.rfile.read(n))})
            if r == "check":
                if self.rx.closing or self.rx.stop_event.is_set():
                    raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
                if n > 4_000_000:
                    raise _Reply(413, {"error": "Too many files at once."})
                try:
                    files = json.loads(self.rfile.read(n) or b"[]")
                except ValueError:
                    raise _Reply(400, {"error": "Bad request."}) from None
                if not isinstance(files, list):
                    raise _Reply(400, {"error": "Bad request."})
                return self._json(200, {"files": self.rx.check(files, device), "device": device,
                                        "room": self.rx.room()})
            if r == "upload":
                q = parse_qs(urlparse(self.path).query)
                g = lambda k, d="": (q.get(k) or [d])[0]  # noqa: E731
                try:
                    size, offset = int(g("size", "0")), int(g("offset", "0"))
                except ValueError:
                    raise _Reply(400, {"error": "Bad request."}) from None
                upload = _Body(self.rfile, n, self.connection)
                res = self.rx.receive(upload, n, unquote(g("name")), size, offset, g("modified") or None, device)
                return self._json(200, res)
            self._nope()
        except _Reply as e:
            self.close_connection = True  # the rest of the body may not have been read
            try:
                self._json(e.status, e.body)
                self._drain(upload)
            except OSError:
                pass  # the phone is gone
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except Exception as e:  # noqa: BLE001
            self.close_connection = True
            stuck = self.rx._drive_stuck()  # a catalog on a drive that was pulled out fails in many ways
            if not stuck:
                eid = diag.record("Import over Wi-Fi", e)
                self.rx.errors.append({"name": "", "error": "Something went wrong on the computer while the phone was "
                                                            "sending. Try again.", "error_id": eid})
            try:
                self._json(507, {**stuck, "all": True}) if stuck else \
                    self._json(500, {"error": "Something went wrong on the computer.", "error_id": eid})
                self._drain(upload)
            except OSError:
                pass

    def _drain(self, body: _Body | None) -> None:
        """Answered before the whole file came: read on for a moment, or closing the connection would throw the
        answer away before the phone has read it."""
        if body is None or body.left <= 0:
            return
        end = time.time() + 2
        self.wfile.flush()
        self.connection.settimeout(0.5)
        while body.left > 0 and time.time() < end:
            if not body.read1(CHUNK):
                return


def phone_page(name: str = "Hand-Down Drive") -> str:
    """`name`: what LocalSend calls this computer (localsend.name_for)."""
    return PHONE_PAGE.replace("__NAME__", html.escape(name))


def login_page(rx: WifiReceiver, password: str) -> str:
    """What the code beside Immich's sign-in opens: the same three things with a button to copy each, because Immich can't read a code itself."""
    st = rx.immich.status() if rx.immich and rx.on else {}
    one = {**st, "who": st.get("name") or "this phone"} if st and hmac.compare_digest(st["password"].encode(), password.encode()) else None
    for p in st.get("phones", []):
        if one is None and p.get("password") and hmac.compare_digest(p["password"].encode(), password.encode()):
            one = {**p, "url": st["url"], "who": p["name"]}
    style = PHONE_PAGE[PHONE_PAGE.index("<style>"):PHONE_PAGE.index("/* the way in")] + "</style>"
    if one is None:
        body = ("<h1>This sign-in was used</h1><p>If this phone is signed in to Immich, you're done here. If not, look at the computer: "
                "it shows a new code.</p>")
    else:
        by_name = st.get("home_url") or ""
        rows = "".join(f'<div class="card row"><div><span class="small muted">{k}</span><code id="v{i}">{html.escape(v)}</code></div>'
                       f'<button class="copy" data-for="v{i}">Copy</button></div>'
                       for i, (k, v) in enumerate((("Server Endpoint URL", one["url"]), ("Email", one["email"]), ("Password", one["password"]))))
        body = (f"<h1>Sign in {html.escape(one['who'])}</h1><p>Open <b>Immich</b> on this phone. Copy each line and paste it there.</p>{rows}"
                "<p>Then tap the cloud at the top of Immich, choose your albums and turn on <b>Enable Backup</b>. After that, go to your home screen and open Immich again.</p>"
                '<p class="muted">Not on the phone yet? It\'s free:</p>'
                '<a class="second" href="https://apps.apple.com/app/id1613945652" target="_blank" rel="noopener">Get Immich for iPhone or iPad</a>'
                '<a class="second" href="https://play.google.com/store/apps/details?id=app.alextran.immich" target="_blank" rel="noopener">Get Immich for Android</a>'
                '<p class="small muted">This sign-in is for one phone. Every phone gets its own on the computer.</p>'
                + (HOME_NAME_SCRIPT.replace("__URL__", json.dumps(by_name)) if by_name else ""))
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
            f'<meta name="robots" content="noindex"><title>Sign in to Immich</title>{style}{LOGIN_STYLE}</head><body>'
            f'<div class="brand">Hand-Down Drive</div>{body}{LOGIN_SCRIPT}</body></html>')


LOGIN_STYLE = """<style>
.row { display:flex; align-items:center; gap:12px; margin:10px 0; } .row > div { flex:1; min-width:0; }
.row code { display:block; font-size:18px; overflow-wrap:anywhere; -webkit-user-select:all; user-select:all; }
.copy { min-width:92px; min-height:48px; border:0; border-radius:12px; background:var(--accent); color:var(--accent-ink); font-weight:600; }
.copy.did { background:var(--ok); } .second { box-sizing:border-box; text-align:center; text-decoration:none; font-weight:600; }
</style>"""
# Can this phone find the computer by its name? Then it gets that address, which stays the same on every computer with this drive.
HOME_NAME_SCRIPT = """<script>
fetch(__URL__ + '/api/server/ping', { mode: 'no-cors', cache: 'no-store' }).then(function () { document.getElementById('v0').textContent = __URL__; }, function () {});
</script>"""
# (a page without https can't use the clipboard any other way)
LOGIN_SCRIPT = """<script>
document.querySelectorAll('.copy').forEach(function (b) { b.onclick = function () {
  var t = document.createElement('textarea'); t.value = document.getElementById(b.dataset.for).textContent;
  t.readOnly = true; t.style.cssText = 'position:fixed;top:0;opacity:0;font-size:16px'; document.body.appendChild(t);
  t.select(); t.setSelectionRange(0, 999); var ok = false; try { ok = document.execCommand('copy'); } catch (e) {} t.remove();
  b.textContent = ok ? 'Copied' : 'Hold to copy'; b.classList.toggle('did', ok);
}; });
</script>"""


# What a phone gets when it scans the code: the way to the LocalSend app, and folded below it, sending from the browser.
PHONE_PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex">
<title>Send photos to Hand-Down Drive</title>
<style>
:root { color-scheme: light dark; --bg:#ece2cd; --card:#fbf5e8; --ink:#2a1c12; --muted:#6f5a46; --accent:#a8431f; --accent-ink:#fff7ea; --line:#d8c6a4; --bad:#8f2a1d; --ok:#3f6b2a; }
@media (prefers-color-scheme: dark) { :root { --bg:#17110c; --card:#231a13; --ink:#f2e5cd; --muted:#b39c80; --accent:#e47b44; --accent-ink:#1d0f06; --line:#3e3024; --bad:#ec7a68; --ok:#9cc27e; } }
* { box-sizing: border-box; }
body { max-width:600px; margin:0 auto; font: 17px/1.45 -apple-system, system-ui, "Segoe UI", Roboto, sans-serif; background:var(--bg); color:var(--ink); padding: 18px 16px calc(28px + env(safe-area-inset-bottom)); }
button { font: inherit; }
h1 { font-size: clamp(21px, 7vw, 28px); line-height:1.2; margin: 2px 0 4px; text-wrap:balance; font-family: Rockwell, "Roboto Slab", Georgia, serif; }
p { margin: 8px 0; }
.muted { color: var(--muted); }
.card { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:14px 16px; margin:14px 0; }
.big { display:block; width:100%; font-size:20px; font-weight:600; padding:18px; border-radius:14px; border:0; background:var(--accent); color:var(--accent-ink); text-align:center; text-decoration:none; -webkit-tap-highlight-color: transparent; }
.big:active { opacity:.85; }
.big[disabled] { opacity:.5; }
.second { display:block; width:100%; font-size:17px; padding:14px; border-radius:12px; border:1px solid var(--line); background:var(--card); color:var(--ink); margin-top:10px; }
input[type=file] { position:absolute; left:-9999px; width:1px; height:1px; opacity:0; }
ol { padding-left: 22px; margin: 6px 0; }
li { margin: 4px 0; }
.bar { height: 10px; background: var(--line); border-radius: 6px; overflow: hidden; }
.bar i { display:block; height:100%; width:0; background: var(--accent); transition: width .2s; }
.files { list-style:none; padding:0; margin:8px 0 0; }
.files li { display:flex; gap:10px; align-items:center; padding:8px 0; border-top:1px solid var(--line); font-size:15px; }
.files .n { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.files .s { color: var(--muted); white-space:nowrap; }
.files .ok { color: var(--ok); }
.brand { display:flex; align-items:center; gap:8px; color:var(--accent); font-weight:700; letter-spacing:.02em; font-size:14px; text-transform:uppercase; }
.files .bad { color: var(--bad); }
.files button { font-size:15px; min-height:44px; padding:6px 14px; border-radius:8px; border:1px solid var(--line); background:var(--card); color:var(--ink); }
[hidden] { display:none !important; }
.hide { display:none; }
.small { font-size: 14px; }
.warn { border-color: var(--bad); }
.warn ul { padding-left: 20px; margin: 6px 0 0; }
.pc { margin: 6px 0 0; font-size: 15px; color: var(--ok); }
.pc:empty { display:none; }
/* the way in: the LocalSend app */
#ls-card { padding:18px 16px; }
#ls-title:focus { outline:none; }
#ls-ask { margin:14px 0 10px; font-size:18px; font-weight:600; }
#ls-stores .second { box-sizing:border-box; text-align:center; text-decoration:none; font-weight:600; }
.how { list-style:none; counter-reset:how; margin:16px 0 0; padding:0; }
.how li { counter-increment:how; position:relative; min-height:32px; margin:0; padding:12px 0 12px 44px; border-top:1px solid var(--line); }
.how li::before { content:counter(how); position:absolute; left:0; top:9px; width:32px; height:32px; border-radius:50%; background:var(--accent); color:var(--accent-ink); font-weight:700; line-height:32px; text-align:center; }
.how .muted { display:block; font-size:15px; }
.checks { list-style:none; margin:12px 0 0; padding:0; }
.checks li { position:relative; margin:0; padding:7px 0 7px 36px; font-weight:600; }
.checks li::before { content:""; position:absolute; left:2px; top:8px; box-sizing:border-box; width:23px; height:23px; border:2px dashed var(--muted); border-radius:50%; }
.checks li.ok::before { content:"\2713" / "Done:"; border:0; background:var(--ok); color:var(--card); font-size:14px; line-height:23px; text-align:center; }
.checks li.new::before { animation: fin-pop .35s ease-out; }
.checks .muted { display:block; font-weight:400; font-size:15px; }
.how li.did { color:var(--muted); }
.how li.did::before { content:"\2713" / "Done:"; background:var(--ok); color:var(--card); }
.how li.did .muted { display:none; }
#ls-side { margin:6px 0 0; font-size:15px; }
#ls-side:empty { display:none; }
#fallback summary { display:flex; align-items:center; gap:10px; min-height:48px; padding:8px 4px; color:var(--muted); font-size:16px; cursor:pointer; list-style:none; -webkit-tap-highlight-color:transparent; }
#fallback summary::-webkit-details-marker { display:none; }
#fallback summary::before { content:""; flex:none; width:8px; height:8px; margin:0 4px; border:solid currentColor; border-width:0 2px 2px 0; transform:rotate(-45deg); }
#fallback[open] summary::before { transform:rotate(45deg); }
#fallback .card { margin-top:4px; }
#pick { margin:14px 0; }
#opt-tip.hide + #pick { margin-top:4px; }
a:focus-visible, button:focus-visible, summary:focus-visible { outline:3px solid var(--accent); outline-offset:3px; border-radius:14px; }
/* progress and waiting */
.step { margin: 0 0 6px; font-size: 14px; font-weight: 600; color: var(--accent); }
.step:empty, #paused:empty { display: none; }
#summary, #wait-title { display: block; font-size: 20px; font-weight: 600; line-height: 1.3; }
#detail, #wait-time { font-variant-numeric: tabular-nums; }
#wait-time { margin: 4px 0 0; }
#wait-time:empty { display: none; }
.bar { position: relative; }
.bar.wait i { visibility: hidden; }
.bar i { position: relative; overflow: hidden; }
.bar.wait::after, .bar.moving i::after { content: ""; position: absolute; inset: 0; width: 40%; animation: sweep 1.8s ease-in-out infinite; }
.bar.wait::after { background: linear-gradient(90deg, transparent, var(--accent), transparent); }
.bar.moving i::after { background: linear-gradient(90deg, transparent, rgba(255,255,255,.5), transparent); }
@keyframes sweep { from { transform: translateX(-100%); } to { transform: translateX(250%); } }
.bar.still i { opacity: .5; }
#paused { font-weight: 600; }
@media (prefers-reduced-motion: reduce) {
  .bar i { transition: none; }
  .bar.moving i::after { display: none; }
  .bar.wait::after { animation: none; width: 100%; background: var(--accent); opacity: .35; }
}
/* ---- phone finish: nothing left to send, so nothing else on the page */
body.over { padding: calc(18px + env(safe-area-inset-top)) calc(16px + env(safe-area-inset-right)) calc(28px + env(safe-area-inset-bottom)) calc(16px + env(safe-area-inset-left)); }
body.over > :not(.brand):not(#alldone):not(#fin-say) { display:none !important; }
/* from the first pick to the finish screen: the step it is on, nothing about the app, no tips */
body.busy > :not(.brand):not(#lost):not(#waiting):not(#progress):not(#copies):not(#file):not(.sr) { display:none; }
#alldone { max-width:440px; margin:0 auto; padding-top:9vh; text-align:center; }
#alldone h2 { font: 700 28px/1.2 Rockwell, "Roboto Slab", Georgia, serif; margin:20px 0 6px; text-wrap:balance; outline:none; }
#fin-left:empty { display:none; }
#alldone .big, #alldone .second { min-height:52px; margin-top:12px; }
.fin-mark { display:block; width:104px; height:104px; margin:0 auto; color:var(--ok); }
.fin-mark circle { fill:currentColor; }
.fin-mark path { fill:none; stroke:var(--bg); stroke-width:7; stroke-linecap:round; stroke-linejoin:round; }
.fin-mark .fin-bang { display:none; }
#alldone.fail .fin-mark { width:72px; height:72px; color:var(--bad); }
#alldone.fail .fin-tick { display:none; }
#alldone.fail .fin-bang { display:inline; }
/* two lines are kept free, so the buttons stay put when the computer's side changes the words */
#fin-line { min-height:2.9em; margin:0 0 10px; color:var(--muted); text-wrap:balance; }
#alldone.fail #fin-line { min-height:0; color:var(--ink); }
#alldone .files { text-align:left; max-height:40vh; overflow-y:auto; margin:16px 0 4px; }
#alldone .files li { flex-wrap:wrap; column-gap:10px; row-gap:0; }
#alldone .files .n { flex:1 1 9em; }
#alldone .files .s { white-space:normal; }
#alldone .files button { display:none; } /* Try again does them all */
#fin-how { text-align:left; margin-top:10px; }
#fin-how summary { min-height:44px; padding:10px 0; text-align:center; color:var(--accent); }
.sr { position:absolute; width:1px; height:1px; margin:0; overflow:hidden; clip-path:inset(50%); white-space:nowrap; }
#alldone :focus-visible { outline:3px solid var(--accent); outline-offset:3px; }
#alldone h2:focus-visible { outline:none; }
@media (prefers-reduced-motion: no-preference) {
  #alldone:not(.hide) .fin-mark { animation: fin-pop .35s ease-out; }
  #alldone:not(.hide) .fin-tick { stroke-dasharray:70; animation: fin-draw .45s .15s ease-out backwards; }
}
@keyframes fin-pop { from { transform:scale(.6); opacity:0; } }
@keyframes fin-draw { from { stroke-dashoffset:70; } to { stroke-dashoffset:0; } }
/* errors and stopping */
.files li { flex-wrap:wrap; gap:2px 10px; }
.files .s.bad { order:1; flex:1 0 100%; white-space:normal; }  /* the reason under the name, all of it */
.stop-send { display:block; min-height:44px; margin:10px auto 0; padding:10px 16px; background:none; border:0; color:var(--muted); font-size:15px; text-decoration:underline; }
</style></head><body>
<div class="brand">Hand-Down Drive</div>
<div class="hide" id="alldone">
  <svg class="fin-mark" viewBox="0 0 100 100" aria-hidden="true"><circle cx="50" cy="50" r="48"/><path class="fin-tick" d="M29 52l15 15 28-32"/><path class="fin-bang" d="M50 27v28M50 72v.5"/></svg>
  <h2 id="fin-title" tabindex="-1"></h2>
  <p id="fin-line"></p>
  <p id="fin-left" class="muted"></p>
  <button class="big hide" id="retry">Try again</button>
  <div id="fin-list"></div>
  <button class="big" id="finish-btn">Done</button>
  <button class="second" id="fin-more">Send more</button>
  <details class="hide" id="fin-how">
    <summary>How to close this tab</summary>
    <ol>
      <li>Press and hold the <b>tabs</b> button (two squares, bottom right or top right).</li>
      <li>Tap <b>Close This Tab</b>.</li>
    </ol>
    <p class="muted small">Safari keeps copies of the photos you selected until this tab is closed, sometimes longer, and
      this page can't remove them. LocalSend clears its own copies.</p>
  </details>
</div>
<p class="sr" id="fin-say" role="status"></p>

<div class="card hide warn" id="lost" role="alert">
  <b>Can't reach the computer</b>
  <p>Your phone and computer need to be on the same Wi-Fi.</p>
  <ul>
    <li>Open <b>Settings › Wi-Fi</b> on this phone and join the network the computer is on (its name is on the
      computer screen). Not a guest network.</li>
    <li>Using a VPN? Turn it off for now.</li>
    <li>Was the import cancelled or finished on the computer? Press <b>Import</b> there and scan the new
      code.</li>
  </ul>
  <button class="second" id="lost-retry">Try again</button>
  <p class="muted small" id="lost-note">This page also keeps trying by itself.</p>
</div>

<div class="card hide" id="waiting">
  <p class="step" id="wait-step"></p>
  <b id="wait-title" role="status">Choose your photos…</b>
  <p class="muted" id="wait-time"></p>
  <div class="bar wait" style="margin-top:12px" aria-hidden="true"><i></i></div>
  <p class="muted" id="wait-detail"></p>
  <button class="stop-send" id="wait-again" type="button">Choose again</button>
</div>

<div class="card hide warn" id="pickfail">
  <b>The phone didn't hand over the photos.</b>
  <p>This happens when the phone runs out of space while it copies the photos for sending, or when a photo
    stored in iCloud can't be downloaded. Nothing was sent and nothing was changed.</p>
  <ul>
    <li>Select fewer at a time: about 100 photos, or a few videos.</li>
    <li>Close this tab and scan the code on the computer again. That lets the phone remove
      its copies.</li>
  </ul>
  <button class="second" id="fail-again" type="button">Choose again</button>
</div>

<div class="card hide" id="progress">
  <p class="step" id="step" role="status"></p>
  <div id="summary">Getting ready…</div>
  <div class="bar" id="bar" style="margin-top:10px" role="progressbar" aria-label="Sending" aria-valuemin="0" aria-valuemax="100"><i id="overall"></i></div>
  <p class="muted" id="detail"></p>
  <p id="paused" role="status"></p>
  <p class="muted small hide" id="keepopen">Keep this page open and the screen on.</p>
  <p class="pc" id="pc"></p>
  <button class="stop-send" id="stop-send" type="button" hidden>Stop sending</button>
  <ul class="files" id="list" hidden></ul>
</div>

<div class="card hide warn" id="copies">
  <p class="step" id="copies-step"></p>
  <b id="copies-title"></b>
  <p id="copies-why"></p>
  <div id="copies-steps">
    <p>To send the originals:</p>
    <ol>
      <li>Tap <b>Choose again</b>, then <b>Photo Library</b>.</li>
      <li>Tap <b>Options</b>, select <b>Current</b>, then go back to the photos.</li>
      <li>Select the same photos and tap <b>Add</b>.</li>
    </ol>
  </div>
  <button class="big" id="copies-again">Choose again</button>
  <button class="second" id="copies-send">Send these anyway</button>
  <p class="muted small" id="copies-note"></p>
</div>

<div class="card" id="ls-card">
  <h1 id="ls-title" tabindex="-1">Send your photos</h1>
  <ul class="checks" role="list">
    <li class="ok">Connected to the computer</li>
    <li id="ls-check" role="status">LocalSend app <span class="muted" id="ls-note">Free, made by other people. Needed once.</span></li>
  </ul>
  <div id="ls-stores" role="group" aria-labelledby="ls-ask">
    <p id="ls-ask">Is LocalSend on this phone already?</p>
    <button class="big" id="ls-have" type="button">Yes, I have it</button>
    <a class="second" id="ls-get" href="https://apps.apple.com/app/id1661733229" target="_blank" rel="noopener">No, get it for iPhone or iPad</a>
    <a class="second" id="ls-other" href="https://play.google.com/store/apps/details?id=org.localsend.localsend_app" target="_blank" rel="noopener">No, get it for Android</a>
  </div>
  <ol class="how" role="list">
    <li id="ls-open">Open <b>LocalSend</b>. <span class="muted">The first time, allow it to use your local network and your photos.</span></li>
    <li>Tap <b>Send</b>, then <b>Media</b>, and select your photos.</li>
    <li>Tap <b>__NAME__</b>.</li>
  </ol>
  <p class="muted">Live Photos arrive as still photos.</p>
  <p class="muted" id="ls-side" role="status"></p>
  <button class="stop-send" id="ls-again" type="button" hidden>LocalSend isn't on this phone?</button>
</div>

<details id="fallback">
  <summary>Can't use the app? Send from this page instead</summary>
  <div class="card">
    <p class="hide" id="opt-tip">In the photo picker, tap <b>Options</b> and select <b>Current</b> before you tap Add.
      That sends the originals.</p>
    <button class="big" id="pick" type="button">Choose photos and videos</button>
    <p class="muted small" id="batch-tip">About 100 at a time works best. The phone copies what you select before sending
      it, and needs free space for that. Keep this page open until it says Done.</p>
  </div>
</details>
<input type="file" id="file" multiple tabindex="-1" aria-hidden="true" accept="image/*,video/*,image/heic,image/heif,.heic,.heif,.mov,.mp4">

<script>
'use strict';
const ua = navigator.userAgent;
const ios = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const $ = (id) => document.getElementById(id);
if (ios) {
  // naming image/heic here makes Safari 17+ turn JPG and PNG pictures into HEIC, so iPhones get the plain list
  $('file').accept = 'image/*,video/*';
  $('opt-tip').classList.remove('hide');
}
// the store for this phone; on anything else (a computer, a browser asking for desktop pages) both stay
if (ios || /Android/i.test(ua)) {
  if (!ios) $('ls-get').href = $('ls-other').href;
  $('ls-get').textContent = 'No, get LocalSend';
  $('ls-other').hidden = true;
}
// Is LocalSend on this phone? A web page can't see that, but the computer can: LocalSend answers it as soon as it is
// open on the same Wi-Fi. Until then the page asks. A yes, or an answer from LocalSend, puts the question away, on later
// visits too.
let hasApp = false;
let said = false;          // Yes, I have it: LocalSend hasn't answered yet
let went = false;          // the store was opened from here, or the page was left to open LocalSend
const remember = (v) => { try { if (v) localStorage.setItem('localsend', '1'); return localStorage.getItem('localsend') === '1'; } catch (e) { return false; } };
function appHere(now) {
  if (now) remember(true);
  if (hasApp && !now) return;
  hasApp = now;
  said = !now;
  $('ls-stores').hidden = true;
  $('ls-title').textContent = now ? 'LocalSend is ready' : 'Open LocalSend';
  $('ls-note').textContent = now ? 'It has found the computer.' : 'You used it here before.';
  $('ls-check').className = now ? 'ok new' : 'ok';
  $('ls-open').classList.toggle('did', now);
  $('ls-again').hidden = now;
}
$('ls-have').addEventListener('click', () => {
  remember(true);
  appHere(false);
  $('ls-check').className = '';  // its check mark comes once LocalSend answers
  $('ls-note').textContent = 'Open it now, so it can find the computer.';
  $('ls-card').scrollIntoView({ block: 'start' });
  $('ls-title').focus({ preventScroll: true });
});
$('ls-again').addEventListener('click', () => {
  said = went = false;
  try { localStorage.removeItem('localsend'); } catch (e) { /* it wasn't kept */ }
  $('ls-stores').hidden = false;
  $('ls-again').hidden = true;
  $('ls-check').className = '';
  $('ls-title').textContent = 'Send your photos';
  $('ls-note').textContent = 'Free, made by other people. Needed once.';
  $('ls-get').focus();
});
async function lookForApp() {
  if (hasApp || document.hidden || document.body.matches('.busy, .over')) return;
  try { if ((await (await fetch('app')).json()).app) { appHere(true); return; } } catch (e) { return; }
  if (!went) return;
  $('ls-title').textContent = 'Now open LocalSend';
  $('ls-check').className = '';
  $('ls-note').textContent = 'Not seen yet. ' + (ios ? 'Opened it already? Turn on LocalSend in Settings \u203a Privacy & Security \u203a Local Network.' : 'Open it once on this Wi-Fi and it gets its check mark here.');
}
if (remember()) appHere(false);
lookForApp();
setInterval(lookForApp, 3000);
document.addEventListener('visibilitychange', () => { if (said && document.hidden) went = true; lookForApp(); });
['ls-get', 'ls-other'].forEach((id) => $(id).addEventListener('click', () => { went = true; }));
// files on their way at once: hides the wait between one file and the next. How many is best depends on the Wi-Fi, the
// phone and the drive, so it is measured (`steer`). A browser has six connections, and `state` needs one
const LANES_LEAST = 2, LANES_MOST = 5;
const lanes = { n: 3, up: true, base: 0, trial: false, rest: 0, nap: 1, from: 0, bytes: 0 };
let steerMs = 4000;        // one measurement
const session = Math.random().toString(36).slice(2) + Date.now().toString(36);
let queue = [];
let workers = 0;
let stopped = false;       // the computer has stopped receiving (Cancel, Finish or Stop there, the app closed)
let offline = false;       // the computer can't be reached: sending waits and carries on by itself
let problem = '';          // why the whole batch stopped (drive full, connection lost for long), in words
let phase = '';            // what this page tells the computer it is doing
let pickOpened = 0;        // when the photo picker was opened (0: not open)
let pc = null;             // the computer's side, from the last `state` answer
let lastReport = 0;
let reportTimer = null;
let drawQueued = false;
// sizes, times and step names as the computer's page writes them, so both screens read the same
function fmt(n) {
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n < 10 && i ? 1 : 0)} ${u[i]}`;
}
function mmss(s) {
  const m = Math.round(s / 60);
  if (s < 90) return Math.round(s) === 1 ? '1 second' : `${Math.round(s)} seconds`;
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}
function timeLeft(s) {
  if (s == null) return '';
  const m = Math.round(s / 60);
  if (s < 60) return 'less than a minute left';
  return m < 60 ? `about ${m} min left` : m % 60 ? `about ${Math.floor(m / 60)} h ${m % 60} min left` : `about ${m / 60} h left`;
}
const STEPS = ['Connect the phone', 'Select photos', 'Saving to the drive', 'Done'];
const stepText = (i) => `Step ${i + 1} of ${STEPS.length} · ${STEPS[i]}`;
const say = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };  // read out only when it changes

function row(f) {
  const li = document.createElement('li');
  const n = document.createElement('span'); n.className = 'n'; n.textContent = f.file.name;
  const s = document.createElement('span'); s.className = 's'; s.textContent = 'Waiting';
  li.append(n, s);
  li.hidden = true;
  f.li = li; f.s = s;
  $('list').append(li);
}
function setRow(f, text, cls) {
  if (f.shown === text + (cls || '')) return;
  f.shown = text + (cls || '');
  f.s.textContent = text; f.s.className = 's' + (cls ? ' ' + cls : '');
  // the list only shows the ones that need attention (a few hundred "Saved" rows helped nobody)
  f.li.hidden = cls !== 'bad';
  const old = f.li.querySelector('button'); if (old) old.remove();
  if (f.state === 'failed') {
    const b = document.createElement('button'); b.textContent = 'Retry';
    b.onclick = () => again([f]);
    f.li.append(b);
  }
}

function counts() {
  let total = 0, done = 0, sent = 0, have = 0, removed = 0, failed = 0, left = 0, skipped = 0, unsent = 0;
  for (const f of queue) {
    if (f.state === 'have') { have++; removed += f.removed ? 1 : 0; continue; }
    if (f.state === 'skipped') { skipped++; continue; }
    total += f.file.size;
    if (f.state === 'done') { sent++; done += f.file.size; } else done += f.sent || 0;
    if (f.state === 'failed') failed++;
    if (f.state === 'stopped') unsent++;
    if (f.state === 'waiting' || f.state === 'sending') left++;
  }
  return { total, done, sent, have, removed, failed, left, skipped, unsent };
}

// the files picked last (or tried again): each batch has its own bar, however many went before it on this page
let peak = 0;              // how far this batch's bar has been: it waits there while part of a file is sent again
function newBatch() {
  // while others are still being sent, what's waiting joins their batch
  queue.forEach((f) => { if (f.state === 'waiting') f.past = false; else if (!workers) f.past = true; });
  if (!workers) peak = 0;
}
function batch() {
  let files = 0, done = 0, bytes = 0, sent = 0;
  for (const f of queue) {
    if (f.past || f.state === 'have' || f.state === 'skipped') continue;
    files++;
    bytes += f.file.size;
    sent += f.state === 'done' ? f.file.size : f.sent || 0;
    if (f.state === 'done' || f.state === 'failed') done++;
  }
  return { files, done, bytes, sent };
}

// ---- the page and the computer tell each other where they are
// Can't reach the computer (the phone left the Wi-Fi, or the computer did): say how to fix it after two misses in a
// row, and keep trying. What was being sent waits by itself meanwhile (backOnline).
let misses = 0;
let lost = false;
function reached(ok) {
  misses = ok ? 0 : misses + 1;
  const was = lost;
  lost = !finished && !stopped && (ok ? false : lost || misses >= 2);
  if (was === lost) return;
  $('lost').classList.toggle('hide', !lost);
  if (lost) { $('lost-note').textContent = 'This page also keeps trying by itself.'; window.scrollTo({ top: 0 }); }
}
$('lost-retry').addEventListener('click', async () => {
  const b = $('lost-retry');
  b.disabled = true; b.textContent = 'Trying…';
  await report(true);
  if (!lost) wakeAll();  // sending carries on now, not at its next look
  b.disabled = false; b.textContent = 'Try again';
  if (lost) $('lost-note').textContent = 'Still can\'t reach it. Check the Wi-Fi name on both, then try again.';
});
setInterval(() => { if (lost && !stopped && !document.hidden) report(); }, 4000);

async function report(now) {
  const t = Date.now();
  if (!now && t - lastReport < 1000) {
    if (!reportTimer) reportTimer = setTimeout(() => { reportTimer = null; report(true); }, 1000 - (t - lastReport));
    return;
  }
  lastReport = t;
  if (await tell() === 'over') computerStopped(true);
  draw();
}
function stateBody() {
  const c = counts();
  const b = batch();
  return JSON.stringify({ session, phase, batch_total: b.files, batch_done: b.done, batch_bytes: b.bytes, batch_bytes_sent: b.sent, total: heldTotal || queue.length, bytes_total: c.total, sent: c.sent, bytes_sent: c.done,
    have: c.have, removed: c.removed, failed: c.failed, skipped: c.skipped, unsent: c.unsent });
}
// one request with a time limit: on a dead Wi-Fi a phone can wait minutes before it says so
async function ask(path, body, ms, type) {
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), ms);
  try {
    const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': type || 'application/json' }, body, signal: stop.signal });
    const d = await r.json().catch(() => ({}));
    return { status: r.status, data: d };
  } catch (e) { return { status: 0, data: {} }; } finally { clearTimeout(timer); }
}
// say where we are; is the computer there? 'ok', 'over' (it stopped receiving for good) or 'no'
async function tell() {
  const r = await ask('state', stateBody(), 8000);
  reached(r.status !== 0);
  if (r.status === 404) return 'over';  // the same address, but another import: this code is no longer in use
  if (r.status !== 200) return r.status ? 'ok' : 'no';
  pc = r.data;
  return pc.on === false ? 'over' : 'ok';
}
function setPhase(p) { if (phase !== p) { phase = p; drawBusy(); report(true); } }
// something was picked, or is being picked: the page shows that and nothing else
function drawBusy() {
  const over = document.body.classList.contains('over');
  document.body.classList.toggle('busy', !over && (counts().left > 0 || (!stopped && (!!pickOpened || ['choosing', 'preparing', 'checking', 'held', 'sending'].includes(phase)))));
}
// keep saying where we are while something is going on, and hear back what the computer did with it
setInterval(() => {
  const busy = phase === 'sending' || phase === 'checking' || phase === 'choosing' || phase === 'preparing' || phase === 'held';
  // stopped or failed with the page open: keep listening, so a Cancel on the computer is heard here too
  const waits = !stopped && !finished && !document.hidden && (phase === 'stopped' || phase === 'picker_failed');
  const settling = pc && (pc.adding || (pc.added > pc.library_added && pc.on));
  if (!offline && (busy || waits || (phase === 'done' && settling))) report();  // (offline: `backOnline` keeps asking)
  if (pickOpened) waitingText();
}, 1500);

let readySince = 0;        // when the phone began handing over the picked photos (as far as this page can tell)
function waitingText() {
  if (Date.now() - pickOpened > 20000 && phase === 'choosing') { readySince = Date.now(); setPhase('preparing'); }
  const ready = phase === 'preparing';
  say('wait-step', stepText(1));
  say('wait-title', ready ? 'Getting the photos ready to send…' : 'Choose your photos…');
  say('wait-detail', (ready ? 'The phone first copies every photo you selected.' : 'After you tap Add, the phone first copies every photo you selected.')
    + ' With hundreds of photos, or videos, that takes a few minutes. Keep this page open and the screen on.');
  say('wait-time', ready ? `${mmss(Math.max(1, (Date.now() - readySince) / 1000))} so far` : '');
}

// picked, not sending yet: which of them are new, and are they the originals? Both take a moment with many photos
function drawChecking(text) {
  $('progress').classList.remove('hide');
  $('keepopen').classList.add('hide');
  $('list').hidden = true;
  say('step', stepText(2));
  say('summary', text);
  say('detail', '');
  say('pc', '');
  $('bar').className = 'bar wait';
  $('bar').removeAttribute('aria-valuenow');
}
function drawSending(c) {
  const b = batch();
  const away = offline;
  peak = Math.max(peak, b.bytes ? Math.min(100, (b.sent / b.bytes) * 100) : 0);
  const at = `${Math.min(b.files, b.done + 1).toLocaleString()} of ${b.files.toLocaleString()}`;
  say('step', stepText(2));
  say('summary', away ? `Paused at ${at}` : `Sending ${at}`);
  $('bar').className = 'bar ' + (away ? 'still' : peak ? 'moving' : 'wait');
  $('bar').setAttribute('aria-valuenow', Math.round(peak));
  $('overall').style.width = peak + '%';
  say('detail', [`${Math.round(peak)}%`, `${fmt(b.sent)} of ${fmt(b.bytes)}`, away || !pc ? '' : timeLeft(pc.secs_left)].filter(Boolean).join(' · '));
  say('paused', away ? 'Lost the connection. Carrying on by itself when it\'s back.' : '');
}

// ---- nothing left to send: the finish screen takes over the page (body.over hides everything else).
// The iPhone keeps its own copy of every picked photo for this tab (WebKit removes them only when the tab is
// closed), and a page can't close a tab it didn't open: after Done the page asks for that, and nothing more.
let finished = false;      // Done was tapped
let unused = false;        // the computer stopped, and nothing was ever sent from this page: LocalSend did it all
let pickedBytes = 0;       // about how much the iPhone keeps for this tab
let pcBefore = null;       // the computer's answer from before the last file: too old to say "in the library"
const VIDEO = /\.(mp4|mov|m4v|3gp|avi|mkv|webm|mts|m2ts|mpg|mpeg|wmv)$/i;
const many = (n) => n.toLocaleString();
// what was sent, in one line: how many were looked at, then how many of them were new (the computer says it the same way)
function tally(saved, there, failed, going) {
  const all = saved + there + failed;
  const some = (n) => many(n) + (going ? '' : n === 1 ? ' photo' : ' photos');
  const soFar = going ? ' so far' : '';
  if (all === saved) return `${some(saved)} saved to the drive${soFar}`;
  if (all === failed) return `${some(failed)} didn't copy`;
  return [`${some(all)} checked${soFar}`, saved ? `${many(saved)} new ${saved === 1 ? 'one' : 'ones'} saved to the drive`
    : (failed ? `${many(there)} ` : all > 1 ? 'all ' : '') + 'already on the drive', failed ? `${many(failed)} didn't copy` : ''].filter(Boolean).join(', ');
}
function showFinish(c) {
  if (finished) return;
  const between = phase === 'checking' || phase === 'held';
  const idle = !c.left && (stopped || (!pickOpened && !between
    && queue.length && (phase === 'done' || phase === 'stopped')));
  const was = document.body.classList.contains('over');
  document.body.classList.toggle('over', !!idle);
  $('alldone').classList.toggle('hide', !idle);
  drawBusy();
  if (!idle) {
    if (was) { $('fin-say').textContent = ''; $('progress').append($('list')); }
    return;
  }
  if (!was) pcBefore = pc;
  const gone = stopped || !!(pc && (!pc.on || pc.closing));  // this page's address has stopped working for good
  const one = queue.find((f) => f.state === 'done');
  // stopped before the end, by the person, the computer or a problem that hit the whole batch
  const cut = c.unsent > 0 || !!problem;
  const cancelled = !!pc && pc.stopped_reason === 'cancelled';
  const why = cancelled ? 'The import was cancelled on the computer.' : 'The computer stopped receiving.';
  const rescan = ' To send the rest, scan the new code on the computer (press Import more there if you don\'t see one)';
  const arrived = unused && !cancelled && pc && pc.on === false ? pc.added : 0;
  const bad = cut || c.failed > 0 || (!queue.length && !arrived);
  const here = c.have - c.removed;  // the others were deleted from the drive before: never said to be there
  let title, line = '';
  if (cut) {
    title = `Stopped: ${many(c.sent)} of ${many(queue.length - c.have - c.skipped)} saved`;
    line = gone ? `${why}${rescan} and select the same photos. What already arrived is skipped.`
      : problem || (c.sent ? 'What was saved is on the photo drive. The rest is only on this phone.' : 'Nothing was sent.');
  } else if (c.failed) {
    title = tally(c.sent, here, c.failed);
    if (gone) line = `${why}${rescan}.`;
  } else if (c.sent) {
    title = c.sent === 1 && !here ? (VIDEO.test(one.file.name) ? '1 video' : '1 photo') + ' saved to the drive' : tally(c.sent, here, 0);
    const bits = [];
    if (c.skipped) bits.push(c.skipped === 1 ? '1 file wasn\'t a photo or video' : `${many(c.skipped)} files weren't photos or videos`);
    else if (pc && pc !== pcBefore && pc.on) {
      if (pc.adding || pc.added > pc.library_added) bits.push('Adding to the photo library');
      else if (pc.library_added) bits.push('In the photo library');
    }
    line = bits.join(' · ');
  } else if (c.have) {
    title = here ? tally(0, here, 0) : 'Nothing new to send';
  } else if (unused) {
    title = arrived ? `${many(arrived)} ${arrived === 1 ? 'photo' : 'photos'} saved to the drive` : cancelled ? why.slice(0, -1) : 'This import is closed';
    line = 'To send more, scan the new code on the computer.';
  } else if (!queue.length) {
    title = why.slice(0, -1);
    line = 'Nothing was sent.';
  } else {
    title = 'Nothing to send';
    line = c.skipped === 1 ? 'That file isn\'t a photo or video.' : 'Those files aren\'t photos or videos.';
  }
  const put = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };
  put('fin-title', title);
  put('fin-line', line);
  put('fin-left', !c.removed ? '' : `${many(c.removed)} left out: you deleted or hid ${c.removed === 1 ? 'it' : 'them'} before. Keep ${c.removed === 1 ? 'it' : 'them'} on this phone if you still want ${c.removed === 1 ? 'it' : 'them'}.`);
  $('alldone').classList.toggle('fail', bad);
  $('retry').classList.toggle('hide', !bad || gone);
  put('retry', cut && !problem ? 'Send the rest' : 'Try again');
  $('finish-btn').className = bad && !gone ? 'second' : 'big';
  $('fin-more').classList.toggle('hide', gone || (bad && !(cut && !problem)));  // stopped by hand: perhaps to pick others
  if ($('list').parentNode !== $('fin-list')) $('fin-list').append($('list'));
  $('list').hidden = !c.failed || !queue.some((f) => !f.li.hidden);
  if (!was) {
    window.scrollTo({ top: 0 });
    $('fin-say').textContent = title + (line ? '. ' + line : '');  // said once; later changes to the line are quiet
  }
}
// back to the sending view, without the last batch's full bar
function reopen() {
  document.body.classList.remove('over');
  $('alldone').classList.add('hide');
  $('fin-say').textContent = '';
  $('progress').append($('list'));
  $('progress').classList.add('hide');
  $('overall').style.width = '0';
  drawBusy();
}
$('fin-more').addEventListener('click', () => { reopen(); $('pick').click(); });
$('finish-btn').addEventListener('click', () => {
  finished = true;
  clearTimeout(reportTimer);
  if (queue.length) setPhase('finished');  // tells the computer (with the counts) before the files are let go
  queue = [];
  $('list').replaceChildren();
  $('file').value = '';
  ['retry', 'fin-list', 'finish-btn', 'fin-more', 'fin-left'].forEach((id) => $(id).classList.add('hide'));
  $('alldone').classList.remove('fail');
  const copies = ios && pickedBytes;
  $('fin-title').textContent = 'All done';
  $('fin-line').textContent = copies ? `Close this tab so this ${/iPhone/.test(ua) ? 'iPhone' : 'iPad'} can remove its copies (about ${fmt(pickedBytes)}). Your photos stay in the Photos app.`
    : 'You can close this page.';
  $('fin-how').classList.toggle('hide', !copies);
  $('fin-say').textContent = '';
  window.scrollTo({ top: 0 });
  $('fin-title').focus();
  try { window.close(); } catch (e) { /* only works for tabs a page opened itself */ }
});

function draw() {
  if (drawQueued) return;
  drawQueued = true;
  requestAnimationFrame(() => { drawQueued = false; drawNow(); });
}
function drawNow() {
  const c = counts();
  $('stop-send').hidden = !c.left;
  showFinish(c);
  if (heldTotal) return;  // checking a new pick, or asking about it: that's what shows, not the last one
  if (!c.left) return;
  $('progress').classList.remove('hide');
  $('keepopen').classList.remove('hide');
  $('list').hidden = !queue.some((f) => !f.li.hidden);
  drawSending(c);
  // the computer's side
  if (pc) {
    const bits = [];
    if (!pc.on) bits.push('The computer has stopped receiving.');
    else {
      const there = c.have - c.removed + pc.dupes;
      if (pc.added || there) bits.push(tally(pc.added, there, 0, true));
    }
    $('pc').textContent = bits.join(' · ');
  }
}

// ---- picking
function openPick() {
  $('fallback').open = true;  // whoever has sent from this page finds the button again
  pickOpened = Date.now();
  $('pickfail').classList.add('hide');
  $('waiting').classList.remove('hide');
  setPhase('choosing');
  drawBusy();
  waitingText();
  $('file').click();
}
// (older iPhones don't say when the picker is closed without a pick: hence wait-again)
['pick', 'wait-again', 'fail-again'].forEach((id) => $(id).addEventListener('click', openPick));
$('fallback').addEventListener('toggle', () => { if ($('fallback').open) $('batch-tip').scrollIntoView({ block: 'nearest' }); });
function pickClosed() {
  pickOpened = 0;
  $('waiting').classList.add('hide');
  drawBusy();
  draw();
}
$('file').addEventListener('cancel', () => {
  const long = pickOpened && Date.now() - pickOpened > 20000;
  pickClosed();
  if (stopped) return;
  // a picker that was open a long time and closed without photos: the phone gave up while copying them
  if (long) { $('pickfail').classList.remove('hide'); setPhase('picker_failed'); }
  else setPhase(queue.some((f) => f.state === 'waiting' || f.state === 'sending') ? 'sending' : queue.length ? settled() : 'cancelled');
});

async function check(files, ms) {
  const body = JSON.stringify(files.map((f) => ({ name: f.name, size: f.size, modified: f.lastModified })));
  const r = await ask('check', body, ms || 60000);
  if (r.status !== 200) throw new Error(String(r.status));
  room = r.data.room == null ? Infinity : r.data.room;
  return r.data.files;
}

// ---- sending. A lost connection (phone asleep, Wi-Fi gone, computer asleep) is waited out and costs nothing; only
// errors with the computer in reach count against a file.
let lostLimit = 10 * 60 * 1000;  // this long without the computer (while the page is awake), then give up
let stallLimit = 30 * 1000;      // an upload that stands still this long is dead: start again from where it was
let napMax = 5000;               // longest wait between two tries
let room = Infinity;             // bytes the computer's drive still takes, from the last `check`
let lostAt = 0;
let lostWait = null;
const TRIES = 4;
const naps = new Set();
const nap = (ms) => new Promise((res) => {
  const wake = () => { clearTimeout(t); naps.delete(wake); res(); };
  const t = setTimeout(wake, ms);
  naps.add(wake);
});
const wakeAll = () => [...naps].forEach((w) => w());
const keyOf = (file) => `${file.name}|${file.size}|${file.lastModified}`;
const settled = () => (problem || queue.some((f) => f.state === 'stopped') ? 'stopped' : 'done');

function send(f) {
  return new Promise((resolve) => {
    const x = new XMLHttpRequest();
    f.x = x; f.moved = Date.now(); f.allOut = false;
    let out = 0;
    const q = new URLSearchParams({ name: f.file.name, size: String(f.file.size), offset: String(f.offset || 0), modified: String(f.file.lastModified || ''), page: '1' });
    x.open('POST', 'upload?' + q.toString());
    x.setRequestHeader('Content-Type', 'application/octet-stream');
    x.upload.onprogress = (e) => {
      f.moved = Date.now(); f.allOut = e.loaded >= e.total;
      lanes.bytes += e.loaded - out; out = e.loaded;
      if (f.state !== 'sending' || f.x !== x) return;
      f.sent = (f.offset || 0) + e.loaded; setRow(f, Math.round((f.sent / f.file.size) * 100) + '%'); draw(); report();
    };
    const end = (status, data) => { if (f.x === x) f.x = null; resolve({ status, data }); };
    x.onload = () => { let d = {}; try { d = JSON.parse(x.responseText); } catch (e) { /* not JSON */ } end(x.status, d); };
    x.onerror = x.ontimeout = x.onabort = () => end(0, {});
    x.send(f.offset ? f.file.slice(f.offset) : f.file);
  });
}
// one more at once, or one fewer: kept when that is faster, taken back when it isn't, and then left alone for longer
function steer(t) {
  if (offline || workers < lanes.n || !queue.some((f) => f.state === 'waiting')) { lanes.from = 0; return; }  // says nothing about the Wi-Fi
  if (!lanes.from) { lanes.from = t; lanes.bytes = 0; return; }
  if (t - lanes.from < steerMs) return;
  const rate = lanes.bytes / (t - lanes.from);
  lanes.from = t; lanes.bytes = 0;
  if (lanes.trial) {
    lanes.trial = false;
    if (rate > lanes.base * (lanes.up ? 1.08 : 0.97)) lanes.nap = 1;
    else {
      lanes.n += lanes.up ? -1 : 1; lanes.up = !lanes.up;
      lanes.rest = lanes.nap; lanes.nap = Math.min(16, lanes.nap * 2);
      moreWorkers(); return;
    }
  } else if (lanes.rest) { lanes.rest--; return; }
  const next = () => lanes.n + (lanes.up ? 1 : -1);
  if (next() < LANES_LEAST || next() > LANES_MOST) lanes.up = !lanes.up;
  lanes.base = rate; lanes.trial = true; lanes.n = next();
  moreWorkers();
}
// an upload that stands still: the phone's side of a dead connection may never say so
let ticked = Date.now();
setInterval(() => {
  const t = Date.now();
  const slept = t - ticked > 10000;  // the phone was asleep: give what was under way a moment first
  ticked = t;
  if (slept) lanes.from = 0; else steer(t);
  queue.forEach((f) => {
    if (!f.x) return;
    const limit = f.allOut ? stallLimit * 6 : stallLimit;  // all sent: the computer is filing it
    if (slept) f.moved = Math.max(f.moved, t - limit + 5000);
    else if (t - f.moved > limit) f.x.abort();
  });
}, 1000);

function fail(f, why) { f.state = 'failed'; setRow(f, why, 'bad'); }
function done(f, text) { f.state = 'done'; f.sent = f.file.size; setRow(f, text, 'ok'); }
function later(f, ms) { f.state = 'waiting'; f.after = ms ? Date.now() + ms : 0; }
// the computer had a problem with this one: again in a moment, a few times
function tryAgain(f, why) {
  f.tries = (f.tries || 0) + 1;
  f.recheck = true;
  if (f.tries >= TRIES) { fail(f, why); return; }
  later(f, Math.min(napMax, 1000 * f.tries));
  setRow(f, 'Trying again…', 'bad');
}
const begun = (f) => !!(f.recheck || f.sent || f.state === 'sending');  // ask the computer what it has before sending again
// nothing more can be sent now (drive full, connection lost for good): one message, not one for every photo
function batchProblem(why) {
  problem = why;
  queue.forEach((f) => { if (f.state === 'waiting' || f.state === 'sending') { f.recheck = begun(f); f.state = 'failed'; f.li.hidden = true; if (f.x) f.x.abort(); } });
  wakeAll(); draw();
}
// the computer takes no more files. `now`: it's off, so what is on its way won't arrive either
function computerStopped(now) {
  stopped = true;
  unused = !queue.length && ['', 'cancelled'].includes(phase);
  if (pickOpened) pickClosed();
  if (dropCopies) dropCopies();  // asked about smaller copies: there's nothing left to answer
  leaveRest(now);
  if (['choosing', 'preparing', 'picker_failed'].includes(phase)) phase = queue.length ? settled() : 'cancelled';  // (nobody to tell)
  $('pickfail').classList.add('hide');
}
function leaveRest(now) {
  queue.forEach((f) => {
    if (f.state !== 'waiting' && !(now && f.state === 'sending')) return;
    f.recheck = begun(f); f.state = 'stopped'; f.after = 0; setRow(f, 'Not sent');
    if (f.x) f.x.abort();
  });
  wakeAll(); draw();
}
$('stop-send').addEventListener('click', () => {
  leaveRest(true);
  setPhase(settled());
  drawNow();
  $('retry').focus();
});
function again(files) {
  problem = '';
  silent = 0;
  files.forEach((f) => { f.state = 'waiting'; f.tries = 0; f.after = 0; setRow(f, 'Waiting'); });
  pump(); draw();
}

// wait until the computer answers again (shared by all uploads: they lose it together)
function backOnline() {
  if (!lostWait) {
    lostWait = (async () => {
      let gone = 0;
      let wait = 1000;
      offline = true; lostAt = Date.now(); draw();
      try {
        while (counts().left && !stopped) {
          const t = Date.now();
          await nap(Math.min(wait, napMax));
          wait = Date.now() - t < Math.min(wait, napMax) - 50 ? 1000 : wait * 2;  // woken early: quick again
          if (!counts().left) break;
          const r = await tell();
          if (r === 'ok') return;
          if (r === 'over') { computerStopped(true); return; }
          gone += Math.min(Date.now() - t, 15000);  // time asleep doesn't count
          if (gone > lostLimit) { batchProblem('Lost the connection to the computer. Check that it\'s on and this phone is on the home Wi-Fi, then try again. If the import was closed on the computer, scan its code again.'); return; }
          draw();
        }
      } finally { offline = false; lostWait = null; draw(); }
    })();
  }
  return lostWait;
}

// Reading a picked file can take forever: an iPhone that is out of space, or still fetching from iCloud, may never
// answer and never say so. Nothing here waits for a file without a limit.
let readLimit = 15 * 1000;
function inTime(promise, ms) {
  let timer;
  return Promise.race([promise, new Promise((_, no) => { timer = setTimeout(() => no(new Error('too slow')), ms); })])
    .finally(() => clearTimeout(timer));
}
const readPart = (part) => inTime(part.arrayBuffer(), readLimit);

// can the phone still read this file? (a photo only in iCloud, or one removed since it was picked, can't be sent)
async function readable(f) {
  const last = f.file.size - 1;
  try {
    for (const p of new Set([0, Math.min(f.offset || 0, last), Math.min(f.sent || 0, last), last])) await readPart(f.file.slice(p, p + 1));
    return true;
  } catch (e) { if (e.message === 'too slow') silent++; return false; }
}
let silent = 0;            // files in a row the phone never handed over
const SILENT_MAX = 3;      // so many: it's the phone, not the photo, and the rest would each take as long
const PHONE_STUCK = 'The phone has stopped handing over the photos. It may be out of space. Close this tab, scan the code on the computer again and select fewer, about 100. What already arrived is skipped.';
const UNREADABLE = 'The phone can\'t read it. Open it in Photos so it downloads, then select it again';

// what does the computer have of this file? False: it isn't a file to send now (or the computer can't say)
async function recheck(f, mine) {
  let c;
  try { c = (await check([f.file], 15000))[0] || {}; } catch (e) {
    if (!mine()) return false;
    if (e.message === '503' || e.message === '404') { later(f); computerStopped(e.message === '404'); return false; }
    if (e.message !== '0') { tryAgain(f, 'The computer couldn\'t take it'); return false; }
    later(f);
    await backOnline();
    return false;
  }
  if (!mine()) return false;
  if (c.have) { done(f, 'Saved ✓'); return false; }  // it did arrive: only the answer got lost
  if ((c.offset || 0) > (f.offset || 0)) f.tries = 0;  // it moves on, however often the connection breaks
  f.offset = f.sent = c.offset || 0;
  if (room < f.file.size - f.offset && room !== Infinity) {
    if (pc && pc.trouble) batchProblem(pc.trouble.error); else fail(f, 'Not enough room on the photo drive');
    return false;
  }
  f.recheck = false;
  return true;
}

async function sendOne(f) {
  const turn = f.turn = (f.turn || 0) + 1;
  const mine = () => f.state === 'sending' && f.turn === turn;  // not stopped (and started again) meanwhile
  if (!f.file.size) { fail(f, 'The phone gave an empty file. Open it in Photos so it downloads, then select it again'); return; }
  if (f.recheck && !(await recheck(f, mine))) return;
  const r = await send(f);
  if (r.status === 200 && r.data.removed) { silent = 0; f.state = 'have'; f.removed = true; f.sent = 0; setRow(f, 'Left out', 'ok'); draw(); return; }
  if (r.status === 200) { silent = 0; done(f, r.data.outcome === 'dupe' ? 'Already there' : 'Saved ✓'); return; }  // (also right after Stop sending)
  if (!mine()) return;  // stopped meanwhile
  const why = r.data.error || 'The computer couldn\'t take it';
  if (r.status === 0) {
    if (!(await readable(f))) { if (mine()) fail(f, UNREADABLE); if (silent >= SILENT_MAX) batchProblem(PHONE_STUCK); return; }
    const there = await tell();
    if (!mine()) return;
    f.recheck = true;
    if (there === 'over') computerStopped(true);
    else if (there === 'no') { later(f); await backOnline(); } else if (pc && pc.trouble) batchProblem(pc.trouble.error);
    else tryAgain(f, 'The connection keeps breaking off');
  } else if (r.status === 409 && r.data.busy) {  // the computer still holds the broken connection of the last try
    f.recheck = true;
    f.busy = (f.busy || 0) + 1;
    if (f.busy > 20) fail(f, why); else later(f, 1500);
  } else if (r.status === 409 && typeof r.data.offset === 'number') {
    if (r.data.offset > (f.offset || 0)) f.tries = 0;
    tryAgain(f, why);
    f.offset = f.sent = r.data.offset; f.recheck = false;
  } else if (r.status === 415) {
    f.state = 'skipped'; setRow(f, 'Not a photo or video', 'bad');
  } else if (r.status === 503 || r.status === 404) {
    later(f); computerStopped(r.status === 404);
  } else if (r.status === 507 && r.data.all) {
    batchProblem(why);
  } else if ([400, 411, 413, 507].includes(r.status) && typeof r.data.offset !== 'number') {
    fail(f, why);  // sending it again won't help
  } else tryAgain(f, why);
}
function next() {
  const going = queue.filter((q) => q.state === 'sending').map((q) => keyOf(q.file));  // the same photo twice: one after the other
  const t = Date.now();
  return queue.find((q) => q.state === 'waiting' && !(q.after > t) && !going.includes(keyOf(q.file)));
}
async function worker() {
  workers++;
  try {
    while (workers <= lanes.n) {
      const f = next();
      if (!f) {
        const soon = queue.filter((q) => q.state === 'waiting' && q.after > Date.now()).map((q) => q.after);
        if (!soon.length) break;
        await nap(Math.min(...soon) - Date.now() + 5);
        continue;
      }
      f.state = 'sending'; setRow(f, '0%');
      await sendOne(f);
      draw();
    }
  } finally {
    workers--;
    if (!workers) { keepAwake(false); if (queue.some((q) => q.state === 'waiting')) pump(); else { setPhase(settled()); report(true); } }
    draw();
  }
}
function moreWorkers() {
  const want = Math.min(lanes.n, queue.filter((f) => f.state === 'waiting').length);
  for (let i = workers; i < want; i++) worker();  // (one with nothing to do ends at once)
}
function pump() {
  if (stopped) leaveRest(true);
  newBatch();
  const waiting = queue.filter((f) => f.state === 'waiting').length;
  if (waiting) setPhase('sending'); else if (!workers) setPhase(settled());
  moreWorkers();
  if (workers) keepAwake(true);
}
// keep the screen on where the browser allows it (not over plain http on most phones, so nothing here promises it)
let wake = null;
async function keepAwake(on) {
  if (!navigator.wakeLock) return;
  try {
    if (on && !document.hidden && (!wake || wake.released)) wake = await navigator.wakeLock.request('screen');
    if (wake && !workers) { const w = wake; wake = null; await w.release(); }
  } catch (e) { /* not allowed now */ }
}
function awakeAgain() { wakeAll(); if (workers) keepAwake(true); }
window.addEventListener('online', awakeAgain);
document.addEventListener('visibilitychange', () => { if (!document.hidden) awakeAgain(); });
// the tab is closed or reloaded halfway: tell the computer, so it doesn't wait for this page
window.addEventListener('pagehide', () => {
  if (!counts().left && !['checking', 'held', 'choosing', 'preparing'].includes(phase)) return;
  try { navigator.sendBeacon('state', JSON.stringify({ ...JSON.parse(stateBody()), phase: queue.length ? 'stopped' : 'cancelled', unsent: counts().left + counts().unsent })); } catch (e) { /* it notices by itself */ }
});
window.addEventListener('pageshow', (e) => { if (e.persisted) { report(true); awakeAgain(); } });

// ---- originals or smaller copies? The iPhone's picker converts photos to JPG and squeezes videos unless
// Options > Current is chosen. A page can't see that setting, only what the phone handed over: the computer looks
// at the start of a few files (originals.py) before anything is sent.
const HEAD = 256 * 1024;
const MOOV = 8 * 1024 * 1024;
let looksLimit = 20 * 1000;  // for all of them together
async function lookPart(file) {
  if (/\.jpe?g$/i.test(file.name)) return file.slice(0, HEAD);
  // a video: find the box that says how it was made (often the last one in the file)
  for (let pos = 0, n = 0; pos + 16 <= file.size && n < 50; n++) {
    const v = new DataView(await readPart(file.slice(pos, pos + 16)));
    const type = String.fromCharCode(v.getUint8(4), v.getUint8(5), v.getUint8(6), v.getUint8(7));
    let size = v.getUint32(0);
    if (size === 1) size = v.getUint32(8) * 4294967296 + v.getUint32(12);
    if (type === 'moov') return file.slice(pos, pos + Math.min(size || MOOV, MOOV));
    if (size < 8) return null;
    pos += size;
  }
  return null;
}
function spread(list, n) {
  if (list.length <= n) return list;
  return Array.from({ length: n }, (_, i) => list[Math.floor((i * list.length) / n)]);
}
async function findCopies(files) {
  const none = { photos: 0, videos: 0 };
  // one HEIC photo proves the picker sent things as they are
  if (!ios || files.some((f) => /\.(heic|heif|dng)$/i.test(f.name))) return none;
  const found = { ...none };
  const until = Date.now() + looksLimit;  // a slow phone or computer: better to send than to keep looking
  const some = [...spread(files.filter((f) => /\.jpe?g$/i.test(f.name)), 12).map((f) => ['photos', f]),
    ...spread(files.filter((f) => /\.(mov|mp4|m4v)$/i.test(f.name)), 4).map((f) => ['videos', f])];
  for (const [kind, f] of some) {
    if (Date.now() > until) break;
    try {
      const part = await lookPart(f);
      if (!part) continue;
      const r = await ask('looks', part, 15000, 'application/octet-stream');
      if (r.status === 0) break;  // no connection, or a file the phone doesn't hand over: sending deals with both
      const look = r.data.looks;
      if (look === 'original') return none;
      if (look === 'copy') found[kind]++;
    } catch (e) { /* can't tell: never hold photos back for that */ }
  }
  return found;
}
let timesHeld = 0;
let dropCopies = null;     // lets go of the pick that is held back
let heldTotal = 0;         // picked, but not in the queue yet: being checked, or held back until the family chooses
let copiesOk = false;      // "Send these anyway" was tapped: don't ask again on this page
function askCopies(found) {
  timesHeld++;
  const again = timesHeld > 1;
  const what = found.photos && found.videos ? 'photos and videos' : found.photos ? 'photos' : 'videos';
  $('copies-title').textContent = again ? 'Still the smaller format' : `These ${what} look like smaller copies, not the originals`;
  const fmtName = found.photos && found.videos ? 'JPG photos and H.264 videos' : found.photos ? 'JPG photos' : 'H.264 videos';
  $('copies-why').textContent = again
    ? `They came as ${fmtName} again. If Options was set to Current this time, ${found.photos ? 'your camera is probably set to save JPG, so these are the originals: send them.' : 'the camera may be set to save this format, or Safari converted them. LocalSend always sends the untouched files.'}`
    : `They came as ${fmtName}, but the iPhone that took them normally saves a better format. The photo picker's Options are probably not set to Current. Nothing has been sent yet.`;
  $('copies-steps').classList.toggle('hide', again);
  $('copies-send').textContent = again ? 'Send these' : 'Send these anyway';
  $('copies-note').textContent = 'Is Settings › Camera › Formats on this iPhone set to Most Compatible? Then these are the originals and fine to send.';
  $('progress').classList.add('hide');
  $('copies-step').textContent = stepText(2);
  $('copies').classList.remove('hide');
  window.scrollTo({ top: 0 });
  return new Promise((resolve) => {
    const close = (send) => {
      dropCopies = null;
      $('copies').classList.add('hide');
      if (queue.length || send) $('progress').classList.remove('hide');
      resolve(send);
    };
    dropCopies = () => close(false);
    $('copies-again').onclick = () => { close(false); $('pick').click(); };
    $('copies-send').onclick = () => { copiesOk = true; close(true); };
  });
}

// hand the picked files to the queue
async function addFiles(files) {
  if (!files.length) return;
  files.forEach((f) => { pickedBytes += f.size; });
  $('progress').classList.remove('hide');
  window.scrollTo({ top: 0, behavior: 'smooth' });
  heldTotal = files.length;  // the computer hears how many were picked
  drawChecking(`Checking which of ${files.length.toLocaleString()} are new…`);
  setPhase('checking');
  let info = [];
  try { info = await check(files); } catch (err) { info = files.map(() => ({ have: false, offset: 0, ok: true })); }
  if (!copiesOk) {
    const fresh = files.filter((f, i) => !(info[i] || {}).have && (info[i] || {}).ok !== false);
    if (ios && fresh.length) drawChecking('Checking that they\'re the originals…');
    const found = await findCopies(fresh);
    if (found.photos || found.videos) {
      heldTotal = files.length;
      setPhase('held');
      const send = await askCopies(found);
      heldTotal = 0;
      if (!send) return;  // choosing again: these are let go, nothing was sent
    }
  }
  heldTotal = 0;
  if (stopped) { draw(); return; }  // cancelled on the computer meanwhile
  // a new pick takes the place of what was stopped, and of failed ones picked again
  const picked = new Set(files.map(keyOf));
  queue = queue.filter((f) => { const old = f.state === 'stopped' || (f.state === 'failed' && picked.has(keyOf(f.file))); if (old) f.li.remove(); return !old; });
  problem = '';
  silent = 0;
  const frag = document.createDocumentFragment();
  const list = $('list');
  const counted = new Set(queue.filter((f) => f.state === 'done' || f.state === 'have').map((f) => keyOf(f.file)));
  files.forEach((file, i) => {
    const c = info[i] || {};
    if (c.have && counted.has(keyOf(file))) return;  // picked again: it's in the numbers already
    const f = { file, have: !!c.have, removed: !!c.removed, offset: c.offset || 0, sent: c.offset || 0, state: c.have ? 'have' : c.ok === false ? 'skipped' : 'waiting' };
    queue.push(f); row(f); frag.append(f.li);
    if (f.have) setRow(f, f.removed ? 'Left out' : 'Already there', 'ok');
    else if (f.state === 'skipped') setRow(f, 'Not a photo or video', 'bad');
  });
  list.append(frag);
  draw();
  pump();
}

$('file').addEventListener('change', async (e) => {
  const files = [...e.target.files];
  e.target.value = '';
  pickClosed();
  $('pickfail').classList.add('hide');
  if (stopped) return;
  if (!files.length) { setPhase(queue.length ? 'done' : 'cancelled'); return; }
  await addFiles(files);
});
$('retry').addEventListener('click', () => again(queue.filter((f) => f.state === 'failed' || f.state === 'stopped')));
window.addEventListener('beforeunload', (e) => { if (queue.some((f) => f.state === 'sending' || f.state === 'waiting')) { e.preventDefault(); e.returnValue = ''; } });
// the screen went off or the tab was put away: say so when it comes back (sending pauses meanwhile on iPhone)
document.addEventListener('visibilitychange', async () => {
  if (document.hidden || finished) return;
  await report(true);
  // back from LocalSend: what the computer has got meanwhile
  if (pc && pc.on && pc.added) say('ls-side', `${many(pc.added)} ${pc.added === 1 ? 'photo' : 'photos'} saved to the drive`);
});
</script>
</body></html>
"""
