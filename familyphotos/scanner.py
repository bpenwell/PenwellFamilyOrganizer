"""Scan a drive: find photos and videos, read their metadata, make previews.

The scan only reads media files. The only writes are inside the library folder
(catalog + thumbnails), which can live on this computer if the drive must stay untouched.
"""
from __future__ import annotations

import errno
import hashlib
import os
import shutil
import sys
import threading
import time
from collections import deque
from datetime import datetime

from . import ahead, broken, diag, drives, jobs, knownsums, lineage, livephotos, metadata, ownfolders, reading, safety
from .catalog import Library, now

SKIP_DIRS = {
    "$recycle.bin", "system volume information", "_photolibrary", "windows", "program files",
    "program files (x86)", "programdata", "appdata", "$windows.~bt", "$windows.~ws", "recovery",
    "msocache", "node_modules", ".git", ".trash", ".trashes", ".spotlight-v100", ".fseventsd",
    "@eadir", ".thumbnails", "thumbs", "_set aside", "lost+found",
}
SKIP_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}
MIN_PHOTO_BYTES = 2_000  # skip tiny icons/web thumbnails
EVENT_GAP_HOURS = 8


def quick_hash(path: str, size: int) -> str | None:
    h = hashlib.sha1(str(size).encode())
    try:
        with open(path, "rb") as f:
            h.update(f.read(65536))
            if size > 131072:
                f.seek(-65536, os.SEEK_END)
                h.update(f.read(65536))
    except OSError:
        return None
    return h.hexdigest()[:20]


def find_ffmpeg() -> str | None:
    exe_dir = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
    for cand in (os.path.join(exe_dir, "ffmpeg.exe"), os.path.join(exe_dir, "ffmpeg")):
        if os.path.isfile(cand):
            return cand
    try:  # the Windows exe ships with this one
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def video_thumbnail(ffmpeg: str, src: str, out: str, size: int = 512) -> bool:
    os.makedirs(os.path.dirname(out), exist_ok=True)
    for ss in ("3", "0"):
        try:
            # two threads: left alone it takes one for every core, and memory for each
            jobs.run_small([ffmpeg, "-v", "error", "-y", "-threads", "2", "-ss", ss, "-i", src, "-frames:v", "1",
                            "-vf", f"scale='min({size},iw)':-2", out], timeout=60)
        except Exception:
            return False
        if os.path.isfile(out) and os.path.getsize(out) > 0:
            return True
    return False


def read_file(lib: Library, rel: str, abs_path: str, size: int, ffmpeg: str | None = None) -> dict:
    """All the scan wants to know of one file, with its preview written: the slow part, and nothing of it is in the catalog
    yet (`ScanJob._save`). Also used for photos that are still being imported (ahead.py)."""
    info = metadata.read_metadata(abs_path, rel)
    key = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:16]
    thumb_rel = f"thumbs/{key[:2]}/{key}.jpg"
    thumb_abs = os.path.join(lib.lib_dir, "thumbs", key[:2], key + ".jpg")
    ok = False
    if info["kind"] == "photo" and not info["error"]:
        ok = metadata.make_thumbnail(abs_path, thumb_abs)
    elif info["kind"] == "video" and ffmpeg:
        ok = video_thumbnail(ffmpeg, abs_path, thumb_abs)
    info["thumb"] = thumb_rel if ok else None
    info["broken"] = "" if ok else broken.look(rel, abs_path, info["kind"], ffmpeg) if info["kind"] == "video" or info["error"] else None
    info["tile"] = None
    if ok:  # the preview was just written, so it's still in memory: make the grid tile now
        from .thumbcache import make_tile

        try:
            with open(thumb_abs, "rb") as f:
                info["tile"] = make_tile(f.read())
        except OSError:
            pass
    info["quick_hash"] = quick_hash(abs_path, size)
    if info["kind"] == "photo" and size <= reading.WHOLE:  # it was just read whole, so it's still in memory: a phone needn't send this one
        try:
            info["sha1"] = knownsums.of_file(abs_path)
        except OSError:
            pass
    if info["kind"] == "photo":
        from .dupes import content_key, dhash

        info["content_key"] = content_key(abs_path)
        if info.get("tile"):
            from .dupes import look

            info["dhash"] = dhash(info["tile"])
            info["look"] = look(info["tile"])
    if ok and info["kind"] == "photo":
        from .blur import SCORE_VERSION, sharpness_of_file

        s = sharpness_of_file(thumb_abs)
        info["sharpness"] = -1 if s is None else s
        info["sharp_v"] = SCORE_VERSION
    return info


def _done_words(found: int, new: int, updated: int) -> str:
    """What the scan found, in one sentence for the page."""
    if not found:
        return "No photos or videos were found here."
    if not new and not updated:
        return "All done. Nothing new since last time."
    parts = [f"{n:,} {'file' if n == 1 else 'files'} {what}" for n, what in ((new, "added"), (updated, "updated")) if n]
    return f"All done: {' and '.join(parts)}."


def picked_folders(lib: Library) -> dict:
    """Which folders of the drive belong to the library: {"take": [] (all of it) or folders, "skip": folders inside those}."""
    import json

    try:
        p = json.loads(lib.meta_get("scan_folders") or "{}")
        return {"take": [str(x) for x in p.get("take") or []], "skip": [str(x) for x in p.get("skip") or []]}
    except (ValueError, TypeError, AttributeError):
        return {"take": [], "skip": []}


def pick_folders(lib: Library, take: list[str], skip: list[str]) -> None:
    import json

    lib.meta_set("scan_folders", json.dumps({"take": take, "skip": skip}))


def unfinished(lib: Library) -> dict | None:
    """What a scan that was cut short (the app closed or updated, the drive unplugged) still had to look through:
    {"folders", "stopped": somebody pressed Stop}. None: nothing."""
    import json

    try:
        u = json.loads(lib.meta_get("scan_unfinished") or "null")
        if isinstance(u, dict):
            left = _still_taken(lib, [str(f) for f in u["folders"]])
            return {"folders": left, "stopped": bool(u.get("stopped"))} if left else None
    except (ValueError, TypeError, KeyError):
        pass
    if lib.meta_get("last_scan"):
        return None
    # versions up to 2.42 didn't write it down: there are photos, and no scan ever got to its end
    c = lib.conn()
    if not c.execute("SELECT 1 FROM photos WHERE kind!='document' LIMIT 1").fetchone():
        return None
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='phone_imports'").fetchone() and c.execute("SELECT 1 FROM phone_imports LIMIT 1").fetchone():
        return None  # they came with an import, which finishes by itself (`filing`)
    return {"folders": picked_folders(lib)["take"] or [""], "stopped": False}


