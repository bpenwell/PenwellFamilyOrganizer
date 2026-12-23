"""Manage › Hand down a copy: this drive's family library on another drive, ready to give away.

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
* once everything is copied, every file on the copy is read back and compared by fingerprint (its size and its
  first and last 64 KB) with the catalog, or with the file here when the catalog doesn't know it. One that
  doesn't match is copied again once; if it still doesn't, it's taken off the copy and the family is told.
* while any file is missing, the copy says so, keeps its in-progress marker and can be tried again.

A finished copy of this library can be brought up to date later: see clone_update.py.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import threading
import time
import uuid

from . import diag, drives, jobs, licensing, livephotos, metadata, paths, portable
from .catalog import Library, now
from .reorganize import SIDECAR_EXTS
from .scanner import MIN_PHOTO_BYTES, SKIP_DIRS, SKIP_FILES, quick_hash

ACTIVE = ("working", "paused", "waiting", "stopping")
PART = ".hdd-part"
IN_PROGRESS = "clone-in-progress.json"
WROTE = "clone-files.txt"
CHUNK = 8 * 1024 * 1024
HEADROOM = 256 * 1024 * 1024  # keep a little room free on the target
FAT_MAX = 4 * 1024 ** 3 - 1   # the biggest file a FAT32 drive can hold
START_HERE = "START HERE.txt"
LOOSE = "."  # the choice for files at the very top of the drive, in no folder

# folders that are Windows' or macOS's own, never family files: the scan's list, with the old names for app data
SYSTEM_DIRS = SKIP_DIRS | {"application data", "local settings"}
# ...and a few more at the top of a drive (further down, "Boot" could well be photos of a boot)
SYSTEM_TOP = SYSTEM_DIRS | {"recycler", "documents and settings", "perflogs", "$winreagent", "$sysreset", "config.msi",
                            "boot", "efi", "found.000", "inetpub"}
SYSTEM_FILES = SKIP_FILES | {"pagefile.sys", "hiberfil.sys", "swapfile.sys", "bootmgr", "bootnxt", "bootsect.bak",
                             "ntldr", "ntdetect.com", "boot.ini", "io.sys", "msdos.sys", "autorun.inf"}
APP_FILES = {n.lower() for n in (portable.EXE_NAME,) + portable.OLD_NAMES}
# inside _PhotoLibrary: what stays behind
LIB_SKIP = {"vault", "backups", "deleted", "plans", "archive", "claude-work", "snapshots"}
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
    if getattr(sys, "frozen", False) and os.path.isfile(sys.executable):
        return sys.executable
    return None


def targets(lib: Library) -> list[dict]:
    """Drives the copy could go to, with room and whether each one can be used (and why not)."""
    out = []
    src = _norm(lib.drive_root)
    for d in drives.list_drives():
        if _norm(d["root"]) == src:
            continue
        mark = _marker(d["root"])
        resume = _resumable(d, lib, mark)
        why = update = None  # update: a copy made earlier, which what's new since can go onto
        if d.get("read_only"):
            why = "This drive can't be written to."
        elif _inside(d["root"], lib.drive_root) or _inside(lib.drive_root, d["root"]):
            why = "This drive is part of the drive being copied."
        elif resume and "extras" not in mark:  # it copied the whole drive, and can't say which files it wrote
            why = ("An older version of the app started a copy here, and that copy may hold more than your photos. "
                   "Erase this drive in File Explorer, then look again.")
        elif d.get("has_library") and not resume:
            info = d.get("library_info") or {}
            if info.get("cloned_from") == lib.info.get("id") and info.get("cloned_at") and d.get("library_on") == "drive":
                update = {"made": info["cloned_at"], "updated": info.get("updated_at")}
            else:
                why = "It already has a Hand-Down Drive library. Pick an empty drive."
        out.append({"volume_id": d["volume_id"], "root": d["root"], "letter": d["letter"], "label": d.get("label") or "",
                    "type": d.get("type") or "", "fs": d.get("fs") or "", "total": d.get("total"), "free": d.get("free"),
                    "small_files": _small_files(d), "resume": resume, "cant": why, "update": update,
                    "resume_with": {"archive": bool(mark.get("include_archive")), "extras": mark.get("extras") or []}
                    if resume else None})
    return out


def _small_files(d: dict) -> bool:
    """FAT32 can't hold a file of 4 GB or more."""
    return (d.get("fs") or "").upper() in ("FAT", "FAT32")


