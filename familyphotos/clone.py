"""Manage › Copy drive: this drive's family library on another drive, ready to give away.

The copy gets every photo, video and document the catalog knows, the files that belong to them (a Live Photo's
clip, edit notes, camera RAW files), the catalog (tags, people, events, stories, fixed dates) and the previews, so
the family member opens it and sees everything at once, with no scan. It also gets the app, so a double-click is
all it takes, and a short START HERE.txt.

What it never copies by itself: anything else on the drive. A family drive often holds tax papers, an old Windows
or somebody's backups too. Those top folders (and other files inside the photo folders) are listed on the page with
their real sizes, unticked (`survey`), and go only when the person picks them.

What it never copies at all:

* hidden photos (``_PhotoLibrary/Vault``): they stay out of every copy of the drive, as the vault promises;
* archived photos, unless the family ticks "Include archived photos" (their catalog rows go too);
* backups, plans and undo files, the old Deleted folder, phone-import staging;
* Windows' and macOS's own folders and app data (the scan's skip list, at any depth), and on the computer's own
  drive the Users folder too: photos in it go because the catalog knows them, the rest of it can't be picked.

Safety:

* this drive is only read. Nothing on it changes.
* the target must be another drive with no Hand-Down Drive library on it. Files already on the target stay;
  nothing there is ever overwritten (a file with the same name is left and reported).
* each file is written to a ``.hdd-part`` name and renamed when complete, so a stopped copy never leaves a
  half file under a real name. Starting again on the same target picks up where it stopped
  (``_PhotoLibrary/clone-in-progress.json`` says whose copy it is, ``clone-files.txt`` which files the copy wrote:
  only those may be replaced, or taken off again when they don't belong to the copy any more).
* the catalog is copied with SQLite's backup API (a consistent snapshot, even while the app is open), without the
  photos that aren't on the copy, and ``library.json`` is written last, with a new library id, so the copy is a
  library of its own.
* once everything is copied, every file on the copy is read back from start to end and compared with what was read
  here (`_digest`, noted while copying). One that doesn't match is copied again once; if it still doesn't, it's taken
  off the copy and the family is told.
* while any file is missing, the copy says so, keeps its in-progress marker and can be tried again, or finished
  without those files when they can't be read any more (`finish_without`).
* nothing stays behind without a word: other folders, folders that wouldn't open and folders the app never looks in
  that hold photos (`LOUD`) are named before the copy and again when it's done (`left`).
* a drive with files of its own is never picked by itself, and a copy somebody has used since is never picked up again.

The copy goes to the top of the drive or into a folder there (`into`), which is then a library of its own that opens like a
drive (`drives.folder_libraries`, `in_folder` in library.json).

With labels on folders (ownfolders.py: Family, Property, Work ...) only the ticked ones go (`going`). What stays leaves nothing on the copy:
no file, preview, name, tag, event or folder name (`stay_ids`, `_forget_left`, `_forget_labels`). The copy keeps the ticked labels in library.json.

Without labels too, the copy doesn't tell about photos that aren't on it: archived ones that weren't ticked, private ones and ones that were
deleted here (`_forget_gone`, `_forget_people`, `_tag_files`). tests/test_clone_privacy.py looks for leaks.

A finished copy of this library can be brought up to date later: see clone_update.py.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from collections import Counter

from . import archive, claude_tags, copycheck, diag, downloads, drives, jobs, labels, licensing, livephotos, metadata, ownfolders, paths, pets, portable, progress, safety, scanner, vault, platforms
from .catalog import Library, now, story_rows
from .reorganize import SIDECAR_EXTS
from .scanner import MIN_PHOTO_BYTES, SKIP_DIRS, SKIP_FILES

ACTIVE = ("working", "paused", "waiting", "stopping")
PART = ".hdd-part"
IN_PROGRESS = "clone-in-progress.json"
KEEPABLE = ("speech", "pets")  # what somebody can leave off a copy that is otherwise whole: what is said in the videos, and the pets
WROTE = "clone-files.txt"
CHUNK = 8 * 1024 * 1024
HEADROOM = 256 * 1024 * 1024  # keep a little room free on the target
FAT_MAX = 4 * 1024 ** 3 - 1   # the biggest file a FAT32 drive can hold
START_HERE = "START HERE.txt"
CAMERA = re.compile(r"[a-z]{0,4}[_-]?[a-z]?\d[\d_\-~(). ]*(\.mp)?\.[a-z0-9]{2,5}", re.I)  # a name a camera gave: IMG_2041.HEIC says nothing
LOOSE = "."  # the choice for files at the very top of the drive, in no folder

# folders that are Windows' or macOS's own, never family files: the scan's list, with the old names for app data
SYSTEM_DIRS = SKIP_DIRS | {"application data", "local settings"}
# ...and a few more at the top of a drive (further down, "Boot" could well be photos of a boot)
SYSTEM_TOP = SYSTEM_DIRS | {"recycler", "documents and settings", "perflogs", "$winreagent", "$sysreset", "config.msi",
                            "boot", "efi", "found.000", "inetpub"}
# skipped by the scan and the copy, yet a family may have put photos in them ("Recovery" from a rescue program): counted and named
LOUD = {"windows", "recovery", "thumbs", "_set aside"}
QUIET_DOT = {".git", ".trash", ".trashes", ".spotlight-v100", ".fseventsd", ".thumbnails", ".documentrevisions-v100",
             ".temporaryitems", ".cache", ".kinshelf-incoming"}
# photos and videos the scan doesn't know (camera RAW on its own, camcorder and DVD files): worth a warning when they stay
OLD_MEDIA = {".vob", ".mod", ".tod", ".dv", ".webm", ".flv", ".mpe", ".nef", ".cr2", ".cr3", ".arw", ".dng", ".orf", ".rw2",
             ".raf", ".psd"}
SYSTEM_FILES = SKIP_FILES | {"pagefile.sys", "hiberfil.sys", "swapfile.sys", "bootmgr", "bootnxt", "bootsect.bak",
                             "ntldr", "ntdetect.com", "boot.ini", "io.sys", "msdos.sys", "autorun.inf"}
APP_FILES = {n.lower() for n in portable.APP_NAMES}
# inside _PhotoLibrary: what stays behind
LIB_SKIP = {"vault", "backups", "deleted", "plans", "archive", "claude-work", "snapshots", "checks",
            downloads.DIR.lower(),  # tools anybody can download again
            "original folders"}  # the readable list of this drive's folders (folderlist.py)
CATALOG_FILES = {"catalog.sqlite", "catalog.sqlite-wal", "catalog.sqlite-shm", "library.json", IN_PROGRESS, WROTE,
                 licensing.DRIVE_FILE, licensing.DRIVE_FILE + ".tmp",  # the product key is the owner's, not the copy's
                 "inventory.csv"}  # a survey's list of every file on the drive, family or not


class CantClone(Exception):
    pass


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/")


def _inside(child: str, parent: str) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or c.startswith(p + os.sep)


def _app_exe() -> str | None:
    """The running app, when it's a built exe (so the copy can be opened with a double-click)."""
    exe = platforms.running_app()
    return exe if exe and os.path.isfile(exe) else None  # a Mac's app is a folder, which only a Mac's own disks can hold


def _signature(db: str) -> list[int] | None:
    """How much a library holds. A copy that isn't finished and has another count was used since."""
    try:
        c = sqlite3.connect(f"file:{db.replace(os.sep, '/').replace('?', '%3f').replace('#', '%23')}?mode=ro", uri=True, timeout=5)
        try:
            return [c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("photos", "photo_tags", "stories")]
        finally:
            c.close()
    except sqlite3.Error:
        return None


def _empty_library(d: dict) -> bool:
    """The new drive was set up in the app first, and nothing is in that library yet: the copy may take its place."""
    lib_dir = os.path.join(d["root"], drives.LIB_DIR)
    if not os.path.isfile(os.path.join(lib_dir, drives.MARKER)) or os.path.exists(os.path.join(lib_dir, "Vault")):
        return False
    return _signature(os.path.join(lib_dir, "catalog.sqlite")) == [0, 0, 0]


def _their_folders(root: str, only_folders: bool = False) -> list[str]:
    """What a drive holds at the top already, apart from Windows' own things and this app."""
    out = []
    try:
        for e in _list(root):
            low = e.name.lower()
            if low.startswith((".", "$")) or low == drives.LIB_DIR.lower():
                continue
            if _is_dir(e):
                if low not in SYSTEM_TOP:
                    out.append(e.name)
            elif not only_folders and low not in SYSTEM_FILES and low not in APP_FILES and not is_start_here(e.path):
                out.append(e.name)
    except OSError:
        pass
    return out


_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.I)


def into(t: dict, folder: str) -> dict:
    """The target `t`, with the copy in a folder at the top of that drive (a new one, or one that's there)."""
    name = folder.strip()
    if not t.get("can_folder"):
        raise CantClone("The copy can't go into a folder on this drive. Look again and select where it goes.")
    if not name or len(name) > 80 or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.startswith((".", "$")) or name.endswith(".") or _RESERVED.fullmatch(name):
        raise CantClone('That name can\'t be used for a folder. Leave out signs such as / : ? * and don\'t start or end with a dot.')
    if name.lower() in SYSTEM_TOP or name.lower() in ("users", drives.LIB_DIR.lower()):
        raise CantClone("That folder belongs to the computer. Select another one.")
    at = os.path.join(t["root"], name)
    if os.path.lexists(at):
        try:
            with os.scandir(t["root"]) as it:  # spelled as it is there
                found = next(e for e in it if e.name == name or os.path.normcase(e.name) == os.path.normcase(name))
                name, fine = found.name, _is_dir(found)
        except (OSError, StopIteration):
            fine = False
        if not fine:
            raise CantClone("That name is taken by something else on the drive. Select another one.")
        if os.path.exists(os.path.join(at, drives.LIB_DIR)):
            raise CantClone("That folder has a Hand-Down Drive library in it already. Select another folder.")
    d = drives.in_folder({**t, "library": None}, name)
    return {**d, "resume": False, "update": None, "cant": None, "can_folder": False}