def _still_taken(lib: Library, folders: list[str]) -> list[str]:
    """Of these folders, what is in the library now: folders somebody left out since don't come back."""
    take = picked_folders(lib)["take"]
    if not take or "" in take:
        return folders
    inside = lambda a, b: not b or a.lower() == b.lower() or a.lower().startswith(b.lower() + "/")  # noqa: E731
    return sorted({f for f in folders if any(inside(f, t) for t in take)} | {t for t in take if any(inside(t, f) for f in folders)})


def _set_unfinished(lib: Library, what: dict | None) -> None:
    import json

    lib.meta_set("scan_unfinished", json.dumps(what) if what else "")


def same_time(a: float, b: float) -> bool:
    """Is this the file's time from the last scan? Some drives (FAT) show every file an hour off once the clocks change:
    without this, a whole drive would be read again twice a year."""
    d = abs(a - b)
    return d < 2 or abs(d - 3600) < 2


def wants_documents(lib: Library) -> bool:
    """"Include documents" was ticked the last time somebody looked for new photos: scans the app starts by itself keep to it."""
    return lib.meta_get("include_documents") == "1"


def newest_first(files: list) -> list:
    """The folders whose names say the latest dates first, so the first photos to look at are ones people know. The others keep
    their order after them, and each folder stays together, which is quickest on a hard disk."""
    folders: dict[str, list] = {}
    for f in files:
        folders.setdefault(f[0].rpartition("/")[0], []).append(f)
    today = now()
    says = {x: metadata.date_from_folder(x) for x in folders}
    dated = sorted((x for x in folders if says[x] and says[x] <= today), key=lambda x: says[x], reverse=True)
    first = set(dated)
    return [f for x in (*dated, *(x for x in folders if x not in first)) for f in folders[x]]


_on_drive: dict[str, dict[int, list[str]]] = {}  # library folder -> size -> files a scan found and may not have read yet


def not_read_yet(lib: Library, qh: str, size: int) -> str | None:
    """This very file is on the drive, but a scan that is still going on (or was stopped) hasn't put it in the catalog yet. For an import
    in the meantime: it would bring the photo in a second time."""
    return next((p for p in list(_on_drive.get(lib.lib_dir, {}).get(size, ())) if quick_hash(lib.abs_path(p), size) == qh), None)


class DriveTrouble(Exception):
    """Reading was stopped because the drive fails time after time. The message is for the family."""


def _cant_read(path: str, size: int) -> Exception | None:
    """Why `quick_hash` got nothing."""
    try:
        with open(path, "rb") as f:
            f.read(65536)
            if size > 131072:
                f.seek(-65536, os.SEEK_END)
                f.read(65536)
    except OSError as e:
        return e
    return None


