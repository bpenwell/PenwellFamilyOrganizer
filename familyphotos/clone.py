"""Manage › Copy the drive for family: a full copy of this drive on another one, ready to hand down.

The copy gets every photo, video and folder on the drive, the catalog (tags, people, events, stories, fixed
dates) and the previews, so the family member opens it and sees everything at once, with no scan. It also
gets the app itself when the app isn't already on the drive, so a double-click is all it takes.

What it never copies:

* hidden photos (``_PhotoLibrary/Vault``): they stay out of every copy of the drive, as the vault promises;
* archived photos, unless the family ticks "Include archived photos" (their catalog rows go too);
* backups, plans and undo files, the old Deleted folder, phone-import staging, Windows' own folders.

Safety:

* this drive is only read. Nothing on it changes.
* the target must be another drive with no Hand-Down Drive library on it. Files already on the target stay;
  nothing there is ever overwritten (a file with the same name is left and reported).
* each file is written to a ``.hdd-part`` name and renamed when complete, so a stopped copy never leaves a
  half file under a real name. Starting again on the same target picks up where it stopped
  (``_PhotoLibrary/clone-in-progress.json`` says whose copy it is).
* the catalog is copied with SQLite's backup API (a consistent snapshot, even while the app is open), and
  ``library.json`` is written last, with a new library id, so the copy is a library of its own.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import threading
import uuid

from . import diag, drives, jobs, paths
from .catalog import Library, now

ACTIVE = ("working", "paused", "waiting", "stopping")
PART = ".hdd-part"
IN_PROGRESS = "clone-in-progress.json"
CHUNK = 8 * 1024 * 1024
HEADROOM = 256 * 1024 * 1024  # keep a little room free on the target

# top folders of a drive that are Windows' or macOS's own, never family files
SKIP_TOP = {"$recycle.bin", "system volume information", "recycler", "$windows.~bt", "$windows.~ws",
            ".trashes", ".trash", ".spotlight-v100", ".fseventsd", ".temporaryitems", ".documentrevisions-v100"}
SKIP_ANY = {".kinshelf-incoming"}  # phone-import staging folders, anywhere
SKIP_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}
# inside _PhotoLibrary: what stays behind
LIB_SKIP = {"vault", "backups", "deleted", "plans", "archive", "claude-work", "snapshots"}
CATALOG_FILES = {"catalog.sqlite", "catalog.sqlite-wal", "catalog.sqlite-shm", "library.json", IN_PROGRESS}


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
        why = None
        if d.get("read_only"):
            why = "This drive can't be written to."
        elif _inside(d["root"], lib.drive_root) or _inside(lib.drive_root, d["root"]):
            why = "This drive is part of the drive being copied."
        elif d.get("has_library") and not _resumable(d, lib):
            mine = (d.get("library_info") or {}).get("cloned_from") == lib.info.get("id")
            why = ("It's already a copy of this drive. Pick an empty drive for the next person."
                   if mine else "It already has a Hand-Down Drive library. Pick an empty drive.")
        out.append({"volume_id": d["volume_id"], "root": d["root"], "letter": d["letter"], "label": d.get("label") or "",
                    "type": d.get("type") or "", "total": d.get("total"), "free": d.get("free"),
                    "resume": _resumable(d, lib), "cant": why})
    return out


def _resumable(d: dict, lib: Library) -> bool:
    mark = paths.read_json(os.path.join(d["root"], drives.LIB_DIR, IN_PROGRESS), {}) or {}
    return bool(mark) and mark.get("source") == lib.info.get("id")


def estimate(lib: Library, include_archive: bool = False) -> dict:
    """What the copy will hold, from the catalog (quick; the job measures the real files before copying)."""
    c = lib.conn()
    live = c.execute("SELECT COUNT(*) n, COALESCE(SUM(size),0) b FROM photos WHERE status NOT IN ('missing','archived')").fetchone()
    arch = c.execute("SELECT COUNT(*) n, COALESCE(SUM(size),0) b FROM photos WHERE status='archived'").fetchone()
    files, size = live["n"], live["b"]
    if include_archive:
        files, size = files + arch["n"], size + arch["b"]
    return {"files": files, "bytes": size, "archived": arch["n"], "archived_bytes": arch["b"]}


def _walk_drive(lib: Library, include_archive: bool):
    """(source path, path on the target) for every file that goes: the drive, then its _PhotoLibrary."""
    root = lib.drive_root
    for d, dirs, files in os.walk(root):
        top = _norm(d) == _norm(root)
        keep = []
        for x in dirs:
            xl = x.lower()
            if (top and (xl in SKIP_TOP or xl == drives.LIB_DIR.lower())) or xl in SKIP_ANY:
                continue
            if _inside(os.path.join(d, x), lib.lib_dir):
                continue
            keep.append(x)
        dirs[:] = sorted(keep, key=str.lower)
        for f in sorted(files, key=str.lower):
            if f.lower() in SKIP_FILES or f.endswith(PART):
                continue
            src = os.path.join(d, f)
            yield src, os.path.relpath(src, root)
    # the catalog folder (on the drive or, for a read-only drive, on this computer) goes to <target>/_PhotoLibrary
    for d, dirs, files in os.walk(lib.lib_dir):
        top = _norm(d) == _norm(lib.lib_dir)
        if top:
            dirs[:] = sorted((x for x in dirs if x.lower() not in LIB_SKIP or (x.lower() == "archive" and include_archive)),
                             key=str.lower)
        for f in sorted(files, key=str.lower):
            if top and (f.lower() in CATALOG_FILES or f.lower().startswith("catalog.sqlite")):
                continue
            if f.lower() in SKIP_FILES or f.endswith(PART) or f.endswith((".sqlite-wal", ".sqlite-shm")):
                continue
            src = os.path.join(d, f)
            yield src, os.path.join(drives.LIB_DIR, os.path.relpath(src, lib.lib_dir))


class Cloner:
    def __init__(self, lib: Library, target: dict, include_archive: bool = False):
        self.lib = lib
        self.target = target
        self.root = target["root"]
        self.include_archive = bool(include_archive)
        self.dest_lib = os.path.join(self.root, drives.LIB_DIR)
        self.stop = threading.Event()
        self.ctl = jobs.Job("clone", f"Copying the drive to {target.get('label') or target.get('letter') or 'the new drive'}",
                            stop=self.stop, unit="bytes")
        self.result = {"target": target.get("letter") or self.root, "label": target.get("label") or "",
                       "copied": 0, "already": 0, "skipped": [], "errors": [], "app_copied": False, "finished": False}
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Cloner":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.ctl.state == "working"

    def status(self) -> dict:
        return {**self.ctl.status(), **self.result}

    def _note(self, key: str, path: str, msg: str) -> None:
        if len(self.result[key]) < 200:
            self.result[key].append({"path": path.replace(os.sep, "/"), "error": msg})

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
            self._note("errors", "", diag.plain(e))
            state = "failed"
        finally:
            detail = self._summary(state)
            self.ctl.finish(state, detail)

    def _summary(self, state: str) -> str:
        r = self.result
        if state == "done":
            return f"The copy on {r['label'] or r['target']} is ready to hand down."
        if state == "stopped":
            return "Stopped. Start again with the same drive to pick up where it left off."
        return "The copy didn't finish."

    def _clone(self) -> None:
        job = self.ctl
        job.progress(0, 0, "Measuring what to copy…")
        items = []
        total = 0
        for src, rel in _walk_drive(self.lib, self.include_archive):
            try:
                size = os.path.getsize(src)
            except OSError as e:
                self._note("errors", rel, diag.plain(e))
                continue
            items.append((src, rel, size))
            total += size
            if len(items) % 500 == 0:
                job.check()
        exe = _app_exe()
        exe_rel = None
        if exe and not _inside(exe, self.lib.drive_root):
            exe_rel = "HandDownDrive.exe"
            items.append((exe, exe_rel, os.path.getsize(exe)))
            total += items[-1][2]
        need = sum(s for src, rel, s in items if not self._already(rel, s))
        free = shutil.disk_usage(self.root).free
        if need + HEADROOM > free:
            raise CantClone(f"The drive needs {_gb(need + HEADROOM)} free and has {_gb(free)}. Pick a bigger drive, "
                            "or leave out archived photos.")
        os.makedirs(self.dest_lib, exist_ok=True)
        paths.write_json(os.path.join(self.dest_lib, IN_PROGRESS),
                         {"source": self.lib.info.get("id"), "started": now(), "include_archive": self.include_archive})
        job.progress(0, total, "Copying photos and videos…")
        done = 0
        for src, rel, size in items:
            job.check()
            dst = os.path.join(self.root, rel)
            if os.path.exists(dst):
                if self._already(rel, size):
                    self.result["already"] += 1
                else:
                    self._note("skipped", rel, "A different file with this name is already on the drive. It was left as it was.")
                done += size
                job.progress(done)
                continue
            try:
                done = self._copy(src, dst, done, rel)
            except jobs.Stopped:
                raise
            except OSError as e:
                self._note("errors", rel, diag.plain(e))
                done += size
                job.progress(done)
                continue
            self.result["copied"] += 1
            if rel == exe_rel:
                self.result["app_copied"] = True
        job.check()
        job.progress(done, total, "Copying names, tags and stories…")
        self._catalog()
        self.result["finished"] = True

    def _already(self, rel: str, size: int) -> bool:
        dst = os.path.join(self.root, rel)
        try:
            if rel.lower().endswith(".sqlite"):  # a snapshot, sized differently from the file it came from
                return os.path.exists(dst) and os.path.exists(os.path.join(self.dest_lib, IN_PROGRESS))
            return os.path.getsize(dst) == size
        except OSError:
            return False

    def _copy(self, src: str, dst: str, done: int, rel: str) -> int:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        part = dst + PART
        try:
            if src.lower().endswith(".sqlite"):  # the app's caches: a consistent snapshot, even while they're in use
                _snapshot(src, part)
                os.replace(part, dst)
                done += os.path.getsize(src)
                self.ctl.progress(done, detail=rel.replace(os.sep, "/"))
                return done
            with open(src, "rb") as fi, open(part, "wb") as fo:
                while True:
                    buf = fi.read(CHUNK)
                    if not buf:
                        break
                    fo.write(buf)
                    done += len(buf)
                    self.ctl.progress(done, detail=rel.replace(os.sep, "/"))
                    if not self.ctl.checkpoint():
                        raise jobs.Stopped()
            shutil.copystat(src, part)
            os.replace(part, dst)
        finally:
            if os.path.exists(part):
                try:
                    os.remove(part)
                except OSError:
                    pass
        return done

    def _catalog(self) -> None:
        """A consistent snapshot of the catalog, trimmed to what the copy holds, then library.json last."""
        dst = os.path.join(self.dest_lib, "catalog.sqlite")
        tmp = dst + PART
        if os.path.exists(tmp):
            os.remove(tmp)
        src = sqlite3.connect(self.lib.db_path, timeout=30)
        try:
            out = sqlite3.connect(tmp)
            try:
                src.backup(out)
                out.execute("PRAGMA foreign_keys = ON")
                if not self.include_archive:
                    ev = [r[0] for r in out.execute("SELECT DISTINCT event_id FROM photos WHERE status='archived' AND event_id IS NOT NULL")]
                    out.execute("DELETE FROM photos WHERE status='archived'")
                    for e in ev:
                        out.execute("UPDATE events SET photo_count=(SELECT COUNT(*) FROM photos WHERE event_id=?) WHERE id=?", (e, e))
                out.commit()
                out.execute("PRAGMA journal_mode = DELETE")
                out.execute("VACUUM")
            finally:
                out.close()
        finally:
            src.close()
        os.replace(tmp, dst)
        info = dict(self.lib.info)
        info.update({"id": str(uuid.uuid4()), "stored_on": "drive", "volume_id": self.target.get("volume_id"),
                     "cloned_from": self.lib.info.get("id"), "cloned_at": now()})
        paths.write_json(os.path.join(self.dest_lib, "library.json"), info)
        readme = os.path.join(self.dest_lib, "README.txt")
        if not os.path.exists(readme):
            src_readme = os.path.join(self.lib.lib_dir, "README.txt")
            if os.path.exists(src_readme):
                shutil.copy2(src_readme, readme)
        try:
            os.remove(os.path.join(self.dest_lib, IN_PROGRESS))
        except OSError:
            pass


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