def targets(lib: Library) -> list[dict]:
    """Drives the copy could go to, with room and whether each one can be used (and why not)."""
    out = []
    src = _norm(lib.drive_root)
    there = drives.list_drives()
    for d in there + [f for x in there if not x.get("in_folder") for f in drives.folder_libraries(x, unfinished=True)]:
        if _norm(d["root"]) == src or (d.get("in_folder") and _inside(d["root"], lib.drive_root)):
            continue
        mark = _marker(d["root"])
        resume = _resumable(d, lib, mark)
        why = update = None  # update: a copy made earlier, which what's new since can go onto
        empty = not resume and d.get("library_on") != "computer" and _empty_library(d)
        if d.get("read_only"):
            why = "This drive can't be written to."
        elif _inside(d["root"], lib.drive_root) or _inside(lib.drive_root, d["root"]):
            why = "This drive is part of the drive being copied."
        elif resume and "extras" not in mark:  # it copied the whole drive, and can't say which files it wrote
            why = ("An older version of the app started a copy here, and that copy may hold more than your photos. "
                   "Erase this drive in File Explorer, then look again.")
        elif mark and mark.get("source") == lib.info.get("id") and not resume and _used(d["root"], mark):
            why = ("The copy on this drive wasn't finished, and someone has used it since. Finishing it would lose what they "
                   "added, so it's left as it is. Use an empty drive for a new copy.")
        elif d.get("has_library") and not resume and not empty:
            info = d.get("library_info") or {}
            if info.get("cloned_from") == lib.info.get("id") and info.get("cloned_at") and d.get("library_on") == "drive":
                update = {"made": info["cloned_at"], "updated": info.get("updated_at")}
            else:
                why = "It already has a Hand-Down Drive library. Select an empty drive."
        if d.get("in_folder") and not resume and not update:
            continue  # somebody else's copy in a folder: the drive itself is on the list
        free_choice = not (resume or why or update or empty)
        out.append({"volume_id": d["volume_id"], "root": d["root"], "letter": d["letter"], "label": d.get("label") or "",
                    "in_folder": d.get("in_folder"), "can_folder": free_choice,
                    "folders": [n for n in _their_folders(d["root"], True) if n.lower() != "users"
                                and not os.path.exists(os.path.join(d["root"], n, drives.LIB_DIR))] if free_choice else [],
                    "type": d.get("type") or "", "fs": d.get("fs") or "", "total": d.get("total"), "free": d.get("free"),
                    "small_files": _small_files(d), "only_on": platforms.only_on(d.get("fs")), "resume": resume, "cant": why, "empty_library": empty, "update": update,
                    "holds": [] if resume or why or update else _their_folders(d["root"]),
                    "resume_with": {"archive": bool(mark.get("include_archive")), "extras": mark.get("extras") or [], "labels": mark.get("labels"),
                                    "kept_back": kept_back(mark.get("kept_back"))}
                    if resume else None})
    return out


def kept_back(said) -> list[str]:
    return [k for k in KEEPABLE if k in (said or ())]


def can_keep(lib: Library) -> dict[str, int]:
    """What there is to leave off a copy: videos with their speech written down, and pets with a name."""
    c = lib.conn()
    there = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    videos = c.execute("SELECT COUNT(*) FROM photos p WHERE p.kind='video' AND p.status!='missing'"
                       " AND EXISTS (SELECT 1 FROM transcript_segments WHERE photo_id=p.id)").fetchone()[0] if "transcript_segments" in there else 0
    named = c.execute("SELECT COUNT(*) FROM tags t WHERE t.grp='Pets' AND EXISTS (SELECT 1 FROM photo_tags WHERE tag_id=t.id AND status!='rejected')").fetchone()[0]
    found = "pets" in there and c.execute("SELECT 1 FROM pets WHERE status='ok' LIMIT 1").fetchone() is not None
    return {"speech": videos, "pets": named, "pets_found": int(found)}


def _small_files(d: dict) -> bool:
    """FAT32 can't hold a file of 4 GB or more."""
    return (d.get("fs") or "").upper() in ("FAT", "FAT32", "VFAT", "MSDOS")  # as Windows, Linux and a Mac call it


def _marker(root: str) -> dict:
    return paths.read_json(os.path.join(root, drives.LIB_DIR, IN_PROGRESS), {}) or {}


def _resumable(d: dict, lib: Library, mark: dict | None = None) -> bool:
    mark = _marker(d["root"]) if mark is None else mark
    if not mark or mark.get("source") != lib.info.get("id"):
        return False
    # a copy with files missing has its own catalog already; one somebody made there since is never replaced
    made = paths.read_json(os.path.join(d["root"], drives.LIB_DIR, drives.MARKER), {}) or {}
    return not made or (made.get("cloned_from") == lib.info.get("id") and not _used(d["root"], mark))


def _used(root: str, mark: dict) -> bool:
    """Photos, tags or stories were added to (or taken from) an unfinished copy since it was made."""
    if not mark.get("holds"):
        return False
    return _signature(os.path.join(root, drives.LIB_DIR, "catalog.sqlite")) not in (None, mark["holds"])


# ------------------------------------------------------------------ START HERE.txt
def is_start_here(path: str) -> bool:
    """The note a finished copy carries, not a family document (a family's own file of that name is one)."""
    if os.path.basename(path).lower() != START_HERE.lower():
        return False
    try:
        with open(path, "rb") as f:
            return f.read(15) == b"Hand-Down Drive"
    except OSError:
        return False


def _start_here(there: list[str], no_mac: bool = False) -> str:
    """`there`: the apps at the top of the copy. `no_mac`: the drive is in a format a Mac can't change (platforms.not_for_a_mac)."""
    get = "  Get the Hand-Down Drive app at handdowndrive.com, then open this drive with it.\n"
    free = "  Looking, searching and playing are free. The app asks for an email address the first time."
    mac = "  The app can't open this drive on a Mac, because a Mac can't change it. You can still look at the photos in the folders.\n"
    exe = next((n for n in there if n.lower().endswith(".exe")), None)
    windows = (f"  Double-click {exe} next to this file.\n" if exe else get) + free
    linux = (f"  Double-click {platforms.LINUX_FILE} next to this file.\n" if platforms.LINUX_FILE in there else get)
    return ("Hand-Down Drive: your family's photos and videos\n\n"
            f"On a Windows computer\n{windows}\n\n"
            "If Windows says it protected your PC\n"
            "  Click More info, then Run anyway. Windows says this about programs it hasn't seen often.\n\n"
            "Before you unplug the drive\n"
            "  Close the app, then click the USB icon by the clock and choose Eject.\n\n"
            f"On a Mac\n{mac if no_mac else get}\n"
            f"On a Linux computer\n{linux}\n"
            "Without the app\n"
            "  The photos and videos are ordinary files in the folders on this drive.\n\n"
            "Please keep the folder called _PhotoLibrary: it holds the names, tags and stories.\n\n"
            "Help: handdowndrive.com\n")


# ------------------------------------------------------------------ what goes
class Plan:
    """Every file for the copy: (source, path on the copy, size, group), group being "family", "archive",
    "library" (previews and the like), "app" or "other:<top folder>"."""

    def __init__(self):
        self.items: list[tuple[str, str, int, str]] = []
        self.kinds = {"photo": 0, "video": 0, "document": 0}  # in "family"
        self.archived = 0
        self.known: set[str] = set()   # catalog paths that were looked for
        self.gone: list[str] = []      # in the catalog, but not on this drive any more
        self.errors: list[tuple[str, str]] = []
        self.others: dict[str, dict] = {}
        self.closed: list[str] = []    # folders that wouldn't open
        self.stay_ids: set[int] = set()  # photos of the catalog that aren't for the copy: gone from the drive, left out or private
        self.private: list[str] = []   # folders that stay here: private ones, and work inside another folder (labels.py)
        self.loud: dict[str, int] = {}  # folders the app never looks in -> photos and videos inside
        self.labels: dict[str, dict] = {}  # label (ownfolders.py) -> what of the library has it
        self.apart: set[int] = set()   # ...the ones in stay_ids because of their label

    def total(self, group: str) -> int:
        return sum(i[2] for i in self.items if i[3] == group)


def _list(folder: str) -> list[os.DirEntry]:
    with os.scandir(folder) as it:
        return sorted(it, key=lambda e: e.name.lower())


def _is_dir(e: os.DirEntry) -> bool:
    """A real folder: a link or a junction could lead anywhere, or round in a circle."""
    return e.is_dir(follow_symlinks=False) and not getattr(e, "is_junction", lambda: False)()