class ScanJob:
    """Runs one scan in a background thread and reports progress."""

    def __init__(self, lib: Library, folders: list[str] | None = None, include_documents: bool | None = None,
                 only: list[str] | None = None, beside: bool = False):
        self.lib = lib
        self.only = only  # just these files (new ones on a handed-down copy): nothing else is looked at or marked missing
        # off unless it was ticked in the scan box; off: no new ones, and those in the library already stay in it
        self.include_documents = wants_documents(lib) if include_documents is None else include_documents
        self.known_docs: dict[str, int] = {}  # path -> size of the documents in the library
        self._sizes: dict[int, list[str]] = {}  # size -> files it came across (`not_read_yet`)
        self._same_picture: dict[str, list[str]] = {}  # picture -> photos that are gone from their place (`_follow_moves`)
        self.passed_by: list = []  # new files that may be one of those under another name or in another folder
        self.folders = folders or [""]
        self.skip: set[str] = set()  # folders the family left out, lower case (`picked_folders`)
        self.kept_out: set[str] = set()  # files that were in a folder before photos were sorted into it, lower case (`labels.kept_out`)
        self.repicked = False  # the folders were just picked again: photos outside them leave the library (files untouched)
        self.state = "starting"
        self.found = 0
        self.done = 0
        self.new = 0
        self.updated = 0
        self.errors = 0
        self.moved = 0
        self.closed: list[str] = []  # folders that wouldn't open
        self.current = ""
        self.recent: deque = deque(maxlen=8)  # the last photos read, for the scan page to show (newest last)
        self.started = time.time()
        self.finished: float | None = None
        self.message = ""
        self._cancel = threading.Event()
        self.workers = jobs.lanes(max(2, min(16, (os.cpu_count() or 4))))
        # beside: what a phone sent, while another scan goes through the drive
        self.ctl = jobs.Job("phone_scan" if beside else "scan", "Adding Phone Photos" if beside else "Finding New Photos",
                            stop=self._cancel, threads=self.workers, unit="files", can_pause=not beside)
        self.later: list = []  # files the drive had trouble with, or that memory ran out on: tried once more at the end
        self._in_a_row = 0
        self._thread = threading.Thread(target=self._work, daemon=True)
        self.live_paths: set[str] = set()  # photos with an iPhone Live clip beside them (livephotos.py)
        self.clip_paths: set[str] = set()  # those clips: part of their photo, not videos of their own
        self.maybe: dict[str, list[str]] = {}  # videos named like a photo, and those photos: looked into after the photos
        self.carry_on = False  # cut short, it goes on the next time the drive opens (an import has its own queue for that)
        self.by_hand = False  # somebody pressed Stop: it doesn't go on by itself
        self.before_events = None  # called with the library once everything is read (dates an import knows better)
        self.after = None  # called with the library when a scan finishes well (the app checks new photos for faces)

    def start(self) -> "ScanJob":
        jobs.register(self.ctl)
        self._thread.start()
        return self

    def cancel(self) -> None:
        self.ctl.cancel()

    def running(self) -> bool:
        return self.state in ("starting", "finding", "reading", "grouping")

    def status(self) -> dict:
        return {
            "paused": self.ctl.paused, "eta_seconds": self.ctl.status()["eta_seconds"] if self.state == "reading" else None,
            "id": self.started, "state": self.state, "found": self.found, "done": self.done, "new": self.new,
            "updated": self.updated, "errors": self.errors, "current": self.current,
            "elapsed": round((self.finished or time.time()) - self.started, 1), "message": self.message,
            "error_id": getattr(self, "error_id", None), "recent": list(self.recent),
        }

    # ---- walking
    def _walk(self, start_rel: str, deep: bool = True):
        root = self.lib.drive_root
        stack = [start_rel]
        parts = [p for p in start_rel.split("/") if p]
        if not all(safety.real_folder(os.path.join(root, *parts[:n + 1])) for n in range(len(parts))):
            return  # a link: its photos are somewhere else, and changing them here would change them there
        while stack:
            rel_dir = stack.pop()
            abs_dir = os.path.join(root, *[p for p in rel_dir.split("/") if p])
            try:
                entries = list(os.scandir(abs_dir))
            except OSError:
                if os.path.isdir(abs_dir):  # there, but it won't open (another computer's permissions, a worn-out spot)
                    self.closed.append(rel_dir)
                continue
            names = []
            for e in entries:
                try:
                    if e.is_file(follow_symlinks=False):
                        names.append(e.name)
                except OSError:
                    pass
            # Which of these videos are Live clips takes opening each one. That comes last, after the photos:
            # done here, a drive with thousands of them says "Finding photos" for minutes before the first photo shows.
            at = f"{rel_dir}/" if rel_dir else ""
            if self.only is None:
                live, clips = set(), set()
                self.maybe.update((at + n, [at + s for s in stills]) for n, stills in livephotos.maybe_pairs(names).items())
            else:
                live, clips = livephotos.pair_folder(names, abs_dir)
            for n in live:
                self.live_paths.add(at + n)
            for e in sorted(entries, key=lambda x: x.name.lower(), reverse=True):
                if not self.ctl.wait_while_paused():
                    return
                name_l = e.name.lower()
                rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
                try:
                    if e.is_dir(follow_symlinks=False):
                        if name_l in SKIP_DIRS or name_l.startswith(".") or rel.lower() in self.skip or not safety.is_folder(e) \
                                or (not rel_dir and drives.is_copy_folder(e.path)):  # a copy of another drive, in a folder here
                            continue
                        if deep:
                            stack.append(rel)
                    elif e.is_file(follow_symlinks=False):
                        if name_l in SKIP_FILES or name_l.startswith("._") or rel.lower() in self.kept_out:
                            continue
                        if not rel_dir and name_l == "start here.txt":  # the note on a handed-down copy
                            from .clone import is_start_here

                            if is_start_here(e.path):
                                continue
                        if e.name in clips:  # a Live Photo's clip goes with its photo
                            self.clip_paths.add(rel)
                            self._sizes.setdefault(e.stat().st_size, []).append(rel)
                            continue
                        kind = metadata.kind_for(e.name)
                        if not kind:
                            continue
                        if kind == "video" and metadata.not_a_video(e.path):
                            continue
                        st = e.stat()
                        if kind == "document" and not self.include_documents and rel not in self.known_docs:
                            if st.st_size in self.known_docs.values():
                                self.passed_by.append((rel, e.path, st.st_size, st.st_mtime))
                            continue
                        if kind == "photo" and st.st_size < MIN_PHOTO_BYTES:
                            continue
                        self._sizes.setdefault(st.st_size, []).append(rel)
                        yield rel, e.path, st.st_size, st.st_mtime
                except OSError:
                    continue

    def _clip(self, rel: str) -> None:
        self.clip_paths.add(rel)
        self.live_paths.update(self.maybe[rel])

    def _known_clip(self, item, known: dict, live_now: set[str]) -> bool:
        """Is this video a Live clip as far as the catalog says? One that isn't in it yet is looked into after the photos."""
        rel, abs_path, size, _ = item
        if rel in known:  # it was a video of its own when it was read: a photo beside it may be new
            yes = livephotos.is_clip(abs_path, size)
        else:
            yes = size <= livephotos.MAX_CLIP_BYTES and any(s in live_now for s in self.maybe[rel])
        if yes:
            self._clip(rel)
        return yes

    def _named(self):
        """The files in `only`, with their Live Photo clips known."""
        want = set(self.only)
        for folder in sorted({p.rpartition("/")[0] for p in want}):
            for item in self._walk(folder, deep=False):
                if item[0] in want:
                    yield item
        self.live_paths &= want
        self.clip_paths &= want

    def _work(self) -> None:
        try:
            self._run()
        finally:
            self.lib.close()  # this thread's connection: an open file keeps the drive busy

    def _run(self) -> None:
        lib = self.lib
        c = lib.conn()
        rest = None  # what an earlier scan of other folders still had to do
        try:
            from . import labels

            self.state = "finding"
            self.ctl.note = "Looking through your folders"  # the bar at the bottom shows a task once there is something to say
            if self.carry_on:
                _on_drive[lib.lib_dir] = self._sizes
                rest = unfinished(lib)
                if rest and ("" in self.folders or set(rest["folders"]) <= set(self.folders)):
                    rest = None
                _set_unfinished(lib, {"folders": sorted({*self.folders, *(rest["folders"] if rest else [])}), "stopped": False})
            left_n = 0
            if self.only is None:
                left_n = labels.clear_out(lib)  # first, so stopping this scan can't leave them listed
                self.kept_out = labels.kept_out(lib)
                self.known_docs = {r["path"]: r["size"] for r in c.execute("SELECT path, size FROM photos WHERE kind='document' AND status!='archived'")}
            files = []
            walked: set[str] = set()  # a folder and one inside it can both be asked for
            for walk in ([self._named()] if self.only is not None else [self._walk(f.strip("/")) for f in self.folders]):
                for item in walk:
                    if item[0] in walked:
                        continue
                    walked.add(item[0])
                    files.append(item)
                    self.found = len(files)
                    self.ctl.note = f"{diag.n_of(self.found, 'file')} found so far"
            if self._cancel.is_set():
                self.state, self.message = "cancelled", "Stopped looking for photos."
                return
            known = {
                r["path"]: (r["size"], r["mtime"], r["id"], bool(r["thumb"]) or r["status"] == "damaged" or bool(r["error"]) or r["kind"] in ("video", "document"), r["status"])
                # archived photos sit in _PhotoLibrary/Archive, which the scan never walks: leave them be
                for r in c.execute("SELECT id, path, size, mtime, thumb, status, kind, error FROM photos WHERE status!='archived'")
            }
            self.state = "reading"
            self.ctl.note = ""
            ffmpeg = find_ffmpeg()
            seen: set[str] = set()
            todo = []
            if self.maybe:
                live_now = {r[0] for r in c.execute("SELECT path FROM photos WHERE live=1 AND status!='archived'")}
                files = [f for f in files if f[0] not in self.maybe or self._cancel.is_set() or not self._known_clip(f, known, live_now)]
                self.found = len(files)
            for rel, abs_path, size, mtime in files:
                seen.add(rel)
                k = known.get(rel)
                if k and k[0] == size and same_time(k[1], mtime) and k[3]:
                    if k[4] == "missing":  # it came back (drive reconnected, folder restored)
                        c.execute("UPDATE photos SET status=CASE WHEN kind='photo' AND IFNULL(error, '')!='' THEN 'damaged' ELSE 'ok' END WHERE id=?", (k[2],))
                    self.done += 1
                    continue
                todo.append((rel, abs_path, size, mtime))
            seen.update(p for p in self.clip_paths if p in known)  # not gone: absorbed into their photo below
            clips = []
            if self.only is None:
                clips = [x for x in todo if x[0] in self.maybe]
                todo = [x for x in todo if x[0] not in self.maybe]
                videos = {k[0] for p, k in known.items() if metadata.kind_for(p) == "video"} if clips else ()
                todo = self._follow_moves(todo, known, seen)
                clips = self._follow_moves([x for x in clips if x[2] in videos], known, seen) + [x for x in clips if x[2] not in videos]
                self._follow_moves(self.passed_by, known, seen)  # a document that was moved stays; the others aren't asked for
            todo = newest_first(todo) + clips  # last: between the photos they would send a hard disk back and forth
            read = reading.Reading(lib.drive_root, self.workers)

            def work(item):
                rel, abs_path, size, mtime = item
                if not self.ctl.checkpoint():
                    return item, None
                if rel in self.maybe and livephotos.is_clip(abs_path, size):
                    return item, {"clip": True}
                info = ahead.take(lib, rel, size, mtime)
                if info is None:
                    info = self._read(read, item, ffmpeg)
                return item, info

            workers = self.workers
            already, gone = self.done, 0
            from .thumbcache import drive_store

            tiles = drive_store(lib)
            tile_batch: list = []
            # results are read at most a few ahead of saving (see jobs.prefetch)
            for item, info, last_try in self._both_times(work, todo, workers):
                if self._cancel.is_set() or info is None:
                    break
                if isinstance(info, Exception):
                    if last_try and isinstance(info, MemoryError):
                        self.errors += 1  # the next scan tries it again
                        continue
                    if last_try and os.path.isdir(lib.drive_root):
                        info = read_file(lib, item[0], item[1], item[2], ffmpeg)  # as it is: listed as damaged, with its reason
                    else:
                        self._put_off(item, info)
                        continue
                else:
                    self._in_a_row = 0
                rel, abs_path, size, mtime = item
                self.current = rel
                if info.get("clip"):
                    self._clip(rel)
                    self.found -= 1
                    gone += 1
                    self.ctl.progress(self.done + gone - already, len(todo))
                    continue
                self._same_picture_moved(item, info, known, seen)
                pid = self._save(rel, size, mtime, info, rel in known)
                if info.get("tile"):
                    tile_batch.append((info["thumb"], info["tile"]))
                    if len(tile_batch) >= 200:
                        tiles.put_many(tile_batch)
                        tile_batch = []
                self.done += 1
                self.ctl.progress(self.done + gone - already, len(todo))
                # commit after every file: until it does, the scan holds the catalog's write lock and family edits
                # wait, also while the scan is paused or waits for the drive
                c.commit()
                if info["kind"] == "photo" and info["thumb"]:
                    sure = info["taken_at"] and info["date_source"] not in metadata.UNCERTAIN_SOURCES
                    self.recent.append({"id": pid, "thumb": info["thumb"], "year": int(info["taken_at"][:4]) if sure else None})
            c.commit()
            tiles.put_many(tile_batch)
            if self._cancel.is_set():
                self.state, self.message = "cancelled", "Stopped. The photos found so far are ready to browse. To carry on, use Manage › Settings and help › Refresh."
                return
            self._live_photos(known, seen)
            # files that disappeared since the last scan are marked, never deleted from the catalog
            whole = self.repicked or any(not f.strip("/") for f in self.folders)
            scanned_prefixes = () if whole else tuple(f.strip("/") + "/" for f in self.folders)
            shut = tuple(f"{f}/" if f else "" for f in self.closed)
            left = []
            for path in known if self.only is None else ():
                if path not in seen and (not scanned_prefixes or path.startswith(scanned_prefixes)) \
                        and not (shut and path.startswith(shut)):  # their folder wouldn't open: nobody knows
                    if path in self._just_imported() and os.path.exists(lib.abs_path(path)):
                        continue  # a phone sent it after its folder was looked through
                    c.execute("UPDATE photos SET status='missing' WHERE path=?", (path,))
                    left.append(path)
            c.commit()
            from .screenshots import judge_all

            judge_all(lib)  # changed files, by the folder and name they first had
            if self.repicked and left:
                labels.leave(lib, [c.execute("SELECT id, path, folder, thumb FROM photos WHERE path=?", (p,)).fetchone() for p in left])
            self.state = "grouping"
            self.ctl.note = "Almost done: putting the photos into events"
            if self.before_events:
                self.before_events(lib)
            build_events(lib)
            lib.meta_set("last_scan", now())
            if self.carry_on:
                _set_unfinished(lib, rest)
            from .inventory import auto_import

            inv = auto_import(lib)
            from .claude_tags import refresh

            refresh(lib)
            words = _done_words(self.found, self.new, self.updated)
            if self.moved:
                words += f" {self.moved:,} moved or renamed, with their tags and stories."
            if left_n and not self.repicked:  # (somebody who just unticked a folder knows)
                words += f" {diag.n_of(left_n, 'file')} left your library, because {'its folder isn' if left_n == 1 else 'their folders aren'}'t ticked. Nothing on the drive changed."
            if self.closed:
                n = len(self.closed)
                words += (f" {diag.n_of(n, 'folder')} wouldn't open and {'was' if n == 1 else 'were'} left out: "
                          f"{', '.join(self.closed[:3])}{' and more' if n > 3 else ''}.")
            if inv:
                words += f" Matched {diag.n_of(inv['matched'], 'file')} to your earlier file list."
            self.message, self.state = words, "done"  # last: a page that hears "done" asks no more
        except Exception as e:  # report, don't crash the app
            self.error_id = diag.record("Scan", e)
            self.message = str(e) if isinstance(e, DriveTrouble) else f"The app stopped looking for photos. {diag.plain(e)}"
            self.state = "error"
        finally:
            if self.carry_on and self.by_hand and self.state == "cancelled":
                try:
                    _set_unfinished(lib, {**(unfinished(lib) or {"folders": self.folders}), "stopped": True})
                except sqlite3.Error:
                    pass
            if self.state == "done" and self.carry_on:
                _on_drive.pop(lib.lib_dir, None)
            self.current = ""
            self.finished = time.time()
            self.ctl.finish({"done": "done", "cancelled": "stopped"}.get(self.state, "failed"))
        if self.state == "done" and self.after:
            try:
                self.after(lib)
            except Exception:
                pass

    # ---- a drive that has trouble
    TROUBLE_IN_A_ROW = 5
    TRY_AGAIN = (1.0, 4.0)  # seconds before a file is read again: a drive that is busy with itself gets time to recover

    def _both_times(self, work, todo: list, workers: int):
        """Every file, a few ahead of saving; then those put off (`later`) once more, one at a time."""
        for item, info in jobs.prefetch(work, todo, self.ctl, workers=workers, ahead=workers * 2):
            yield item, info, False
        again, self.later = self.later, []
        for item, info in jobs.prefetch(work, again, self.ctl, workers=1, ahead=1):
            yield item, info, True

    def _read(self, read, item, ffmpeg):
        """What `read_file` says, or the exception when that says nothing about the file: the drive didn't give it, or memory
        ran out. (A photo saved as damaged is never read again.)"""
        rel, abs_path, size, _ = item
        for wait in (*self.TRY_AGAIN, None):
            e = read(abs_path, size, self._cancel)
            info = None
            if not drives.is_trouble(e):
                info = read_file(self.lib, rel, abs_path, size, ffmpeg)
                if (info["error"] or "").startswith("MemoryError"):
                    jobs.free_memory()
                    return MemoryError(info["error"])
                e = _cant_read(abs_path, size) if info["quick_hash"] is None else None
                if e is not None and not os.path.isdir(self.lib.drive_root):
                    return OSError(errno.ENODEV, "the drive is gone")
            if not drives.is_trouble(e):
                return info
            if wait is None or self._cancel.wait(wait):
                return e

    def _put_off(self, item, e: Exception) -> None:
        """Try this file again at the end. When one file after the other fails it's the drive: going on would only make that worse."""
        self.later.append(item)
        if isinstance(e, MemoryError):
            return
        self._in_a_row += 1
        diag.record("Reading a file on the drive", e)
        if self._in_a_row >= self.TROUBLE_IN_A_ROW or not os.path.isdir(self.lib.drive_root):
            raise DriveTrouble("The drive keeps having trouble, so the app stopped reading it to be safe. Your photos are not changed. "
                               "Check the cable or try another USB port, then open the drive again to carry on.")

    def _just_imported(self) -> set[str]:
        """Photos an import saved that aren't sorted yet."""
        if self._imported is None:
            c = self.lib.conn()
            there = c.execute("SELECT 1 FROM sqlite_master WHERE name='to_sort'").fetchone()
            self._imported = {r[0] for r in c.execute("SELECT path FROM to_sort")} if there else set()
        return self._imported

    _imported: set[str] | None = None

    def _live_photos(self, known: dict, seen: set) -> None:
        """Mark photos that have a Live clip, and fold clips an older scan cataloged as videos into their photo
        (tags, stories and a fixed date go to the photo; the clip file itself is left alone)."""
        from .dupes import _merge_into

        c = self.lib.conn()
        live_now = {r["path"]: r["id"] for r in c.execute("SELECT id, path FROM photos WHERE live=1 AND status!='archived'")}
        for path in sorted(self.live_paths - set(live_now)):
            c.execute("UPDATE photos SET live=1 WHERE path=?", (path,))
        for path, pid in live_now.items():
            if path in seen and path not in self.live_paths:
                c.execute("UPDATE photos SET live=0 WHERE id=?", (pid,))
        c.commit()
        for rel in sorted(self.clip_paths):
            if rel not in known:
                continue
            r = c.execute("SELECT id, thumb, event_id FROM photos WHERE path=?", (rel,)).fetchone()
            known.pop(rel, None)
            if not r:
                continue
            stem = os.path.splitext(rel)[0].lower()
            owner = c.execute(
                "SELECT id FROM photos WHERE kind='photo' AND live=1 AND status NOT IN ('missing','archived')"
                " AND lower(substr(path, 1, length(path) - length(ext))) = ? ORDER BY lower(ext) IN ('.heic','.heif') DESC, id",
                (stem,)).fetchone()
            if owner:
                _merge_into(c, r["id"], owner["id"])
            c.execute("DELETE FROM photos WHERE id=?", (r["id"],))
            if r["event_id"]:
                c.execute("UPDATE events SET photo_count=(SELECT COUNT(*) FROM photos WHERE event_id=? AND status NOT IN ('missing','archived')) WHERE id=?",
                          (r["event_id"], r["event_id"]))
            c.commit()
            if r["thumb"]:
                try:
                    os.remove(os.path.join(self.lib.lib_dir, *r["thumb"].split("/")))
                except OSError:
                    pass

    def _follow_moves(self, todo: list, known: dict, seen: set) -> list:
        """Files that were moved or renamed keep their tags, stories and dates.

        A new path whose fingerprint (size + first/last 64 KB) matches a catalog entry that
        is no longer at its old path is treated as the same file, just moved. Only files as big as one that is gone are
        opened here. A picture whose date was rewritten elsewhere is known once it was read (`_same_picture_moved`).
        """
        c = self.lib.conn()
        imported = set()  # the import knows these are new: it looked
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='to_sort'").fetchone():
            imported = {r[0] for r in c.execute("SELECT path FROM to_sort")}
        if all(item[0] in imported or item[0] in known for item in todo):
            return todo
        gone = self._gone([p for p in known if p not in seen])
        if not gone:
            return todo
        by_fp: dict[tuple, list[str]] = {}
        by_ck: dict[str, list[str]] = {}
        for p in gone:
            r = c.execute("SELECT size, quick_hash, content_key FROM photos WHERE path=?", (p,)).fetchone()
            if r and r["quick_hash"]:
                by_fp.setdefault((r["size"], r["quick_hash"]), []).append(p)
            if r and r["content_key"]:  # same picture even if its date was rewritten elsewhere
                by_ck.setdefault(r["content_key"], []).append(p)
        self._same_picture = by_ck
        if not by_fp:
            return todo
        sizes = {size for size, _ in by_fp}
        remaining = []
        for item in todo:
            rel, abs_path, size, mtime = item
            if size not in sizes or rel in known or rel in imported or not self.ctl.checkpoint() \
                    or not self._moved_here(item, by_fp.get((size, quick_hash(abs_path, size))), known, seen):
                remaining.append(item)
                continue
            self.done += 1
        return remaining

    def _gone(self, paths: list[str]) -> list[str]:
        """Of these photos, the ones that aren't at their place on the drive any more. A scan of a few folders hasn't seen the rest
        of the drive, so each folder is listed once: much quicker than asking for every file."""
        there: dict[str, set[str]] = {}
        out = []
        for p in paths:
            if self._cancel.is_set():
                return []
            folder, _, name = p.rpartition("/")
            if folder not in there:
                try:
                    there[folder] = set(os.listdir(self.lib.abs_path(folder) if folder else self.lib.drive_root))
                except OSError:
                    there[folder] = set()
            if name not in there[folder] and not os.path.exists(self.lib.abs_path(p)):  # (written another way it's still there)
                out.append(p)
        return out

    def _same_picture_moved(self, item, info: dict, known: dict, seen: set) -> None:
        """A new file with the very picture of a photo that is gone from its place: it was moved, and its date was rewritten."""
        if self._same_picture and item[0] not in known and info.get("content_key") and item[0] not in self._just_imported():
            self._moved_here(item, self._same_picture.get(info["content_key"]), known, seen)

    def _moved_here(self, item, cands: list[str] | None, known: dict, seen: set) -> bool:
        """This file is one of the photos that were at `cands`: its row follows it."""
        # one that was already followed to a new place (its fingerprint and its picture are both listed) is used once
        while cands and (cands[0] not in known or os.path.exists(self.lib.abs_path(cands[0]))):
            cands.pop(0)
        if not cands:
            return False
        rel, _, _, mtime = item
        old = cands.pop(0)
        folder, filename = (rel.rsplit("/", 1) if "/" in rel else ("", rel))
        c = self.lib.conn()
        moved_id = c.execute("SELECT id FROM photos WHERE path=?", (old,)).fetchone()
        if moved_id:  # moved or renamed outside the app: remember where it was
            lineage.record(self.lib, moved_id[0], "moved (found by scan)", rel, commit=False)
            ownfolders.moved_outside(self.lib, old, rel)
        c.execute(
            "UPDATE photos SET path=?, folder=?, filename=?, mtime=?, status=CASE WHEN status='missing'"
            " THEN 'ok' ELSE status END WHERE path=?",
            (rel, folder, filename, mtime, old),
        )
        c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (rel, old))
        c.commit()  # between two files nothing holds up what the family saves
        known[rel] = known.pop(old)
        seen.add(rel)
        self.moved += 1
        return True

    def _save(self, rel: str, size: int, mtime: float, info: dict, existed: bool) -> int:
        c = self.lib.conn()
        folder, filename = (rel.rsplit("/", 1) if "/" in rel else ("", rel))
        ext = os.path.splitext(filename)[1].lower()
        status = "damaged" if info["error"] and info["kind"] == "photo" else "ok"
        if status == "damaged":
            self.errors += 1
        vals = dict(
            path=rel, folder=folder, filename=filename, ext=ext, kind=info["kind"], size=size, mtime=mtime,
            quick_hash=info["quick_hash"], width=info["width"], height=info["height"],
            taken_at=info["taken_at"], date_source=info["date_source"], camera_make=info["camera_make"],
            camera_model=info["camera_model"], lat=info["lat"], lon=info["lon"],
            orientation=info["orientation"], thumb=info["thumb"], status=status, error=info["error"],
            dhash=info.get("dhash"), content_key=info.get("content_key"), sharpness=info.get("sharpness"),
            view_turns=0, sha1=info.get("sha1"),  # a new or changed file: its fresh preview isn't turned
            sharp_v=info.get("sharp_v"), look=info.get("look"), shot_note=info.get("shot_note"),
            broken=info.get("broken"),
        )
        # an import that was read beside this scan may have added it since
        existed = existed or c.execute("SELECT 1 FROM photos WHERE path=?", (rel,)).fetchone() is not None
        if info["kind"] == "photo":
            from . import screenshots

            vals["shot"], vals["shot_why"] = screenshots.judge(
                rel, None, info["width"], info["height"], bool(info["camera_make"] or info["camera_model"]), info["lat"] is not None,
                info.get("shot_note"))
            vals["shot_v"] = None if existed else screenshots.RULES  # one that was here before: its first folder counts too (judge_all)
        if existed:
            row = c.execute("SELECT id, date_source, view_turns, content_key, orientation FROM photos WHERE path=?",
                            (rel,)).fetchone()
            pid = row["id"]
            # a turn for viewing outlives a file another program only touched (same picture, same orientation)
            keep_turns = (row["view_turns"] or 0) if (
                info["kind"] == "photo" and info["thumb"] and info.get("content_key")
                and row["content_key"] == info["content_key"] and row["orientation"] == info["orientation"]) else 0
            if row["date_source"] == "user" or (
                row["date_source"] in ("claude", "phone") and info["date_source"] in metadata.UNCERTAIN_SOURCES
            ):
                vals.pop("taken_at")
                vals.pop("date_source")  # keep a date someone fixed by hand or Claude estimated, or the one from the phone
            sets = ", ".join(f"{k}=?" for k in vals if k != "path")
            c.execute(f"UPDATE photos SET {sets} WHERE id=?", [v for k, v in vals.items() if k != "path"] + [pid])
            self.updated += 1
            if keep_turns:
                from . import crop

                try:  # the fresh preview is made again turned; its unturned tile isn't needed
                    crop.set_view_turns(self.lib, pid, keep_turns)
                    info["tile"] = None
                except crop.CantCrop:
                    pass
        else:
            vals["added_at"] = now()
            cols = ", ".join(vals)
            q = ", ".join("?" for _ in vals)
            pid = c.execute(f"INSERT INTO photos(id, {cols}) VALUES ({lineage.NEW_ID}, {q})", list(vals.values())).lastrowid
            self.new += 1
        for grp, name in info["tags"]:
            self.lib.set_tag(pid, grp, name, source="file")
        return pid