def _marker(root: str) -> dict:
    return paths.read_json(os.path.join(root, drives.LIB_DIR, IN_PROGRESS), {}) or {}


def _resumable(d: dict, lib: Library, mark: dict | None = None) -> bool:
    mark = _marker(d["root"]) if mark is None else mark
    if not mark or mark.get("source") != lib.info.get("id"):
        return False
    # a copy with files missing has its own catalog already; one somebody made there since is never replaced
    made = paths.read_json(os.path.join(d["root"], drives.LIB_DIR, drives.MARKER), {}) or {}
    return not made or made.get("cloned_from") == lib.info.get("id")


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


def _start_here(app: str | None) -> str:
    windows = (f"  Double-click {app} next to this file. Looking, searching and playing\n"
               "  need no key and no account." if app else
               "  Get the Hand-Down Drive app at handdowndrive.com, then open this drive with it.\n"
               "  Looking, searching and playing need no key and no account.")
    return ("Hand-Down Drive: your family's photos and videos\n\n"
            f"On a Windows computer\n{windows}\n\n"
            "On a Mac\n"
            "  The app is for Windows. The photos and videos are ordinary files in the folders\n"
            "  on this drive, so you can open them in Finder.\n\n"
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

    def total(self, group: str) -> int:
        return sum(i[2] for i in self.items if i[3] == group)


def _list(folder: str) -> list[os.DirEntry]:
    with os.scandir(folder) as it:
        return sorted(it, key=lambda e: e.name.lower())


def _is_dir(e: os.DirEntry) -> bool:
    """A real folder: a link or a junction could lead anywhere, or round in a circle."""
    return e.is_dir(follow_symlinks=False) and not getattr(e, "is_junction", lambda: False)()


def make_plan(lib: Library, include_archive: bool = False, extras: list[str] | tuple = (), look: bool = False,
              check=lambda: None, only: set[str] | None = None) -> Plan:
    """What the copy will hold. look=True also measures everything else on the drive, for the page to offer.
    only: just these photos and the files that belong to them (an update, clone_update.py)."""
    p = Plan()
    root = lib.drive_root
    norm = os.path.normcase
    c = lib.conn()
    folders: dict[str, list] = {}
    catalogued, seen = set(), set()  # seen: planned already, or never offered as another file
    for r in c.execute("SELECT path, folder, filename, kind, status FROM photos ORDER BY path"):
        if r["status"] == "missing":  # not family files any more as far as the app knows; offered if they're back
            continue
        catalogued.add(norm(r["path"]))
        if r["status"] == "archived":
            seen.add(norm(r["path"]))
            if not include_archive:
                continue
        if only is not None and r["path"] not in only:
            continue
        folders.setdefault(r["folder"], []).append(r)

    def add(e, rel, size, group):
        p.items.append((e, rel.replace("/", os.sep), size, group))
        seen.add(norm(rel))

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
        want: dict[str, str] = {}  # names of files that belong to a photo here -> its group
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
            add(e.path, r["path"], size, group)
            if group == "archive":
                p.archived += 1
            elif r["kind"] in p.kinds:
                p.kinds[r["kind"]] += 1
            if r["kind"] == "document":
                continue
            stem = os.path.splitext(r["filename"])[0]
            names = {x + ext for x in (r["filename"].lower(), stem.lower()) for ext in SIDECAR_EXTS}
            if livephotos._orig_stem(stem):  # IMG_O1.AAE: the iPhone's recipe for the unedited photo
                names.add(livephotos._orig_stem(stem).lower() + ".aae")
            for n in names:
                want[n] = "family" if "family" in (group, want.get(n)) else group
        for e in here.values():
            rel = f"{folder}/{e.name}" if folder else e.name
            if e.name.lower() not in want or norm(rel) in catalogued or not e.is_file(follow_symlinks=False):
                continue
            try:
                add(e.path, rel, e.stat().st_size, want[e.name.lower()])
            except OSError as ex:
                p.errors.append((rel, diag.plain(ex)))

    if only is not None:
        _still_here(lib)
        return p

    # 2. the app, at the top of the copy
    exe, name = _app_for_copy(lib)
    if exe:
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
                    low == portable.INFO and exe == _app_exe() and exe)):  # it says which version is on this drive
                continue
            rel = f"{drives.LIB_DIR}/{f}" if top else f"{drives.LIB_DIR}/{inside}/{f}"
            if norm(rel) in seen:
                continue
            try:
                add(os.path.join(d, f), rel, os.path.getsize(os.path.join(d, f)), group)
            except OSError as ex:
                p.errors.append((rel, diag.plain(ex)))

    # 4. everything else on the drive: only what the person picked, or measured for the page
    if look or extras:
        _others(p, lib, seen, set(extras), look, check)
    _still_here(lib)
    return p