def make_plan(lib: Library, include_archive: bool = False, extras: list[str] | tuple = (), look: bool = False,
              check=lambda: None, only: set[str] | None = None, going: set[str] | None = None, keep: list[str] | tuple = ()) -> Plan:
    """What the copy will hold. look=True also measures everything else on the drive, for the page to offer.
    only: just these photos and the files that belong to them (an update, clone_update.py).
    going: only the folders with these labels (ownfolders.py); None is all of them. keep: what else stays here (KEEPABLE)."""
    p = Plan()
    root = lib.drive_root
    norm = os.path.normcase
    c = lib.conn()
    folders: dict[str, list] = {}
    catalogued, seen = set(), set()  # seen: planned already, or never offered as another file
    is_private = labels.private_check(lib)
    archive.ensure_schema(c)
    places = ownfolders.Places(lib)
    label_of: dict[str, str] = {}  # path -> label
    apart: dict[str, list[str]] = {}  # folder -> names of the photos in it whose label doesn't go
    stays: set[str] = set()  # what the app made of photos that stay here: previews, by path
    shown: set[str] = set()  # ...and of the ones that go
    ids: set[int] = set()    # photos the copy may have
    for r in c.execute("SELECT id, path, folder, filename, kind, status, thumb, archived_from FROM photos ORDER BY path"):
        # missing: not family files any more as far as the app knows; offered if they're back (never the private ones)
        if r["status"] == "missing" or is_private(r["path"]) or (r["archived_from"] and is_private(r["archived_from"])):
            p.stay_ids.add(r["id"])
            if r["thumb"]:
                stays.add(norm(f"{drives.LIB_DIR}/{r['thumb']}"))
            if r["status"] == "archived":
                seen.add(norm(r["path"]))
            continue
        label = label_of[r["path"]] = places.of_photo(r["id"], r["folder"], r["archived_from"])
        if not places.goes(r["id"], r["folder"], r["archived_from"], going):
            p.stay_ids.add(r["id"])
            p.apart.add(r["id"])
            if r["thumb"]:
                stays.add(norm(f"{drives.LIB_DIR}/{r['thumb']}"))
            seen.add(norm(r["path"]))  # a ticked folder around it doesn't bring it either
            apart.setdefault(r["folder"], []).append(r["filename"])
            continue
        catalogued.add(norm(r["path"]))
        if r["status"] == "archived":
            seen.add(norm(r["path"]))
            if not include_archive:
                p.stay_ids.add(r["id"])
                if r["thumb"]:
                    stays.add(norm(f"{drives.LIB_DIR}/{r['thumb']}"))
                continue
        ids.add(r["id"])
        if r["thumb"]:
            shown.add(norm(f"{drives.LIB_DIR}/{r['thumb']}"))
        if only is not None and r["path"] not in only:
            continue
        folders.setdefault(r["folder"], []).append(r)

    def add(e, rel, size, group, label=None, kind=None):
        p.items.append((e, rel.replace("/", os.sep), size, group))
        seen.add(norm(rel))
        if label:
            n = p.labels.setdefault(label, {"files": 0, "documents": 0, "bytes": 0, "big": 0, "archived": 0, "archived_bytes": 0, "archived_big": 0})
            was = "archived_" if group == "archive" else ""
            n[was + "bytes"] += size
            n[was + "big"] += size > FAT_MAX
            if kind:
                n["archived" if was else "documents" if kind == "document" else "files"] += 1

    # 1. the photos, videos and documents in the catalog, with the files that belong to them
    for folder, rows in folders.items():
        check()
        p.known.update(r["path"] for r in rows)
        if any(x.lower() in SKIP_DIRS - {drives.LIB_DIR.lower()} for x in folder.split("/")):
            continue
        abs_dir = lib.abs_path(folder) if folder else root
        try:
            here = {norm(e.name): e for e in _list(abs_dir)}
        except (FileNotFoundError, NotADirectoryError):
            p.gone += [r["path"] for r in rows]
            continue
        except OSError as ex:
            p.errors += [(r["path"], diag.plain(ex)) for r in rows]
            continue
        want: dict[str, tuple[str, str]] = {}  # names of files that belong to a photo here -> its group and label
        for r in rows:
            group = "archive" if r["status"] == "archived" else "family"
            e = here.get(norm(r["filename"]))
            if e is None or not e.is_file():
                p.gone.append(r["path"])
                continue
            if not folder and is_start_here(e.path):
                continue
            try:
                size = e.stat().st_size
            except OSError as ex:
                p.errors.append((r["path"], diag.plain(ex)))
                continue
            label = label_of[r["path"]]
            add(e.path, r["path"], size, group, label, r["kind"])
            if group == "archive":
                p.archived += 1
            elif r["kind"] in p.kinds:
                p.kinds[r["kind"]] += 1
            if r["kind"] == "document":
                continue
            for n in _beside(r["filename"]):
                if want.get(n, ("",))[0] != "family":
                    want[n] = (group, label)
        if safety.breaks(folder) == "a DVD" and any(r["kind"] == "video" for r in rows):  # its menus and lists too, or it plays nowhere
            want.update({n.lower(): want.get(n.lower(), ("family", label_of[rows[0]["path"]])) for n in (e.name for e in here.values())})
        for e in here.values():
            rel = f"{folder}/{e.name}" if folder else e.name
            if e.name.lower() not in want or norm(rel) in catalogued or not e.is_file(follow_symlinks=False):
                continue
            try:
                add(e.path, rel, e.stat().st_size, *want[e.name.lower()])
            except OSError as ex:
                p.errors.append((rel, diag.plain(ex)))

    if only is not None:
        _still_here(lib)
        return p

    for folder, names in apart.items():  # what belongs to a photo that stays, stays (unless a photo that goes has it too)
        seen.update(norm(f"{folder}/{n}" if folder else n) for name in names for n in _beside(name))

    stays -= shown

    # 2. the app, at the top of the copy
    apps = _apps_for_copy(lib)
    for exe, name in apps:
        try:
            p.items.append((exe, name, os.path.getsize(exe), "app"))
        except OSError as ex:
            p.errors.append((name, diag.plain(ex)))

    # 3. previews, faces and tag files (the catalog itself comes last, see Cloner._catalog)
    for d, dirs, files in os.walk(lib.lib_dir):
        check()
        top = _norm(d) == _norm(lib.lib_dir)
        if top:
            dirs[:] = [x for x in dirs if x.lower() not in LIB_SKIP or (x.lower() == "archive" and include_archive)]
        dirs.sort(key=str.lower)
        inside = os.path.relpath(d, lib.lib_dir).replace(os.sep, "/")
        group = "archive" if inside.split("/")[0].lower() == "archive" else "library"
        for f in sorted(files, key=str.lower):
            low = f.lower()
            if low in SKIP_FILES or low.endswith((PART, ".sqlite-wal", ".sqlite-shm")):
                continue
            if top and (low in CATALOG_FILES or low.startswith(("catalog.sqlite", ".tmp-")) or (
                    low == portable.INFO and _app_exe())):  # it says which version is on this drive
                continue
            if inside.split("/")[0].lower() == "claude-tags" or top and low == "known-places.json":
                continue  # they name photos and places that stay here or were deleted (_catalog writes what goes)
            if "speech" in keep and inside.split("/")[0].lower() == "transcripts":
                continue
            rel = f"{drives.LIB_DIR}/{f}" if top else f"{drives.LIB_DIR}/{inside}/{f}"
            if norm(rel) in seen or norm(rel) in stays or low == "stories.json" and top:  # the copy gets its own (Cloner._catalog)
                continue
            if going is not None and group == "archive" and not ownfolders.goes(places.label(inside.partition("/")[2]), going):
                continue
            of = _made_for(inside, f)
            if of is not None and of not in ids:  # stays here, or was deleted
                continue
            try:
                add(os.path.join(d, f), rel, os.path.getsize(os.path.join(d, f)), group)
            except OSError as ex:
                p.errors.append((rel, diag.plain(ex)))

    # 4. everything else on the drive: only what the person picked, or measured for the page
    if look or extras:
        _others(p, lib, seen, set(extras), look, check, is_private, places, going)
    _still_here(lib)
    return p


def _beside(filename: str) -> set[str]:
    """Names, in lower case, of the files that may belong to this photo."""
    stem = os.path.splitext(filename)[0]
    names = {x + ext for x in (filename.lower(), stem.lower()) for ext in SIDECAR_EXTS}
    if livephotos._orig_stem(stem):  # IMG_O1.AAE: the iPhone's recipe for the unedited photo
        names.add(livephotos._orig_stem(stem).lower() + ".aae")
    return names


def _names_left(rejected: str, known: set[str]) -> str | None:
    """The people a face isn't (faces.rejected), without the ones nobody on the copy knows."""
    return "\n".join(n for n in rejected.split("\n") if n.lower() in known) or None


def _names_a_pet(tag) -> bool:
    """In a tag file (docs/claude-tags-format.md)."""
    return isinstance(tag, dict) and str(tag.get("group") or "").strip().lower() == "pets"


def _still_here(lib: Library) -> None:
    if not os.path.isdir(lib.drive_root) or not os.path.isdir(lib.lib_dir):  # unplugged: "not there" would mean nothing
        raise CantClone("The drive with your photos isn't connected any more. Plug it back in and try again.")


def _made_for(inside: str, name: str) -> int | None:
    """The photo a transcript ("Beach [12].srt") or a Live Photo's cached clip ("12-3456-789.mp4") was made for."""
    m = re.search(r"\[(\d+)\]\.srt$", name) if inside == "transcripts" else re.match(r"(\d+)-", name) if inside == "live" else None
    return int(m.group(1)) if m else None


def _apps_for_copy(lib: Library) -> list[tuple[str, str]]:
    """The app files for the top of the copy, and their names there: the ones on this drive (for other kinds of computers too)
    and this running app, last."""
    own = portable.exe_name()
    out = [(on, os.path.basename(on)) for on in portable.apps_on(lib.drive_root)]
    exe = _app_exe()
    if exe:
        out = [x for x in out if portable.kind_of(x[1]) != portable.kind_of(own)] + [(exe, own)]
    return out


def _others(p: Plan, lib: Library, seen: set, extras: set, look: bool, check, is_private, places, going) -> None:
    root = lib.drive_root
    said = labels.read(lib)
    own = portable.is_system_drive(root) and sys.platform == "win32"
    family = {i[1].split(os.sep)[0] if os.sep in i[1] else LOOSE for i in p.items if i[3] == "family"}

    def note(name, e, rel):
        low = e.name.lower()
        if low in SYSTEM_FILES or low.startswith(("._", "ntuser.dat")) or low.endswith(PART):
            return
        if name == LOOSE and (low in APP_FILES or low.startswith("dumpstack.log") or is_start_here(e.path)):
            return
        if os.path.normcase(rel) in seen or not e.is_file(follow_symlinks=False):
            return
        size = e.stat().st_size
        o = p.others.setdefault(name, {"name": name, "files": 0, "bytes": 0, "media": 0, "big": 0, "labels": {},
                                       "in_library": name in family, "work": said.get(name) == "work"})
        its = o["labels"].setdefault(places.label(rel.rpartition("/")[0]), {"files": 0, "bytes": 0, "media": 0, "big": 0})
        for n in (o, its):
            n["files"] += 1
            n["bytes"] += size
            n["big"] += size > FAT_MAX
            n["media"] += _is_media(e.name, size)
        if name in extras:
            p.items.append((e.path, rel.replace("/", os.sep), size, f"other:{name}"))

    def loud(e, rel, top):
        """A folder that's skipped by its name: say so if there are photos in it."""
        low = e.name.lower()
        if low in QUIET_DOT or low.startswith("$") or not (low in LOUD or low.startswith(".")) or (top and low == "windows"):
            return
        n = 0
        for d, dirs, files in os.walk(e.path):
            check()
            for f in files:
                try:
                    n += _is_media(f, os.path.getsize(os.path.join(d, f)))
                except OSError:
                    pass
        if n:
            p.loud[rel] = n

    def walk(name, start):
        stack = [start]
        while stack:
            check()
            rel_dir = stack.pop()
            if is_private(rel_dir) or (rel_dir != start and said.get(rel_dir) == "work"):  # never part of a folder that was ticked
                p.private.append(rel_dir)
                continue
            taken = ownfolders.goes(places.label(rel_dir), going)  # else its files stay, whatever was ticked around it
            try:
                entries = _list(lib.abs_path(rel_dir))
            except OSError as ex:
                p.closed.append(rel_dir)
                if name in extras:
                    p.errors.append((rel_dir, diag.plain(ex)))
                continue
            for e in entries:
                rel = f"{rel_dir}/{e.name}"
                try:
                    if _is_dir(e):
                        if e.name.lower() not in SYSTEM_DIRS and not e.name.startswith((".", "$")) \
                                and not _inside(e.path, lib.lib_dir):
                            stack.append(rel)
                        elif not _inside(e.path, lib.lib_dir):
                            loud(e, rel, False)
                    elif taken:
                        note(name, e, rel)
                except OSError as ex:
                    if name in extras:
                        p.errors.append((rel, diag.plain(ex)))

    found = set()
    for e in _list(root):
        low = e.name.lower()
        try:
            if _is_dir(e):
                if low in SYSTEM_TOP or low.startswith((".", "$")) or (own and low == "users") or _inside(e.path, lib.lib_dir):
                    if look and not own and not _inside(e.path, lib.lib_dir):
                        loud(e, e.name, True)
                    continue
                if is_private(e.name):
                    p.private.append(e.name)
                    continue
                found.add(e.name)
                if look or e.name in extras:
                    walk(e.name, e.name)
            elif (look or LOOSE in extras) and ownfolders.goes(places.label(""), going):
                note(LOOSE, e, e.name)
        except OSError as ex:
            if e.name in extras or LOOSE in extras:
                p.errors.append((e.name, diag.plain(ex)))
    lost = extras - found - {LOOSE}
    if lost:
        raise CantClone(f"“{sorted(lost)[0]}” can't be copied from this drive. Look again and check what's ticked.")