def split_into_events(rows) -> list[list]:
    """Split one folder's photos into events.

    * Photos with a trustworthy date are sorted by time; a gap of more than 8 hours, or a new
      calendar year, starts a new event (so a 2004 visit and 2005 photos never share an event).
    * Photos whose date is only a guess (folder name, scan/clock-reset date, file date) can't be
      placed in time, so they form their own event for that folder instead of joining a dated one.
    """
    dated, unsure = [], []
    for r in rows:
        dt = None
        if r["taken_at"] and r["date_source"] not in metadata.UNCERTAIN_SOURCES:
            try:
                dt = datetime.fromisoformat(r["taken_at"])
            except ValueError:
                dt = None
        (dated if dt else unsure).append((dt, r))
    dated.sort(key=lambda x: x[0])
    parts: list[list] = []
    last = None
    for dt, r in dated:
        if last is None or dt.year != last.year or (dt - last).total_seconds() > EVENT_GAP_HOURS * 3600:
            parts.append([])
        parts[-1].append(r)
        last = dt
    if unsure:
        parts.append([r for _, r in unsure])
    return parts


def _new_event(c, folder: str, items) -> int:
    dates = sorted(i["taken_at"] for i in items if i["taken_at"])
    eid = c.execute(
        "INSERT INTO events(folder, start_at, end_at, photo_count) VALUES (?,?,?,?)",
        (folder, dates[0] if dates else None, dates[-1] if dates else None, len(items)),
    ).lastrowid
    c.executemany("UPDATE photos SET event_id=? WHERE id=?", [(eid, i["id"]) for i in items])
    return eid