def _still_here(lib: Library) -> None:
    if not os.path.isdir(lib.drive_root) or not os.path.isdir(lib.lib_dir):  # unplugged: "not there" would mean nothing
        raise CantClone("The drive with your photos isn't connected any more. Plug it back in and try again.")


def _app_for_copy(lib: Library) -> tuple[str | None, str]:
    """The app file for the top of the copy, and its name there: this running app, or the one on this drive."""
    exe = _app_exe()
    if exe:
        return exe, portable.EXE_NAME
    on = portable._exe_on({"root": lib.drive_root})
    return on, os.path.basename(on) if on else portable.EXE_NAME


def _others(p: Plan, lib: Library, seen: set, extras: set, look: bool, check) -> None:
    root = lib.drive_root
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
        o = p.others.setdefault(name, {"name": name, "files": 0, "bytes": 0, "media": 0, "big": 0,
                                       "in_library": name in family})
        o["files"] += 1
        o["bytes"] += size
        o["big"] += size > FAT_MAX
        o["media"] += metadata.kind_for(e.name) in ("photo", "video") and size >= MIN_PHOTO_BYTES
        if name in extras:
            p.items.append((e.path, rel.replace("/", os.sep), size, f"other:{name}"))

    def walk(name, start):
        stack = [start]
        while stack:
            check()
            rel_dir = stack.pop()
            try:
                entries = _list(lib.abs_path(rel_dir))
            except OSError as ex:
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
                    else:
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
                    continue
                found.add(e.name)
                if look or e.name in extras:
                    walk(e.name, e.name)
            elif look or LOOSE in extras:
                note(LOOSE, e, e.name)
        except OSError as ex:
            if e.name in extras or LOOSE in extras:
                p.errors.append((e.name, diag.plain(ex)))
    lost = extras - found - {LOOSE}
    if lost:
        raise CantClone(f"“{sorted(lost)[0]}” can't be copied from this drive. Look again and check what's ticked.")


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
            "archived_big": big["archive"], "gone": len(p.gone),
            "others": sorted(p.others.values(), key=lambda o: (o["name"] == LOOSE, o["name"].lower()))}


_survey: Survey | None = None
_survey_lock = threading.Lock()