def _is_media(name: str, size: int) -> bool:
    return size >= MIN_PHOTO_BYTES and (metadata.kind_for(name) in ("photo", "video")
                                        or os.path.splitext(name)[1].lower() in OLD_MEDIA)


def _left(p: Plan, extras=()) -> dict:
    """What stays behind, for the page: before the copy and on its finish screen."""
    return {"others": sorted((o for o in p.others.values() if o["name"] not in extras),
                             key=lambda o: (o["name"] == LOOSE, o["name"].lower())),
            "private": sorted(p.private, key=str.lower)[:50], "closed": p.closed[:50], "closed_count": len(p.closed),
            "loud": [{"path": k, "media": n} for k, n in sorted(p.loud.items())[:50]]}


# ------------------------------------------------------------------ measuring, for the page
class Survey:
    """Measures the copy in the background: what the library holds, and what else is on the drive. A big drive
    takes a while to go through, so the page shows it when it's ready. Only reads, and gives up when nobody
    is looking at the page any more."""

    FRESH = 60    # seconds a finished measurement is shown again without a new one
    AWAY = 15

    def __init__(self, lib: Library):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.state = "working"
        self.result: dict | None = None
        self.wanted = self.finished = time.monotonic()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _check(self) -> None:
        if self.stop.is_set() or time.monotonic() - self.wanted > self.AWAY:
            raise jobs.Stopped()

    def _run(self) -> None:
        try:
            self.result = _measured(self.lib, make_plan(self.lib, include_archive=True, look=True, check=self._check))
            self.state = "done"
        except jobs.Stopped:
            self.state = "stopped"
        except Exception as e:  # noqa: BLE001 - the page falls back on the catalog's own numbers
            diag.record("Measuring the drive for a copy", e)
            self.state = "failed"
        finally:
            self.finished = time.monotonic()
            self.lib.close()


def _measured(lib: Library, p: Plan) -> dict:
    big = {"family": 0, "archive": 0}
    for i in p.items:
        if i[2] > FAT_MAX:
            big["archive" if i[3] == "archive" else "family"] += 1
    return {"files": p.kinds["photo"] + p.kinds["video"], "documents": p.kinds["document"],
            "bytes": p.total("family") + p.total("library") + p.total("app") + os.path.getsize(lib.db_path),
            "archived": p.archived, "archived_bytes": p.total("archive"), "big": big["family"],
            "archived_big": big["archive"], "gone": len(p.gone), **_left(p),
            # each label by itself, for the ticks: "rest" is the app and the previews, which any copy has
            **_by_label(lib, p.labels), "rest": p.total("library") + p.total("app") + os.path.getsize(lib.db_path)}


def _by_label(lib: Library, n: dict[str, dict]) -> dict:
    """`labels`: the ticks. `groups`: what to add up for them, because a folder with two labels goes along once."""
    keys = ("files", "documents", "bytes", "big", "archived", "archived_bytes", "archived_big")
    groups = [{"labels": ownfolders.parts(k), **{x: v.get(x, 0) for x in keys}} for k, v in n.items()]
    return {"labels": [{"name": x, **{k: sum(g[k] for g in groups if x in g["labels"]) for k in keys}} for x in ownfolders.used(lib)],
            "groups": groups}


def _catalog_by_label(lib: Library) -> dict[str, dict]:
    """The same numbers from the catalog, until the drive is measured."""
    places, out = ownfolders.Places(lib), {}
    if not places.rows:
        return out
    for r in lib.conn().execute("SELECT id, folder, kind, status, archived_from, COALESCE(size, 0) size FROM photos WHERE status!='missing'"):
        n = out.setdefault(places.of_photo(r["id"], r["folder"], r["archived_from"]), Counter())
        old = r["status"] == "archived"
        n["archived" if old else "documents" if r["kind"] == "document" else "files"] += 1
        n["archived_bytes" if old else "bytes"] += r["size"]
    return out


_survey: Survey | None = None
_survey_lock = threading.Lock()


def estimate(lib: Library, again: bool = False) -> dict:
    """What the copy will hold: measured from the files themselves, with the catalog's own numbers until that's done
    ("measuring"). again=True measures afresh."""
    global _survey
    with _survey_lock:
        s = _survey
        if s is None or s.lib.lib_dir != lib.lib_dir or s.state == "stopped" or (
                s.state != "working" and (again or (s.result and [x["name"] for x in s.result["labels"]] != ownfolders.used(lib)) or time.monotonic() - s.finished > Survey.FRESH)):
            if s:
                s.stop.set()
            s = _survey = Survey(lib)
            s.thread.start()
        s.wanted = time.monotonic()
    if s.state == "done" and s.result and [x["name"] for x in s.result["labels"]] == ownfolders.used(lib):
        return {**s.result, "measuring": False, "failed": False}
    c = lib.conn()
    n = {r["k"]: r for r in c.execute(
        "SELECT CASE WHEN status='archived' THEN 'archived' ELSE kind END k, COUNT(*) n, COALESCE(SUM(size),0) b"
        " FROM photos WHERE status!='missing' GROUP BY k")}
    of = lambda k, f: n[k][f] if k in n else 0  # noqa: E731
    return {"files": of("photo", "n") + of("video", "n"), "documents": of("document", "n"),
            "bytes": of("photo", "b") + of("video", "b") + of("document", "b"), "archived": of("archived", "n"),
            "archived_bytes": of("archived", "b"), "big": 0, "archived_big": 0, "gone": 0, "others": [],
            "private": [], "closed": [], "closed_count": 0, "loud": [], **_by_label(lib, _catalog_by_label(lib)), "rest": 0,
            "measuring": s.state != "failed", "failed": s.state == "failed"}


def forget_estimate() -> None:
    """The copy itself measures again: don't read the drive twice at once."""
    global _survey
    with _survey_lock:
        if _survey:
            _survey.stop.set()
            _survey = None


THEIRS = "Another file with this name is on that drive already, and it was left as it was. Rename or move that one, then try again."