def build_events(lib: Library) -> None:
    """Group new photos into events: same folder, taken close together in time.

    Existing events are left alone (see regroup_events to fix older groupings). Documents have their own tab and aren't in events.
    """
    with _grouping:  # two scans that end together would each make an event for the same photos
        _build_events(lib)


_grouping = threading.Lock()


def _build_events(lib: Library) -> None:
    c = lib.conn()
    rows = c.execute(
        "SELECT id, folder, taken_at, date_source FROM photos WHERE status NOT IN ('missing','archived') AND event_id IS NULL AND kind!='document'"
    ).fetchall()
    by_folder: dict[str, list] = {}
    for r in rows:
        by_folder.setdefault(r["folder"], []).append(r)
    for folder, items in by_folder.items():
        for part in split_into_events(items):
            _new_event(c, folder, part)
    c.execute(
        "UPDATE events SET photo_count=(SELECT COUNT(*) FROM photos p WHERE p.event_id=events.id AND p.status NOT IN ('missing','archived'))"
    )
    c.commit()


EVENT_LEVEL_GROUPS = ("Events", "Places", "Setting")


def _part(rows, stays: bool) -> dict:
    """What the Events page shows of one part of an event: how many, from when to when, and up to three pictures."""
    dates = sorted(r["taken_at"] for r in rows if r["taken_at"])
    seen = [r for r in rows if r["thumb"]]
    if len(seen) > 3:  # the first, one from the middle and the last
        seen = [seen[0], seen[len(seen) // 2], seen[-1]]
    return {"count": len(rows), "start": dates[0] if dates else None, "end": dates[-1] if dates else None, "stays": stays,
            "guess": all(r["date_source"] in metadata.UNCERTAIN_SOURCES or not r["taken_at"] for r in rows),
            "thumbs": [{"id": r["id"], "thumb": r["thumb"]} for r in seen]}


def regroup_events(lib: Library, apply: bool = False, only: set[int] | None = None, journal: list | None = None) -> dict:
    """Split existing events that mix years, or mix dated photos with undated ones.

    The biggest part keeps the event, its name and anything confirmed. Photos that move to a new
    event lose the tags Claude gave the *whole old event* (its name, place, setting), since
    those described the old grouping; the new events go back to Claude. Tags the family added, tags
    from the files, and Claude's per-photo tags (bonfire, boat...) all stay. Confirmed events are
    never touched, nor ones with a story (it would leave the photos that move) or that somebody chose to keep together. With
    apply=False nothing changes; it only reports what would happen, event by event. `only`: just these events. `journal` gets
    what splitevents.py needs to undo it.
    """
    c = lib.conn()
    report = {"events_checked": 0, "events_split": 0, "photos_moved": 0, "new_events": 0,
              "claude_tags_removed": 0, "events": [], "applied": apply}
    events = c.execute("SELECT * FROM events WHERE status != 'confirmed' AND photo_count > 0 AND NOT keep_whole"
                       " AND id NOT IN (SELECT CAST(target_key AS INTEGER) FROM stories WHERE target='event')").fetchall()
    for ev in events:
        if only is not None and ev["id"] not in only:
            continue
        rows = c.execute(
            "SELECT id, folder, taken_at, date_source, thumb FROM photos WHERE event_id=? AND status NOT IN ('missing','archived')", (ev["id"],)
        ).fetchall()
        report["events_checked"] += 1
        parts = split_into_events(rows)
        if len(parts) <= 1:
            continue
        parts.sort(key=len, reverse=True)
        keep, move = parts[0], parts[1:]
        moved_ids = [r["id"] for p in move for r in p]
        # tags Claude put on every photo of the old event = event-level tags
        member_ids = [r["id"] for r in rows]
        qs = ",".join("?" * len(member_ids))
        shared = [r[0] for r in c.execute(
            f"SELECT pt.tag_id FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id IN ({qs})"
            f" AND pt.source='claude' AND t.grp IN ({','.join('?' * len(EVENT_LEVEL_GROUPS))})"
            f" GROUP BY pt.tag_id HAVING COUNT(DISTINCT pt.photo_id) = ?",
            member_ids + list(EVENT_LEVEL_GROUPS) + [len(member_ids)],
        )]
        n_tags = 0
        if shared:
            mq = ",".join("?" * len(moved_ids))
            sq = ",".join("?" * len(shared))
            n_tags = c.execute(
                f"SELECT COUNT(*) FROM photo_tags WHERE source='claude' AND photo_id IN ({mq}) AND tag_id IN ({sq})",
                moved_ids + shared,
            ).fetchone()[0]
        report["events_split"] += 1
        report["photos_moved"] += len(moved_ids)
        report["new_events"] += len(move)
        report["claude_tags_removed"] += n_tags
        if not apply:
            report["events"].append({"id": ev["id"], "name": ev["name"], "folder": ev["folder"],
                                     "parts": [_part(keep, True)] + [_part(p, False) for p in move]})
        if apply:
            tags = []
            if shared:
                if journal is not None:
                    tags = [tuple(r) for r in c.execute(
                        "SELECT photo_id, tag_id, source, confidence, status, note, updated_at FROM photo_tags"
                        f" WHERE source='claude' AND photo_id IN ({mq}) AND tag_id IN ({sq})", moved_ids + shared)]
                c.execute(
                    f"DELETE FROM photo_tags WHERE source='claude' AND photo_id IN ({mq}) AND tag_id IN ({sq})",
                    moved_ids + shared,
                )
            made = [(_new_event(c, ev["folder"], p), [r["id"] for r in p]) for p in move]
            if journal is not None:
                journal.append({"event": ev["id"], "was": (ev["name"], ev["place"], ev["status"]), "made": made, "tags": tags})
            dates = sorted(r["taken_at"] for r in keep if r["taken_at"])
            c.execute("UPDATE events SET start_at=?, end_at=?, photo_count=? WHERE id=?",
                      (dates[0] if dates else None, dates[-1] if dates else None, len(keep), ev["id"]))
    if apply:
        c.commit()
    return report


def _event_span(c, eid: int) -> None:
    """Recount an event's photos and dates after photos moved in or out."""
    dates = [r[0] for r in c.execute(
        "SELECT taken_at FROM photos WHERE event_id=? AND status NOT IN ('missing','archived') AND taken_at IS NOT NULL"
        " ORDER BY taken_at", (eid,))]
    n = c.execute("SELECT COUNT(*) FROM photos WHERE event_id=? AND status NOT IN ('missing','archived')", (eid,)).fetchone()[0]
    c.execute("UPDATE events SET start_at=?, end_at=?, photo_count=? WHERE id=?",
              (dates[0] if dates else None, dates[-1] if dates else None, n, eid))


def _common_folder(folders: list[str]) -> str:
    if len(folders) == 1:
        return folders[0]
    parts = [f.split("/") for f in folders]
    out = []
    for bits in zip(*parts):
        if len(set(bits)) != 1:
            break
        out.append(bits[0])
    return "/".join(out)


class CantMove(ValueError):
    pass


def move_to_event(lib: Library, photo_ids: list[int], event_id: int | None = None,
                  name: str | None = None, place: str | None = None) -> dict:
    """The family moves photos into another event (event_id) or a new one (name / place).

    Like regroup_events, the moved photos lose the AI's tags for their *old* event as a whole (the
    event-level tags it put on every photo of that event) and the old event's name and place tags are
    marked rejected by the family, so the AI doesn't put them back. Tags the family added, tags from the
    files and the AI's per-photo tags stay. The destination is marked confirmed by the family: its name
    and place go on the moved photos as family tags, and later AI runs leave the event alone.
    """
    c = lib.conn()
    ids = sorted({int(i) for i in photo_ids})
    if not ids:
        raise CantMove("Select at least one photo.")
    qs = ",".join("?" * len(ids))
    rows = c.execute(f"SELECT id, folder, event_id FROM photos WHERE id IN ({qs}) AND status NOT IN ('missing','archived')",
                     ids).fetchall()
    if not rows:
        raise CantMove("Those photos aren't in the library any more.")
    name = (name or "").strip() or None
    place = (place or "").strip().strip("/") or None
    if event_id is not None:
        dest = c.execute("SELECT * FROM events WHERE id=?", (int(event_id),)).fetchone()
        if not dest:
            raise CantMove("That event isn't there any more.")
        rows = [r for r in rows if r["event_id"] != dest["id"]]
    elif not (name or place):
        raise CantMove("Give the new event a name or a place.")
    old_events = sorted({r["event_id"] for r in rows if r["event_id"]})
    removed = 0
    for oid in old_events:
        ev = c.execute("SELECT * FROM events WHERE id=?", (oid,)).fetchone()
        if not ev:
            continue
        moving = [r["id"] for r in rows if r["event_id"] == oid]
        members = [r[0] for r in c.execute(
            "SELECT id FROM photos WHERE event_id=? AND status NOT IN ('missing','archived')", (oid,))]
        mq = ",".join("?" * len(moving))
        # the AI's tags for the old event as a whole: on every one of its photos (same rule as regroup_events)
        shared = [r[0] for r in c.execute(
            f"SELECT pt.tag_id FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id IN ({','.join('?' * len(members))})"
            f" AND pt.source='claude' AND t.grp IN ({','.join('?' * len(EVENT_LEVEL_GROUPS))})"
            f" GROUP BY pt.tag_id HAVING COUNT(DISTINCT pt.photo_id) = ?",
            members + list(EVENT_LEVEL_GROUPS) + [len(members)],
        )] if len(members) > 1 else []
        if shared:
            removed += c.execute(
                f"DELETE FROM photo_tags WHERE source='claude' AND photo_id IN ({mq}) AND tag_id IN ({','.join('?' * len(shared))})",
                moving + shared,
            ).rowcount
        # the old event's own name and place no longer describe these photos
        for grp, old in (("Events", ev["name"]), ("Places", ev["place"])):
            tid = lib.tag_id(grp, old, create=False) if old else None
            if tid and not (grp == "Places" and place and lib.tag_id("Places", place, create=False) == tid):
                removed += c.execute(
                    f"UPDATE photo_tags SET status='rejected', source='user', updated_at=? WHERE tag_id=? AND photo_id IN ({mq})"
                    " AND status != 'rejected'", [now(), tid] + moving,
                ).rowcount
    if event_id is None:
        folders = sorted({r["folder"] for r in rows})
        eid = c.execute(
            "INSERT INTO events(folder, name, place, photo_count, source, status) VALUES (?,?,?,?, 'user', 'confirmed')",
            (_common_folder(folders), name, place, len(rows)),
        ).lastrowid
        dest_name, dest_place = name, place
    else:
        eid = dest["id"]
        dest_name, dest_place = dest["name"], dest["place"]
        c.execute("UPDATE events SET status='confirmed', source='user' WHERE id=?", (eid,))
    moved = [r["id"] for r in rows]
    c.executemany("UPDATE photos SET event_id=? WHERE id=?", [(eid, pid) for pid in moved])
    for pid in moved:
        if dest_name:
            lib.set_tag(pid, "Events", dest_name, "user")
        if dest_place:
            lib.set_tag(pid, "Places", dest_place, "user")
    for x in old_events + [eid]:
        _event_span(c, x)
    c.commit()
    return {"moved": len(moved), "event_id": eid, "tags_removed": removed}