def estimate(lib: Library, again: bool = False) -> dict:
    """What the copy will hold: measured from the files themselves, with the catalog's own numbers until that's done
    ("measuring"). again=True measures afresh."""
    global _survey
    with _survey_lock:
        s = _survey
        if s is None or s.lib.lib_dir != lib.lib_dir or s.state == "stopped" or (
                s.state != "working" and (again or time.monotonic() - s.finished > Survey.FRESH)):
            if s:
                s.stop.set()
            s = _survey = Survey(lib)
            s.thread.start()
        s.wanted = time.monotonic()
    if s.state == "done" and s.result:
        return {**s.result, "measuring": False, "failed": False}
    c = lib.conn()
    n = {r["k"]: r for r in c.execute(
        "SELECT CASE WHEN status='archived' THEN 'archived' ELSE kind END k, COUNT(*) n, COALESCE(SUM(size),0) b"
        " FROM photos WHERE status!='missing' GROUP BY k")}
    of = lambda k, f: n[k][f] if k in n else 0  # noqa: E731
    return {"files": of("photo", "n") + of("video", "n"), "documents": of("document", "n"),
            "bytes": of("photo", "b") + of("video", "b") + of("document", "b"), "archived": of("archived", "n"),
            "archived_bytes": of("archived", "b"), "big": 0, "archived_big": 0, "gone": 0, "others": [],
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
    def __init__(self, lib: Library, target: dict, include_archive: bool = False, extras: list[str] | tuple = ()):
        self.lib = lib
        self.target = target
        self.root = target["root"]
        self.include_archive = bool(include_archive)
        self.extras = sorted({str(x) for x in extras})
        self.dest_lib = os.path.join(self.root, drives.LIB_DIR)
        self.stop = threading.Event()
        self.ctl = jobs.Job("clone", f"Copying the drive to {target.get('label') or target.get('letter') or 'the new drive'}",
                            stop=self.stop, unit="bytes")
        self.resuming = False
        self.app_theirs = False
        self.wrote: dict[str, float] = {}  # files an earlier or this run put on the copy: path -> file time
        self.result = {"target": target.get("letter") or self.root, "label": target.get("label") or "",
                       "volume_id": target.get("volume_id"), "include_archive": self.include_archive, "extras": self.extras,
                       "copied": 0, "already": 0, "skipped": [], "errors": [], "app_copied": False, "finished": False,
                       "phase": "copy", "checked": 0, "recopied": 0, "bad": [], "bad_count": 0,
                       "missing": 0, "gone": 0, "app": None}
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
        if state == "done" and r["missing"]:
            n = r["missing"]
            return f"{diag.n_of(n, 'file')} {'is' if n == 1 else 'are'} missing from the copy on {where}. Open Hand down a copy to try again."
        if state == "done":
            return f"The copy on {where} is ready to hand down."
        if state == "stopped":
            return "Stopped. Start again with the same drive to pick up where it left off."
        return "The copy didn't finish."

    def _clone(self) -> None:
        job = self.ctl
        job.progress(0, 0, "Measuring what to copy…")
        plan = make_plan(self.lib, self.include_archive, self.extras, check=job.check)
        items = plan.items
        self.resuming = _resumable(self.target, self.lib)
        if self.resuming:
            self._read_wrote()
        total = sum(i[2] for i in items)
        need = os.path.getsize(self.lib.db_path) + sum(s for src, rel, s, g in items if not self._already(src, rel, s))
        free = shutil.disk_usage(self.root).free
        if need + HEADROOM > free:
            raise CantClone(f"The drive needs {_gb(need + HEADROOM)} free and has {_gb(free)}. Pick a bigger drive, "
                            "or leave out archived photos or other folders.")
        os.makedirs(self.dest_lib, exist_ok=True)
        paths.write_json(os.path.join(self.dest_lib, IN_PROGRESS),
                         {"source": self.lib.info.get("id"), "started": now(), "include_archive": self.include_archive,
                          "extras": self.extras})
        for rel, msg in plan.errors:
            self._miss("errors", rel, msg)
        self.result["gone"] = len(plan.gone)
        if not plan.errors:  # only when everything here could be read: "not in the plan" is then sure
            self._take_off({rel for src, rel, s, g in items})
        job.progress(0, total, "Copying photos and videos…")
        good = self._check_copy(self._copy_all(items))
        job.check()
        job.progress(job.done, detail="Copying names, tags and stories…")
        self._catalog(good, plan)
        self.result["finished"] = not self.result["missing"]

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
                try:
                    end = self._copy(src, dst, done, rel)
                except OSError as e:
                    if not os.path.isdir(self.dest_lib):
                        raise CantClone("The drive the copy goes to was unplugged. Plug it back in and start again "
                                        "with the same drive.") from e
                    if not os.path.isdir(self.lib.lib_dir):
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
                        rel, at = json.loads(line)
                        self.wrote[str(rel).replace("/", os.sep)] = float(at)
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
        log.write(json.dumps([rel.replace(os.sep, "/"), at]) + "\n")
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

    def _take_off(self, planned: set[str]) -> None:
        """Files an earlier run put on the copy that don't belong to it any more: hidden, archived, moved or
        deleted here since, or in a folder that was ticked then and isn't now."""
        for rel in sorted(set(self.wrote) - planned):
            dst = os.path.join(self.root, rel)
            if self._ours(rel) and os.path.isfile(dst):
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
        known = {r["path"]: (r["size"], r["quick_hash"]) for r in self.lib.conn().execute(
            "SELECT path, size, quick_hash FROM photos WHERE quick_hash IS NOT NULL")}
        self.result["phase"] = "check"
        self.ctl.unit = "files"
        self.ctl.progress(0, len(placed), "Checking the copy…")
        for n, (src, rel, mine) in enumerate(placed, 1):
            self.ctl.check()
            if not self._matches(src, rel, known):
                if not os.path.isdir(self.dest_lib):
                    raise CantClone("The drive was unplugged while the copy was being checked. Plug it back in and "
                                    "start again with the same drive.")
                if self._fix(src, rel, mine, known):
                    good.add(rel.replace(os.sep, "/"))
            else:
                good.add(rel.replace(os.sep, "/"))
            self.result["checked"] = n
            self.ctl.progress(n, detail=rel.replace(os.sep, "/"))
        return good

    def _matches(self, src: str, rel: str, known: dict) -> bool:
        dst = os.path.join(self.root, rel)
        try:
            size = os.path.getsize(dst)
        except OSError:
            return False
        if self._cache(rel):  # a snapshot of a cache: never the same bytes as the file it came from
            return size > 0
        got = (size, quick_hash(dst, size))
        if got[1] is None:
            return False
        if known.get(rel.replace(os.sep, "/")) == got:
            return True
        try:  # not in the catalog, or changed since the last scan: the file here decides
            size = os.path.getsize(src)
        except FileNotFoundError:  # moved or deleted here since it was copied: nothing to compare with
            return True
        except OSError:
            return False
        return got == (size, quick_hash(src, size))

    def _fix(self, src: str, rel: str, mine: bool, known: dict) -> bool:
        """A file on the copy that doesn't match. Only one this copy wrote may be replaced; any other could be theirs."""
        if not mine:
            self._miss("skipped", rel, THEIRS)
            return False
        dst = os.path.join(self.root, rel)
        why = "It didn't match the original, even after copying it again."
        try:
            self._copy(src, dst, 0, rel, report=False)  # replaces our own file only once the new one is complete
            if self._matches(src, rel, known):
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
        part = dst + PART
        try:
            if self._cache(rel):  # the app's caches: a consistent snapshot, even while they're in use
                _snapshot(src, part)
                os.replace(part, dst)
                done += os.path.getsize(src)
                if report:
                    self.ctl.progress(done, detail=rel.replace(os.sep, "/"))
                return done
            with open(src, "rb") as fi, open(part, "wb") as fo:
                while True:
                    buf = fi.read(CHUNK)
                    if not buf:
                        break
                    fo.write(buf)
                    done += len(buf)
                    if report:
                        self.ctl.progress(done, detail=rel.replace(os.sep, "/"))
                    if not self.ctl.checkpoint():
                        raise jobs.Stopped()
            shutil.copystat(src, part)
            if os.path.exists(dst):  # only ever one of ours
                _remove(dst)
            os.replace(part, dst)
        finally:
            if os.path.exists(part):
                try:
                    os.remove(part)
                except OSError:
                    pass
        return done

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
                left = [(i, path, status, ev) for i, path, status, ev in out.execute(
                    "SELECT id, path, status, event_id FROM photos") if path not in good or status == "missing"]
                for i, path, status, ev in left:
                    if path not in plan.known and status not in ("missing", "archived"):
                        self._miss("errors", path, "It was added or moved here while the copy was being made.")
                out.executemany("DELETE FROM photos WHERE id=?", [(x[0],) for x in left])
                out.executemany("UPDATE events SET photo_count=(SELECT COUNT(*) FROM photos WHERE event_id=?"
                                " AND status!='archived') WHERE id=?", [(e, e) for e in {x[3] for x in left if x[3]}])
                out.commit()
                out.execute("PRAGMA journal_mode = DELETE")
                out.execute("VACUUM")
            finally:
                out.close()
        finally:
            src.close()
        for side in ("-wal", "-shm"):  # of a catalog an earlier run left here, opened since: never read into this one
            if os.path.exists(dst + side):
                os.remove(dst + side)
        os.replace(tmp, dst)
        info = dict(self.lib.info)
        info.update({"id": str(uuid.uuid4()), "stored_on": "drive", "volume_id": self.target.get("volume_id"),
                     "cloned_from": self.lib.info.get("id"), "cloned_at": at})
        info.pop("updated_at", None)  # when this library is a copy itself
        if self.result["app"] and _app_exe() and not self.app_theirs:
            paths.write_json(os.path.join(self.dest_lib, portable.INFO),
                             {"version": portable.__version__, "file": self.result["app"]})
        paths.write_json(os.path.join(self.dest_lib, "library.json"), info)
        if self.result["missing"]:
            return  # not finished: the marker stays, so the same drive can be tried again
        note = os.path.join(self.root, START_HERE)
        try:
            with open(note, "x", encoding="utf-8", newline="\r\n") as f:  # "x": never over a file that's there
                f.write(_start_here(self.result["app"]))
        except OSError:
            pass
        for name in (WROTE, IN_PROGRESS):
            try:
                os.remove(os.path.join(self.dest_lib, name))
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