class Cloner:
    def __init__(self, lib: Library, target: dict, include_archive: bool = False, extras: list[str] | tuple = (),
                 name: str = "", note: str = "", going: list[str] | None = None, keep: list[str] | None = None):
        self.going = None if going is None else sorted({str(x) for x in going})  # the labels that go along (ownfolders.py); None: all
        if keep is None:  # nobody said: as the copy was begun
            keep = (target.get("resume_with") or {}).get("kept_back")
        self.keep = kept_back(keep)  # what stays here although its photos go
        self.name, self.note = name.strip()[:80], note.strip()[:600]  # for whoever gets it: the library's name, a few words
        self.lib = lib
        self.target = target
        self.root = target["root"]
        self.include_archive = bool(include_archive)
        self.extras = sorted({str(x) for x in extras})
        self.dest_lib = os.path.join(self.root, drives.LIB_DIR)
        self.stop = threading.Event()
        self.ctl = jobs.Job("clone", f"Copying Drive to {target.get('label') or target.get('letter') or 'the new drive'}",
                            stop=self.stop, unit="bytes", light=True)
        self.resuming = False
        self.app_theirs = False
        self.wrote: dict[str, float] = {}  # files an earlier or this run put on the copy: path -> file time
        self.begun: set[str] = set()       # files it started on, which a power cut may have left half
        self.digests: dict[str, str] = {}  # ...and what was read here when each was copied (_digest)
        self.result = {"target": target.get("letter") or self.root, "label": target.get("label") or "",
                       "volume_id": target.get("volume_id"), "in_folder": target.get("in_folder"), "include_archive": self.include_archive, "extras": self.extras, "labels": self.going, "kept_back": self.keep,
                       "copied": 0, "already": 0, "skipped": [], "errors": [], "app_copied": False, "finished": False,
                       "phase": "copy", "checked": 0, "recopied": 0, "bad": [], "bad_count": 0,
                       "missing": 0, "gone": 0, "app": None, "left": None, "photos": 0, "people": 0}
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Cloner":
        forget_estimate()
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.ctl.state in ACTIVE

    def status(self) -> dict:
        return {**self.ctl.status(), **self.result}

    def _note(self, key: str, path: str, msg: str) -> None:
        if len(self.result[key]) < 200:
            self.result[key].append({"path": path.replace(os.sep, "/"), "error": msg})

    def _miss(self, key: str, path: str, msg: str) -> None:
        """A file that belongs on the copy and isn't there."""
        self.result["missing"] += 1
        self._note(key, path, msg)

    # ---- the work
    def _run(self) -> None:
        state = "done"
        try:
            with jobs.awake():
                self._clone()
            if self.stop.is_set():
                state = "stopped"
        except jobs.Stopped:
            state = "stopped"
        except Exception as e:  # noqa: BLE001
            self.result["error_id"] = diag.record("Copying the drive for family", e)
            self._note("errors", "", str(e) if isinstance(e, CantClone) else diag.plain(e))
            state = "failed"
        finally:
            detail = self._summary(state)
            self.ctl.finish(state, detail)

    def _summary(self, state: str) -> str:
        r = self.result
        where = r["label"] or r["target"]
        if state == "done" and r["missing"] and not r.get("without"):
            n = r["missing"]
            return f"{diag.n_of(n, 'file')} {'is' if n == 1 else 'are'} missing from the copy on {where}. Open Copy drive to try again."
        if state == "done":
            return f"The copy on {where} is ready to hand down."
        if state == "stopped":
            return "Stopped. Start again with the same drive to pick up where it left off."
        return "The copy didn't finish."

    def _clone(self) -> None:
        job = self.ctl
        job.progress(0, 0, "Measuring what to copy…")
        plan = make_plan(self.lib, self.include_archive, self.extras, look=True, check=job.check, going=self._going(), keep=self.keep)
        self.result["left"] = {**_left(plan, self.extras), "apart": len(plan.apart),
                               "labels": [x for x in ownfolders.used(self.lib) if self.going is not None and x not in self.going]}
        items = plan.items
        self.resuming = _resumable(self.target, self.lib)
        if not self.resuming and _empty_library(self.target):
            self.resuming = True  # its own (empty) library files make way
            shutil.rmtree(os.path.join(self.dest_lib, "snapshots"), ignore_errors=True)
        if self.resuming:
            self._read_wrote()
        total = sum(i[2] for i in items)
        need = os.path.getsize(self.lib.db_path) + sum(s for src, rel, s, g in items if not self._already(src, rel, s))
        free = shutil.disk_usage(os.path.dirname(self.root) if self.target.get("in_folder") else self.root).free
        if need + HEADROOM > free:
            raise CantClone(f"The drive needs {_gb(need + HEADROOM)} free and has {_gb(free)}. Select a bigger drive, "
                            "or leave out archived photos or other folders.")
        os.makedirs(self.dest_lib, exist_ok=True)
        paths.write_json(os.path.join(self.dest_lib, IN_PROGRESS),
                         {"source": self.lib.info.get("id"), "started": now(), "include_archive": self.include_archive,
                          "extras": self.extras, "labels": self.going, "kept_back": self.keep, "in_folder": bool(self.target.get("in_folder"))})
        for rel, msg in plan.errors:
            self._miss("errors", rel, msg)
        self.result["gone"] = len(plan.gone)
        if not plan.errors:  # only when everything here could be read: "not in the plan" is then sure
            self._take_off({rel for src, rel, s, g in items})
        job.progress(0, total, "Copying photos and videos…")
        good = self._check_copy(self._copy_all(items))
        job.check()
        job.progress(job.done, detail="Copying names, tags and stories…")
        self.good = good
        self._catalog(good, plan)
        self.result["finished"] = not self.result["missing"]

    def _going(self) -> set[str] | None:
        return None if self.going is None else set(self.going)

    def _copy_all(self, items: list) -> list[tuple[str, str, bool]]:
        """Copy the files that aren't there yet. Returns (source, path on the copy, ours to replace) for every file
        the check reads back."""
        job = self.ctl
        done = 0
        placed = []
        with self._wrote_log() as log:
            for src, rel, size, group in items:
                job.check()
                dst = os.path.join(self.root, rel)
                ours = self._ours(rel)
                if os.path.exists(dst) and (not ours or self._already(src, rel, size)):
                    if self._already(src, rel, size):
                        self.result["already"] += 1
                        placed.append((src, rel, ours))
                        self._has_app(group, rel)
                    elif group == "app":  # an app is there: fine for whoever gets the drive
                        self.result["app"], self.app_theirs = rel, True
                    else:
                        self._miss("skipped", rel, THEIRS)
                    done += size
                    job.progress(done)
                    continue
                if size > FAT_MAX and _small_files(self.target):
                    self._miss("errors", rel, "This drive can't hold files over 4 GB.")
                    done += size
                    job.progress(done)
                    continue
                log.write(json.dumps([rel.replace(os.sep, "/"), None]) + "\n")
                log.flush()
                try:
                    end = self._copy(src, dst, done, rel)
                except OSError as e:
                    if not os.path.isdir(self.dest_lib):
                        raise CantClone("The drive the copy goes to was unplugged. Plug it back in and start again "
                                        "with the same drive.") from e
                    if not os.path.isdir(self.lib.lib_dir) or not os.path.isdir(self.lib.drive_root):
                        raise CantClone("The drive with your photos was unplugged. Plug it back in and start again "
                                        "with the same drive.") from e
                    self._miss("errors", rel, diag.plain(e))
                    done += size
                    job.progress(done)
                    continue
                done = end
                self._log(log, rel)
                self.result["copied"] += 1
                placed.append((src, rel, True))
                self._has_app(group, rel)
                self.result["app_copied"] = self.result["app_copied"] or group == "app"
        return placed

    def _wrote_log(self):
        return open(os.path.join(self.dest_lib, WROTE), "a", encoding="utf-8")

    def _has_app(self, group: str, rel: str) -> None:
        if group == "app":
            self.result["app"] = rel

    # ---- which files on the copy are ours
    def _read_wrote(self) -> None:
        try:
            with open(os.path.join(self.dest_lib, WROTE), encoding="utf-8") as f:
                for line in f:
                    try:
                        rel, at, *digest = json.loads(line)
                        rel = str(rel).replace("/", os.sep)
                        if at is None:
                            self.begun.add(rel)
                            continue
                        self.wrote[rel] = float(at)
                        if digest and digest[0]:
                            self.digests[rel] = str(digest[0])
                        else:
                            self.digests.pop(rel, None)
                    except (ValueError, TypeError):  # the last line of a copy that was cut off
                        continue
        except (OSError, UnicodeDecodeError):
            pass

    def _log(self, log, rel: str) -> None:
        try:
            at = os.path.getmtime(os.path.join(self.root, rel))
        except OSError:
            return
        self.wrote[rel] = at
        log.write(json.dumps([rel.replace(os.sep, "/"), at, self.digests.get(rel)]) + "\n")
        log.flush()

    def _ours(self, rel: str) -> bool:
        """Did this copy put the file there? Only then may it be replaced or taken off. A file somebody changed or
        swapped since has another time, and is theirs."""
        if self.resuming and rel.split(os.sep)[0] == drives.LIB_DIR:
            return True  # the copy's own previews and tag files
        if rel not in self.wrote:
            return False
        try:
            return abs(os.path.getmtime(os.path.join(self.root, rel)) - self.wrote[rel]) < 3
        except OSError:
            return True  # not there: free to write

    def _cut_off(self, rel: str) -> bool:
        """A file that was all there, but not yet written down as ours, when the power went. It didn't exist before (`_copy_all`)."""
        try:
            return rel in self.begun and rel not in self.wrote and os.path.getsize(os.path.join(self.root, rel)) == os.path.getsize(self.lib.abs_path(rel.replace(os.sep, "/")))
        except OSError:
            return False

    def _take_off(self, planned: set[str]) -> None:
        """Files an earlier run put on the copy that don't belong to it any more: hidden, archived, moved or
        deleted here since, or in a folder that was ticked then and isn't now."""
        for rel in sorted((set(self.wrote) | self.begun) - planned):
            dst = os.path.join(self.root, rel)
            part = os.path.isfile(_long(dst + PART))
            if part:
                _remove(_long(dst + PART))
            if part or ((self._ours(rel) or self._cut_off(rel)) and os.path.isfile(dst)):
                if os.path.isfile(dst):
                    _remove(dst)
                d = os.path.dirname(rel)
                while d:  # and the folders that leaves empty
                    try:
                        os.rmdir(os.path.join(self.root, d))
                    except OSError:
                        break
                    d = os.path.dirname(d)

    # ---- reading the copy back
    def _check_copy(self, placed: list[tuple[str, str, bool]]) -> set[str]:
        """Compare every file on the copy with what it should be, and copy again the ones that don't match.
        Returns the paths (as the catalog writes them) of the files that are right."""
        good = set()
        sizes = [self._size(rel) for src, rel, mine in placed]
        self.result["phase"] = "check"
        self.result["to_check"] = len(placed)
        self.ctl.progress(0, sum(sizes), "Checking the copy…")
        done = 0
        for n, (src, rel, mine) in enumerate(placed, 1):
            self.ctl.check()
            if not self._matches(src, rel, done):
                if not os.path.isdir(self.dest_lib):
                    raise CantClone("The drive was unplugged while the copy was being checked. Plug it back in and "
                                    "start again with the same drive.")
                if self._fix(src, rel, mine):
                    good.add(rel.replace(os.sep, "/"))
            else:
                good.add(rel.replace(os.sep, "/"))
            self.result["checked"] = n
            done += sizes[n - 1]
            self.ctl.progress(done, detail=rel.replace(os.sep, "/"))
        return good

    def _size(self, rel: str) -> int:
        try:
            return os.path.getsize(os.path.join(self.root, rel))
        except OSError:
            return 0

    def _digest(self, path: str, done: int | None = None, rel: str = "") -> str:
        """A fingerprint of the whole file, read from start to end."""
        h = hashlib.blake2b(digest_size=16)
        with open(_long(path), "rb") as f:
            while True:
                buf = f.read(CHUNK)
                if not buf:
                    return h.hexdigest()
                h.update(buf)
                if done is not None:
                    done += len(buf)
                    self.ctl.progress(done, detail=rel.replace(os.sep, "/"))
                self.ctl.check()

    def _matches(self, src: str, rel: str, done: int | None = None) -> bool:
        dst = os.path.join(self.root, rel)
        try:
            size = os.path.getsize(dst)
        except OSError:
            return False
        if self._cache(rel):  # a snapshot of a cache: never the same bytes as the file it came from
            return size > 0
        try:
            _forget_cached(dst)  # read it from the drive, not from what Windows remembers of it
            got = self._digest(dst, done, rel)
        except OSError:
            return False
        if self.digests.get(rel) == got:
            return True
        try:  # there already, or changed here since it was copied: the file here decides
            return size == os.path.getsize(src) and got == self._digest(src)
        except FileNotFoundError:  # moved or deleted here since it was copied: nothing to compare with
            return rel not in self.digests
        except OSError:
            return False

    def _fix(self, src: str, rel: str, mine: bool) -> bool:
        """A file on the copy that doesn't match. Only one this copy wrote may be replaced; any other could be theirs."""
        if not mine:
            self._miss("skipped", rel, THEIRS)
            return False
        dst = os.path.join(self.root, rel)
        why = "It didn't match the original, even after copying it again."
        try:
            self._copy(src, dst, 0, rel, report=False)  # replaces our own file only once the new one is complete
            if self._matches(src, rel):
                self.result["recopied"] += 1
                return True
        except OSError as e:
            why = diag.plain(e)
        try:  # never hand down a damaged photo as if it were fine
            _remove(dst)
        except OSError:
            pass
        if rel == self.result["app"]:
            self.result["app"] = None
        self.result["bad_count"] += 1
        self._miss("bad", rel, why)
        return False

    def _already(self, src: str, rel: str, size: int) -> bool:
        dst = os.path.join(self.root, rel)
        try:
            if self._cache(rel):  # a snapshot, sized differently from the file it came from: is it the latest?
                newest = [os.path.getmtime(x) for x in (src, src + "-wal") if os.path.exists(x) and os.path.getsize(x)]
                return self.resuming and os.path.getmtime(dst) >= max(newest, default=0)
            return os.path.getsize(dst) == size
        except OSError:
            return False

    @staticmethod
    def _cache(rel: str) -> bool:
        """One of the app's own databases (previews, faces), copied as a snapshot."""
        return rel.lower().endswith(".sqlite") and rel.split(os.sep)[0] == drives.LIB_DIR

    def _copy(self, src: str, dst: str, done: int, rel: str, report: bool = True) -> int:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        part = _long(dst + PART)
        dst = _long(dst)
        digest = hashlib.blake2b(digest_size=16)
        try:
            if self._cache(rel):  # the app's caches: a consistent snapshot, even while they're in use
                _snapshot(src, part)
                os.replace(part, dst)
                done += os.path.getsize(src)
                if report:
                    self.ctl.progress(done, detail=rel.replace(os.sep, "/"))
                return done
            with open(_long(src), "rb") as fi, open(part, "wb") as fo:
                while True:
                    buf = fi.read(CHUNK)
                    if not buf:
                        break
                    fo.write(buf)
                    digest.update(buf)
                    done += len(buf)
                    if report:
                        self.ctl.progress(done, detail=rel.replace(os.sep, "/"))
                    if not self.ctl.checkpoint():
                        raise jobs.Stopped()
                fo.flush()
                if fo.tell() >= SYNC_OVER:  # really on the drive before it's read back; too slow for every small preview
                    platforms.to_drive(fo.fileno())
            try:
                shutil.copystat(_long(src), part)
            except OSError:  # a date the other drive can't hold (before 1980): the photo itself is all there
                pass
            if os.path.exists(dst):  # only ever one of ours
                _remove(dst)
            os.replace(part, dst)
            self.digests[rel] = digest.hexdigest()
        finally:
            if os.path.exists(part):
                try:
                    os.remove(part)
                except OSError:
                    pass
        return done

    def _forget_left(self, out: sqlite3.Connection, left: list) -> None:
        """The photos that stay here leave the copy's catalog, with what is only about them: words, tags, their events' names,
        where they were, and which folders of this drive were left out."""
        out.execute("CREATE TEMP TABLE staying (id INTEGER PRIMARY KEY, path TEXT, ev INTEGER)")
        out.executemany("INSERT INTO staying VALUES (?,?,?)", [(i, path, ev) for i, path, status, ev in left])
        out.execute("CREATE TEMP TABLE staying_tags AS SELECT DISTINCT tag_id FROM photo_tags WHERE photo_id IN (SELECT id FROM staying)")
        is_private = labels.private_check(self.lib)
        on: dict[str, bool] = {}  # who is on photos that stay -> on a private one?
        for path, name in out.execute("SELECT s.path, t.name FROM staying s JOIN photo_tags pt ON pt.photo_id=s.id JOIN tags t ON t.id=pt.tag_id"
                                      " WHERE t.grp='People' AND pt.status!='rejected'"):
            on[name] = on.get(name, False) or is_private(path)
        for t in vault._photo_tables(out):
            out.execute(f'DELETE FROM "{t}" WHERE photo_id IN (SELECT id FROM staying)')
        out.execute("DELETE FROM stories WHERE target='photo' AND target_key IN (SELECT path FROM staying)")
        out.execute("DELETE FROM photos WHERE id IN (SELECT id FROM staying)")
        out.execute("DELETE FROM tags WHERE id IN (SELECT tag_id FROM staying_tags) AND id NOT IN (SELECT tag_id FROM photo_tags)")
        empty = "SELECT ev FROM staying WHERE ev IS NOT NULL AND ev NOT IN (SELECT event_id FROM photos WHERE event_id IS NOT NULL)"
        out.execute(f"DELETE FROM stories WHERE target='event' AND CAST(target_key AS INTEGER) IN ({empty})")
        out.execute(f"DELETE FROM events WHERE id IN ({empty})")
        self._forget_people(out, on)
        out.execute("DROP TABLE staying_tags")
        out.execute("DROP TABLE staying")
        out.execute("DELETE FROM meta WHERE key IN (?,?)", (labels.KEY, labels.CHECKED))
        out.execute("DELETE FROM meta WHERE key IN (?,?)", (labels.UNTICKED, labels.NEXT))
        if out.execute("SELECT 1 FROM sqlite_master WHERE name='own_folders'").fetchone():  # labels of folders that aren't in the library name them
            is_outside, is_private = labels.outside(self.lib), labels.private_check(self.lib)
            out.executemany("DELETE FROM own_folders WHERE path=?", [(p,) for (p,) in out.execute("SELECT path FROM own_folders").fetchall()
                                                                    if is_outside(p + "/x") and (is_private(p) or p.split("/")[0] not in self.extras)])
        out.execute("DELETE FROM meta WHERE key=?", (copycheck.GO_ON,))
        if out.execute("SELECT 1 FROM sqlite_master WHERE name='kept_out'").fetchone():  # only what came along with a ticked folder
            out.executemany("DELETE FROM kept_out WHERE path=?",
                            [(p,) for (p,) in out.execute("SELECT path FROM kept_out").fetchall() if p.split("/")[0] not in self.extras])
        picked = scanner.picked_folders(self.lib)
        said = labels.read(self.lib)
        # these came along with a folder that was ticked, and stay out of the library there too
        skip = [s for s in picked["skip"] if s.split("/")[0] in self.extras and (s not in said or "/" not in s and said[s] == "work")]
        out.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('scan_folders', ?)", (json.dumps({"take": picked["take"], "skip": skip}),))
        row = out.execute("SELECT value FROM meta WHERE key='reorganize'").fetchone()
        try:
            o = json.loads(row[0]) if row else None
            if isinstance(o, dict) and (o.get("keep") or o.get("loose")):
                out.execute("UPDATE meta SET value=? WHERE key='reorganize'", (json.dumps({**o, "keep": [], "loose": []}),))
        except (ValueError, TypeError):
            pass

    def _forget_people(self, out: sqlite3.Connection, on: dict[str, bool]) -> None:
        """Whoever is only on photos that stay here isn't named on the copy. Somebody the family linked to others (a grandfather whose only
        photo is in the archive) stays on the family's map, unless a private photo is what knows them."""
        for name, private in on.items():
            if out.execute("SELECT 1 FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.grp='People' AND t.name=? COLLATE NOCASE"
                           " AND pt.status!='rejected'", (name,)).fetchone():
                continue
            there = {r[0] for r in out.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "person_links" in there:
                if not private and out.execute("SELECT 1 FROM person_links WHERE a=? COLLATE NOCASE OR b=? COLLATE NOCASE", (name, name)).fetchone():
                    continue
                out.execute("DELETE FROM person_links WHERE a=? COLLATE NOCASE OR b=? COLLATE NOCASE", (name, name))
            out.execute("DELETE FROM people WHERE name=? COLLATE NOCASE", (name,))
            out.execute("DELETE FROM stories WHERE target='person' AND target_key=? COLLATE NOCASE", (name,))
            out.execute("DELETE FROM photo_tags WHERE tag_id IN (SELECT id FROM tags WHERE grp='People' AND name=? COLLATE NOCASE)", (name,))
            out.execute("DELETE FROM tags WHERE grp='People' AND name=? COLLATE NOCASE", (name,))
            if "person_refs" in there:
                out.execute("DELETE FROM person_refs WHERE person=? COLLATE NOCASE", (name,))
            if "faces" in there:
                out.execute("UPDATE faces SET person=NULL, person_source=NULL, match=NULL WHERE person=? COLLATE NOCASE", (name,))
                for i, no in out.execute("SELECT id, rejected FROM faces WHERE rejected IS NOT NULL").fetchall():
                    left = [x for x in no.split("\n") if x.lower() != name.lower()]
                    if len(left) != len(no.split("\n")):
                        out.execute("UPDATE faces SET rejected=? WHERE id=?", ("\n".join(left) or None, i))

    def _forget_gone(self, out: sqlite3.Connection) -> None:
        """What the app remembers of photos that were deleted here: names, folders, stories. Two things stay. A copy that was cleared out
        for one that goes along keeps its first folder (oldfolders.py), and a name a camera gave stays without its folder, so that a phone
        doesn't bring the deleted photo back (phones.Known)."""
        there = {r[0] for r in out.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        is_private = labels.private_check(self.lib)
        out.execute("DELETE FROM stories WHERE target='photo' AND target_key NOT IN (SELECT path FROM photos)")
        out.execute("DELETE FROM events WHERE id NOT IN (SELECT event_id FROM photos WHERE event_id IS NOT NULL)")
        out.execute("DELETE FROM stories WHERE target='event' AND CAST(target_key AS INTEGER) NOT IN (SELECT id FROM events)")
        # (a person nobody has a photo of may have been typed in for the family's map, so people stay)
        out.execute("DELETE FROM tags WHERE grp!='People' AND id NOT IN (SELECT tag_id FROM photo_tags)")
        for t in vault._photo_tables(out):  # what was said in a deleted video, for one
            if t != "origins":
                out.execute(f'DELETE FROM "{t}" WHERE photo_id IS NULL OR photo_id NOT IN (SELECT id FROM photos)')
        if "pets" in there:  # a pet that is only on photos that stay: neither "maybe Rex" nor "not Rex"
            pets = {r[0].lower() for r in out.execute("SELECT name FROM tags WHERE grp='Pets'")}
            for i, name, source, no in out.execute("SELECT id, name, source, rejected FROM pets WHERE source='suggested' OR rejected IS NOT NULL").fetchall():
                maybe = source == "suggested" and (name or "").lower() not in pets
                out.execute("UPDATE pets SET name=?, source=?, match=CASE WHEN ? THEN NULL ELSE match END, rejected=? WHERE id=?",
                            (None if maybe else name, None if maybe else source, maybe, _names_left(no or "", pets), i))
        if "file_changes" in there:
            out.executemany("DELETE FROM file_changes WHERE id=?", [(i,) for i, a, b in out.execute("SELECT id, from_path, to_path FROM file_changes").fetchall()
                                                                    if is_private(a or "") or is_private(b or "")])
        if "origins" in there:
            here = {r[0] for r in out.execute("SELECT id FROM photos")}
            same = {k for r in out.execute("SELECT content_key FROM photos UNION SELECT content_key FROM origins WHERE photo_id IN (SELECT id FROM photos)") for k in r if k}
            for pid, path, name, key in out.execute("SELECT photo_id, orig_path, orig_filename, content_key FROM origins").fetchall():
                if pid in here:
                    if is_private(path or ""):  # it was in a private folder first: that goes along without a word
                        out.execute("UPDATE origins SET (orig_path, orig_filename, orig_folder)=(SELECT path, filename, folder FROM photos WHERE id=?)"
                                    " WHERE photo_id=?", (pid, pid))
                elif key in same and not is_private(path or ""):
                    pass
                elif CAMERA.fullmatch(name or ""):
                    out.execute("UPDATE origins SET orig_path=NULL, orig_folder=NULL, content_key=NULL, dhash=NULL, taken_at=NULL WHERE photo_id=?", (pid,))
                else:
                    out.execute("DELETE FROM origins WHERE photo_id=?", (pid,))
        if "phone_imports" in there:
            known = {r[0] for r in out.execute("SELECT path FROM photos")}
            if "origins" in there:
                known |= {r[0] for r in out.execute("SELECT orig_path FROM origins WHERE photo_id IN (SELECT id FROM photos)")}
            for i, name, path in out.execute("SELECT rowid, name, path FROM phone_imports WHERE path IS NOT NULL").fetchall():
                if path in known:
                    continue
                if CAMERA.fullmatch(name or ""):
                    out.execute("UPDATE phone_imports SET path=NULL WHERE rowid=?", (i,))
                else:
                    out.execute("DELETE FROM phone_imports WHERE rowid=?", (i,))

    def _tag_files(self, out: sqlite3.Connection) -> None:
        """The answers of the AI tags and the places the family named, without the photos, events and places that aren't on the copy."""
        have = {r[0] for r in out.execute("SELECT path FROM photos")}
        events = {r[0] for r in out.execute("SELECT id FROM events")}
        folder = os.path.join(self.lib.lib_dir, "claude-tags")
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
            data = paths.read_json(os.path.join(folder, name)) if name.lower().endswith(".json") else None
            if not isinstance(data, dict):
                continue
            for k, fits in (("photos", lambda x: x.get("path") in have), ("events", lambda x: x.get("event_id") in events)):
                if isinstance(data.get(k), list):
                    data[k] = [x for x in data[k] if isinstance(x, dict) and fits(x)]
                for x in data[k] if "pets" in self.keep and isinstance(data.get(k), list) else ():
                    if isinstance(x.get("tags"), list):
                        x["tags"] = [t for t in x["tags"] if not _names_a_pet(t)]
            os.makedirs(os.path.join(self.dest_lib, "claude-tags"), exist_ok=True)
            paths.write_json(os.path.join(self.dest_lib, "claude-tags", name), data)
        if not os.path.isfile(claude_tags.known_places_path(self.lib)):
            return
        known = claude_tags.load_known_places(self.lib)
        used = {r[0].lower() for r in out.execute("SELECT t.name FROM tags t WHERE t.grp='Places' AND EXISTS (SELECT 1 FROM photo_tags WHERE tag_id=t.id)")}
        keep = []
        for x in known["places"]:
            was = x.get("confirmed_photos") or []
            x["confirmed_photos"] = [f for f in was if f in have]
            if x["confirmed_photos"] or not was or str(x.get("tag") or x.get("name") or "").removeprefix("Places/").lower() in used:
                keep.append(x)
        known["places"] = keep
        paths.write_json(os.path.join(self.dest_lib, "known-places.json"), known)

    def _keep_back(self, out: sqlite3.Connection) -> None:
        """What was left unticked (KEEPABLE) leaves no word on the copy. The app there can look for it by itself, as in any new library."""
        there = {r[0] for r in out.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "speech" in self.keep:
            for t in ("transcript_segments", "transcript_progress"):
                if t in there:
                    out.execute(f"DELETE FROM {t}")
            out.execute("DELETE FROM meta WHERE key='transcribe_state'")
            if os.path.isdir(os.path.join(self.dest_lib, "transcripts")):  # from a run that had it ticked
                shutil.rmtree(os.path.join(self.dest_lib, "transcripts"))
        if "pets" in self.keep:
            for t in ("pets", "pet_scans"):
                if t in there:
                    out.execute(f"DELETE FROM {t}")
            for t, col in (("photo_tags", "tag_id"), ("tag_undo", "tag_id"), ("tag_rename_undo", "old_tag_id"), ("tag_rename_undo", "new_tag_id")):
                if t in there:
                    out.execute(f"DELETE FROM {t} WHERE {col} IN (SELECT id FROM tags WHERE grp='Pets')")
            out.execute("DELETE FROM tags WHERE grp='Pets'")
            out.execute("DELETE FROM meta WHERE key=?", (pets.STATE_KEY,))

    def _forget_labels(self, out: sqlite3.Connection) -> None:
        """A copy with only some labels: nothing else in its catalog says what was in the other folders. The photos themselves are gone from
        it already (_forget_left); this is what the app keeps by name or path."""
        ownfolders.for_copy(self.lib, out, self._going())
        there = {r[0] for r in out.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in ("phone_imports", "to_sort", "imports"):
            if t in there:
                out.execute(f'DELETE FROM "{t}"')
        for t in ("origins", "file_changes", "deleted_files"):  # photos deleted here long ago, too
            if t in there:
                out.execute(f'DELETE FROM "{t}" WHERE photo_id IS NULL OR photo_id NOT IN (SELECT id FROM photos)')
        # a sunset that was in the house's folder first goes along without saying so
        places = ownfolders.Places(self.lib)
        stays = lambda path: bool(path) and not ownfolders.goes(places.label(path.rpartition("/")[0]), self.going)  # noqa: E731
        if "origins" in there:
            for pid, orig in out.execute("SELECT photo_id, orig_path FROM origins").fetchall():
                if stays(orig):
                    out.execute("UPDATE origins SET (orig_path, orig_filename, orig_folder)=(SELECT path, filename, folder FROM photos WHERE id=?)"
                                " WHERE photo_id=?", (pid, pid))
        for t, a, b in (("file_changes", "from_path", "to_path"), ("crops", "path", "new_path")):
            if t in there:
                out.executemany(f"DELETE FROM {t} WHERE id=?", [(i,) for i, x, y in out.execute(f"SELECT id, {a}, {b} FROM {t}").fetchall() if stays(x) or stays(y)])
        # what is left of photos that were deleted here
        out.execute("DELETE FROM stories WHERE target='photo' AND target_key NOT IN (SELECT path FROM photos)")
        out.execute("DELETE FROM events WHERE id NOT IN (SELECT event_id FROM photos WHERE event_id IS NOT NULL)")
        out.execute("DELETE FROM stories WHERE target='event' AND CAST(target_key AS INTEGER) NOT IN (SELECT id FROM events)")
        for i, folder in out.execute("SELECT id, folder FROM events").fetchall():
            if stays(folder + "/x"):
                out.execute("UPDATE events SET folder=(SELECT folder FROM photos WHERE event_id=? ORDER BY id LIMIT 1) WHERE id=?", (i, i))
        # somebody or a place that is only in what stays: no name, birth date or story of theirs
        out.execute("DELETE FROM people WHERE name COLLATE NOCASE NOT IN (SELECT t.name FROM tags t JOIN photo_tags pt ON pt.tag_id=t.id"
                    " WHERE t.grp='People' AND pt.status!='rejected')")
        # "this isn't Pat", or a guess that it might be, on a photo that goes
        out.execute("DELETE FROM photo_tags WHERE status='rejected' AND tag_id IN (SELECT t.id FROM tags t WHERE t.grp='People'"
                    " AND NOT EXISTS (SELECT 1 FROM photo_tags pt WHERE pt.tag_id=t.id AND pt.status!='rejected'))")
        known = {r[0].lower() for r in out.execute("SELECT t.name FROM tags t JOIN photo_tags pt ON pt.tag_id=t.id WHERE t.grp='People'")}
        if "person_refs" in there:
            out.executemany("DELETE FROM person_refs WHERE person=?", [(n,) for (n,) in out.execute("SELECT DISTINCT person FROM person_refs").fetchall() if n.lower() not in known])
        if "faces" in there:
            for i, person, no in out.execute("SELECT id, person, rejected FROM faces WHERE person IS NOT NULL OR rejected IS NOT NULL").fetchall():
                if person and person.lower() not in known:
                    out.execute("UPDATE faces SET person=NULL, person_source=NULL, match=NULL WHERE id=?", (i,))
                if no:
                    left = _names_left(no, known)
                    if left != no:
                        out.execute("UPDATE faces SET rejected=? WHERE id=?", (left, i))
        if "person_links" in there:
            out.execute("DELETE FROM person_links WHERE a COLLATE NOCASE NOT IN (SELECT name FROM people) OR b COLLATE NOCASE NOT IN (SELECT name FROM people)")
        out.execute("DELETE FROM stories WHERE target='person' AND target_key COLLATE NOCASE NOT IN (SELECT name FROM people)")
        out.execute("DELETE FROM stories WHERE target='place' AND NOT EXISTS (SELECT 1 FROM tags WHERE grp='Places'"
                    " AND (name=target_key COLLATE NOCASE OR name LIKE '%/' || target_key OR name LIKE target_key || '/%' OR name LIKE '%/' || target_key || '/%'))")
        out.execute("DELETE FROM tags WHERE id NOT IN (SELECT tag_id FROM photo_tags)")
        out.execute("DELETE FROM meta WHERE key IN ('people_not_same', 'free_names') OR key LIKE 'merge_people:%'")
        row = out.execute("SELECT value FROM meta WHERE key='scan_folders'").fetchone()
        if row:
            o = json.loads(row[0])
            out.execute("UPDATE meta SET value=? WHERE key='scan_folders'",
                        (json.dumps({k: [f for f in v if ownfolders.goes(places.label(f), self.going)] for k, v in o.items()}),))
            if "kept_out" in there:
                out.executemany("DELETE FROM kept_out WHERE path=?", [(p,) for (p,) in out.execute("SELECT path FROM kept_out").fetchall()
                                                                       if not ownfolders.goes(places.label(p.rpartition("/")[0]), self.going)])
        known = claude_tags.load_known_places(self.lib)
        goes = {r[0].lower() for r in out.execute("SELECT name FROM tags WHERE grp='Places'")}
        known["places"] = [x for x in known.get("places", []) if str(x.get("tag") or x.get("name") or "").removeprefix("Places/").lower() in goes]
        have = {r[0] for r in out.execute("SELECT path FROM photos")}
        for x in known["places"]:
            x["confirmed_photos"] = [f for f in x.get("confirmed_photos") or [] if f in have]
        paths.write_json(os.path.join(self.dest_lib, "known-places.json"), known)

    def _stories(self, out: sqlite3.Connection) -> None:
        """The plain copy of the stories, of the ones that go along."""
        out.row_factory = sqlite3.Row
        try:
            rows = story_rows(out)
        finally:
            out.row_factory = None
        if rows:
            paths.write_json(os.path.join(self.dest_lib, "stories.json"), {"version": 1, "stories": rows})
        elif os.path.exists(os.path.join(self.dest_lib, "stories.json")):  # from a run that had more ticked
            _remove(os.path.join(self.dest_lib, "stories.json"))

    def _trim_pictures(self, catalog: str) -> None:
        """The small pictures travel as one file each for photos and faces: only the ones of photos in the copy's catalog may be in it."""
        for name, mine in (("tiles.sqlite", "SELECT thumb FROM c.photos WHERE thumb IS NOT NULL"), ("faces.sqlite", "SELECT CAST(id AS TEXT) FROM c.faces")):
            p = os.path.join(self.dest_lib, name)
            if not os.path.isfile(p):
                continue
            store = sqlite3.connect(p, isolation_level=None)
            try:
                store.execute("ATTACH ? AS c", (catalog,))
                if name == "faces.sqlite" and not store.execute("SELECT 1 FROM c.sqlite_master WHERE name='faces'").fetchone():
                    mine = "SELECT NULL WHERE 0"
                gone = store.execute(f"DELETE FROM main.tiles WHERE key NOT IN ({mine})").rowcount
                store.execute("DETACH c")
                if gone:
                    store.execute("VACUUM")  # and out of the file's unused space
                fine = True
            except sqlite3.DatabaseError:
                fine = False
            finally:
                store.close()
            if not fine:  # damaged, so nobody can say what's in it. The app makes these files again by itself
                _remove(p)

    def _catalog(self, good: set[str], plan: Plan) -> None:
        """A consistent snapshot of the catalog, trimmed to what the copy holds, then library.json last."""
        dst = os.path.join(self.dest_lib, "catalog.sqlite")
        tmp = dst + PART
        if os.path.exists(tmp):
            os.remove(tmp)
        at = now()  # before the snapshot: a name added while it's being tidied up counts as new for the next update
        src = sqlite3.connect(self.lib.db_path, timeout=30)
        try:
            out = sqlite3.connect(tmp)
            try:
                src.backup(out)
                out.execute("PRAGMA foreign_keys = ON")
                for t in ("merge_undo", "merge_runs", "merge_differs", "copy_covers", "copy_checks", "copy_apart",
                          "vault_wipe", "vault_scrub", "vault_todo", "phone_logins", "update_wrote"):  # what was merged into this drive is undone here, not on the copy, and a copy has no copy of its own yet
                    out.execute(f"DROP TABLE IF EXISTS {t}")
                progress.forget(out)  # what was done here is this drive's: the copy begins its own
                out.execute("DELETE FROM meta WHERE key='library_info'")  # (rescue.py) the copy is a library of its own
                left = [(i, path, status, ev) for i, path, status, ev in out.execute(
                    "SELECT id, path, status, event_id FROM photos") if path not in good or status == "missing"]
                for i, path, status, ev in left:
                    if path not in plan.known and i not in plan.stay_ids and status not in ("missing", "archived"):
                        self._miss("errors", path, "It was added or moved here while the copy was being made.")
                self._forget_left(out, left)
                self._forget_gone(out)
                if self.going is not None:
                    self._forget_labels(out)
                else:
                    self._tag_files(out)
                self._keep_back(out)
                out.executemany("UPDATE events SET photo_count=(SELECT COUNT(*) FROM photos WHERE event_id=?"
                                " AND status!='archived') WHERE id=?", [(e, e) for e in {x[3] for x in left if x[3]}])
                out.commit()
                self._stories(out)
                out.execute("PRAGMA journal_mode = DELETE")
                out.execute("VACUUM")
                r = self.result
                r["photos"] = out.execute("SELECT COUNT(*) FROM photos WHERE kind!='document'").fetchone()[0]
                r["people"] = out.execute("SELECT COUNT(DISTINCT t.id) FROM tags t JOIN photo_tags pt ON pt.tag_id=t.id"
                                          " WHERE t.grp='People' AND pt.status!='rejected'").fetchone()[0]
                if out.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                    raise CantClone("The file with names and tags didn't copy correctly. Start again with the same drive.")
            finally:
                out.close()
        finally:
            src.close()
        for side in ("-wal", "-shm"):  # of a catalog an earlier run left here, opened since: never read into this one
            if os.path.exists(dst + side):
                os.remove(dst + side)
        with open(tmp, "rb+") as f:
            platforms.to_drive(f.fileno())
        self._trim_pictures(tmp)
        os.replace(tmp, dst)
        info = dict(self.lib.info)
        info.update({"id": str(uuid.uuid4()), "stored_on": "drive", "volume_id": self.target.get("volume_id"),
                     "cloned_from": self.lib.info.get("id"), "cloned_at": at})
        info.pop("in_folder", None)
        if self.target.get("in_folder"):
            info["in_folder"] = True
        info.pop("updated_at", None)  # when this library is a copy itself
        info.pop("labels", None)
        if self.going is not None:  # what an update may bring (clone_update.py), and what a check may miss (secondcheck.py)
            info["labels"] = self.going
        info.pop("kept_back", None)
        if self.keep:  # so that an update doesn't bring it after all
            info["kept_back"] = self.keep
        info.pop("note", None)  # one that came with this library was for its owner
        if self.name:
            info["name"] = self.name
        if self.note:
            info["note"] = self.note
        if self.result["app"] and _app_exe() and not self.app_theirs:
            paths.write_json(os.path.join(self.dest_lib, portable.INFO),
                             {"version": portable.__version__, "file": self.result["app"]})
        paths.write_json(os.path.join(self.dest_lib, "library.json"), info)
        ownfolders.stayed(self.lib, info["id"], plan.apart)
        if self.result["missing"]:  # not finished: the marker stays, so the same drive can be tried again
            mark = _marker(self.root)
            mark["holds"] = _signature(dst)
            paths.write_json(os.path.join(self.dest_lib, IN_PROGRESS), mark)
            return
        self._wrap_up()

    def _wrap_up(self) -> None:
        # every file in `good` was read back from the copy, so the app needn't ask about a second copy of those (copycheck.py)
        try:
            copycheck.record_copy(self.lib, self.target, self.good, self.result["missing"])
        except sqlite3.Error as e:  # the copy itself is fine: the app only goes on asking
            diag.record("Noting the finished copy", e)
        note = os.path.join(self.root, START_HERE)
        try:
            with open(note, "x", encoding="utf-8", newline="\r\n") as f:  # "x": never over a file that's there
                f.write(_start_here([os.path.basename(p) for p in portable.apps_on(self.root)],
                                    platforms.not_for_a_mac(self.target.get("fs"))))
        except OSError:
            pass
        for name in (WROTE, IN_PROGRESS):
            try:
                os.remove(os.path.join(self.dest_lib, name))
            except OSError:
                pass

    def finish_without(self) -> dict:
        """The missing files can't be had (a worn-out spot on the old drive): the family takes the copy as it is."""
        if self.running() or self.ctl.state != "done" or not self.result["missing"]:
            raise CantClone("There's no copy waiting for missing files.")
        mark = _marker(self.root)
        if mark.get("source") != self.lib.info.get("id"):
            raise CantClone("The drive with the copy isn't connected any more. Plug it back in and try again.")
        self._wrap_up()
        self.result["finished"] = self.result["without"] = True
        self.ctl.detail = self._summary("done")
        return self.status()


SYNC_OVER = 1024 * 1024


def _long(path: str) -> str:
    """Windows stops at 260 letters in a path unless it's written this way."""
    if sys.platform != "win32" or len(path) < 240 or path.startswith("\\\\"):
        return path
    return "\\\\?\\" + os.path.abspath(path)


def _forget_cached(path: str) -> None:
    """Windows lets go of what it holds of a file in memory when the file is opened unbuffered. Best effort."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateFileW.restype = wintypes.HANDLE
            k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        wintypes.DWORD, wintypes.HANDLE]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            # GENERIC_READ, shared with everyone, OPEN_EXISTING, FILE_FLAG_NO_BUFFERING
            h = k32.CreateFileW(_long(path), 0x80000000, 7, None, 3, 0x20000000, None)
            if h and h != wintypes.HANDLE(-1).value:
                k32.CloseHandle(h)
        elif sys.platform == "darwin":
            platforms.forget_cached(path)
        elif hasattr(os, "posix_fadvise"):
            fd = os.open(path, os.O_RDONLY)
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            finally:
                os.close(fd)
    except OSError:
        pass


def _remove(path: str) -> None:
    """Remove a file the copy wrote, also when it's marked read-only like the one it came from."""
    try:
        os.chmod(path, 0o666)
    except OSError:
        pass
    os.remove(path)


def _snapshot(src: str, dst: str) -> None:
    a = sqlite3.connect(src, timeout=30)
    try:
        b = sqlite3.connect(dst)
        try:
            a.backup(b)
            b.execute("PRAGMA journal_mode = DELETE")
        finally:
            b.close()
    finally:
        a.close()


def _gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else f"{max(1, round(n / 1e6))} MB"
