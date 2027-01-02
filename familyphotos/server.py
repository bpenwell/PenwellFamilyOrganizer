"""Local web server: serves the app UI and a small JSON API on 127.0.0.1 only."""
from __future__ import annotations

import base64
import hashlib
import json
import math
from collections import OrderedDict
import mimetypes
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import (__version__, account, agent_prompt, ahead, ai_tags, atlas, bestshot, blur, broken, changelog, claude_tags, copycheck, crop, datefix, desktop, desktopicon, diag, doclook, docread, documents, downloads, drives, dupes, faces, filedates, filing, foldernames, importclock, inventory, jobs, knownsums, labels, licensing, livephotos, longtasks, merge,
               metadata, onecopy, paths, people, pets, photomap, platforms, playable, portable, posters, printed, rescue, safety, screenshots, secondcheck, sharefile, search, sharpen, snapshots, speechoffer, splitevents, tagkinds, thumbcache, together, tones, tooearly, toolpics, transcribe, updater, vault, videos)
from . import foldertree, progress, ready
from .catalog import Library, now
from .scanner import ScanJob, pick_folders, picked_folders, unfinished, wants_documents


class AppState:
    def __init__(self):
        self.lock = threading.RLock()
        self.lib: Library | None = None
        self.claimed: str | None = None  # the open library's name in onecopy.py
        self.drive: dict | None = None
        self.scan: ScanJob | None = None
        self.next_folders: tuple[str, threading.Thread] | None = None  # (library, thread) that reads folders once the scan is done (`_read_later`)
        self.phone_scan: ScanJob | None = None  # reads what a phone sent while `scan` is still at the rest of the drive
        self.faces: faces.FaceJob | None = None
        self.pets: pets.PetJob | None = None
        self.printed: printed.PrintedJob | None = None
        self.warmer = None
        self.ready = None
        self.posters = None
        self.looks = None
        self.sharp = None
        self.shots = None  # screenshots.Finder
        self.tones = None
        self.doc_looks = None  # doclook.Looks: pictures of the documents
        self.keeper = None  # snapshots.Keeper
        self.bestshot = None
        self.people_look = None  # "No people" in the filters: the photos nobody looked at yet
        self.bestshot_at = 0.0
        self.sharpening = None
        self.deleting = None
        self.reorganizing = None  # reorganize.Reorganizer
        self.cloning = None       # clone.Cloner
        self.merge_look = None    # merge.Look
        self.merging = None       # merge.Merger
        self.comparing = None     # samefolders.Compare
        self.phone_sums = None    # knownsums.Listing
        self.file_dates = None    # filedates.Check
        self.checking_copy = None  # secondcheck.Check
        self.sharpen_setup = sharpen.Setup()
        self.transcribe: transcribe.TranscribeJob | None = None
        self.vault_job: vault.VaultJob | None = None
        self.phone_listers: dict = {}  # source id -> phones.Lister
        self.phone_import = None       # phones.Importer
        self.airdrop = None            # airdrop.AirDropSource, once somebody opened it
        self.phone_import_at = 0.0     # when the last import finished (listings older than this are redone)
        self.wifi = None               # phones.WifiReceiver
        self.closing = False           # an update is about to start the new copy: begin nothing new

    def scanning(self) -> bool:
        return self.scan_now() is not None

    def scan_now(self) -> ScanJob | None:
        """The scan that is going on: of the drive, or else of what a phone sent."""
        return next((s for s in (self.scan, self.phone_scan) if s and s.running()), None)

    def moving_files(self, scan: bool = True, importing: bool = False, deleting: bool = False, hiding: bool = False) -> str | None:
        """Why files can't be moved right now (another job is moving or reading them), or None.
        scan=False: a running scan is fine (it notices a photo that moved on the next pass).
        importing=True: an import asks for itself. deleting=True: so does a delete, which is added to the one going on.
        hiding=True: and so does hiding. Deleting and hiding wait for each other by themselves (`after`)."""
        if scan and self.scanning():
            return "The app is looking for new photos. Wait until it's done."
        if self.reorganizing and self.reorganizing.running():
            return "Photos are being sorted into folders. Wait for that to finish."
        if self.deleting and self.deleting.running and not deleting:
            return "Photos are being deleted, archived or put back. Wait for that to finish."
        if self.vault_job and self.vault_job.running() and not hiding:
            return "Photos are being hidden or put back. Wait for that to finish."
        if not importing and self.phone_import and self.phone_import.running():
            return "Photos are being imported from a phone. Wait for that to finish."
        if self.cloning and self.cloning.running():
            return "Your library is being copied to another drive. Wait for that to finish."
        if self.merging and self.merging.running():
            return "Names and tags from another drive are being brought in. Wait for that to finish."
        return None

    def require_lib(self) -> Library:
        if not self.lib:
            raise ApiError(409, "No library is open. Select a drive first.")
        if drive_gone(self.lib) and not reconnect_drive():
            raise ApiError(409, "The drive with your photos isn't connected any more. Plug it back in, "
                                "then try again.")
        return self.lib

    def require_organize(self) -> Library:
        """Editing is always allowed once a library is open (there used to be a Browse/Organize switch)."""
        return self.require_lib()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


STATE = AppState()
# shop links from a drive someone was given say so (licensing.shop_link)
licensing.handed_down = lambda: bool(STATE.lib and STATE.lib.info.get("cloned_from"))
copycheck.open_drive = lambda: STATE.drive if STATE.lib else None
licensing.open_library = lambda: STATE.lib  # its drive can carry the product key


def drive_gone(lib: Library) -> bool:
    """The open library's drive was pulled out, or came back under another letter (or another drive took its letter)."""
    if not os.path.isdir(lib.drive_root):
        return True
    if lib.info.get("stored_on") == "computer":
        return False
    info = paths.read_json(os.path.join(lib.lib_dir, drives.MARKER), None)
    return not info or info.get("id") != lib.info.get("id")


_reconnect_lock = threading.Lock()


def reconnect_drive() -> bool:
    """Open the library again where its drive is now (same volume, new letter). False if it isn't connected."""
    with _reconnect_lock:
        lib, drive = STATE.lib, STATE.drive
        if not lib or not drive_gone(lib):
            return True
        want = lib.info.get("id")
        found = None
        for d in drives.list_drives():  # same drive under a new letter (or a new mount path)
            if d.get("library") and (d.get("library_info") or {}).get("id") == want:
                found = d
                if d["volume_id"] == (drive or {}).get("volume_id"):
                    break
        if not found:
            return False
        try:
            if not open_library(found["volume_id"]).get("opened"):
                return False
        except ApiError:
            return False
        import logging

        logging.getLogger("familyphotos").info("the drive came back at %s: library opened again", found["root"])
        return True


def open_home_drive() -> str | None:
    """When the app runs from a photo drive, open that drive's library at start (a new computer knows no other)."""
    if STATE.lib:
        return None
    try:
        vid = portable.home_volume_id()
        if vid and open_library(vid).get("opened"):
            return vid
    except Exception as e:  # noqa: BLE001 - the page then shows the drives to pick from
        diag.record("Opening the drive the app runs from", e)
    finally:
        if STATE.lib:  # this thread shows the window from now on: a connection left here could keep the catalog locked until the app closes
            STATE.lib.close()
    return None


def _stop_imports_for(lib_dir: str) -> None:
    """Another library is being opened: an import into the one open now stops (it goes on in the background, so
    nothing else would). Opening the same one again leaves it running."""
    if STATE.lib is None or STATE.lib.lib_dir == lib_dir:
        return
    if STATE.wifi and STATE.wifi.on:
        STATE.wifi.stop("closed", wait=False)
    if STATE.phone_import and STATE.phone_import.running():
        STATE.phone_import.stop.set()


def damaged_library(d: dict, can_open: bool = False) -> dict:
    """The answer to "open this drive" when the library's file is damaged: what the family can do about it."""
    return {"damaged": True, "can_open": can_open, "drive": d, "copies": snapshots.copies(d["library"])}


def look_for_first_photos(lib: Library) -> bool:
    """An empty library was opened (a new drive, most likely) and there are photos on it now: scan by itself."""
    if lib.conn().execute("SELECT 1 FROM photos WHERE kind!='document' LIMIT 1").fetchone():
        return False
    look = ScanJob(Library(lib.drive_root, lib.lib_dir), include_documents=False)
    limit = threading.Timer(3, look.cancel)  # opening stays quick whatever is on the drive
    limit.daemon = True
    limit.start()
    try:
        return next(look._walk(""), None) is not None
    finally:
        limit.cancel()


def carry_on_looking(lib: Library, asked: bool = False) -> bool:
    """A scan was cut short (the app was closed, the drive unplugged): go on where it was, so the photos it didn't get to aren't
    missing without anybody knowing. One that somebody stopped waits until it's `asked` for."""
    left = unfinished(lib)
    if not left or (left["stopped"] and not asked) or STATE.scanning():
        return False
    start_scan({"folders": left["folders"]})
    return True


def _unread(lib: Library) -> bool:
    """For the list of years: photos are missing from it, and nothing is reading them."""
    return not STATE.scanning() and unfinished(lib) is not None


def open_library(volume_id: str, anyway: bool = False) -> dict:
    """Open a drive's library. `anyway`: a part of its file is damaged, but it opens (snapshots.SUSPECT)."""
    d = drives.get_drive(volume_id)
    if not d:
        raise ApiError(404, "That drive isn't connected any more. Press Refresh.")
    if drives.twins(volume_id):
        raise ApiError(409, "Two drives that are plugged in are exact copies of each other, so the app can't tell which one you mean. "
                            "Unplug the one you want to keep as it is, then press Open again.")
    if not d["library"]:
        return {"needs_scan": True, "drive": d}
    if d["read_only"] and (d.get("library_info") or {}).get("stored_on") != "computer":
        if platforms.system() == platforms.MAC and platforms.not_for_a_mac(d.get("fs")):
            raise ApiError(409, "This drive was set up for Windows, and a Mac can't save anything on it, so the app can't open it here. "
                                "Open it on a Windows computer. There you can hand down a copy to a drive formatted as exFAT, which works on both.")
        raise ApiError(409, "This drive is locked against changes, so your library can't open. "
                            "Turn off the small lock switch on the drive or its adapter, plug the drive in again, then press Open.")
    rescue.mend_marker(d)
    probe = None
    try:
        probe = snapshots.probe(d["library"])
        if d["library"] in snapshots.SUSPECT and not anyway:
            return damaged_library(d, can_open=True)
        return _open_library(d, probe)
    except sqlite3.DatabaseError as e:
        if not snapshots.is_damage(e):
            raise
        diag.record("Opening the library", e)
        snapshots.SUSPECT.add(d["library"])
        if STATE.lib and STATE.lib.lib_dir == d["library"]:
            close_library()
        return damaged_library(d)
    finally:
        if probe is not None:
            probe.close()


LET_GO_WAIT = 8  # seconds: a copy that was just closed still finishes the photo it was at


def _take_back(d: dict) -> int:
    """A library that was started over: what its damaged file still knows (rescue.py). Nothing has the catalog open here."""
    try:
        return rescue.adopt(d["root"], d["library"])
    except Exception as e:  # noqa: BLE001 - it opens as it is, and this is tried again the next time
        diag.record("Reading an earlier library file", e)
        return 0


def _open_library(d: dict, probe=None) -> dict:
    with STATE.lock:
        if STATE.scanning():
            raise ApiError(409, "The app is looking for new photos. Wait until it's done, or stop it first.")
        name = onecopy.library_name(d["library"])
        if not onecopy.claim(name, wait=LET_GO_WAIT):
            raise ApiError(409, "This drive is already open in another copy of Hand-Down Drive on this computer. Use that one, or "
                                "close it and press Open again. If you can't find it, restart the computer.")
        onecopy.let_go(STATE.claimed)
        STATE.claimed = name
        _stop_imports_for(d["library"])
        if STATE.lib:
            STATE.lib.release()
        vault.SESSION.lock_all()  # another drive (or the same one again): its hidden photos start locked
        back = 0
        if rescue.waiting(d["root"], d["library"]):
            if probe is not None:
                probe.close()
            back = _take_back(d)
        STATE.lib = Library(d["root"], d["library"]).hold()
        downloads.use(STATE.lib.lib_dir)
        rescue.remember_marker(STATE.lib)
        STATE.drive = d
        try:  # a hide the app was closed in the middle of: wipe what it didn't get to
            vault.finish_wipes(STATE.lib)
            from . import archive

            archive.finish_moves(STATE.lib)  # ... or of archiving: the photo is found where it went
            crop.finish_changes(STATE.lib)  # ... or of a crop or a turn
            snapshots.tidy(STATE.lib)
            if not STATE.lib.meta_get("scan_unfinished"):  # a drive from before Progress: its start is worked out once
                progress.begin(STATE.lib, about=True)
        except (OSError, sqlite3.Error):
            STATE.lib.undo_unsaved()
        if STATE.ready:
            STATE.ready.stop.set()
        STATE.ready = ready.Ready(STATE.lib, (_progress_page, _progress_people), busy=lambda: bool(STATE.moving_files())).start()
        # One after the other: they all read the same drive, and a hard disk that has to jump between them is slower at
        # everything. The small pictures come first: the page shows them, and the look-alike check reads them.
        _begin_check("warmer", STATE.lib)
        _begin_check("posters", STATE.lib)
        if STATE.doc_looks:
            STATE.doc_looks.stop.set()
            STATE.doc_looks = None
        look_at_documents(STATE.lib)
        for name in ("looks", "sharp", "shots"):
            _begin_check(name, STATE.lib)
        _start_bestshot(STATE.lib)
        _start_keeper(STATE.lib)
        if STATE.transcribe:
            STATE.transcribe.halt()
            STATE.transcribe = None
        _resume_transcribe(STATE.lib)
        _resume_faces(STATE.lib)
        _resume_pets(STATE.lib)
        _resume_printed(STATE.lib)
        if STATE.phone_sums:
            STATE.phone_sums.ctl.halt()
            STATE.phone_sums = None
        _list_known(STATE.lib)
        ai_tags.halt()  # AI tags worked on the drive that was open
        _stop_comparing()
        _counts.clear()
    claude_tags.refresh(STATE.lib)
    portable.note_running(STATE.lib, d)
    s = paths.settings()
    s["last_volume_id"] = d["volume_id"]
    paths.save_settings(s)
    out = {"opened": True, "library": STATE.lib.describe(), "drive": d}
    if back > 0:
        out["rescued"] = back
    try:
        if look_for_first_photos(STATE.lib):
            start_scan({})
            out["scanning"] = True
        elif carry_on_looking(STATE.lib):
            out["carrying_on"] = True
        _read_later(STATE.lib, [])  # folders that were still waiting when the app was closed
    except (ApiError, OSError, sqlite3.Error):
        STATE.lib.undo_unsaved()
    try:  # before anything older is moved by itself: does an earlier "go on without a copy" still hold?
        copycheck.notice_if_said(STATE.lib)
    except (OSError, sqlite3.Error) as e:
        STATE.lib.undo_unsaved()
        diag.record("Looking for a copy of this drive", e)
    _finish_moves(STATE.lib)
    _finish_imports(STATE.lib)
    _resume_ai_tags(STATE.lib)
    return out


CHECKS = {  # begun each time a drive opens, and again from Long tasks after somebody stopped one
    "warmer": lambda lib: thumbcache.Warmer(lib, busy=_after()),
    "posters": lambda lib: posters.Posters(lib, busy=_after()),
    "looks": lambda lib: dupes.LookHasher(lib, busy=_after("warmer")),
    "sharp": lambda lib: blur.Scorer(lib, busy=_after("warmer", "looks")),
    "shots": lambda lib: screenshots.Finder(lib, busy=_after("warmer", "looks", "sharp")),
}


def _progress_page(lib: Library) -> dict:
    return _cached(lib, "progress", "page", lambda: progress.page(lib))


def _progress_people(lib: Library) -> dict:
    return _cached(lib, "progress", "people", lambda: progress.people(lib))


def _begin_check(name: str, lib: Library) -> None:
    was = getattr(STATE, name)
    if was:
        was.stop.set()
    setattr(STATE, name, CHECKS[name](lib).start())


def _start_keeper(lib: Library) -> None:
    """The daily spare copy of the catalog (snapshots.py) waits while photos are read, moved or hidden."""
    if STATE.keeper:
        STATE.keeper.stop.set()
    STATE.keeper = snapshots.Keeper(lib, busy=lambda: bool(STATE.moving_files()),
                                    scanning=lambda: STATE.scanning() and not STATE.moving_files(scan=False)).start()


def close_library() -> None:
    """Stop everything that works on the open library and let go of its drive."""
    with STATE.lock:
        for job in (STATE.warmer, STATE.posters, STATE.doc_looks, STATE.looks, STATE.sharp, STATE.shots, STATE.tones, STATE.bestshot, STATE.people_look, STATE.sharpening, STATE.keeper, STATE.ready):
            if job:
                job.stop.set()
        _stop_comparing()
        _counts.clear()
        if STATE.transcribe:
            STATE.transcribe.halt()
        ai_tags.halt()
        if STATE.wifi:
            STATE.wifi.stop("closed", wait=False)
        ahead.close()
        # the jobs that work on the library's files stop between files too: left running, they kept saving
        # to a library the page shows as closed and blocked the same jobs on the next drive
        if STATE.faces and STATE.faces.active:
            STATE.faces.ctl.halt()
        _halt_pets()
        for scan in (STATE.scan, STATE.phone_scan):
            if scan:
                scan.cancel()
        for job in (STATE.deleting, STATE.vault_job, STATE.reorganizing, STATE.phone_import, STATE.cloning, STATE.merging,
                    STATE.comparing, STATE.file_dates, STATE.checking_copy):
            if job:
                job.stop.set()
        if STATE.merge_look:
            STATE.merge_look.close()
        STATE.merge_look = STATE.merging = None
        STATE.warmer = STATE.posters = STATE.transcribe = STATE.wifi = STATE.keeper = STATE.ready = None
        STATE.phone_listers = {}
        STATE.airdrop = None
        STATE.comparing = STATE.file_dates = STATE.checking_copy = None
        if STATE.lib:
            STATE.lib.release()
        STATE.lib = STATE.drive = None
        onecopy.let_go(STATE.claimed)
        STATE.claimed = None
        vault.SESSION.lock_all()


def repair_library(body: dict) -> dict:
    """A damaged library, from the drive list: put a spare copy in its place, or start it over with a scan.
    Only when it really is damaged; the damaged file is set aside, never deleted."""
    d = drives.get_drive(str(body.get("volume_id") or ""))
    if not d or not d["library"]:
        raise ApiError(404, "That drive isn't connected any more. Plug it in and try again.")
    lib_dir = d["library"]
    if lib_dir not in snapshots.SUSPECT:
        raise ApiError(409, "This library opens fine, so there is nothing to put right.")
    if body.get("confirm") is not True:
        raise ApiError(400, "Confirm it first.")
    busy = STATE.moving_files()
    if busy:
        raise ApiError(409, busy)
    if STATE.lib and STATE.lib.lib_dir == lib_dir:
        close_library()
    try:
        if body.get("copy"):
            snapshots.restore(lib_dir, str(body["copy"]))
            return open_library(d["volume_id"])
        got = rescue.mend(d["root"], lib_dir)
        if got is None:
            snapshots.start_over(lib_dir)
        lib = Library(d["root"], lib_dir)
        snapshots.bring_back_stories(lib)
        lib.close()
        start_scan({"volume_id": d["volume_id"]})
        return {"scanning": True, "drive": d, "rescued": got or 0}
    except snapshots.CantRestore as e:
        raise ApiError(409, str(e))


def folder_list() -> dict:
    """Original folders › the list that opens without the app: write it on the drive."""
    from . import folderlist, reorganize

    lib = STATE.require_lib()
    if reorganize.can_apply(lib):
        raise ApiError(409, "Your library is kept on this computer, so nothing is written on the drive.")
    try:
        return folderlist.make(lib)
    except OSError as e:
        raise ApiError(409, "Couldn't write the list. " + diag.plain(e))


def open_drive_folder() -> dict:
    """Show the open drive in this computer's own file window, to copy photos in."""
    lib = STATE.require_lib()
    try:
        if sys.platform == "win32":
            os.startfile(lib.drive_root)  # noqa: S606 (the drive that's open, never a path from the page)
        else:
            import subprocess

            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", lib.drive_root],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        diag.record("Opening the drive's folder", e)
        raise ApiError(409, "Couldn't open the drive. Open it in your file manager instead.")
    return {"ok": True}


def open_document(body: dict) -> dict:
    """A document in this computer's own program (Word, Excel...), or its folder. By its number in the library, never by a path."""
    lib = STATE.require_lib()
    pid, how = body.get("id"), body.get("how", "program")
    if type(pid) is not int or how not in ("program", "folder"):
        raise ApiError(400, "Select a document to open.")
    try:
        documents.open_here(lib, pid, how)
    except documents.CantOpen as e:
        raise ApiError(404, str(e))
    except OSError as e:
        diag.record("Opening a document", e)
        raise ApiError(409, "This computer couldn't open the document. It may not have a program for this kind of file. The document is fine.")
    return {"ok": True}


def start_scan(body: dict) -> dict:
    volume_id = body.get("volume_id")
    location = body.get("store", "drive")
    d = drives.get_drive(volume_id) if volume_id else (STATE.drive and drives.get_drive(STATE.drive["volume_id"]))
    if not d:
        raise ApiError(404, "That drive isn't connected any more.")
    with STATE.lock:
        if STATE.scanning():
            raise ApiError(409, "The app is already looking for photos.")
        if STATE.reorganizing and STATE.reorganizing.running():
            raise ApiError(409, "Photos are being sorted into folders. Press Refresh when that's done.")
        if STATE.merging and STATE.merging.running():
            raise ApiError(409, "Names and tags from another drive are being brought in. Press Refresh when that's done.")
        lib_dir = d["library"]
        if not lib_dir:
            if location == "drive" and d["read_only"]:
                raise ApiError(400, "This drive is locked against changes, so choose 'On this computer only'.")
            lib_dir = os.path.join(d["root"], drives.LIB_DIR) if location == "drive" else drives.local_library_dir(d["volume_id"])
            lib = Library.create(d["root"], lib_dir, body.get("name") or drives.library_name(d["label"]), d["volume_id"], location)
            lib.close()
            _take_back({**d, "library": lib_dir})  # Windows' repair can take the whole library away, and leave a piece or a spare copy
        else:
            lib = Library(d["root"], lib_dir)
        _stop_imports_for(lib_dir)
        if STATE.lib and STATE.lib is not lib:
            STATE.lib.release()
        STATE.lib, STATE.drive = lib.hold(), d
        rescue.remember_marker(lib)
        if not STATE.keeper or STATE.keeper.lib.lib_dir != lib_dir:  # a new library is never "opened"
            _start_keeper(lib)
        folders = [_inside_drive(f) for f in (body.get("folders") or []) if isinstance(f, str)]
        before = picked_folders(lib)
        if "skip" in body:  # picked in the scan box: later scans keep to it
            pick_folders(lib, folders, [_inside_drive(f) for f in body["skip"] or [] if isinstance(f, str)])
            labels.after_picking(lib, before)
        picked = picked_folders(lib)
        private = labels.private_check(lib)
        if folders and all(private(f) for f in folders if f) and "" not in folders:
            raise ApiError(409, "That folder is private. Change that first, in Manage › Folders › Your folders.")
        folders = picked["take"] if "skip" in body else [f for f in folders if not f or not private(f)] or picked["take"]
        if STATE.faces and STATE.faces.active:  # one writer at a time; faces pick up again after the scan
            STATE.faces.ctl.halt()  # not Stop: face finding carries on after the scan
        # the scan thread gets its own Library so it has its own database connection
        if "include_documents" in body:
            lib.meta_set("include_documents", "1" if body["include_documents"] else "")
        STATE.scan = ScanJob(Library(d["root"], lib_dir), folders or None)
        STATE.scan.skip = labels.left_out(lib)
        STATE.scan.repicked = picked != before
        STATE.scan.carry_on = True
        STATE.scan.after = _after_photos
        STATE.scan.ctl.busy = _phone_first
        STATE.scan.start()
    s = paths.settings()
    s["last_volume_id"] = d["volume_id"]
    paths.save_settings(s)
    return {"started": True}


def _resume_faces(lib: Library) -> None:
    """Carry on finding faces if it was running (or paused) when the app last closed or updated, and begin in a library
    where somebody said yes and it never ran."""
    try:
        wanted = lib.meta_get("faces_state", "") or ("running" if _faces_first_time(lib) else "")
        if wanted == "done" and FACES_BY_ITSELF and faces.agreed(lib) and (faces.turned_due(lib) or faces.doubts_due(lib)):
            wanted = "running"  # done by a version that missed the faces in photos lying on their side: those are looked at once more. Or one that didn't look twice: hands and tires among the faces go
    except Exception:
        return
    if wanted not in ("running", "paused") or not faces.support().get("models_ready"):
        return
    if STATE.faces and STATE.faces.active:
        return
    if wanted == "running":  # duplicates first, here too
        _after_photos(lib)
        return
    STATE.faces = faces.FaceJob(Library(lib.drive_root, lib.lib_dir), start_paused=True).start()


def _resume_transcribe(lib: Library) -> None:
    """Carry on with speech to text if it was running (or paused) when the app last closed."""
    try:
        wanted = lib.meta_get("transcribe_state", "")
    except Exception:
        return
    if wanted not in ("running", "paused") or not transcribe.SETUP.status()["installed"]:
        return
    if not licensing.unlocked_for(lib):  # it carries on the next time the drive opens with a key
        return

    def go():
        if wanted == "running" and transcribe.script_running():
            return  # the old script is still going; the family starts the app's run when it's done
        with STATE.lock:
            if STATE.lib is not None and STATE.lib.lib_dir == lib.lib_dir and not STATE.transcribe:
                STATE.transcribe = transcribe.TranscribeJob(lib, busy=_after(),
                                                            start_paused=wanted == "paused").start()

    threading.Thread(target=go, daemon=True).start()


AI_STATE = "ai_tags_state"  # only between an update and the next time the drive opens: AI tags were at work


def _ai_busy() -> bool:
    return bool(_after()() or (STATE.vault_job and STATE.vault_job.running()))


def _keep_ai_tags() -> None:
    r = ai_tags.RUNNER
    if r and r.running() and not r.stop.is_set():
        try:
            r.lib.meta_set(AI_STATE, "paused" if r.ctl.paused else "running")
        except sqlite3.Error as e:  # nothing is lost: "Start tagging" goes on with the next event
            diag.record("Keeping AI tags for after the update", e)


def _resume_ai_tags(lib: Library) -> None:
    """Carry on with AI tags when an update cut them off. Closing the app doesn't do this: that can be meant as a stop."""
    try:
        was = lib.meta_get(AI_STATE, "")
        if not was:
            return
        lib.meta_set(AI_STATE, "")
        if licensing.unlocked_for(lib):
            ai_tags.start(lib, busy=_ai_busy, paused=was == "paused")
    except (ai_tags.CantRun, sqlite3.Error) as e:
        diag.record("Going on with AI tags", e)


def start_transcribe() -> dict:
    lib = STATE.require_lib()
    if not transcribe.SETUP.status()["installed"]:
        raise ApiError(409, "Set up speech to text first.")
    with STATE.lock:
        if STATE.transcribe and STATE.transcribe.state == "working":
            STATE.transcribe.resume()
            return transcribe_status()
    if transcribe.script_running():
        raise ApiError(409, "The older speech-to-text window is still open. Close it, then press Start here. "
                            "Finished tapes are kept.")
    imported = transcribe.import_script(lib)
    with STATE.lock:
        STATE.transcribe = transcribe.TranscribeJob(lib, busy=_after()).start()
    out = transcribe_status()
    out["imported"] = imported
    return out


def tasks_overview() -> dict:
    """Manage › Long tasks."""
    lib = STATE.require_lib()
    return longtasks.overview(lib, STATE, licensing.unlocked_for(lib))


def _start_task(lib: Library, key: str) -> None:
    """Start one task from Long tasks, or let it go on. The locked ones are the ones that need a key on their own page too."""
    ctl = jobs.get(key)
    if ctl and ctl.state == "working" and not ctl.stopping:
        ctl.resume()
        return
    if key in ("transcribe", "aitags") and not licensing.unlocked_for(lib):
        raise ApiError(402, licensing.NEEDED)
    check = {b[0]: b[1] for b in longtasks.BY_ITSELF}.get(key)
    if key == "scan":
        carry_on_looking(lib, asked=True)
    elif key == "documents":
        look_at_documents(lib)
    elif key == "bestshot":
        _start_bestshot(lib)
    elif check:
        with STATE.lock:
            _begin_check(check, lib)
    elif key == "faces":
        if STATE.scanning() and faces.agreed(lib) and faces.support().get("models_ready"):
            lib.meta_set("faces_state", "running")  # it begins by itself after the photos (AfterPhotos)
        else:
            start_faces()
    elif key == "pets":
        start_pets()
    elif key == "filedates":
        file_dates_action("/api/file-dates/scan", {})
    elif key == "printed":
        start_printed()
    elif key == "transcribe":
        start_transcribe()
    elif key == "aitags":
        try:
            ai_tags.start(lib, busy=_ai_busy)
        except ai_tags.CantRun as e:
            raise ApiError(409, str(e))
    elif key == "tones":
        thumbs_colors(lib, {"why": {}}, again=True, everything=True)
    else:
        raise ApiError(404, "That task isn't on the list any more.")


def start_tasks(body: dict) -> dict:
    """The ones that were ticked, in the order of the list. One that can't start doesn't hold up the others: the page says why."""
    lib = STATE.require_lib()
    keys = body.get("keys")
    if not isinstance(keys, list) or not keys:
        raise ApiError(400, "Tick a task first.")
    started, problems = [], []
    for key in sorted({str(k) for k in keys}, key=lambda k: longtasks.ORDER.index(k) if k in longtasks.ORDER else 99):
        try:
            _start_task(lib, key)
            started.append(key)
        except ApiError as e:
            problems.append({"key": key, "message": e.message})
    longtasks.count_again()
    return {"started": started, "problems": problems}


def transcribe_status() -> dict:
    lib = STATE.require_lib()
    job = STATE.transcribe if STATE.transcribe and STATE.transcribe.lib.lib_dir == lib.lib_dir else None
    return {"setup": transcribe.SETUP.status(), "summary": transcribe.summary(lib),
            "job": job.status() if job else None}


def speech_offer() -> dict:
    """The Videos tab asks whether to mention speech to text. While lengths are still being read it asks again."""
    lib = STATE.require_lib()
    lib_dir = lib.lib_dir
    if STATE.scanning() or speechoffer.measure(lib, alive=lambda: _open_now(lib_dir), busy=STATE.scanning):
        return {"measuring": True, "offer": None}
    offer = speechoffer.known(lib)
    if offer:
        setup = transcribe.SETUP.status()
        offer.update(unlocked=licensing.unlocked_for(lib), download_mb=0 if setup["installed"] else setup["download_mb"])
    return {"measuring": False, "offer": offer}


def _inside_drive(path: str) -> str:
    """A folder on a drive as the page writes it ("Trips/PEI"), never one outside it."""
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    if any(p in (".", "..") or ":" in p for p in parts):
        raise ApiError(400, "That folder isn't on the drive.")
    return "/".join(parts)


def folders_in(volume_id: str, path: str = "") -> list[dict]:
    """The folders in a drive's folder, for picking: how many photos and videos are right in each, and if it has folders too."""
    d = drives.get_drive(volume_id)
    if not d:
        raise ApiError(404, "Drive not found.")
    path = _inside_drive(path)
    here = os.path.join(d["root"], *path.split("/")) if path else d["root"]
    out = []
    try:
        for name in foldertree.look(here)[0]:
            f = {"name": name, "path": f"{path}/{name}" if path else name, "media": 0, "docs": 0, "more": False}
            try:
                inside, f["media"], f["docs"] = foldertree.look(os.path.join(here, name))
                f["more"] = bool(inside)
            except OSError:
                f["closed"] = True
            out.append(f)
    except OSError as ex:
        raise ApiError(500, "Couldn't read the drive. " + diag.plain(ex))
    return out


def _with_labels(d: dict | None, folders: list[dict]) -> list[dict]:
    """The folders of a list with what was said of them, when they're on the drive of the open library."""
    lib = STATE.lib
    # (by the drive too: its folders may have been listed before it had a library)
    if folders and lib and d and (d["library"] == lib.lib_dir or STATE.drive and d["volume_id"] == STATE.drive["volume_id"]):
        from . import ownfolders

        said = labels.states(lib, [f["path"] for f in folders])
        tags = ownfolders.states(lib, [f["path"] for f in folders])
        for f in folders:
            f["label"] = said[f["path"]]["label"]
            f.update({k: tags[f["path"]][k] for k in ("tag", "tags", "tag_said", "tags_inside")})
            f["here"] = _in_library(lib, f["path"])
    return folders


def _in_library(lib: Library, folder: str) -> bool:
    """Photos in this folder, or in one inside it, are in the library now."""
    where, args = ("path > ? AND path < ? AND ", (folder + "/", folder + "0")) if folder else ("", ())  # "0" comes right after "/"
    return lib.conn().execute(f"SELECT 1 FROM photos WHERE {where}status NOT IN ('missing','archived') LIMIT 1", args).fetchone() is not None


def folders_quick(volume_id: str, path: str, again: bool = False) -> dict:
    """The folders in a drive's folder without waiting for what's in them. "" opens the list: the reading ahead starts.
    `again`: read this one folder from the drive now, in case it changed since."""
    path = _inside_drive(path)
    t = foldertree.of(volume_id) if path or again else None
    if t is None:
        d = drives.get_drive(volume_id)
        if not d:
            raise ApiError(404, "Drive not found.")
        t = foldertree.tree(d)
    picked, here, docs = {"take": [], "skip": []}, False, False
    if not path and STATE.lib and t.drive["library"] == STATE.lib.lib_dir:
        picked, here, docs = labels.tidy(STATE.lib), _in_library(STATE.lib, ""), wants_documents(STATE.lib)
    try:
        node = t.again(path) if again else t.folder(path) if path else t.open()
    except OSError as ex:
        raise ApiError(500, "Couldn't read the drive. " + diag.plain(ex))
    if node is None:
        raise ApiError(404, "That folder isn't on the drive any more.")
    if node.closed:
        raise ApiError(500, "That folder won't open.")
    return {"folders": _with_labels(t.drive, foldertree.listing(node, path)), "picked": picked, "here": here, "documents": docs}


def folders_ahead(volume_id: str, paths: list[str], counts: list[str]) -> dict:
    """What was read by now of the folders on the page's screen."""
    t = foldertree.of(volume_id)
    if t is None:  # the app was started again since the list was opened
        d = drives.get_drive(volume_id)
        if not d:
            raise ApiError(404, "Drive not found.")
        t = foldertree.tree(d)
        t.open()
    try:
        out = t.ahead([_inside_drive(p) for p in paths], [_inside_drive(p) for p in counts])
    except OSError as ex:
        raise ApiError(404, "Couldn't read the drive. " + diag.plain(ex))
    _with_labels(t.drive, [f for o in out["folders"] for f in [o, *o.get("inside", [])]])
    return out


def folder_labels(path: str) -> dict:
    """What the folders in one folder of the drive are: family, work, private, or not said yet."""
    lib = STATE.require_lib()
    labels.tidy(lib)
    found = folders_in(STATE.drive["volume_id"], path)
    said = labels.states(lib, [f["path"] for f in found])
    for f in found:
        f["to_check"] = len(labels.to_check(lib, f["path"])) if f["more"] and said[f["path"]]["label"] != "private" else 0
    return {"folders": [{**f, **said[f["path"]]} for f in found], "wait": labels.new_folders_wait(lib),
            "busy": STATE.moving_files()}


def label_folder(body: dict) -> dict:
    lib = STATE.require_lib()
    with STATE.lock:
        # a scan going on would bring photos that leave straight back; a folder that joins waits for its turn (`_read_later`)
        busy = STATE.moving_files(scan=not ("scan" in body or body.get("label") == "family"))
        if busy:
            raise ApiError(409, busy)
        if "wait" in body:
            return {"wait": labels.new_folders_wait(lib, bool(body["wait"]))}
        if "scan" in body:  # gone through a folder: read the ones that are family now, together
            picks = labels.Picks(picked_folders(lib))
            rels = [r for r in (_inside_drive(str(x)) for x in body["scan"] or []) if r and picks.on(r)]
            if rels:
                _scan_family(lib, rels)
            return {"scan": rels}
        rel = _inside_drive(str(body.get("path") or ""))
        if not rel or not os.path.isdir(lib.abs_path(rel)):
            raise ApiError(404, "That folder isn't on the drive any more.")
        if body.get("hold_back"):
            return labels.hold_back(lib, rel)
        said = labels.states(lib, [rel])[rel]
        # in the library already, with everything in it: there is nothing to read (Refresh looks for files that were added since)
        had = said["label"] == "family" and not said["inside"] and not any(f.startswith(rel.lower() + "/") for f in labels.kept_out(lib))
        try:
            out = labels.set_label(lib, rel, str(body.get("label") or ""))
        except ValueError as e:
            raise ApiError(400, str(e))
        if had:
            out["scan"] = None
        if out["scan"] and not body.get("later"):
            _scan_family(lib, [out["scan"]])
    return out


def _after(*names: str):
    """For a job's `busy`: what it waits for, by its label, while a scan or one of these jobs is at work (one that was paused
    isn't waited for). "" when it can go on. A job that is waiting itself names the one at the front of the line."""
    def busy() -> str:
        scan = STATE.scan_now()
        if scan:
            return scan.ctl.label
        for name in names:
            job = getattr(STATE, name)
            going = job is not None and (job.active if name == "faces" else job.thread.is_alive())
            if going and not job.ctl.paused:
                return job.ctl.waiting_for or job.ctl.label
        return ""

    return busy


def _scan_family(lib: Library, folders: list[str]) -> None:
    """Read folders that just became family, after the scan that is going on. The caller holds the lock and knows that nothing is moving files."""
    if STATE.scanning():
        _read_later(lib, folders)
        return
    if STATE.faces and STATE.faces.active:
        STATE.faces.ctl.halt()
    STATE.scan = ScanJob(Library(lib.drive_root, lib.lib_dir), folders)
    STATE.scan.skip = labels.left_out(lib)
    STATE.scan.carry_on = True
    STATE.scan.after = _after_photos
    STATE.scan.ctl.busy = _phone_first
    STATE.scan.start()


NEXT_FOLDERS = labels.NEXT


def _next_folders(lib: Library) -> list[str]:
    try:
        return [str(f) for f in json.loads(lib.meta_get(NEXT_FOLDERS) or "[]")]
    except (ValueError, TypeError):
        return []


def _read_later(lib: Library, folders: list[str]) -> None:
    """Folders that joined the library while another scan is at work: they're read by themselves when it's done, also after the app was closed."""
    with STATE.lock:
        todo = _next_folders(lib)
        todo += [f for f in folders if f not in todo]
        if not todo:
            return
        if folders:
            lib.meta_set(NEXT_FOLDERS, json.dumps(todo))
        if _folders_waiting():
            return
        t = threading.Thread(target=_read_next, args=(lib.drive_root, lib.lib_dir), name="next-folders", daemon=True)
        STATE.next_folders = (lib.lib_dir, t)
        t.start()


def _folders_waiting() -> bool:
    n = STATE.next_folders
    return bool(n and n[1].is_alive() and STATE.lib and n[0] == STATE.lib.lib_dir)


def _read_next(root: str, lib_dir: str) -> None:
    lib = Library(root, lib_dir)
    try:
        while _open_now(lib_dir):
            with STATE.lock:
                s = STATE.scan
                if _open_now(lib_dir) and not STATE.moving_files() and not (s and s._thread.is_alive()):
                    picks = labels.Picks(picked_folders(lib))
                    todo = [f for f in _next_folders(lib) if picks.on(f)]
                    if s and s.state in ("cancelled", "error") and s.lib.lib_dir == lib_dir:
                        # stopped, or the drive has trouble: these wait together with what that scan didn't get to
                        left = unfinished(lib) or {"folders": [], "stopped": s.by_hand}
                        lib.meta_set("scan_unfinished", json.dumps({**left, "folders": sorted({*left["folders"], *todo})}) if todo else lib.meta_get("scan_unfinished") or "")
                    elif todo:
                        _scan_family(lib, todo)
                    lib.meta_set(NEXT_FOLDERS, "")
                    return
            time.sleep(0.3)
    except (OSError, sqlite3.Error) as e:  # they're still noted, and read when the drive opens again
        diag.record("Reading the folders that were added", e)
    finally:
        lib.close()


def _scan_status() -> dict:
    """The scan for the page. `waiting`: another one follows by itself, so it isn't over when this one is."""
    return {**(STATE.scan.status() if STATE.scan else {"state": "idle"}), "waiting": _folders_waiting()}


def _start_bestshot(lib: Library) -> None:
    """Rate the faces in look-alike sets (best shot) once the scan and the look check are out of the way."""
    if STATE.bestshot and STATE.bestshot.state in ("starting", "working") and not STATE.bestshot.stop.is_set():
        return
    STATE.bestshot_at = time.time()
    STATE.bestshot = bestshot.Rater(lib, busy=_after("looks", "sharp", "faces"), sets=_dupes, people_busy=_after("looks", "sharp")).start()


BLURRY_SHOW = {
    "all": "All",
    "sharper": "Has a sharper copy or look-alike",
    "nopeople": "No one in it",
    "maybe": "Maybe someone",
    "people": "Someone in it",
    "small": "Small pictures (under 1 megapixel)",
}


def _sharper_elsewhere(lib: Library) -> set[int]:
    """Blurry photos that are in a duplicate or look-alike set with a sharp photo: deleting the blurry one
    loses the least."""
    d = _dupes(lib)
    out: set[int] = set()
    for g in d["groups"]:
        if any(not x["blurry"] and x["blur_pct"] is not None for x in g["items"]):
            out.update(x["id"] for x in g["items"] if x["blurry"])
    return out


def blurry_list(lib: Library, params: dict, sharper: set | None = None) -> dict:
    """Photos that look out of focus or shaken, blurriest first (or by date). ?fine=1 lists ones marked fine.
    ?show= narrows the list (see BLURRY_SHOW); ?ids=1 answers only the ids of the whole list.
    `sharper`: the ones with a sharper copy, when the caller has them (or can't know them yet)."""
    c = lib.conn()
    blur.ensure_schema(c)
    dupes.ensure_schema(c)
    bestshot.ensure_schema(c)
    fine = (params.get("fine") or [""])[0] == "1"
    here, leaving = search.not_leaving(params.get("leaving"))
    here = f"p.status NOT IN ('missing','archived') AND {here}"
    base = f"{here} AND " + ("p.kind='photo' AND p.blur_ok=1" if fine else blur.blurry_sql())
    people = bestshot.level_sql(c)
    if sharper is None:
        sharper = _sharper_elsewhere(lib) if not fine else set()
    shows = {
        "all": "1",
        "sharper": f"p.id IN ({','.join(str(int(i)) for i in sharper) or 'NULL'})",
        "nopeople": f"{people} = {bestshot.NO}",
        "maybe": f"{people} IN ({bestshot.MAYBE}, {bestshot.NOT_YET})",
        "people": f"{people} = {bestshot.YES}",
        "small": "(p.width IS NOT NULL AND p.width * p.height < 1000000)",
    }
    show = (params.get("show") or ["all"])[0]
    if show not in shows:
        show = "all"
    where = f"{base} AND {shows[show]}"
    args: list = [*leaving]
    if params.get("year"):
        y = int(params["year"][0])
        where += " AND p.taken_at >= ? AND p.taken_at < ?"
        args += [f"{y:04d}", f"{y + 1:04d}"]
    if (params.get("ids") or [""])[0] == "1":
        return {"ids": [r[0] for r in c.execute(f"SELECT p.id FROM photos p WHERE {where}", args)]}
    order = ("p.taken_at IS NULL, p.taken_at, p.path" if (params.get("sort") or [""])[0] == "date"
             else "p.sharpness, p.path")
    limit = max(1, min(int((params.get("limit") or ["200"])[0]), 1000))  # -1 would mean no limit to SQLite
    offset = max(0, int((params.get("offset") or ["0"])[0]))
    total = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {where}", args).fetchone()[0]
    rows = c.execute(
        f"SELECT p.id, p.path, p.folder, p.filename, p.kind, p.taken_at, p.date_source, p.width, p.height, p.size,"
        f" p.thumb, p.status, p.sharpness, {people} AS people,"
        f" (SELECT e.photo_id FROM enhanced e WHERE e.source_id=p.id ORDER BY e.id DESC LIMIT 1)"
        f" AS copy_id FROM photos p WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
        args + [limit, offset],
    ).fetchall()
    items = []
    for r in rows:
        it = dict(r)
        it["blur_pct"] = blur.blur_pct(r["sharpness"])
        it["people"], it["maybe"] = r["people"] == bestshot.YES, r["people"] in (bestshot.MAYBE, bestshot.NOT_YET)
        it["sharper_copy"] = r["id"] in sharper
        items.append(it)
    years = c.execute(
        f"SELECT substr(p.taken_at,1,4) y, COUNT(*) n FROM photos p WHERE"
        f" {here} AND {blur.blurry_sql()} AND p.taken_at IS NOT NULL GROUP BY y ORDER BY y DESC", leaving
    ).fetchall()
    counts = {} if fine else {k: c.execute(f"SELECT COUNT(*) FROM photos p WHERE {base} AND {q}", leaving).fetchone()[0]
                              for k, q in shows.items()}
    marked_fine = c.execute("SELECT COUNT(*) FROM photos WHERE status NOT IN ('missing','archived') AND blur_ok=1").fetchone()[0]
    # originals that already have an AI-sharpened copy: the family wants only the copy in searches (2.3)
    originals = [dict(r) for r in c.execute(
        "SELECT o.id, e.photo_id AS copy_id FROM enhanced e JOIN photos o ON o.id=e.source_id JOIN photos cp ON cp.id=e.photo_id"
        " WHERE o.status NOT IN ('missing','archived') AND cp.status NOT IN ('missing','archived')")]
    return {"total": total, "offset": offset, "items": items, "years": [dict(r) for r in years],
            "sharpened_originals": originals, "marked_fine": marked_fine, "cutoff": blur.BLURRY_BELOW, "show": show,
            "shows": [{"key": k, "label": v, "n": counts.get(k)} for k, v in BLURRY_SHOW.items()]}


def thumbs_seen(lib: Library) -> dict:
    return _cached(lib, "thumbs", "look", lambda: toolpics.look(lib))


def thumbs_colors(lib: Library, seen: dict, again: bool = False, everything: bool = False) -> dict:
    """How far the colors of the thumbnails are (tones.py). What wasn't measured yet is begun when the page opens; after a stop, or when
    it didn't work, only when somebody asks (`again`). `everything`: every photo in the library, for "Plain photos"."""
    with STATE.lock:
        job = STATE.tones if STATE.tones and STATE.tones.lib.lib_dir == lib.lib_dir else None
        if not (job and job.thread.is_alive()):
            todo = tones.missing(lib, None if everything else seen["why"].keys() - _leaving(lib))
            if todo and (again or not job or job.state == "done" or everything and not job.everything):
                job = STATE.tones = tones.Measurer(lib, todo, everything).start()
            elif not todo:
                return {"state": "done"}
        st = job.ctl.status()
        return {"state": st["state"], "done": job.done, "total": job.total, "eta_seconds": st["eta_seconds"]}


def thumbs_dates(lib: Library) -> dict:
    """The dates that thumbnails know and their full-size photos don't, saved on those photos like a date fixed by hand
    (Manage › Dates can put them in the files, or take them back)."""
    n = 0
    for t, photo in thumbs_seen(lib)["dates"].items():
        edit_tags({"ids": [photo], "date_from": t})
        n += 1
    return {"changed": n}


COMPARE = "Finding Duplicates"
_comparing: dict = {}  # db_path -> the jobs.Job of a comparison going on now
_counts: dict = {}     # db_path -> what Manage's comparison last found, or the error id when it didn't work


_compared: dict = {}  # question -> the last comparison: what it found, and what it rested on
OTHER_CHANGES = [0]  # goes up after every POST that may change the duplicates in another way than taking photos out
# deletes, archiving, hiding, putting back and "Not duplicates" are worked into the last list instead of comparing every photo again
ONLY_TAKES_OUT = frozenset({"/api/damaged/ok", "/api/vault/hide", "/api/delete", "/api/duplicates/all", "/api/duplicates/keep-all", "/api/together", "/api/second-copy/look", "/api/delete/look"})


def _after_removals(lib: Library, key) -> dict | None:
    """The last duplicates without what went since, or None when the photos have to be compared (again). A photo that came in, a
    file that is gone or anything else the family changed asks for that; so does a list from long ago."""
    last = _compared.get(key)
    if not last or STATE.scanning() or last["rests_on"] != _dupes_rest_on():
        return None
    if last["at_change"] == dupes.Deleter.changed and not (STATE.deleting and STATE.deleting.running) and not (STATE.vault_job and STATE.vault_job.running()):
        return None  # nothing went since: then the usual answer is as good (_cached)
    if time.monotonic() - last["when"] > max(3600.0, 60 * last["took"]):
        return None
    if not (STATE.deleting and STATE.deleting.running) and dupes.came_back(lib, last["noted"]):
        return None  # a photo that was in the Archive when they were compared is in no set of that list
    before = dupes.Deleter.gone
    rows, missing = _photo_count(lib)
    after = dupes.Deleter.gone
    if missing != last["photos"][1] or not last["photos"][0] - (after - last["gone"]) - 1 <= rows <= last["photos"][0] - (before - last["gone"]):
        return None
    return dupes.as_it_is_now(lib, last["found"])


def _dupes_rest_on() -> tuple:
    """Changes with everything but a delete or a hide that can make the list of duplicates another one."""
    return (OTHER_CHANGES[0], STATE.looks.done if STATE.looks else 0, STATE.posters.broken if STATE.posters else 0,
            *(getattr(getattr(j, "ctl", j), "state", None) for j in (STATE.scan, STATE.reorganizing, STATE.merging)))


def _photo_count(lib: Library) -> tuple:
    return tuple(lib.conn().execute("SELECT COUNT(*), COUNT(CASE WHEN status='missing' THEN 1 END) FROM photos").fetchone())


def _dupes_shown(lib: Library, similar: bool = True, url: str | None = None) -> dict:
    """The duplicate sets as the page shows them: photos on their way out are gone already."""
    found = _dupes(lib, similar, url)
    gone = _leaving(lib)
    return dupes.without(found, gone) if gone else found


def _leaving(lib: Library, actions=("delete", "archive")) -> set[int]:
    """Photos of this library that are being deleted, archived or hidden right now, which can take minutes."""
    job, hide = STATE.deleting, STATE.vault_job
    out = job.going(actions) if job and job.running and job.lib.lib_dir == lib.lib_dir else set()
    return out | hide.going() if hide and hide.running() and hide.lib.lib_dir == lib.lib_dir else out


def _cached_list(lib: Library, kind: str, url: str, params: dict, compute):
    """A page of photos without the ones on their way out: left out here and not by the page, or a page of 60 that was just
    deleted came back empty until all 60 were really gone."""
    gone = _leaving(lib)
    if gone:  # what goes can change before the catalog does
        url = f"{url} without {len(gone)} {hash(frozenset(gone))}"
    return _cached(lib, kind, url, lambda: compute(lib, {**params, "leaving": gone}))


def _dupes(lib: Library, similar: bool = True, url: str | None = None) -> dict:
    """The duplicate sets. Comparing 140,000 photos takes from seconds to minutes, so it is a job in the bottom bar and
    Activity (with the time left) once it has gone on for a moment, wherever the question came from."""
    def compare():
        out = _after_removals(lib, key)  # a delete may have begun, or ended, while this waited for its turn
        if out is not None:
            return out
        ctl = jobs.Job("compare", COMPARE, unit="photos", can_pause=False, light=True)
        ctl.lib_dir = lib.lib_dir
        began = time.monotonic()

        def progress(done, total):
            if ctl.stopping:
                raise jobs.Stopped()
            ctl.progress(done, total)
            if time.monotonic() - began > 0.7 and jobs.get("compare") is not ctl:
                jobs.register(ctl)
        _comparing[lib.db_path] = ctl
        how = "failed"
        then = {"rests_on": _dupes_rest_on(), "at_change": dupes.Deleter.changed, "gone": dupes.Deleter.gone, "photos": _photo_count(lib),
                "noted": dupes.last_noted(lib)}
        try:
            out = dupes.find_groups(lib, similar, progress)
            how = "done"
            _counts.get(lib.db_path, {}).pop("failed", None)  # it works again
            if not STATE.lib or STATE.lib.db_path != lib.db_path:
                return out  # closed meanwhile: the list of the library that is open now stays
            for old in [k for k in _compared if k[0] != lib.db_path]:  # 50 MB a piece on a big drive
                _compared.pop(old, None)
            _compared[key] = {**then, "found": out, "when": time.monotonic(), "took": time.monotonic() - began}
            return out
        except jobs.Stopped:
            how = "stopped"
            raise
        finally:
            _comparing.pop(lib.db_path, None)
            ctl.finish(how)
    url = url or "/api/duplicates?similar=1"
    key = (lib.db_path, url)
    return _after_removals(lib, key) or _cached(lib, "dupes", url, compare)


def _stop_comparing() -> None:
    for ctl in list(_comparing.values()):
        ctl.halt()


class _Compare:
    """Manage asks for the duplicates without waiting for them: this works them out on its own thread."""
    running: dict = {}  # db_path -> _Compare
    lock = threading.Lock()

    def __init__(self, lib: Library):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.gen = _user_gen()  # a change the family makes from now on isn't in this answer
        self.thread = threading.Thread(target=self._run, name="compare", daemon=True)

    def _run(self) -> None:
        path = self.lib.db_path
        try:
            tiers = _dupes_shown(self.lib)["tiers"]
            _counts[path] = {"dupes": sum(t["extra_files"] for t in tiers.values()),
                             "dupes_tiers": {k: t["extra_files"] for k, t in tiers.items()}, "failed": False}
        except jobs.Stopped:
            _counts[path] = {**_counts.get(path, {}), "failed": True}
        except Exception as e:  # noqa: BLE001 - the page says it couldn't be checked, with the details to copy
            _counts[path] = {**_counts.get(path, {}), "failed": diag.record("Looking for duplicates", e)}
        finally:
            with _Compare.lock:
                _Compare.running.pop(path, None)
            self.lib.close()

    @classmethod
    def ask(cls, lib: Library, wait: float) -> bool:
        """Start one (or join the one going on) and give it a moment. False: it's still going, or already out of date."""
        until = time.monotonic() + wait
        while True:
            with cls.lock:
                job = cls.running.get(lib.db_path)
                if job is None:
                    job = cls.running[lib.db_path] = cls(lib)
                    job.thread.start()
            job.thread.join(max(0.0, until - time.monotonic()))
            if job.thread.is_alive():
                return False
            if job.gen == _user_gen():
                return True
            if time.monotonic() >= until:
                return False


MANAGE_WAIT = 0.8  # seconds Manage waits for the duplicates before it answers without them


def _still_working(lib: Library) -> list[dict]:
    """What is still being worked out about the photos, for the steps on Manage: a count that rests on it isn't final."""
    out = []

    def add(what, steps, done=0, total=0, eta=None, paused=False):
        out.append({"what": what, "steps": steps, "done": round(done or 0), "total": round(total or 0),
                    "eta_seconds": eta, "paused": bool(paused)})

    scan = STATE.scan_now()
    if scan:
        s = scan.status()
        add("scan", ["screenshots", "dupes", "blurry", "naming", "events"], s["done"], s["found"] if s["state"] != "finding" else 0,
            s["eta_seconds"], s["paused"])
    for job, what, steps in ((STATE.looks, "looks", ["dupes"]), (STATE.sharp, "sharp", ["blurry"]),
                            (STATE.shots, "shots", ["screenshots"])):
        if job and job.state in ("starting", "working") and job.lib.lib_dir == lib.lib_dir and job.total:
            st = job.ctl.status()
            add(what, steps, job.done, job.total, st["eta_seconds"], st["state"] == "paused")
    f = STATE.faces
    if f and f.active and f.lib.lib_dir == lib.lib_dir:
        s = f.status()
        add("faces", ["naming"], s["done"], s["total"], s["eta_seconds"], s["paused"])
    return out


def manage_summary(lib: Library, wait: float = MANAGE_WAIT, again: bool = False) -> dict:
    """Counts for the Manage tab's cards. It answers right away: what takes longer (comparing every photo) is in `still`
    with how far it is, and the page asks again until it's done. `failed`: steps that couldn't be checked."""
    out: dict = {"dupes": None, "failed": {}, "paused": jobs.paused_count()}
    if not STATE.scanning():  # comparing while photos stream in would be out of date before it's done
        failed = _counts.get(lib.db_path, {}).get("failed")
        if failed and not again and lib.db_path not in _Compare.running:  # not over and over by itself; "Check again" is followed to its end
            out["failed"]["dupes"] = failed
        elif not _Compare.ask(lib, wait):
            ctl = _comparing.get(lib.db_path)
            st = ctl.status() if ctl else {}
            out["still"] = [{"what": "compare", "steps": ["dupes"], "done": round(st.get("done", 0)), "total": round(st.get("total", 0)),
                             "eta_seconds": st.get("eta_seconds"), "paused": False}]
        failed = _counts.get(lib.db_path, {}).get("failed")
        if failed and "still" not in out:
            out["failed"]["dupes"] = failed
    out["still"] = _still_working(lib) + out.get("still", [])
    out.update({k: v for k, v in _counts.get(lib.db_path, {}).items() if k != "failed"})
    try:
        judging = STATE.shots and STATE.shots.lib.lib_dir == lib.lib_dir and STATE.shots.thread.is_alive() and not STATE.shots.judged.is_set()
        out["screenshots"] = None if judging else screenshots.count(lib, _leaving(lib))
    except Exception as e:  # noqa: BLE001
        out["screenshots"] = None
        out["failed"]["screenshots"] = diag.record("Counting screenshots", e)
    try:
        out["blurry"] = blur.count(lib)
    except Exception as e:  # noqa: BLE001
        out["blurry"] = None
        out["failed"]["blurry"] = diag.record("Counting blurry photos", e)
    try:
        out["thumbs"] = len(_cached(lib, "thumbs", "count", lambda: toolpics.counted(lib)) - _leaving(lib))
    except Exception as e:  # noqa: BLE001
        out["thumbs"] = None
        out["failed"]["thumbs"] = diag.record("Counting thumbnails", e)
    try:
        out["archived"] = lib.conn().execute("SELECT COUNT(*) FROM photos WHERE status='archived'").fetchone()[0]
    except Exception:
        out["archived"] = 0
    try:
        out["speech"] = speechoffer.known(lib)
    except Exception:
        out["speech"] = None
    try:
        out["deleted"] = lib.conn().execute("SELECT COUNT(*) FROM deleted_files").fetchone()[0]
    except Exception:
        out["deleted"] = 0
    try:
        datefix.ensure_schema(lib.conn())
        out["dates"] = lib.conn().execute(
            "SELECT COUNT(*) FROM date_fixes f JOIN photos p ON p.id=f.photo_id WHERE p.status NOT IN ('missing','archived')").fetchone()[0]
    except Exception:
        out["dates"] = None
    try:
        out["printed"] = printed.waiting(lib)
    except Exception:
        out["printed"] = 0
    try:
        out["file_dates"] = filedates.waiting(lib)
    except Exception:  # noqa: BLE001
        out["file_dates"] = 0
    try:
        out["early"] = tooearly.waiting(lib)
    except Exception as e:  # noqa: BLE001
        out["early"] = 0
        diag.record("Looking for dates before somebody was born", e)
    try:
        out["second_copy"] = copycheck.summary(lib) if licensing.unlocked_for(lib) else None
    except Exception as e:  # noqa: BLE001
        out["second_copy"] = None
        diag.record("Looking for a second copy", e)
    try:
        from . import reorganize

        out["organize"] = reorganize.waiting(lib)
    except Exception:
        out["organize"] = None
    # the guided steps on the Manage page: faces still to name and events Claude wants checked
    try:
        out["worked"], out["enough"] = _cached(lib, "progress", "worked", lambda: progress.worked(lib)), progress.enough(lib)
    except Exception as e:  # noqa: BLE001
        out["worked"], out["enough"] = False, {}
        diag.record("Counting what was done", e)
    try:
        c = lib.conn()
        r = c.execute(
            f"SELECT COUNT(DISTINCT CASE WHEN {faces.UNNAMED} AND cluster_id IS NOT NULL THEN cluster_id END) g,"
            f" SUM(person_source='suggested') s FROM faces f WHERE status='ok' AND {faces.LIVE}").fetchone()
        out["faces_groups"], out["faces_guesses"] = r[0] or 0, r[1] or 0
        if lib.meta_get("faces_enabled", "0") != "1" and not (r[0] or r[1]):
            raise LookupError("Finding family and friends isn't included in this copy of the app.")
    except Exception:  # faces never turned on: nothing to name yet
        out["faces_groups"] = out["faces_guesses"] = None
    # ... and the People step says they aren't, where this copy of the app can find them
    try:
        out["faces_off"] = bool(out["faces_groups"] is None and lib.meta_get("faces_enabled", "0") != "1" and faces.support()["ok"]
                                and lib.conn().execute("SELECT 1 FROM photos WHERE status='ok' AND kind='photo' LIMIT 1").fetchone())
    except Exception:
        out["faces_off"] = False
    try:
        out["events_review"] = lib.conn().execute("SELECT COUNT(*) FROM events WHERE status='review' AND photo_count > 0").fetchone()[0]
    except Exception:
        out["events_review"] = None
    return out


def reorganize_info() -> dict:
    """Manage › Folders › Sort photos: the layouts, the options used last time, past runs and the job."""
    from . import reorganize

    lib = STATE.require_lib()
    saved = reorganize.saved_options(lib)
    lib_rel = os.path.relpath(lib.lib_dir, lib.drive_root).replace(os.sep, "/")
    folders = []
    try:  # the drive's top folders, for "only this folder"
        for n in sorted(os.listdir(lib.drive_root), key=str.lower):
            if os.path.isdir(os.path.join(lib.drive_root, n)) and n != lib_rel and \
                    n.lower() not in reorganize._SKIP_TOP and not n.startswith("."):
                folders.append(n)
    except OSError:
        pass
    return {"layouts": [{"key": k, **v} for k, v in reorganize.LAYOUTS.items()],
            "month_styles": [{"key": k, **v} for k, v in reorganize.MONTH_STYLES.items()],
            "options": {**reorganize.default_options(), **(saved or {})}, "first_time": not (saved or {}).get("applied"),
            "waiting": reorganize.waiting(lib), "held": len(copycheck.waiting(lib)), "cant": reorganize.can_apply(lib), "runs": reorganize.runs(lib)[:10],
            "folders": folders[:200], "never_move": reorganize.never_move(lib), "busy": STATE.moving_files(),
            "job": STATE.reorganizing.status() if STATE.reorganizing else None}


# ------------------------------------------------------------------ Manage › Folders (ownfolders.py)
def folders_page(params: dict) -> dict:
    """What the Folders page fills in after the folders themselves are on screen: labels, and how many photos of the library are in each."""
    from . import ownfolders, reorganize

    lib = STATE.require_lib()
    rel = _inside_drive(params.get("path", [""])[0])
    n = _cached(lib, "folder-counts", "", lambda: {"folders": ownfolders.folder_counts(lib), "labels": ownfolders.counts(lib)})
    low = rel.lower() + "/" if rel else ""
    kept = {ownfolders.FAMILY, *ownfolders.READY, *ownfolders.used(lib)}
    said = ownfolders.states(lib, [rel])[rel] if rel else {}
    return {"labels": [{"name": x, "n": n["labels"].get(x, 0), "spare": x not in kept} for x in ownfolders.names(lib)],
            "counts": {k: v for k, v in n["folders"].items() if k.startswith(low) and "/" not in k[len(low):]},
            "here": {**said, **(labels.states(lib, [rel])[rel] if rel else {}), "photos": n["folders"].get(rel.lower(), 0) if rel else 0},
            "main": (reorganize.saved_options(lib) or {}).get("dest") or reorganize.DEFAULT_DEST, "cant": reorganize.can_apply(lib),
            "wait": labels.new_folders_wait(lib),
            "busy": "The app is still looking for new photos." if STATE.scanning() else STATE.moving_files()}


_PLACING: dict[str, dict] = {}  # moves by hand of this session: how far each one is


def folders_post(path: str, body: dict) -> dict:
    from . import clone, ownfolders, reorganize

    lib = STATE.require_lib()
    try:
        if path == "/api/folders/label":
            # a label only says what the folder is for: one that is private or left out stays so
            rel = ownfolders.check_place(lib, _inside_drive(str(body.get("path") or "")), private=True)
            with jobs.user_action():
                tags = [str(x) for x in body["tags"]] if isinstance(body.get("tags"), list) else str(body.get("tag") or "")
                said = ownfolders.set_label(lib, rel, tags, inside=body.get("inside") is True)
            clone.forget_estimate()
            return {"tag": ownfolders.shown(said)}
        if path == "/api/folders/forget-label":
            ownfolders.forget_label(lib, str(body.get("name") or ""))
            return {"ok": True}
        if path == "/api/folders/new":
            with jobs.user_action():
                rel = ownfolders.make(lib, _inside_drive(str(body.get("parent") or "")), str(body.get("name") or ""))
                if body.get("tag"):
                    ownfolders.set_label(lib, rel, str(body["tag"]))
            _folder_again(rel.rpartition("/")[0])
            return {"path": rel}
        if path == "/api/folders/move":
            with jobs.user_action():
                if body.get("folder"):
                    old = _inside_drive(str(body["folder"]))
                    to, ids = ownfolders.place_folder(lib, old, _inside_drive(str(body.get("to") or "")))
                else:
                    old = None
                    to, ids = ownfolders.place(lib, body.get("ids") or [], _inside_drive(str(body.get("to") or "")))
            if not ids:
                return {"run": None, "to": to, "n": 0}
            run = reorganize.new_run()
            going = ownfolders.Places(lib).going
            _move_by_hand(lib, run, to, {i: going[i] for i in ids if i in going}, old)
            return {"run": run, "to": to, "n": len(ids)}
    except ownfolders.CantMove as e:
        raise ApiError(409, str(e))
    except OSError as e:
        raise ApiError(500, "The drive didn't allow that. " + diag.plain(e))
    raise ApiError(404, "Not found.")


def _folder_again(path: str) -> None:
    """Folders were made or emptied on the open drive: the list that was read ahead has to know."""
    t = foldertree.of(STATE.drive["volume_id"]) if STATE.drive else None
    try:
        while t is not None and t.again(path) is None and path:
            path = path.rpartition("/")[0]
    except OSError:
        pass  # it's read when it's opened


def _move_by_hand(lib: Library, run: str, to: str, went: dict[int, str], folder: str | None = None) -> None:
    """The files of photos somebody moved follow, as soon as nothing else moves files. The catalog knows where they go already
    (`to_place`), so a move that was cut off is finished when the drive opens again. `went`: the folder each photo was sent to. One that is
    sent somewhere else before its file has followed belongs to that move, not to this one."""
    from . import ownfolders, reorganize

    at = _PLACING[run] = {"state": "waiting", "to": to, "total": len(went), "done": 0, "moved": 0, "errors": [], "why": STATE.moving_files(importing=True)}

    def go():
        mine = Library(lib.drive_root, lib.lib_dir)
        job = None
        try:
            while job is None:
                while _open_now(lib.lib_dir) and STATE.moving_files(importing=True):
                    at["why"] = STATE.moving_files(importing=True)
                    time.sleep(0.4)
                with _SETTLE:  # (never held while waiting: a phone's photos would wait along)
                    if not _open_now(lib.lib_dir):
                        at["state"] = "stopped"
                        return
                    going = ownfolders.Places(mine).going
                    p = reorganize.plan(mine, reorganize.saved_options(mine), ids={i for i, f in went.items() if going.get(i) == f}, run=run, into=to)
                    why = list(dict.fromkeys(s["why"] for s in p["skipped"]))
                    if not p["moves"]:
                        break
                    with STATE.lock:
                        if STATE.moving_files(importing=True):
                            continue
                        job = STATE.reorganizing = reorganize.Reorganizer(mine, run).start()
                    at.update(state="moving", why=None)
                    while job.thread.is_alive():
                        job.thread.join(0.3)
                        at.update(done=job.ctl.done, moved=job.result["moved"])
            if job is not None:
                at.update(done=job.ctl.done, moved=job.result["moved"])
                why = [e["error"] for e in job.result["errors"]] + why
            at["errors"] = why[:5]
            if not _open_now(lib.lib_dir) or drive_gone(mine):
                at["state"] = "stopped"  # the rest comes the next time this drive opens
                return
            ownfolders.placed(mine, went)
            if folder:
                ownfolders.left_empty(mine, folder)
                mine.meta_set(ownfolders.FOLDER_MOVE, "")
            for f in {to, folder or to}:
                _folder_again(f.rpartition("/")[0])
                _folder_again(f)
            at["state"] = "stopped" if job is not None and job.stop.is_set() else "done"
        except Exception as e:  # noqa: BLE001 - the photos are still where they were
            at.update(state="failed", errors=[diag.plain(e)], error_id=diag.record("Moving photos into a folder", e))
            if _open_now(lib.lib_dir) and not drive_gone(mine):
                ownfolders.placed(mine, went)
        finally:
            from . import clone

            clone.forget_estimate()  # what goes on a copy changed
            mine.close()

    threading.Thread(target=go, name="move-by-hand", daemon=True).start()


def _finish_moves(lib: Library) -> None:
    """The drive was just opened: photos somebody moved, whose files hadn't followed when the app was closed."""
    from . import ownfolders, reorganize

    if reorganize.can_apply(lib) or not licensing.unlocked_for(lib):
        return
    try:
        if not STATE.moving_files(importing=True, scan=False):
            reorganize.finish_cut_off(lib)
    except OSError as e:
        diag.record("Finishing a move that was cut off", e)  # a scan finds the files where they are
    going = ownfolders.Places(lib).going
    old, new = json.loads(lib.meta_get(ownfolders.FOLDER_MOVE) or "[null, null]")
    todo = {}
    for i, to in going.items():  # a whole folder is one move again, with one Undo
        whole = bool(new) and (to.lower() + "/").startswith(new.lower() + "/")
        todo.setdefault((new, old) if whole else (to, None), {})[i] = to
    for n, ((to, folder), went) in enumerate(todo.items()):
        time.sleep(0.002 * bool(n))  # each run has a name of its own
        _move_by_hand(lib, reorganize.new_run(), to, went, folder)


def look_for_people(params: dict) -> dict:
    """"No people" in the filters: how many photos of this list nobody has looked at yet, and the job that does."""
    lib = STATE.require_lib()
    job = STATE.people_look
    if job and job.thread.is_alive():  # asked every second or so: nothing is searched for it
        p = job.people
        return {"left": max(0, p["total"] - p["done"]), "going": True, "done": p["done"], "total": p["total"], "state": "working"}
    out = {"left": 0, "going": False, "done": 0, "total": 0, "state": job.state if job else None}
    out["left"] = len(search.find_photos(lib, {k: v for k, v in params.items() if k != "start"} | {"somebody": ["unknown"], "ids": ["1"]})["ids"])
    return out


def start_people_look(body: dict) -> dict:
    """Look at the photos of this list (or of every photo) that nobody has looked at yet."""
    lib = STATE.require_lib()
    params = {str(k): [str(v)] for k, v in body.items() if k not in ("somebody", "ids", "start")}
    left = search.find_photos(lib, params | {"somebody": ["unknown"], "ids": ["1"]})["ids"]
    with STATE.lock:
        going = STATE.people_look and STATE.people_look.thread.is_alive()
        if left and not going and bestshot.can_see_people():
            STATE.people_look = bestshot.Look(lib, left).start()
    return look_for_people(params)


def reorganize_post(path: str, body: dict) -> dict:
    from . import reorganize

    lib = STATE.require_lib()
    try:
        if path == "/api/reorganize/never":
            return {"never_move": reorganize.set_never(lib, body.get("keep"), body.get("loose"))}
        if path == "/api/reorganize/preview":
            p = reorganize.plan(lib, body.get("options") or {}, write=reorganize.can_apply(lib) is None)
            if not p["moves"] and p["options"]["scope"] == "all" and reorganize.can_apply(lib) is None:
                reorganize.save_options(lib, {**p["options"], "applied": now()})  # everything fits already: imports follow it
            return {**reorganize.summary(p), "cant": reorganize.can_apply(lib)}
        if path in ("/api/reorganize/apply", "/api/reorganize/undo"):
            if body.get("confirm") is not True:
                raise ApiError(400, "Confirm it first.")
            with STATE.lock:
                busy = STATE.moving_files()
                if busy:
                    raise ApiError(409, busy)
                joins = [] if path.endswith("/undo") else reorganize.load_plan(lib, str(body.get("run") or "")).get("joins") or []
                if joins and body.get("into_unticked") is not True:
                    raise ApiError(409, f"{joins[0]['folder']} already holds files that aren't in your library. Preview the moves again and confirm that first.")
                STATE.reorganizing = reorganize.Reorganizer(lib, str(body.get("run") or ""),
                                                            undo=path.endswith("/undo")).start()
            return STATE.reorganizing.status()
    except reorganize.CantReorganize as e:
        raise ApiError(409, str(e))
    raise ApiError(404, "Not found.")


def clone_info(again: bool = False) -> dict:
    """Manage › Copy drive: the drives it could go to, its size, and the job."""
    from . import clone

    lib = STATE.require_lib()
    copying = bool(STATE.cloning and STATE.cloning.running())
    return {"targets": clone.targets(lib), "can_keep": clone.can_keep(lib), "estimate": None if copying else clone.estimate(lib, again),
            "shop_url": licensing.shop_link("drives"),
            "busy": None if copying else STATE.moving_files(scan=False),
            "job": STATE.cloning.status() if STATE.cloning else None}


def clone_news(volume_id: str) -> dict:
    """What a copy made earlier doesn't have yet."""
    from . import clone, clone_update

    lib = STATE.require_lib()
    t = next((x for x in clone.targets(lib) if x["volume_id"] == volume_id and x["update"]), None)
    if t is None:
        raise ApiError(404, "That drive isn't connected any more. Plug it in and try again.")
    try:
        return clone_update.whats_new(lib, t["root"]).summary()
    except clone.CantClone as e:
        raise ApiError(409, str(e))


def clone_post(path: str, body: dict) -> dict:
    from . import clone, ownfolders

    lib = STATE.require_lib()
    if path == "/api/clone/start":
        if body.get("confirm") is not True:
            raise ApiError(400, "Confirm it first.")
        t = next((x for x in clone.targets(lib) if x["volume_id"] == body.get("volume_id")), None)
        if t is None:
            raise ApiError(404, "That drive isn't connected any more. Plug it in and try again.")
        if t["cant"]:
            raise ApiError(409, t["cant"])
        if body.get("folder"):  # into a folder on that drive
            try:
                t = clone.into(t, str(body["folder"]))
            except clone.CantClone as e:
                raise ApiError(409, str(e))
        offered, going = ownfolders.used(lib), body.get("labels")
        if offered and (not isinstance(going, list) or set(map(str, going)) - set(offered)):  # never take along what the page didn't say
            raise ApiError(409, "The labels of your folders changed. Look again, then select which ones go along.")
        if offered and not going:
            raise ApiError(400, "Select at least one label to copy.")
        going = [str(x) for x in going] if offered else None
        keep = body.get("kept_back") if isinstance(body.get("kept_back"), list) else None  # None: as the copy was begun or made
        with STATE.lock:
            busy = STATE.moving_files(scan=False)
            if busy:
                raise ApiError(409, busy)
            if t["update"]:
                from .clone_update import Updater

                STATE.cloning = Updater(lib, t, going, keep).start()
            else:
                STATE.cloning = clone.Cloner(lib, t, include_archive=bool(body.get("include_archive")),
                                             extras=[str(x) for x in body.get("extras") or []],
                                             name=str(body.get("name") or ""), note=str(body.get("note") or ""), going=going, keep=keep).start()
        return STATE.cloning.status()
    if path == "/api/clone/finish":  # the files that are missing can't be read any more: take the copy as it is
        if not STATE.cloning:
            raise ApiError(409, "There's no copy waiting for missing files.")
        try:
            return STATE.cloning.finish_without()
        except clone.CantClone as e:
            raise ApiError(409, str(e))
    raise ApiError(404, "Not found.")


def second_copy_info() -> dict:
    """Manage › Check copy: the drives it could be on, the check that runs, and what the last one found."""
    lib = STATE.require_lib()
    job = STATE.checking_copy
    if job and job.running():  # the list is being written, and both drives are busy
        return {"job": job.status()}
    return {"targets": secondcheck.targets(lib), "last": secondcheck.last(lib), "job": job.status() if job else None, "busy": STATE.moving_files(scan=False),
            "went_on": (copycheck.summary(lib) or {}).get("went_on", [])}


def check_second_copy(body: dict) -> dict:
    lib = STATE.require_lib()
    how = body.get("how") or "new"
    folder = _inside_drive(str(body.get("folder") or ""))
    if how not in ("new", "again", "fill"):
        raise ApiError(400, "That isn't something the app can check.")
    t = next((x for x in secondcheck.targets(lib) if x["volume_id"] == body.get("volume_id") and body.get("root") in (None, x["root"])), None)
    if t is None:
        raise ApiError(404, "That drive isn't connected any more. Plug it in and try again.")
    if t["cant"]:
        raise ApiError(409, t["cant"])
    if not os.path.isdir(os.path.join(t["root"], *folder.split("/"))):
        raise ApiError(404, "That folder isn't on the drive any more. Select another one.")
    if how == "fill" and (body.get("confirm") is not True or t["read_only"]):
        raise ApiError(400, "This drive can't be written to." if t["read_only"] else "Confirm it first.")
    with STATE.lock:
        busy = STATE.moving_files(scan=False)
        if not busy and STATE.checking_copy and STATE.checking_copy.running():
            busy = "A second copy is being checked already. Wait for that to finish."
        if busy:
            raise ApiError(409, busy)
        STATE.checking_copy = secondcheck.Check(lib, t, folder, how).start()
    return STATE.checking_copy.status()


def merge_info() -> dict:
    """Manage › Names and tags: the other drives with a library, what was found on the one picked, the job and what can be undone."""
    lib = STATE.require_lib()
    others = [{"volume_id": d["volume_id"], "label": d.get("label") or "", "letter": d.get("letter") or "", "name": (d.get("library_info") or {}).get("name") or ""}
              for d in drives.list_drives() if d["library"] and os.path.normcase(d["library"]) != os.path.normcase(lib.lib_dir)]
    look, job = STATE.merge_look, STATE.merging
    if look is not None and look.state == "ready" and not (job and job.running()) and not (look.source.shared or any(d["volume_id"] == look.volume_id for d in others)):
        look.close()  # that drive was unplugged
        look = STATE.merge_look = None
    going = bool(job and job.running())
    return {"drives": others, "look": look.status() if look else None, "job": job.status() if job else None, "runs": [] if going else merge.runs(lib)[:1],
            "differs": 0 if going else merge.differences(lib, 0)["total"],
            "busy": None if going else STATE.moving_files()}


def share_post(path: str, body: dict) -> dict:
    """People › Share people, and opening a file somebody sent (sharefile.py)."""
    lib = STATE.require_lib()
    try:
        if path == "/api/share/make":
            if body.get("agreed") is not True:
                raise ApiError(400, "Tick the box first: everyone in it should be fine with being shared.")
            return sharefile.make(lib, body.get("people") if isinstance(body.get("people"), list) else [], body.get("pictures") is not False, str(body.get("from") or ""), body.get("details") is True)
        if path == "/api/share/show":
            sharefile.show(body.get("file"))
            return {"ok": True}
        if path == "/api/share/tell":
            return sharefile.tell(body.get("to"), body.get("people"), str(body.get("from") or ""))
        if path == "/api/share/send":
            return sharefile.send(body.get("file"), body.get("to") if isinstance(body.get("to"), list) else [], body.get("people"), str(body.get("from") or ""))
        if path == "/api/share/answer":
            if body.get("yes") is True and body.get("check") is True:
                sharefile.check_email(body.get("email"))
                return {"ok": True}
            sharefile.answer(str(body.get("id") or ""), body.get("yes") is True, str(body.get("email") or ""))
            return {"ok": True}
        if path != "/api/share/open":
            raise ApiError(404, "Not found.")
        look = STATE.merge_look
        if body.get("again"):  # they said yes to looking for faces after it was opened: the pictures count now
            if not isinstance(look, sharefile.Look):
                raise ApiError(409, "Open the file again.")
            data = look.data
        else:
            if isinstance(body.get("data"), str):
                try:
                    sealed = base64.b64decode(body["data"], validate=True)
                except ValueError:
                    raise ApiError(400, sharefile.NOT_ONE)
            else:
                sealed = sharefile.read_file(body.get("file"))
            data = sharefile.open_file(sealed, str(body.get("code") or ""))
    except sharefile.CantShare as e:
        raise ApiError(400, str(e))
    with STATE.lock:
        if STATE.merging and STATE.merging.running():
            raise ApiError(409, "Names and tags are being brought in already.")
        if STATE.merge_look:
            STATE.merge_look.close()
        STATE.merging = None
        STATE.merge_look = sharefile.Look(lib, data).start()
    return {"looking": True}


def merge_post(path: str, body: dict) -> dict:
    lib = STATE.require_lib()
    if path == "/api/merge/look":
        d = drives.get_drive(str(body.get("volume_id") or ""))
        if not d or not d["library"]:
            raise ApiError(404, "That drive isn't connected any more, or Hand-Down Drive was never set up on it.")
        if os.path.normcase(d["library"]) == os.path.normcase(lib.lib_dir):
            raise ApiError(400, "That's the drive that is open. Select the other one.")
        with STATE.lock:
            if STATE.merging and STATE.merging.running():
                raise ApiError(409, "Names and tags are being brought in already.")
            if STATE.merge_look:
                STATE.merge_look.close()
            STATE.merging = None
            STATE.merge_look = merge.Look(lib, d).start()
        return {"looking": True}
    if path == "/api/merge/done":  # the result was read
        with STATE.lock:
            if STATE.merging and not STATE.merging.running():
                STATE.merging = None
        return {"ok": True}
    if path == "/api/merge/settle":  # keep mine, or take theirs
        lib = STATE.require_organize()
        dated = merge.settle_difference(lib, [int(i) for i in body.get("ids") or []], bool(body.get("take")))
        if dated:
            _dates_changed(lib, dated)
        return {"left": merge.differences(lib, 0)["total"], "match_later": faces.match_due(lib)}
    if path not in ("/api/merge/start", "/api/merge/undo"):
        raise ApiError(404, "Not found.")
    with STATE.lock:
        busy = STATE.moving_files()
        if busy:
            raise ApiError(409, busy)
        try:
            if path == "/api/merge/undo":
                run = str(body.get("run") or "")
                if not any(r["run"] == run for r in merge.runs(lib)):
                    raise ApiError(404, "That was undone already.")
                job = merge.Merger(lib, undo_run=run)
            else:
                look = STATE.merge_look
                if look is None or look.state != "ready":
                    raise ApiError(409, "Look at the other drive first.")
                answers = body.get("answers")
                job = merge.Merger(lib, look, answers if isinstance(answers, dict) else {},
                                   keep=body.get("kept_back") if isinstance(body.get("kept_back"), list) else None)
                STATE.merge_look = None
        except merge.CantMerge as e:
            raise ApiError(409, str(e))
        if STATE.faces and STATE.faces.active:  # it goes on when this is done
            STATE.faces.ctl.halt()
            STATE.faces._thread.join(30)
        STATE.merging = job.start()

    def after():
        job.thread.join()
        if _open_now(lib.lib_dir):
            _after_photos(STATE.lib)

    threading.Thread(target=after, daemon=True).start()
    return job.status()


def _phone_first() -> str:
    """For the `busy` of a scan of the drive: it rests while a phone is sending, and while what it sent is read. Somebody is
    waiting for that, and the drive does one thing at a time. A phone that went quiet isn't waited for."""
    rx, side = STATE.wifi, STATE.phone_scan
    if rx is not None and rx.on and rx.arriving():
        return rx.ctl.label
    return side.ctl.label if side is not None and side.running() else ""


def _phone_waits_for() -> str:
    """The task that keeps an import's photos out of the library for now, by its label."""
    for job in (STATE.merging, STATE.reorganizing, STATE.vault_job):
        if job and job.running():
            return job.ctl.label
    return STATE.deleting.ctl.label if STATE.deleting and STATE.deleting.running else ""


def _phone_scan(folders: list[str], lib_dir: str | None = None):
    """Scan the folders an import just filled. None: another scan (or a job moving files) is running, ask again;
    False: no library, or another one is open now than the one (`lib_dir`) the import filled."""
    with STATE.lock:
        lib = STATE.lib
        if STATE.closing or lib is None or (lib_dir is not None and lib.lib_dir != lib_dir):
            return False
        # the drive itself may be read for hours, or be paused: what the phone sent is read beside it (sorting waits, `_sort_later`)
        beside = STATE.scan is not None and STATE.scan.carry_on and STATE.scan.state in ("finding", "reading")
        if STATE.scanning() and (not beside or (STATE.phone_scan and STATE.phone_scan.running())):
            return None
        # an import over Wi-Fi goes on while the family does other things: don't read folders being moved
        if (STATE.merging and STATE.merging.running()) or (STATE.reorganizing and STATE.reorganizing.running()) or (STATE.vault_job and STATE.vault_job.running()) or \
                (STATE.deleting and STATE.deleting.running):
            return None
        if STATE.faces and STATE.faces.active:
            STATE.faces.ctl.halt()
        from . import phones

        docs = any(safety.under(f, [phones.DOC_DEST]) for f in folders)  # they were asked for in the import itself
        scan = ScanJob(Library(lib.drive_root, lib.lib_dir), folders, include_documents=docs, beside=beside)
        scan.skip = labels.left_out(lib)
        scan.before_events = filing.before_events
        if beside:
            STATE.phone_scan = scan
        else:
            STATE.scan = scan
        scan.start()  # duplicates and faces are looked for once the photos are sorted (_settle)
        return scan


_SETTLE = threading.Lock()  # one import at a time is read and sorted


def _waiting_photos() -> set[str]:
    try:
        return set(filing.pending(STATE.lib)) if STATE.lib else set()
    except sqlite3.Error:
        return set()


def _settle(lib_dir: str, folders: list[str], settling, scan=None, before: set[str] | None = None) -> None:
    """Photos an import saved: read them (dates, previews, events), sort them into the family's folders, then check
    them for duplicates, blur and faces (`_after_photos`). `settling` (phones.Settling) says how far it is. Call with `_SETTLE` held; `scan`: already
    started, with `before` waiting then (what comes in while it reads is for the next time). What can't be done now
    stays in the queue for the next import, or the next time this drive opens."""
    settling.at("")
    while scan is None:  # another scan, or a job that moves files, is running: wait for it
        before = _waiting_photos()
        scan = _phone_scan(folders, lib_dir)
        if scan is None:
            time.sleep(1.0)
    if not scan:
        return
    settling.at("reading", scan=scan)
    _follow(scan, scan._thread, settling)
    if scan.state != "done" or not _open_now(lib_dir):
        return
    if STATE.scanning():  # the photos are in the library; files are only moved when nothing reads the drive
        _sort_later(lib_dir)
        return
    lib = Library(STATE.lib.drive_root, lib_dir)
    try:
        read = set(folders)
        paths = [p for p in filing.pending(lib) if filing.in_library(lib, p) or (p in (before or ()) and p.rpartition("/")[0] in read)]
        _sort_waiting(lib, paths, settling)
    except Exception as e:  # noqa: BLE001 - the photos are saved and in the library; only the sorting didn't happen
        diag.record("Sorting imported photos", e)
    finally:
        lib.close()
        if _open_now(lib_dir):
            _after_photos(STATE.lib)


_LATER: set[str] = set()  # libraries with imported photos that are sorted once the scan of the drive is over


def _sort_later(lib_dir: str) -> None:
    with STATE.lock:
        if lib_dir in _LATER:
            return
        _LATER.add(lib_dir)

    def go():
        try:
            while _open_now(lib_dir) and STATE.scanning():
                time.sleep(1.0)
        finally:
            with STATE.lock:
                _LATER.discard(lib_dir)
        if _open_now(lib_dir):  # (otherwise they are sorted the next time this drive opens)
            _finish_imports(STATE.lib)

    threading.Thread(target=go, name="sort-later", daemon=True).start()


def _open_now(lib_dir: str) -> bool:
    return not STATE.closing and STATE.lib is not None and STATE.lib.lib_dir == lib_dir


def _follow(job, thread, settling) -> None:
    while thread.is_alive():
        thread.join(0.5)
        settling.look()


def _sort_waiting(lib: Library, paths: list[str], settling, quiet: bool = False) -> None:
    """Move these queued photos into the family's folders and take them off the queue (`_SETTLE` held)."""
    from . import reorganize

    job = None
    paths, wait = copycheck.hold(lib, paths)
    if wait:  # older photos stay where they are until somebody answered about a second copy (Sort photos says so)
        filing.done(lib, sorted(set(wait) - filing.would_move(lib, wait)))
    plan = filing.sort_plan(lib, paths, quiet)
    until = time.time() + 600
    while plan and job is None:
        with STATE.lock:
            if not _open_now(lib.lib_dir):
                return
            busy = STATE.moving_files(importing=True) or jobs.user_waiting()
            if not busy:
                job = STATE.reorganizing = reorganize.Reorganizer(lib, plan["run"]).start()
        if busy:
            if (STATE.cloning and STATE.cloning.running()) or time.time() > until:
                return  # they're in the library under their years; they're sorted with the next import
            time.sleep(0.5)
    if job is not None:
        settling.at("sorting", sort=job)
        _follow(job, job.thread, settling)
        settling.moved.update(job.moved)
        if job.stop.is_set() and (not _open_now(lib.lib_dir) or drive_gone(lib)):  # closed halfway: the rest comes next time
            paths = [p for p in paths if p in job.moved]
    filing.done(lib, paths)


_DATED: set[str] = set()  # photos that got another date and wait to follow it


def _dates_changed(lib: Library, ids: list[int]) -> tuple[int, int]:
    """Someone fixed the date of these photos: their files move to that date's folder, a moment later and all together
    (dates are often fixed one after another). Returns how many will move, and how many wait for an answer about a second copy.
    Both are a guess: some are in the right place already."""
    paths = filing.follow_dates(lib, ids)
    if not paths:
        return 0, 0
    waits = len(copycheck.hold(lib, paths)[1])
    with STATE.lock:
        first = not _DATED
        _DATED.update(paths)

    def go():
        from . import phones

        time.sleep(1.5)
        with _SETTLE:
            with STATE.lock:
                now_, _ = list(_DATED), _DATED.clear()
            if not _open_now(lib.lib_dir):
                return  # they're in the queue for the next time this drive opens
            mine = Library(lib.drive_root, lib.lib_dir)
            try:
                _sort_waiting(mine, now_, phones.Settling(), quiet=True)
            except Exception as e:  # noqa: BLE001 - the date is saved; the file stays where it was
                diag.record("Moving photos to their new date", e)
            finally:
                mine.close()

    if first:
        threading.Thread(target=go, daemon=True).start()
    return len(paths) - waits, waits


def _finish_imports(lib: Library) -> None:
    """The drive was just opened: photos an import saved, or whose date was fixed, but the app was closed before they were
    read and sorted."""
    from . import phones

    if phones.can_import(lib) or not licensing.unlocked_for(lib):
        return

    def go():
        with _SETTLE:
            mine, settling = Library(lib.drive_root, lib.lib_dir), phones.Settling()
            try:
                if not _open_now(lib.lib_dir):
                    return
                filing.names_again(mine)
                foldernames.catch_up(mine)
                paths = filing.pending(mine)
                there = [p for p in paths if os.path.isfile(mine.abs_path(p))]
                if len(there) < len(paths) and not drive_gone(mine):
                    filing.done(mine, sorted(set(paths) - set(there)))
                new = [p for p in there if not filing.in_library(mine, p)]
                docs = phones.unlisted_documents(mine)
                if there and not new:
                    _sort_waiting(mine, there, settling)
            except Exception as e:  # noqa: BLE001 - tried again the next time it opens
                diag.record("Finishing an import", e)
                return
            finally:
                mine.close()
            if new or docs:
                _settle(lib.lib_dir, filing.folders_of(new) + docs, settling)
            rx = STATE.wifi
            if settling.moved and rx is not None and rx.lib.lib_dir == lib.lib_dir:  # a phone began meanwhile: its photos went along
                rx.library_done(0, settling.moved)
            imp = STATE.phone_import
            if settling.moved and imp is not None and imp.lib.lib_dir == lib.lib_dir:  # or a memory card
                imp.settling.moved.update(settling.moved)

    threading.Thread(target=go, daemon=True).start()


def _wifi_stopped(rx, folders: list[str]) -> None:
    """When the Wi-Fi import stops (Finish, page closed, idle): read and sort what came in. `rx.adding`
    stays on until that is done, so the page can hold See them until then."""
    try:
        if folders:
            with _SETTLE:
                _settle(rx.lib.lib_dir, folders, rx.settling)
                rx.library_done(0, rx.settling.moved)
                importclock.later(rx.timed, **rx.settling.took)
    finally:
        rx.adding = False


def _wifi_quiet(rx, folders: list[str], n: int) -> bool:
    """The phone paused while sending over Wi-Fi: read and sort what came in so far now, so the photos
    show up without waiting for Finish. False if a scan is already running (the receiver asks again later)."""
    if not folders or not _SETTLE.acquire(blocking=False):
        return False
    job = None
    try:
        before = _waiting_photos()
        job = _phone_scan(folders, rx.lib.lib_dir)
    finally:
        if not job:
            _SETTLE.release()
    if not job:
        return False
    rx.scanning_now = True

    def go():
        try:
            _settle(rx.lib.lib_dir, folders, rx.settling, scan=job, before=before)
            rx.library_done(n, rx.settling.moved)
            importclock.later(rx.timed, **rx.settling.took)
        finally:
            _SETTLE.release()
            rx.scanning_now = False
            rx._sync_job()

    rx.settling.on_change = rx._sync_job
    threading.Thread(target=go, daemon=True).start()
    return True


def _card_settle(lib_dir: str):
    def settle(folders, settling):
        with _SETTLE:
            _settle(lib_dir, folders, settling)
    return settle


def phones_shown(params: dict) -> dict:
    """The finish screen of an import: which years its photos are in. `after`: only what a Wi-Fi import received after
    this number (its earlier photos were on a finish screen before); without it, the last memory card."""
    lib = STATE.require_lib()
    if "after" in params:
        rx = STATE.wifi
        if rx is None:
            raise ApiError(404, "Nothing was imported yet.")
        with rx.lock:
            paths = [r["path"] for r in rx.received if r["i"] > int(params["after"][0]) and r["outcome"] == "added"
                     and r["path"] and r["kind"] in ("photo", "video")]
        since = rx.started
    else:
        imp = STATE.phone_import
        if imp is None:
            raise ApiError(404, "Nothing was imported yet.")
        paths, since = list(imp.saved), imp.ctl.started
    return filing.shown(lib, paths, datetime.fromtimestamp(since).isoformat(timespec="seconds"))


def phones_info() -> dict:
    """Import from phone: memory cards found now, the options, and any import or phone session."""
    from . import phones, reorganize

    lib = STATE.require_lib()
    out = []
    for src in phones.folder_sources(lib):
        d = src.public()
        lst = STATE.phone_listers.get(src.id)
        if lst is not None and lst.state == "ready" and lst.at >= STATE.phone_import_at:
            d["new"], d["already"] = lst.summary.get("new"), lst.summary.get("already")
        d["label"] = phones.phone_names(lib).get(src.device_key) or src.name
        out.append(d)
    for lst in list(STATE.phone_listers.values()):  # folders picked on another drive, while that's plugged in
        if lst.source.keep_folders and lst.lib.lib_dir == lib.lib_dir and not lst.source.gone():
            out.append({**lst.source.public(), "label": lst.source.name})
    if STATE.airdrop is not None:
        out.append({**STATE.airdrop.public(), "label": phones.phone_names(lib).get(STATE.airdrop.device_key) or STATE.airdrop.name})
    imp = STATE.phone_import
    return {"sources": out, "options": phones.options(lib), "sorts_into": reorganize.sorts_into(lib), "cant": phones.can_import(lib), "busy": STATE.moving_files(),
            "job": imp.status() if imp else None, "wifi": STATE.wifi.status() if STATE.wifi else None,
            "platform": sys.platform}


def _phone_source(source_id: str):
    from . import phones

    lst = STATE.phone_listers.get(source_id)
    if STATE.airdrop is not None and STATE.airdrop.id == source_id:
        return STATE.airdrop
    for src in phones.folder_sources(STATE.lib):
        if src.id == source_id:
            return src
    if lst is not None:
        return lst.source
    raise ApiError(404, "That card isn't connected any more. Put it back in.")


def phones_preview(source_id: str, refresh: bool = False) -> dict:
    from . import phones

    lib = STATE.require_lib()
    with STATE.lock:
        lst = STATE.phone_listers.get(source_id)
        stale = lst is not None and lst.state in ("ready", "error") and (refresh or lst.at < STATE.phone_import_at)
        if lst is None or stale:
            src = _phone_source(source_id)
            lst = STATE.phone_listers[source_id] = phones.Lister(lib, src).start()
    st = lst.status()
    st["label"] = phones.phone_names(lib).get(lst.source.device_key) or lst.source.name
    if lst.source.keep_folders:
        st["label"], st["dest"] = lst.source.name, phones.DRIVE_DEST
        st["folders"] = _biggest_folders(lst)
    return st


def _biggest_folders(lst) -> list[dict]:
    """The folders the new photos are in, for a look before they're brought over."""
    n: dict[str, int] = {}
    for i in lst.items if lst.state == "ready" else ():
        if i.status == "new" and i.kind in ("photo", "video"):
            n[i.folder] = n.get(i.folder, 0) + 1
    return [{"path": k, "count": v} for k, v in sorted(n.items(), key=lambda x: (-x[1], x[0]))[:200]]


def _start_wifi(lib: Library, dest: str, ip: str = ""):
    """Receive from phones (call with the lock held)."""
    from . import phones

    rx = phones.WifiReceiver(lib, dest, ip=ip or None)

    def stopped(folders, rx=rx):
        rx.adding = bool(folders)
        threading.Thread(target=_wifi_stopped, args=(rx, folders), daemon=True).start()

    rx.on_stop = stopped
    rx.waits_for = _phone_waits_for
    rx.on_quiet = lambda folders, n, rx=rx: _wifi_quiet(rx, folders, n)
    rx.list_known = lambda asked: _list_known(lib, asked)
    STATE.wifi = rx.start()
    return rx


def phones_post(path: str, body: dict) -> dict:
    from . import phones

    lib = STATE.require_lib()
    try:
        if path == "/api/phones/pick":  # folders on another drive: look what's new in them
            why = phones.can_import(lib)
            if why:
                raise ApiError(409, why)
            d = drives.get_drive(str(body.get("volume_id") or ""))
            if not d:
                raise ApiError(404, "That drive isn't connected any more. Plug it in and try again.")
            if os.path.normcase(os.path.abspath(d["root"])) == os.path.normcase(os.path.abspath(lib.drive_root)):
                raise ApiError(409, "These photos are already on this drive. Use Manage › Settings and help › Refresh instead.")
            take = [_inside_drive(str(x)) for x in body.get("take") or []]
            if not take:
                raise ApiError(400, "Select at least one folder.")
            src = phones.DriveSource(d["root"], d.get("label") or "", d["volume_id"], take,
                                     [_inside_drive(str(x)) for x in body.get("skip") or []])
            with STATE.lock:
                if STATE.phone_import and STATE.phone_import.running():
                    raise ApiError(409, "An import is already running.")
                STATE.phone_listers[src.id] = phones.Lister(lib, src).start()
            return {"source": src.id}
        if path == "/api/phones/airdrop":  # start looking for photos an iPhone sends to this Mac
            from . import airdrop

            if not airdrop.offered():
                raise ApiError(409, "AirDrop only works on a Mac.")
            why = phones.can_import(lib)
            if why:
                raise ApiError(409, why)
            src = airdrop.AirDropSource()
            src.list_items()  # the Mac asks now whether the app may look there, and a no is said here
            STATE.airdrop = src
            return {"source": src.id}
        if path == "/api/phones/names":  # everything picked is here already: only their folders' names are kept
            lst = STATE.phone_listers.get(str(body.get("source") or ""))
            if lst is None or lst.state != "ready" or not lst.source.keep_folders:
                raise ApiError(409, "Look through the folders again first.")
            base = f"{phones.DRIVE_DEST}/{phones.device_folder(lst.source.name)}"
            return {"kept": phones.keep_context(lib, lst.source, base, lst.items)}
        if path == "/api/phones/import":
            why = phones.can_import(lib)
            if why:
                raise ApiError(409, why)
            with STATE.lock:
                if STATE.phone_import and STATE.phone_import.running():
                    raise ApiError(409, "An import is already running.")
                busy = STATE.moving_files()
                if busy and not STATE.scanning():
                    raise ApiError(409, busy)
                lst = STATE.phone_listers.get(str(body.get("source") or ""))
                if lst is None or lst.state != "ready":
                    raise ApiError(409, "The card is still being read. Try again in a moment.")
                drive = lst.source.keep_folders
                dest = phones.DRIVE_DEST if drive else phones.clean_dest(lib, body.get("dest"))
                label = lst.source.name if drive else str(body.get("name") or "").strip() or phones.phone_names(lib).get(lst.source.device_key) or lst.source.name
                label = phones.device_folder(label)
                items = [i for i in lst.items if i.status == "new"] + (lst.docs if body.get("documents") is True else [])
                if not items:
                    raise ApiError(409, "Everything on it is in your library already.")
                if not drive:
                    phones.save_options(lib, dest)
                    phones.set_phone_name(lib, lst.source.device_key, label)
                imp = phones.Importer(lib, lst.source, items, dest, label,
                                      settle=_card_settle(lib.lib_dir))
                imp.start()
                STATE.phone_import = imp

                def mark_done(imp=imp, lst=lst):
                    imp.thread.join()
                    if drive:  # the ones that weren't copied because they're here: also two copies on that drive itself
                        mine = Library(lib.drive_root, lib.lib_dir)
                        try:
                            phones.keep_context(mine, lst.source, imp.placer.base_rel, lst.items, imp.settling.moved)
                        finally:
                            mine.close()
                    STATE.phone_import_at = time.time()

                threading.Thread(target=mark_done, daemon=True).start()
            return imp.status()
        if path == "/api/phones/wifi/start":
            why = phones.can_import(lib)
            if why:
                raise ApiError(409, why)
            with STATE.lock:
                if STATE.wifi and STATE.wifi.on:
                    want = str(body.get("ip") or "")
                    moved = STATE.wifi.net_state() == "changed"  # this computer is on another Wi-Fi now: new code
                    if (STATE.wifi.active and not moved) or (not moved and (not want or want == STATE.wifi.ip)):
                        STATE.wifi.pc_poll()
                        return STATE.wifi.status()
                    STATE.wifi.stop("closed", wait=False)  # "Try another address": start again on that one
                dest = phones.clean_dest(lib, body.get("dest"))
                phones.save_options(lib, dest)
                return _start_wifi(lib, dest, str(body.get("ip") or "")).status()
        if path == "/api/phones/wifi/immich":  # whole albums, with the Immich app: the import page's first choice
            rx = STATE.wifi
            if rx is None or not rx.on:
                raise ApiError(409, "The import isn't on any more. Open it again.")
            rx.use_immich()
            return rx.status()
        if path in ("/api/phones/wifi/immich/name", "/api/phones/wifi/immich/again", "/api/phones/wifi/immich/remove"):
            im = STATE.wifi.immich if STATE.wifi and STATE.wifi.on else None
            if im is None:
                raise ApiError(409, "The import isn't on any more. Open it again.")
            login = str(body.get("id") or "")
            if path.endswith("/name"):
                im.rename(login, str(body.get("name") or ""))
            elif path.endswith("/again"):
                im.again(login)
            else:
                im.remove(login)
            return STATE.wifi.status()
        if path == "/api/phones/wifi/answer":  # a phone with LocalSend asks to send: let it in or not
            rx = STATE.wifi
            if rx is None or not rx.on or rx.localsend is None:
                raise ApiError(409, "The import isn't on any more. Open it again.")
            rx.localsend.answer(str(body.get("id") or ""), body.get("yes") is True)
            rx._sync_job()  # the bottom bar stops asking
            return rx.status()
        if path == "/api/phones/wifi/stop":
            rx = STATE.wifi
            if rx is None:
                return {"on": False}
            # Cancel stops at once; the phone still has a half-sent file. Finish waits for files on their way.
            rx.stop("cancelled" if body.get("cancel") else "finished" if body.get("finish") else "closed",
                    wait=not body.get("cancel"))
            return rx.status()
    except phones.CantImport as e:
        raise ApiError(409, str(e))
    raise ApiError(404, "Not found.")


def photo_detail(pid: int) -> dict:
    lib = STATE.require_lib()
    c = lib.conn()
    r = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not r:
        raise ApiError(404, "Photo not found.")
    out = dict(r)
    out.pop("look", None)  # the look-alike fingerprint (bytes) isn't for the page
    out["tags"] = lib.photo_tags(pid)
    out["other_dates"] = [datefix.describe_typed(d) for d in datefix.other_days(c, pid)]
    out["days"] = printed.days_in(c, pid, r["taken_at"]) if r["kind"] == "video" else []
    out["date_uncertain"] = r["date_source"] in metadata.UNCERTAIN_SOURCES
    if r["event_id"]:
        ev = c.execute("SELECT * FROM events WHERE id=?", (r["event_id"],)).fetchone()
        out["event"] = dict(ev) if ev else None
    # ages of tagged people on that date
    ages = []
    if r["taken_at"]:
        for t in out["tags"]:
            if t["grp"] == "People" and t["status"] != "rejected":
                p = c.execute("SELECT birth_date FROM people WHERE name=? COLLATE NOCASE", (t["name"],)).fetchone()
                if p and p["birth_date"] and _age_on(p["birth_date"], r["taken_at"]) >= 0:
                    ages.append({"name": t["name"], "age": _age_on(p["birth_date"], r["taken_at"])})
    out["ages"] = ages
    out["early"] = tooearly.on_page(c, pid, r["taken_at"])  # who wasn't born yet: its date can't be right
    from . import safety

    out["part_of"] = safety.breaks(r["folder"] or "") if r["status"] != "archived" else None
    out["dupes"] = [dict(x) for x in c.execute(
        "SELECT id, path FROM photos WHERE quick_hash=? AND id!=? AND status NOT IN ('missing','archived')", (r["quick_hash"], pid)
    )] if r["quick_hash"] else []
    out["browser_can_show"] = r["ext"] in (
        metadata.BROWSER_IMAGE_EXTS | metadata.BROWSER_VIDEO_EXTS | metadata.BROWSER_DOC_EXTS
    )
    out["stories"] = lib.stories_for_photo(pid)
    out["blurry"] = r["kind"] == "photo" and blur.is_blurry(r["sharpness"]) and not r["blur_ok"]
    out["can_crop"] = (r["kind"] == "photo" and r["ext"] in crop.FORMATS
                       and (lib.info or {}).get("stored_on") != "computer")
    out["crop_makes_jpg"] = r["ext"] in crop.TO_JPG  # iPhone photos (HEIC): the page says so before anything changes
    out["last_crop"] = crop.last_crop(lib, pid) if r["kind"] == "photo" else None
    out["view_turns"] = (r["view_turns"] or 0) if "view_turns" in r.keys() else 0
    out["sharpened_from"] = sharpen.source_of(lib, pid) if r["kind"] == "photo" else None
    out["sharper_copies"] = sharpen.copies_of(lib, pid) if r["kind"] == "photo" else []
    out["archived"] = r["status"] == "archived"
    # an iPhone Live Photo: the short clip beside it plays from the viewer
    out["live"] = bool(r["kind"] == "photo" and livephotos.clip_of(lib, r["path"], c, cached=True))
    if out["archived"]:  # archived photos can be looked at, put back or deleted, not changed
        out["can_crop"] = False
    out["can_sharpen"] = out["can_crop"] and not out["sharpened_from"]
    from . import lineage

    out["origin"] = lineage.origin(lib, pid)
    # "1970-1980" or "2008 - Maybe - Lake" isn't January 1st: the page says what the folder said
    vague = metadata.vague_folder((out["origin"] or {}).get("orig_folder") or r["folder"] or "") if r["date_source"] == "folder" else None
    out["date_said"] = {"when": vague[0], "folder": vague[1]} if vague else None
    out["faces"] = faces.photo_faces(lib, pid)
    out["without_face"] = faces.without_face(lib, pid) if r["kind"] == "photo" and not out["archived"] else []
    out["pets"] = pets.photo_pets(lib, pid)
    out["pet_names"] = pets.names(lib) if out["pets"] else []
    return out



# --------------------------------------------------------------------------- hidden photos (vault.py)
def vault_status(lib: Library) -> dict:
    unlocked = vault.SESSION.get(lib) is not None
    job = STATE.vault_job
    return {
        "set_up": vault.is_set_up(lib), "unlocked": unlocked, "cant": vault.can_change(lib),
        "count": vault.entry_count(lib, _leaving_vault(lib)) if unlocked else None, "min_passcode": vault.MIN_PASSCODE,
        "auto_lock_minutes": vault.AUTO_LOCK_SECONDS // 60,
        "job": job.status() if job else None,
        "unfinished": vault.unfinished(lib) if vault.is_set_up(lib) and not (job and job.running()) else [],
    }


def _leaving_vault(lib: Library) -> set[str]:
    """Hidden photos that are being put back or deleted right now."""
    job = STATE.vault_job
    return job.going_entries() if job and job.running() and job.lib.lib_dir == lib.lib_dir else set()


def _vault_key(lib: Library) -> bytes:
    try:
        return vault.SESSION.need(lib)
    except vault.Locked as e:
        raise ApiError(403, str(e))


def vault_get(path: str, params: dict) -> dict:
    lib = STATE.require_lib()
    if path == "/api/vault":
        return vault_status(lib)
    if path == "/api/vault/list":
        return vault.listing(lib, _vault_key(lib), _leaving_vault(lib))
    if path == "/api/vault/copies":  # before hiding: other copies of the same pictures on the drive
        ids = [int(i) for x in params.get("ids") or [] for i in x.split(",") if i.strip()]
        return {"copies": sorted(set(vault.copies_of(lib, ids)) - _being_deleted())}
    if path == "/api/vault/job":
        return STATE.vault_job.status() if STATE.vault_job else {"state": "none"}
    raise ApiError(404, "Not found.")


_vault_misses = [0]


def vault_post(path: str, body: dict) -> dict:
    lib = STATE.require_lib()
    try:
        if path == "/api/vault/setup":
            key, code = vault.set_up(lib, str(body.get("passcode") or ""))
            vault.SESSION.put(lib, key)
            return {**vault_status(lib), "recovery_code": code}
        if path == "/api/vault/unlock":
            try:
                key = vault.unlock(lib, str(body.get("passcode") or ""), str(body.get("recovery") or "") or None)
            except vault.WrongSecret:
                _vault_misses[0] += 1
                time.sleep(min(5, _vault_misses[0]))  # slows down guessing from this computer
                what = "recovery code" if body.get("recovery") else "passcode"
                raise ApiError(403, f"That {what} isn't right.")
            _vault_misses[0] = 0
            vault.SESSION.put(lib, key)
            return vault_status(lib)
        if path == "/api/vault/lock":
            vault.SESSION.lock_lib(lib)
            return vault_status(lib)
        if path == "/api/vault/passcode":
            vault.change_passcode(lib, _vault_key(lib), str(body.get("new_passcode") or ""))
            return vault_status(lib)
        if path == "/api/vault/recovery":
            return {**vault_status(lib), "recovery_code": vault.change_recovery(lib, _vault_key(lib))}
        if path in ("/api/vault/hide", "/api/vault/unhide", "/api/vault/delete"):
            action = path.rsplit("/", 1)[1]
            key = _vault_key(lib)
            if body.get("confirm") is not True:
                raise ApiError(400, "Confirm it first.")
            if action == "hide":
                ids = [int(i) for i in body.get("ids") or []]
                if body.get("copies"):
                    ids += vault.copies_of(lib, ids)
                items = list(dict.fromkeys(ids))
            else:
                items = list(dict.fromkeys(str(e) for e in body.get("entries") or []))
            if not items:
                raise ApiError(400, "Select at least one photo.")
            with STATE.lock:
                busy = STATE.moving_files(scan=False, deleting=True, hiding=True)  # reorganizing or importing the same files
                if busy:
                    raise ApiError(409, busy)
                job, number = STATE.vault_job, None
                if job and job.running() and job.lib.lib_dir == lib.lib_dir:  # done after the ones before, nobody waits for those
                    there = _leaving_vault(lib) if action != "hide" else _being_deleted()
                    items = [i for i in items if i not in there] or items  # a copy that goes already
                    number = job.add(lib, items, action)
                if number is None:
                    if job and job.running():
                        job.thread.join(5)  # it is finishing, or was stopped between two photos
                    if job and job.running():
                        raise ApiError(409, "The app is still stopping what you did before. Try again in a moment.")
                    STATE.vault_job = job = vault.VaultJob(lib, key, items, action, after=STATE.deleting)
                    number = job.batches[0].number
                    job.start()
            return {**job.status(), "batch": number, "total": len(items)}
        if path == "/api/vault/leave":  # the app closed before these were hidden, and somebody wants to keep them in the library
            with STATE.lock:
                if not (STATE.vault_job and STATE.vault_job.running()):
                    vault.leave_unfinished(lib)
            return vault_status(lib)
    except vault.Locked as e:
        raise ApiError(403, str(e))
    except vault.VaultError as e:
        raise ApiError(400, str(e))
    raise ApiError(404, "Not found.")

# --------------------------------------------------------------------------- faces
def start_faces(redo_all: bool = False, refresh_only: bool = False) -> dict:
    lib = STATE.require_lib()
    sup = faces.support()
    if not sup["ok"]:
        raise ApiError(400, sup["reason"])
    with STATE.lock:
        if not refresh_only and not faces.agreed(lib):  # inside the lock: "Delete all face data" takes the yes back under it
            raise ApiError(409, "Say yes to looking for faces first. You'll find the question on the Family and friends page.")
        if STATE.scanning():
            raise ApiError(409, "The app is looking for new photos. It finds family and friends by itself after that.")
        if STATE.faces and STATE.faces.active:
            return {"started": False, "running": True}
        if STATE.merging and STATE.merging.running():
            raise ApiError(409, "Names and tags from another drive are being brought in. Everyone is checked when that's done.")
        extra = {"refresh_only": True} if refresh_only else {}
        STATE.faces = faces.FaceJob(Library(lib.drive_root, lib.lib_dir), redo_all=redo_all, **extra).start()
    return {"started": True}


def look_at_documents(lib: Library, first: list[int] | None = None) -> None:
    """Make thumbnails of the documents that have none yet, in the background. `first`: the ones on the screen. Somebody who pressed Stop
    isn't asked again by looking at the page: it goes on after the next scan, or when the drive opens."""
    with STATE.lock:
        if not (STATE.lib and STATE.lib.lib_dir == lib.lib_dir) or STATE.closing:
            return
        job = STATE.doc_looks
        if first is not None and job and job.stop.is_set():
            return
        if job and job.alive() and not job.stop.is_set():
            job.again = job.again or first is None
        elif doclook.waiting(lib):
            job = STATE.doc_looks = doclook.Looks(lib, busy=_after("warmer", "posters"), urgent=_after()).start()
        if job and first:
            job.first(first)


def _after_photos(lib: Library) -> None:
    """New photos are in the library: check them by itself, so nobody has to open Manage for it. Duplicates and look-alikes
    first, then blurry photos, then faces (the order of the steps on Manage)."""
    try:
        if STATE.lib and STATE.lib.lib_dir == lib.lib_dir:
            look_at_documents(lib)
            AfterPhotos(lib).start()
    except sqlite3.Error:
        pass


class AfterPhotos:
    """One at a time: what was added last starts it again. It only waits and starts things; the work itself is in jobs
    the family can see and stop."""
    now: "AfterPhotos | None" = None

    def __init__(self, lib: Library):
        self.root, self.lib_dir = lib.drive_root, lib.lib_dir
        self.at = "waiting"  # waiting, dupes, blurry, faces
        self.thread = threading.Thread(target=self._run, name="after-photos", daemon=True)
        if _faces_wanted(lib):  # closed before it gets to the faces: it goes on the next time this drive opens
            lib.meta_set("faces_state", "running")

    def start(self) -> "AfterPhotos":
        AfterPhotos.now = self
        self.thread.start()
        return self

    def _mine(self) -> bool:
        return AfterPhotos.now is self and _open_now(self.lib_dir)

    def _wait(self, going) -> bool:
        """Wait while `going()`. False: this isn't needed any more."""
        while self._mine():
            if not going():
                return True
            time.sleep(0.3)
        return False

    @staticmethod
    def _more_coming() -> bool:
        """Photos are still being added: comparing now would be out of date before it's done."""
        rx = STATE.wifi
        return STATE.scanning() or _folders_waiting() or bool(STATE.merging and STATE.merging.running()) \
            or bool(STATE.phone_import and STATE.phone_import.running()) or bool(rx and rx.on and rx.receiving())

    @staticmethod
    def _filling(job) -> bool:
        """Is this check still going through older photos? (Paused by the family: the rest doesn't wait for it.)"""
        return bool(job and job.thread.is_alive() and not job.ctl.paused)

    def _run(self) -> None:
        lib = Library(self.root, self.lib_dir)
        try:
            if not self._wait(self._more_coming):
                return
            progress.arrived(lib)  # how it all began, and what every import brought
            self.at = "dupes"
            if not self._wait(lambda: self._filling(STATE.looks)):
                return
            t = time.monotonic()
            _Compare.ask(lib, 0)  # kept for Manage and the Duplicates page
            if not self._wait(lambda: lib.db_path in _Compare.running):
                return
            from . import folderlist

            folderlist.refresh(lib)
            rx = STATE.wifi
            if rx is not None and rx.lib.lib_dir == self.lib_dir:
                importclock.later(rx.timed, checking=time.monotonic() - t)
            self.at = "blurry"
            if not self._wait(lambda: self._filling(STATE.sharp)):
                return
            progress.note(lib, copies=_counts.get(lib.db_path, {}).get("dupes"), blurry=blur.count(lib))
            self.at = "faces"
            if self._wait(self._more_coming) and _faces_wanted(lib):
                start_faces()
            _resume_printed(lib)  # both wait for the faces by themselves
            _resume_pets(lib)
            _list_known(lib)
        except (ApiError, sqlite3.Error):
            pass
        except Exception as e:  # noqa: BLE001 - the pages still work these out when they are opened
            diag.record("Checking new photos", e)
        finally:
            lib.close()


def _faces_wanted(lib: Library) -> bool:
    return bool(faces.support().get("models_ready")) and (lib.meta_get("faces_enabled", "0") == "1" or _faces_first_time(lib))


FACES_BY_ITSELF = True  # (most tests turn it off)


def _faces_first_time(lib: Library) -> bool:
    """There are photos, somebody said yes to looking for faces, and it never ran. (Stopped by hand counts as looked: it
    isn't begun again each time the app opens.)"""
    return FACES_BY_ITSELF and lib.meta_get("faces_enabled", "0") != "1" and faces.agreed(lib) and \
        lib.conn().execute("SELECT 1 FROM photos WHERE status='ok' AND kind='photo' LIMIT 1").fetchone() is not None


def faces_question() -> dict:
    """"Look for faces in your photos?": asked once in a library, and only where there are photos and faces can be found."""
    lib = STATE.require_lib()
    return {"ask": bool(FACES_BY_ITSELF and not faces.agreed(lib) and not lib.meta_get(faces.ANSWER, "") and faces.support()["ok"]
                        and lib.conn().execute("SELECT 1 FROM photos WHERE status='ok' AND kind='photo' LIMIT 1").fetchone())}


def faces_answer(body: dict) -> dict:
    """Yes or no. `now`: they pressed "Look for faces", so it doesn't wait for the other checks."""
    lib = STATE.require_lib()
    yes = body.get("yes") is True
    faces.answer(lib, yes)
    if not yes or STATE.scanning():  # after a scan it starts by itself
        return {"started": False}
    if body.get("now") or not faces.support().get("models_ready"):
        return start_faces()
    _after_photos(lib)
    return {"started": True}


def faces_delete(body: dict) -> dict:
    lib = STATE.require_lib()
    if body.get("confirm") is not True:
        raise ApiError(400, "Confirm it first.")
    busy = STATE.moving_files()
    if busy:
        raise ApiError(409, busy)
    job = STATE.faces
    if job and job.active:
        job.ctl.halt()
        job._thread.join(60)  # not while holding the lock: the job may be waiting for it
    with STATE.lock:
        if STATE.moving_files() or (STATE.faces and STATE.faces.active):
            raise ApiError(409, "The app is still stopping the search for family and friends. Try again in a minute.")
        STATE.faces = None
        return faces.delete_all(lib)


def faces_status() -> dict:
    lib = STATE.require_lib()
    job = STATE.faces.status() if STATE.faces and STATE.faces.lib.lib_dir == lib.lib_dir else None
    return {"support": faces.support(), "job": job, "summary": faces.summary(lib), "free_names": licensing.free_names()}


def _match_due(lib: Library) -> bool:
    """The app was closed before the other faces were checked against the family's last changes."""
    try:
        return faces.match_due(lib)
    except sqlite3.Error:  # a damaged catalog: the page says so itself
        return False


def faces_action(path: str, body: dict) -> dict:
    """The family changed who is who. Each change is saved at once and answers right away; checking every other
    face against it takes seconds on a big library, so the page asks for that (`match`) once, after the last one."""
    lib = STATE.require_organize()
    if path == "/api/faces/match":
        return faces.match_all(lib, give_way=True)
    if path == "/api/faces/background":
        faces.set_show_background(lib, bool(body.get("show")))
        try:  # names and groups again with that; busy with something else, the page asks for it (match_later)
            started = start_faces(refresh_only=True)["started"]
        except ApiError:
            started = False
        return {"show": faces.show_background(lib), "started": started, "match_later": not started}
    ids = body.get("face_ids") or []
    try:
        if path == "/api/faces/name":
            if body.get("rest") is not None:  # a whole group: the faces on screen, the others, the ones clicked away
                out = faces.name_group(lib, ids, body["rest"], body.get("out") or [], body.get("name", ""), match=False)
            else:
                out = faces.name_faces(lib, ids, body.get("name", ""), match=False)
        elif path == "/api/faces/not":
            out = faces.not_person(lib, ids, (body.get("name") or "").strip() or None, match=False)
        elif path == "/api/faces/confirm":
            out = faces.confirm(lib, ids, match=False)
        elif path == "/api/faces/ignore":
            out = faces.not_ignored(lib, ids) if body.get("undo") else faces.ignore(lib, ids)
        elif path == "/api/faces/add":
            out = faces.add_face(lib, int(body.get("photo_id") or 0), str(body.get("name") or ""), body.get("box"))
        elif path == "/api/faces/remove":
            out = faces.remove_added(lib, int(body.get("face_id") or 0))
        elif path == "/api/faces/unknown":
            out = faces.set_unknown(lib, ids)
        elif path == "/api/faces/stranger":
            out = faces.not_stranger(lib, ids) if body.get("undo") else faces.set_stranger(lib, ids, body.get("rest") or [])
        else:
            raise ApiError(404, "Unknown API.")
    except ValueError as e:
        raise ApiError(400, str(e))
    return {**out, "match_later": faces.match_due(lib)}


# --------------------------------------------------------------------------- pets
def _pets_wait() -> str | bool:
    """Pets are looked for last: every other check goes first, and nothing is read while files move."""
    return _after("faces", "looks", "sharp", "warmer")() or bool(STATE.moving_files())


def start_pets(redo_all: bool = False, **extra) -> dict:
    lib = STATE.require_lib()
    sup = pets.support()
    if not sup["ok"]:
        raise ApiError(400, sup["reason"])
    with STATE.lock:
        if STATE.pets and STATE.pets.thread.is_alive() and not STATE.pets.stop.is_set():
            return {"started": False, "running": True}
        STATE.pets = pets.PetJob(Library(lib.drive_root, lib.lib_dir), busy=_pets_wait, redo_all=redo_all, **extra).start()
    return {"started": True}


def _list_known(lib: Library, asked: bool = False):
    """Which photos here a phone needn't send (knownsums.py). `asked`: a phone just came to this import; else the list is only kept up to date where that
    happened before. After Stop nothing more is read until then."""
    try:
        with STATE.lock:
            job = STATE.phone_sums
            if STATE.closing or STATE.lib is None or STATE.lib.lib_dir != lib.lib_dir:
                return None
            if asked and not knownsums.wanted(lib):
                lib.meta_set(knownsums.WANTED, "1")
            if not knownsums.wanted(lib) or not licensing.unlocked_for(lib):
                return None
            if job is None or job.lib.lib_dir != lib.lib_dir or (asked and job.stop.is_set()):
                job = STATE.phone_sums = knownsums.Listing(lib, busy=lambda: bool(STATE.moving_files(scan=False)))
            return job.look()
    except (OSError, sqlite3.Error) as e:
        diag.record("Finding photos a phone can skip", e)
        return None


def _halt_pets() -> None:
    for job in (STATE.pets, STATE.printed, STATE.phone_sums):
        if job:
            job.ctl.halt()


def _resume_pets(lib: Library) -> None:
    """Once somebody asked for pets on this drive, new photos are looked at by themselves, and a look that was cut off goes on."""
    try:
        if STATE.lib and STATE.lib.lib_dir == lib.lib_dir:
            if lib.meta_get(pets.STATE_KEY, "") == "paused" and pets.support().get("models_ready"):
                start_pets(start_paused=True)
            elif pets.wanted(lib):
                start_pets()
    except (ApiError, sqlite3.Error):
        pass


# --------------------------------------------------------------------------- dates printed on the photos
def start_printed(first: int | None = None, **extra) -> dict:
    lib = STATE.require_lib()
    sup = printed.support()
    if not sup["ok"]:
        raise ApiError(400, sup["reason"])
    with STATE.lock:
        if STATE.printed and STATE.printed.active and STATE.printed.thread.is_alive() and not STATE.printed.stop.is_set():
            if first:
                STATE.printed.ask(first)
            if not extra.get("only") and STATE.printed.only:
                STATE.printed.all_of_them()
            return {"started": False, "running": True}
        STATE.printed = printed.PrintedJob(Library(lib.drive_root, lib.lib_dir), busy=lambda: _after("faces", "looks", "sharp", "warmer")() or bool(STATE.moving_files()),
                                           first=first, **extra).start()
    return {"started": True}


def _resume_printed(lib: Library) -> None:
    """Once somebody asked for printed dates on this drive, new photos are looked at by themselves, and a look that was cut off goes on."""
    try:
        if STATE.lib and STATE.lib.lib_dir == lib.lib_dir:
            if lib.meta_get(printed.STATE_KEY, "") == "paused" and printed.support().get("models_ready"):
                start_printed(start_paused=True)
            elif printed.wanted(lib):
                start_printed()
    except (ApiError, sqlite3.Error):
        pass


def printed_page() -> dict:
    lib = STATE.require_lib()
    job = STATE.printed.status() if STATE.printed and STATE.printed.lib.lib_dir == lib.lib_dir else None
    return {"support": printed.support(), "job": job, "to_check": printed.to_check(lib, "photo"), "videos": printed.to_check(lib, "video"), "waiting": printed.waiting(lib),
            "asked": bool(lib.meta_get(printed.STATE_KEY, "")), "photos": printed.to_answer(lib)}


def printed_action(path: str, body: dict) -> dict:
    lib = STATE.require_lib()
    if path == "/api/printed/scan":
        return start_printed(first=int(body["id"]) if body.get("id") else None)
    if path == "/api/printed/cancel":
        if STATE.printed:
            STATE.printed.ctl.cancel()
        return {"ok": True}
    if path == "/api/printed/read":  # the photo with Fix the date open
        pid = int(body["id"])
        out = printed.of_photo(lib, pid)
        if out["state"] == "offer" and body.get("look"):  # a video takes minutes, so only once somebody asks
            start_printed(first=pid, only=True)
            return {**out, "state": "wait", "message": ""}
        job = STATE.printed
        if out["state"] == "offer" and job and (said := job.at_work_on(pid)):
            out.update(state="wait", message=said)
        elif out["state"] == "offer" and job and job.state == "error":
            out["message"] = job.message
        elif out["state"] == "ask" and job and job.active:
            out.update(state="wait", message=job.message)
        elif out["state"] == "ask" and job and job.state == "error":
            out["message"] = job.message
        return out
    if path == "/api/printed/no":
        return {"changed": printed.dismiss(lib, body.get("ids") or [])}
    if path == "/api/printed/use":
        ids = printed.accept(lib, None if body.get("all_sure") else body.get("ids") or [])
        moving, waits = _dates_changed(lib, ids) if ids else (0, 0)
        return {"ids": ids, "changed": len(ids), "moving": moving, "waits": waits}
    raise ApiError(404, "Unknown request.")


def file_dates_page() -> dict:
    lib = STATE.require_lib()
    job = STATE.file_dates.status() if STATE.file_dates and STATE.file_dates.lib.lib_dir == lib.lib_dir else None
    return {"job": job, "to_check": filedates.to_check(lib), **filedates.listing(lib)}


def file_dates_action(path: str, body: dict) -> dict:
    if path == "/api/file-dates/scan":  # only reads
        lib = STATE.require_lib()
        with STATE.lock:
            if not (STATE.file_dates and STATE.file_dates.running()):
                STATE.file_dates = filedates.Check(lib, busy=lambda: STATE.scanning() or bool(STATE.moving_files())).start()
        return STATE.file_dates.status()
    lib = STATE.require_organize()
    ids = [int(i) for i in body.get("ids") or []]
    if path == "/api/file-dates/no":
        return {"changed": filedates.dismiss(lib, ids)}
    if path == "/api/file-dates/use":
        ids = filedates.use(lib, None if body.get("all_sure") else ids)
    elif path == "/api/file-dates/undo":
        ids = filedates.undo(lib, None if body.get("all") else ids)
    else:
        raise ApiError(404, "Unknown request.")
    moving, waits = _dates_changed(lib, ids) if ids else (0, 0)
    return {"ids": ids, "changed": len(ids), "moving": moving, "waits": waits}


def early_action(path: str, body: dict) -> dict:
    lib = STATE.require_organize()
    if path == "/api/early/ok":
        return {"changed": tooearly.date_is_right(lib, body.get("ids") or [])}
    if path == "/api/early/use":
        try:
            ids = tooearly.use(lib, body.get("items") or [])
        except (ValueError, KeyError, TypeError) as e:
            raise ApiError(400, str(e) if isinstance(e, ValueError) else "Select the photos first.")
        moving, waits = _dates_changed(lib, ids) if ids else (0, 0)
        return {"ids": ids, "changed": len(ids), "moving": moving, "waits": waits}
    raise ApiError(404, "Unknown request.")


def pets_page(offset: int = 0, choice: str = "auto", every: bool = False) -> dict:
    """`choice`: which pets to list, "auto" or a number of photos. `every`: the ones it leaves out are shown for now."""
    lib = STATE.require_lib()
    least = pets.least(lib, choice)
    groups = pets.groups(lib, offset, min_photos=0 if every else least)
    if offset:
        return groups
    job = STATE.pets.status() if STATE.pets and STATE.pets.lib.lib_dir == lib.lib_dir else None
    return {"support": pets.support(), "job": job, "summary": pets.summary(lib), "pets": pets.pets(lib),
            "least": least, "automatic": pets.least(lib), **groups}


def pets_action(path: str, body: dict) -> dict:
    lib = STATE.require_organize()
    ids, name = body.get("pet_ids") or [], str(body.get("name") or "").strip()
    try:
        if path == "/api/pets/name":
            return pets.name_pets(lib, ids, name)
        if path == "/api/pets/not":
            return pets.not_pet(lib, ids, name or None)
        if path == "/api/pets/confirm":
            return pets.confirm(lib, ids)
        if path == "/api/pets/ignore":
            return pets.ignore(lib, ids)
        if path == "/api/pets/rename":
            return pets.rename(lib, name, str(body.get("rename_to") or ""))
        if path == "/api/pets/delete":
            return pets.delete(lib, name)
    except ValueError as e:
        raise ApiError(400, str(e))
    raise ApiError(404, "Unknown API.")


def _age_on(birth: str, when: str) -> int:
    b = [int(x) for x in re.findall(r"\d+", birth)[:3]] + [1, 1]
    w = [int(x) for x in re.findall(r"\d+", when)[:3]]
    age = w[0] - b[0]
    if (w[1], w[2]) < (b[1], b[2]):
        age -= 1
    return age


def edit_tags(body: dict) -> dict:
    lib = STATE.require_organize()
    ids = [int(i) for i in body.get("ids", [])]
    c = lib.conn()
    n = 0
    split_into: list[str] = []
    added: set[int] = set()
    for t in body.get("add", []):
        grp, name = tagkinds.kind(t.get("group") or ""), (t.get("name") or "").strip()
        if grp not in claude_tags.GROUPS or not name:
            raise ApiError(400, "Select a kind of tag and type a name.")
        names = [name]
        if grp == "People":  # "Sam and Alex" or "Sam, Alex": one tag per person
            names = people.several_people(name) or [name]
            if len(names) > 1:
                split_into = names
            names = [people.find(lib, x) or x for x in names]  # "sam" joins "Sam"
        for nm in names:
            for pid in ids:
                added.add(lib.set_tag(pid, grp, nm, "user", 1.0, "ok"))
                n += 1
    people_removed = []
    for tid in body.get("remove", []):
        if int(tid) in added:  # a rename that only changed capitals: the tag just added stays
            continue
        for pid in ids:
            c.execute(
                "UPDATE photo_tags SET status='rejected', source='user', updated_at=? WHERE photo_id=? AND tag_id=?",
                (now(), pid, int(tid)),
            )
            n += 1
        t = c.execute("SELECT grp, name FROM tags WHERE id=?", (int(tid),)).fetchone()
        if t and t["grp"] == "People":
            people_removed.append(t["name"])
        if t and t["grp"] == "Pets":
            c.commit()
            pets.tag_removed(lib, ids, t["name"])
    if people_removed:
        c.commit()
        # a face named that person in these photos isn't them either: unname it, so the face (and every
        # face that was recognized from it) stops putting the wrong name on other photos
        for name in people_removed:
            faces.tag_removed(lib, ids, name, match=False)
    prev = datefix.before(lib, ids) if (body.get("date_from") or body.get("date")) else {}
    if body.get("date_from"):
        src = c.execute("SELECT taken_at FROM photos WHERE id=?", (int(body["date_from"]),)).fetchone()
        if not src or not src["taken_at"]:
            raise ApiError(400, "That photo has no date to copy.")
        for pid in ids:
            c.execute("UPDATE photos SET taken_at=?, date_source='user' WHERE id=?", (src["taken_at"], pid))
            n += 1
    elif body.get("date"):
        try:  # "January 1998", "7/4/1998", "Summer 1998" as well as 1998-07-04
            date, *more = datefix.parse_typed_dates(str(body["date"]))
        except ValueError as e:
            raise ApiError(400, str(e))
        full = (date + "-01-01")[:10] if len(date) == 4 else (date + "-01")[:10] if len(date) == 7 else date
        for pid in ids:
            c.execute("UPDATE photos SET taken_at=?, date_source='user' WHERE id=?", (full + "T12:00:00", pid))
            datefix.set_other_days(c, pid, more)
            n += 1
    if body.get("date_from") or body.get("date"):
        datefix.remember(lib, ids, prev)  # so the fix can be written into the files later, or undone
    c.commit()
    moving, waits = _dates_changed(lib, ids) if prev else (0, 0)
    return {"changed": n, "split_into": split_into, "moving": moving, "waits": waits,
            "match_later": bool(people_removed) and faces.match_due(lib)}


def tag_together(body: dict) -> dict:
    """Tags, a date, an event and a story for every photo of a set at once (web/together.js). Everything is checked before the first
    change, and all of it is one Undo (together.py)."""
    from .scanner import CantMove, move_to_event

    lib = STATE.require_organize()
    ids = together.live(lib, body.get("ids") or [])
    if not ids:
        raise ApiError(400, "Those photos aren't in the library any more.")
    tags = body.get("tags") or []
    if any(tagkinds.kind(t.get("group") or "") not in claude_tags.GROUPS or not (t.get("name") or "").strip() for t in tags):
        raise ApiError(400, "Select a kind of tag and type a name.")
    date, event, story = str(body.get("date") or "").strip(), body.get("event") or {}, str(body.get("story") or "").strip()
    if date:
        try:
            datefix.parse_typed_dates(date)
        except ValueError as e:
            raise ApiError(400, str(e))
    eid, name = event.get("id"), str(event.get("name") or "").strip()
    if eid and not lib.conn().execute("SELECT 1 FROM events WHERE id=?", (int(eid),)).fetchone():
        raise ApiError(400, "That event isn't there any more.")
    if not (tags or date or eid or name or story):
        raise ApiError(400, "Fill in at least one of the boxes.")
    was = together.Before(lib, ids)
    out = {"photos": len(ids), "moving": 0, "waits": 0, "split_into": []}
    if date:  # first, so the event's own dates are worked out from the new one
        r = edit_tags({"ids": ids, "date": date})
        out.update(moving=r["moving"], waits=r["waits"])
    if eid or name:
        try:
            moved = move_to_event(lib, ids, int(eid) if eid else None, None if eid else name)
        except CantMove as e:
            raise ApiError(400, str(e))
    if tags:  # after the event: moving takes the old event's name off the photos
        out["split_into"] = edit_tags({"ids": ids, "add": tags})["split_into"]
    stories, author = [], str(body.get("author") or "")
    if story and name and not eid:  # the new event holds just these photos: one story, changed in one place
        stories.append(lib.save_story("event", str(moved["event_id"]), story, author=author))
    elif story:  # an event that was there already has other photos too
        c = lib.conn()
        for i in ids:
            path = c.execute("SELECT path FROM photos WHERE id=?", (i,)).fetchone()[0]
            stories.append(lib.save_story("photo", path, story, author=author, export=False))
        lib.export_stories()
    key = str(body.get("not_duplicates") or "") or None
    if key:
        dupes.keep_all(lib, [key])
    else:
        OTHER_CHANGES[0] += 1  # the set stays on the page, with its new date and tags
    out["run"] = was.keep(lib, stories, key)
    return out


def undo_together(body: dict) -> dict:
    lib = STATE.require_organize()
    r = together.undo(lib, int(body.get("run") or 0))
    if r is None:
        raise ApiError(409, "This can't be undone here any more. Open a photo to change its tags, date or event.")
    if r["hidden"]:
        dupes.keep_all(lib, [r["hidden"]], on=False)
    if r["dated"]:
        _dates_changed(lib, r["dated"])
    return {"photos": len(r["ids"])}


def date_suggestions(pid: int) -> dict:
    """Dates this photo probably should have: its copies and look-alikes, and its neighbours in the folder."""
    lib = STATE.require_lib()
    c = lib.conn()
    me = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not me:
        raise ApiError(404, "Photo not found.")
    cols = "id, path, filename, taken_at, date_source, thumb"
    out, seen, born = [], {pid}, tooearly.born(c, pid)

    def add(rows, why):
        for r in rows:
            if r["id"] in seen or not r["taken_at"]:
                continue
            if r["date_source"] in metadata.UNCERTAIN_SOURCES and r["taken_at"][:10] == (me["taken_at"] or "")[:10]:
                continue  # the same guess this photo already has: nothing to copy
            if any(tooearly.before_birth(r["taken_at"], p["birth_date"]) for p in born):
                continue  # somebody in this photo wasn't born yet
            seen.add(r["id"])
            d = dict(r)
            d["why"] = why
            d["reliable"] = r["date_source"] not in metadata.UNCERTAIN_SOURCES
            out.append(d)

    if me["quick_hash"]:
        add(c.execute(f"SELECT {cols} FROM photos WHERE quick_hash=? AND status NOT IN ('missing','archived')", (me["quick_hash"],)), "Same file")
    if me["dhash"]:
        near = [r for r in c.execute(f"SELECT {cols}, dhash FROM photos WHERE folder=? AND dhash IS NOT NULL AND dhash!=''", (me["folder"],))
                if dupes.looks_alike(me["dhash"], r["dhash"])]
        add(near, "Looks the same")
    neighbours = c.execute(
        f"SELECT {cols} FROM photos WHERE folder=? AND status NOT IN ('missing','archived') AND id!=? ORDER BY filename", (me["folder"], pid)
    ).fetchall()
    names = [r["filename"] for r in neighbours]
    import bisect

    i = bisect.bisect(names, me["filename"])
    add(neighbours[max(0, i - 3):i] + neighbours[i:i + 3], "Next to it in the folder")
    more = datefix.other_days(c, pid)  # several dates: the box starts with them, so a change to one keeps the rest
    typed = ", ".join(datefix.describe_typed(d).replace(",", "") for d in [me["taken_at"][:10], *more]) if more and me["taken_at"] else ""
    return {"photo": {"id": me["id"], "kind": me["kind"], "taken_at": me["taken_at"], "date_source": me["date_source"], "typed": typed}, "suggestions": out[:12]}


def list_plans() -> list[dict]:
    lib = STATE.require_lib()
    d = os.path.join(lib.lib_dir, "plans")
    out = []
    if os.path.isdir(d):
        for name in sorted(os.listdir(d), reverse=True):
            p = os.path.join(d, name)
            if os.path.isfile(p) and name.lower().endswith((".csv", ".json", ".txt", ".md")):
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    preview = f.read(4000)
                out.append({"name": name, "size": os.path.getsize(p), "preview": preview})
    return out


def events_list(params: dict) -> list[dict]:
    lib = STATE.require_lib()
    status = (params.get("status") or [None])[0]
    sql = ("SELECT e.*, (SELECT id FROM photos p WHERE p.event_id=e.id AND p.thumb IS NOT NULL AND p.kind!='document' AND p.status NOT IN ('missing','archived') ORDER BY p.taken_at LIMIT 1) AS cover_id"
           " FROM events e WHERE e.photo_count > 0")
    args = []
    if status:
        sql += " AND e.status=?"
        args.append(status)
    sql += " ORDER BY e.start_at DESC LIMIT 2000"
    return [dict(r) for r in lib.conn().execute(sql, args)]


def update_event(body: dict) -> dict:
    lib = STATE.require_organize()
    c = lib.conn()
    eid = int(body["id"])
    ev = c.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
    if not ev:
        raise ApiError(404, "Event not found.")
    name = (body.get("name") or "").strip() or None
    place = (body.get("place") or "").strip().strip("/") or None
    members = [r[0] for r in c.execute("SELECT id FROM photos WHERE event_id=?", (eid,))]
    # drop the old event/place tags that came from this event, then apply the confirmed ones
    for old_grp, old in (("Events", ev["name"]), ("Places", ev["place"])):
        if old:
            tid = lib.tag_id(old_grp, old, create=False)
            if tid:
                c.execute(
                    "UPDATE photo_tags SET status='rejected', source='user', updated_at=? WHERE tag_id=? AND photo_id IN (%s)"
                    % ",".join("?" * len(members)), [now(), tid] + members,
                ) if members else None
    for pid in members:
        if name:
            lib.set_tag(pid, "Events", name, "user")
        if place:
            lib.set_tag(pid, "Places", place, "user")
    c.execute("UPDATE events SET name=?, place=?, status='confirmed', source='user' WHERE id=?", (name, place, eid))
    c.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- HTTP


# what the family is looking at right now (jobs.viewing)
LOOKING_AT = re.compile(r"/(thumb|media|face)/|/api/(photo/|photos$|lucky/some$)")


class Handler(BaseHTTPRequestHandler):
    server_version = "FamilyPhotos/" + __version__
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep the console quiet
        if os.environ.get("FAMILYPHOTOS_DEBUG"):
            super().log_message(fmt, *args)

    # -- guards against other websites poking the local server
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def end_headers(self):
        # another website can't show the app in a frame or load the family's photos; the app's own frames (PDFs) can
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, status: int = 200):
        self._send(status, json.dumps(data, default=str).encode("utf-8"), "application/json; charset=utf-8",
                   {"Cache-Control": "no-store"})

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > (90_000_000 if self.path.startswith("/api/share/open") else 5_000_000):
            raise ApiError(413, "That's too much at once. Try fewer photos.")
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            raise ApiError(400, "Bad JSON.")

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method: str):
        looking = None
        try:
            if not self._host_ok():
                raise ApiError(403, "Forbidden host.")
            url = urlparse(self.path)
            path = unquote(url.path)
            params = parse_qs(url.query)
            if method == "POST":
                # custom header forces a CORS preflight, which we never approve, so other sites can't post here
                if self.headers.get("X-Family-Photos") != "1":
                    raise ApiError(403, "Open Hand-Down Drive to do this.")
                body = self._body()
                if not licensing.allowed(path, body):  # the free Viewer looks; organizing needs a key (licensing.py)
                    return self._json({"error": licensing.needed(path), "licence_needed": True}, 402)
                if path != "/api/update/install":
                    LAST_CHANGE[0] = time.monotonic()
                USER_CHANGES[0] += 1  # (and again once it's saved) slow answers kept during jobs are stale now
                if path not in ONLY_TAKES_OUT and not path.startswith("/api/jobs/"):
                    OTHER_CHANGES[0] += 1
                with jobs.user_action(), _bump_after():  # background jobs hold back while the family's change is saved
                    try:
                        return self._post(path, body)
                    except sqlite3.OperationalError as e:
                        if "locked" not in str(e) and "busy" not in str(e):
                            raise
                        if path in FILE_CHANGING_POSTS:
                            # the file may already be changed: running it again would turn or crop it twice
                            if STATE.lib is not None:
                                try:
                                    STATE.lib.conn().rollback()
                                except Exception:
                                    pass
                            eid = diag.record(f"Saving ({path})", e)
                            return self._json({"error": "This may not have been saved, because your library was busy. "
                                                        "Look at the photo before trying again. " + diag.explain_lock(),
                                               "error_id": eid}, 503)
                        # something else was writing: undo the half-done change and try once more
                        if STATE.lib is not None:
                            try:
                                STATE.lib.conn().rollback()
                            except Exception:
                                pass
                        time.sleep(0.5)
                        try:
                            return self._post(path, body)
                        except sqlite3.OperationalError as e2:
                            if "locked" not in str(e2) and "busy" not in str(e2):
                                raise
                            eid = diag.record(f"Saving ({path})", e2)
                            return self._json({"error": "This wasn't saved, because your library was busy. "
                                                        + diag.explain_lock(), "error_id": eid}, 503)
            if LOOKING_AT.match(path):  # a photo on its way to the screen: background work waits for it
                looking = self._looking = jobs.viewing().__enter__()
            if path.startswith("/api/"):
                return self._get_api(path, params)
            if path.startswith("/thumb/"):
                return self._thumb(int(path.split("/")[2]), (params.get("s") or ["t"])[0])
            if path.startswith("/media/"):
                parts = path.split("/")
                if len(parts) == 4 and parts[3] == "live":  # an iPhone Live Photo's clip (livephotos.py)
                    return self._live_clip(int(parts[2]))
                if len(parts) == 4 and parts[3] == "play":  # a video the browser can't open by itself (playable.py)
                    return self._play(int(parts[2]), (params.get("t") or ["0"])[0])
                if len(parts) == 4 and parts[3] == "page":  # a document the browser can't open by itself (doclook.py)
                    return self._document_page(int(parts[2]))
                return self._media(int(parts[2]))
            if path.startswith("/printed/"):
                return self._small(printed.strip(STATE.require_lib(), int(path.split("/")[2])))
            if path.startswith("/pet/"):
                return self._small(pets.read_crop(STATE.require_lib(), int(path.split("/")[2])))
            if path.startswith("/face/"):
                return self._face(int(path.split("/")[2]))
            if path.startswith("/merge-face/"):  # a face on the other drive (Names and tags)
                look = STATE.merge_look
                data = None
                if look is not None and look.state == "ready":
                    try:
                        data = look.source.crop(int(path.split("/")[2]))
                    finally:
                        look.source.done()
                if data is None:
                    raise ApiError(404, "No picture.")
                return self._send(200, data, "image/jpeg", {"Cache-Control": "no-store"})
            if path.startswith("/vault/"):  # a hidden photo, unsealed in memory while the vault is unlocked
                parts = path.split("/")
                if len(parts) != 4 or parts[2] not in ("thumb", "media"):
                    raise ApiError(404, "Not found.")
                return self._vault_part(parts[3], parts[2])
            if path.startswith("/deleted-thumb/"):  # files in the old Deleted folder (Manage › Deleted folder)
                data = dupes.deleted_preview(STATE.require_lib(), int(path.split("/")[2]), (params.get("s") or ["t"])[0] == "l")
                if data is None:
                    raise ApiError(404, "No preview.")
                return self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=86400"})
            return self._static(path)
        except ApiError as e:
            self._json({"error": e.message}, e.status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            if snapshots.is_damage(e) and STATE.lib is not None:
                snapshots.SUSPECT.add(STATE.lib.lib_dir)  # the page offers a spare copy (snapshots.py)
            eid = diag.record(f"{method} {self.path.split('?')[0]}", e)
            msg = diag.plain(e)
            try:
                self._json({"error": msg, "error_id": eid}, 500)
            except Exception:
                pass
        finally:
            # each request runs on its own short-lived thread: close its database handles now
            # instead of leaving them for the garbage collector
            if looking:
                looking.over()
            lib = STATE.lib
            if lib is not None:
                lib.close()
            thumbcache.close_thread()

    # -- GET API
    def _get_api(self, path: str, params: dict):
        if path == "/api/status":
            gone = bool(STATE.lib) and drive_gone(STATE.lib) and not reconnect_drive()
            return self._json({
                "drive_gone": gone,
                "version": __version__,
                "pid": os.getpid(),
                "os": platforms.system(),
                "in_browser": bool(desktop.IN_BROWSER["url"]),  # then the page has a button that closes the app
                "asks_itself": desktop.page_asks(),  # closing this window is a question the page asks (`closing_stops`)
                "ffmpeg": _ffmpeg_name(),
                "video_previews": STATE.posters.status() if STATE.posters and STATE.lib else None,
                "look_hashes": STATE.looks.status() if STATE.looks and STATE.lib else None,
                "people_check": STATE.bestshot.status()["people"] if STATE.bestshot and STATE.lib else None,
                "screenshots": STATE.shots.status() if STATE.shots and STATE.lib else None,
                "sharpness": STATE.sharp.status() if STATE.sharp and STATE.lib else None,
                "library": library_summary(STATE.lib) if STATE.lib and not gone else None,
                "drive": STATE.drive,
                "scan": _scan_status() if STATE.scan else None,
                "match_later": bool(STATE.lib) and not gone and _match_due(STATE.lib),
                "damaged": bool(STATE.lib) and STATE.lib.lib_dir in snapshots.SUSPECT,
                "support_email": diag.SUPPORT_EMAIL,
                "last_volume_id": paths.settings().get("last_volume_id"),
            })
        if path == "/api/account":  # signing in with an email (account.py)
            return self._json(account.status())
        if path == "/api/account/ask":
            return self._json(account.ask_status())
        if path == "/api/account/reach":
            return self._json(account.reach())
        if path == "/api/licence":
            licensing.refresh_revoked(background=True)
            licensing.recount_full()
            return self._json(licensing.status())
        if path == "/api/licence/ask":  # waiting for the buyer's yes (licensing.ask_buyer)
            return self._json(licensing.ask_status())
        if path == "/api/licence/key":  # only when "Show my key" or "Copy my key" is pressed
            return self._json(licensing.shown_key())
        if path == "/api/licence/shop":
            return self._json(licensing.shop())
        if path == "/api/ai/settings":  # AI tags (ai_tags.py): the way, the model, the masked key, the job
            return self._json(ai_tags.settings_view())
        if path == "/api/ai/preview":
            return self._json(ai_tags.preview(STATE.require_lib()))
        if path == "/api/ai/try":  # one event first: which one, or what the AI said about it
            skip = {int(x) for x in (params.get("skip") or [""])[0].split(",") if x.isdigit()}
            return self._json(ai_tags.try_view(STATE.require_lib(), skip))
        if path == "/api/ai/left":  # how many photos the plan has left for the cloud
            try:
                return self._json(ai_tags.cloud_left(ai_tags.check_ready("cloud")))
            except (ai_tags.CantRun, ai_tags.AIError) as e:
                return self._json({"error": str(e)})
        if path == "/api/ai/agent":  # their own agent: the prompt to copy, and how far it is
            return self._json(agent_prompt.status(STATE.require_lib()))
        if path == "/api/diagnostics":
            lib = STATE.lib
            text = diag.report(lib, STATE.drive, (params.get("error") or [None])[0])
            return self._json({"text": text, "other_copies": diag.other_copies()})
        if path == "/api/jobs":
            m = jobs.memory_status()
            c = jobs.cpu_status()
            return self._json({"limit": jobs.cpu_limit(), "cpus": jobs.CPUS, "jobs": jobs.all_status(), "saved": drive_saved(), "stops": bool(closing_stops()),
                               "whole_app": jobs.whole_app_limited(), "other_copies": diag.other_copies_lately(), "cpu_pct": c["app_pct"],
                               "slowdown": jobs.slowdown_reason(c, m), "history": jobs.usage_history(),
                               "memory": {"limit": jobs.mem_limit(), "total": m["total"], "app_bytes": m["app_bytes"],
                                          "app_pct": m["app_pct"], "computer_pct": m["computer_pct"], "note": m["note"]}})
        if path == "/api/tasks":
            return self._json(tasks_overview())
        if path == "/api/transcribe":
            return self._json(transcribe_status())
        if path == "/api/transcribe/offer":
            return self._json(speech_offer())
        m = re.match(r"^/api/transcript/(\d+)$", path)
        if m:
            lib = STATE.require_lib()
            pid = int(m.group(1))
            return self._json({"segments": transcribe.segments(lib, pid), "progress": transcribe.progress_of(lib, pid)})
        if path == "/api/notices":  # Manage › Open-source parts; empty when run from source
            return self._json({"text": changelog.bundled_text("THIRD-PARTY-NOTICES.txt")})
        if path == "/api/changelog":
            return self._json({"current": __version__, "versions": changelog.bundled()})
        if path == "/api/update":
            if params.get("check", [""])[0] == "1":
                return self._json(updater.UPDATER.check(force=True))
            if os.environ.get("FAMILYPHOTOS_NO_UPDATE_CHECK"):
                return self._json(updater.UPDATER.status())
            return self._json(updater.UPDATER.refresh())
        if path == "/api/duplicates/disc":  # the DVD this video is part of, beside the one to keep: only looks
            from . import discs

            try:
                d = discs.look(STATE.require_lib(), int((params.get("id") or ["0"])[0]), int((params.get("keep") or ["0"])[0]))
            except discs.Stays as e:
                return self._json({"stays": str(e)})
            return self._json({k: d[k] for k in ("kind", "folder", "keep_folder", "files", "bytes", "ids")})
        if path == "/api/duplicates":
            lib = STATE.require_lib()
            similar = params.get("similar", ["1"])[0] != "0"
            if similar and time.time() - STATE.bestshot_at > 300:  # new look-alikes since: rate their faces
                _start_bestshot(lib)
            try:
                return self._json({**_dupes_shown(lib, similar, self.path), "damaged": broken.count(lib, _leaving(lib))})
            except jobs.Stopped:
                raise ApiError(409, "Looking for duplicates was stopped. Open this page again to start it over.")
        if path == "/api/manage":
            return self._json(manage_summary(STATE.require_lib(), again="again" in params))
        if path == "/api/datefix":
            lib = STATE.require_lib()
            return self._json({**datefix.plan(lib), "runs": datefix.runs(lib),
                               "can_write": (lib.info or {}).get("stored_on") != "computer"})
        if path == "/api/date-parse":  # the Fix the date dialog's "Saves as" line, while typing
            try:
                d, *more = datefix.parse_typed_dates((params.get("q") or [""])[0])
                pid = (params.get("id") or [""])[0]  # one photo: say so when somebody in it wasn't born yet
                early = tooearly.who(STATE.require_lib().conn(), int(pid), d) if pid.isdigit() and not more else []
                return self._json({"date": d, "label": datefix.describe_typed(d), "more": [datefix.describe_typed(x) for x in more], "early": early})
            except ValueError as e:
                return self._json({"error": str(e)})
        if path == "/api/thumbnails":
            lib = STATE.require_lib()
            gone, seen = _leaving(lib), thumbs_seen(lib)  # asked before and after: one may have gone while the list was made
            colors = thumbs_colors(lib, seen, "again" in params, params.get("group") == ["plain"])  # before the list: what is done by now is in it
            return self._json({**toolpics.listing(lib, seen, {**params, "leaving": gone | _leaving(lib)}), "measuring": colors})
        if path == "/api/sharpen":
            return self._json({"setup": STATE.sharpen_setup.status(),
                               "job": STATE.sharpening.status() if STATE.sharpening else None})
        if path == "/api/damaged":
            lib = STATE.require_lib()
            if "all" in params:  # what "Archive all" is about
                return self._json({"ids": broken.everything(lib, _leaving(lib))})
            return self._json(broken.page(lib, "kept" in params, int(params.get("limit", ["60"])[0]), int(params.get("offset", ["0"])[0]), _leaving(lib)))
        if path == "/api/screenshots":
            lib = STATE.require_lib()
            one = {k: v[0] for k, v in params.items()}
            if one.get("all") == "1":  # what "Clear all" is about
                return self._json(screenshots.to_clear(lib, _leaving(lib)))
            return self._json(screenshots.page(lib, one.get("group", "sure"), one.get("kept") == "1", int(one.get("limit") or 60), int(one.get("offset") or 0), _leaving(lib)))
        if path == "/api/blurry":
            lib = STATE.require_lib()
            # the list doesn't wait minutes for the photos to be compared: which ones have a sharper copy is added after
            if params.get("show", [""])[0] != "sharper" and params.get("fine", [""])[0] != "1" and not _Compare.ask(lib, MANAGE_WAIT):
                out = blurry_list(lib, {**params, "leaving": _leaving(lib)}, sharper=set())
                for x in out.get("shows", []):
                    if x["key"] == "sharper":
                        x["n"] = None
                return self._json({**out, "comparing": True})
            try:
                return self._json(_cached_list(lib, "blurry", self.path, params, blurry_list))
            except jobs.Stopped:
                raise ApiError(409, "Comparing your photos was stopped. Open this page again to start it over.")
        if path.startswith("/api/similar/"):
            lib = STATE.require_lib()
            from . import similar

            pid = int(path.rsplit("/", 1)[1])
            n = max(1, min(20, int((params.get("n") or ["10"])[0])))
            if params.get("same"):  # before it is archived or deleted: does one that looks the same stay?
                return self._json({"same": similar.same_look(lib, pid, _looks_generation(lib), _leaving(lib))})
            return self._json({"items": similar.similar(lib, pid, n, _looks_generation(lib))})
        if path == "/api/delete":
            return self._json(STATE.deleting.status() if STATE.deleting else {"state": "none"})
        if path == "/api/phones":
            return self._json(phones_info())
        if path == "/api/phones/preview":
            return self._json(phones_preview((params.get("source") or [""])[0], (params.get("refresh") or [""])[0] == "1"))
        if path == "/api/phones/shown":
            return self._json(phones_shown(params))
        if path == "/api/phones/job":
            return self._json(STATE.phone_import.status() if STATE.phone_import else {"state": "none"})
        if path == "/api/phones/wifi":
            if STATE.wifi is None:
                return self._json({"on": False})
            STATE.wifi.pc_poll()
            return self._json(STATE.wifi.status())
        if path == "/api/phones/qr.svg":
            from . import qr

            if STATE.wifi is None or not STATE.wifi.on:
                raise ApiError(404, "Wi-Fi import isn't on.")
            code = (params.get("in") or [""])[0]  # one phone's sign-in for Immich (`phones.login_page`)
            code = f"in/{code}" if code.isascii() and code.isalnum() and len(code) < 20 else ""
            return self._send(200, qr.svg(STATE.wifi.url + code).encode(), "image/svg+xml", {"Cache-Control": "no-store"})
        if path == "/api/phones/arrived":  # a print for the "Sending" step: by its number, never by a path
            i = (params.get("i") or [""])[0]
            data = STATE.wifi.arrived(int(i)) if STATE.wifi and i.isascii() and i.isdigit() and len(i) < 9 else None
            if not data:
                raise ApiError(404, "No preview.")
            return self._send(200, data, "image/jpeg", {"Cache-Control": "no-store"})  # the page asks once for each
        if path == "/api/phones/airdrop":
            from .phones import CantImport

            if STATE.airdrop is None:
                raise ApiError(404, "Open AirDrop on the Import page first.")
            try:
                return self._json(STATE.airdrop.waiting())
            except CantImport as e:
                raise ApiError(409, str(e))
        if path == "/api/phones/thumb":
            from . import phones

            lst = STATE.phone_listers.get((params.get("source") or [""])[0])
            key = (params.get("key") or [""])[0]
            it = next((i for i in (lst.items if lst else []) if i.key == key), None)
            data = phones.thumb(lst.source, it) if it is not None and lst.source.kind == "folder" else None
            if not data:
                raise ApiError(404, "No preview.")
            return self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=600"})
        if path == "/api/reorganize/group":  # the photos of one folder in the preview
            from . import reorganize

            try:
                return self._json({"ids": reorganize.in_group(STATE.require_lib(), params.get("run", [""])[0], params.get("top", [""])[0])})
            except reorganize.CantReorganize as e:
                raise ApiError(404, str(e))
        if path == "/api/reorganize/check":
            from . import reorganize

            return self._json({"out_of_place": reorganize.out_of_place(STATE.require_lib())})
        if path == "/api/reorganize":
            return self._json(reorganize_info())
        if path == "/api/share":
            lib = STATE.require_lib()
            return self._json({**sharefile.choices(lib), "from": (lib.info or {}).get("name") or ""})
        if path == "/api/share/relatives":
            return self._json(sharefile.relatives())
        if path == "/api/share/waiting":
            return self._json({"shares": sharefile.waiting()})
        if path == "/api/share/found":
            return self._json({"files": sharefile.found()})
        if path == "/api/merge":
            return self._json(merge_info())
        if path == "/api/merge/differences":
            return self._json(merge.differences(STATE.require_lib()))
        if path == "/api/second-copy":
            return self._json(second_copy_info())
        if path == "/api/second-copy/files":
            return self._json(secondcheck.names(STATE.require_lib(), params.get("kind", [""])[0], max(0, int(params.get("start", ["0"])[0] or 0))))
        if path == "/api/clone/news":
            return self._json(clone_news((params.get("volume_id") or [""])[0]))
        if path == "/api/clone":
            return self._json(clone_info((params.get("again") or ["0"])[0] == "1"))
        if path == "/api/reorganize/job":
            return self._json(STATE.reorganizing.status() if STATE.reorganizing else {"state": "none"})
        if path.startswith("/api/vault"):
            return self._json(vault_get(path, params))
        if path == "/api/archive":
            lib = STATE.require_lib()
            from . import archive

            q = lambda k, d: (params.get(k) or [d])[0]  # noqa: E731
            return self._json(archive.listing(lib, int(q("offset", "0")), int(q("limit", "60")), q("sort", "newest"),
                                              ids_only=q("ids", "") == "1", leaving=_leaving(lib, tuple(dupes.ACTIONS))))
        if path == "/api/deleted":
            lib = STATE.require_lib()
            return self._json({"files": dupes.list_deleted(lib), "can_delete": (lib.info or {}).get("stored_on") != "computer"})
        m = re.match(r"^/api/date-suggestions/(\d+)$", path)
        if m:
            return self._json(date_suggestions(int(m.group(1))))
        if path == "/api/drives":
            ds = drives.list_drives()
            home = portable.home_drive(ds)
            return self._json({"drives": ds, "last_volume_id": paths.settings().get("last_volume_id"),
                               "home_volume_id": home["volume_id"] if home and not portable.is_system_drive(home["root"]) else None})
        if path == "/api/drive-room":  # how full the open drive is now
            u = shutil.disk_usage(STATE.require_lib().drive_root)
            return self._json({"total": u.total, "free": u.free})
        if path == "/api/desktop-icon":
            return self._json(desktopicon.status())
        if path == "/api/portable":
            lib = STATE.require_lib()
            return self._json(portable.status(lib, STATE.drive))
        if path == "/api/folders":
            vid = params.get("volume_id", [""])[0]
            d = drives.get_drive(vid)
            picked = {"take": [], "skip": []}
            if STATE.lib and d and d["library"] == STATE.lib.lib_dir:
                picked = labels.tidy(STATE.lib)
            found = folders_in(vid, params.get("path", [""])[0])
            return self._json({"folders": _with_labels(d, found), "picked": picked})
        if path == "/api/folders/quick":  # the same at once, with the counts following from /api/folders/ahead (foldertree.py)
            return self._json(folders_quick(params.get("volume_id", [""])[0], params.get("path", [""])[0], bool(params.get("again"))))
        if path == "/api/folders/ahead":
            return self._json(folders_ahead(params.get("volume_id", [""])[0], params.get("path", []), params.get("count", [])))
        if path == "/api/folders/page":  # Manage › Folders (ownfolders.py)
            return self._json(folders_page(params))
        if path == "/api/folders/move":
            at = _PLACING.get(params.get("run", [""])[0])
            if at is None:
                raise ApiError(404, "That move isn't known any more.")
            return self._json(at)
        if path == "/api/people-look":
            return self._json(look_for_people(params))
        if path == "/api/folder-labels":  # which folders are in the library (labels.py)
            return self._json(folder_labels(params.get("path", [""])[0]))
        if path == "/api/original-folders":  # Manage › Original folders (oldfolders.py)
            from . import oldfolders

            lib = STATE.require_lib()
            t = _cached(lib, "oldfolders", "", lambda: oldfolders.tree(lib))
            words = params.get("q", [""])[0].strip()
            if words:
                return self._json(oldfolders.find(lib, t, words))
            out = oldfolders.page(lib, t, params.get("path", [""])[0], max(0, int(params.get("start", ["0"])[0] or 0)))
            if out is None:
                raise ApiError(404, "There's no folder with that name.")
            from . import folderlist

            return self._json({**out, "list": folderlist.status(lib)})
        if path == "/api/same-folders":  # Manage › Duplicate folders (samefolders.py)
            from . import samefolders

            lib = STATE.require_lib()
            found = _cached(lib, "samefolders", "", lambda: samefolders.pairs(lib))
            return self._json({"pairs": found[:100], "total": len(found), "job": STATE.comparing.status() if STATE.comparing else None})
        if path == "/api/folder-labels/check":  # the folders in one that still need an answer
            return self._json({"folders": labels.to_check(STATE.require_lib(), _inside_drive(params.get("path", [""])[0]))})
        if path == "/api/folder-labels/look":
            rel = _inside_drive(params.get("path", [""])[0])
            lib = STATE.require_lib()
            if not rel or labels.private_check(lib)(rel) or not os.path.isdir(lib.abs_path(rel)):
                raise ApiError(404, "That folder can't be shown.")
            return self._json(labels.peek(lib, rel))
        if path == "/api/folder-labels/picture":
            data = labels.picture(STATE.require_lib(), _inside_drive(params.get("path", [""])[0]))
            if data is None:
                raise ApiError(404, "That picture can't be shown.")
            return self._send(200, data, "image/jpeg", {"Cache-Control": "no-store"})
        if path == "/api/scan":
            return self._json(_scan_status())
        if path == "/api/onthisday":
            lib = STATE.require_lib()
            return self._json(_cached(lib, "onthisday", self.path, lambda: on_this_day(lib, params)))
        if path in ("/api/lucky", "/api/lucky/some", "/api/lucky/day", "/api/lucky/options"):  # random photos (lucky.py)
            from . import lucky

            lib = STATE.require_lib()
            flat = {**{k: (v or [""])[0] for k, v in params.items()}, "leaving": _leaving(lib)}
            if path == "/api/lucky/options":
                return self._json(_cached(lib, "lucky", f"{self.path} {time.strftime('%Y-%m-%d')}", lambda: lucky.options(lib)))  # (it says what there is from this day)
            try:
                return self._json({"/api/lucky/day": lucky.day, "/api/lucky/some": lucky.some}.get(path, lucky.pick)(lib, flat))
            except ValueError as e:
                raise ApiError(400, str(e))
        if path == "/api/progress":  # Manage › Progress (progress.py)
            lib = STATE.require_lib()
            return self._json({**_progress_page(lib), "enough": progress.enough(lib)})
        if path == "/api/progress/people":
            lib = STATE.require_lib()
            return self._json(_progress_people(lib))
        if path in ("/api/growing", "/api/growing/age", "/api/growing/people"):  # Growing up (growing.py)
            from . import growing

            lib = STATE.require_lib()
            name, key = ((params.get(k) or [""])[0] for k in ("name", "key"))
            if path == "/api/growing/people":
                return self._json(_cached(lib, "growing", self.path, lambda: {"people": growing.children(lib)}))
            if path == "/api/growing/age":
                return self._json({"items": growing.one_age(lib, name, key)})
            r = _cached(lib, "growing", self.path, lambda: growing.growing(lib, name))
            if r is None:
                raise ApiError(404, f"Nobody called {name} is named in these photos.")
            return self._json(r)
        if re.fullmatch(r"/api/videos/\d+/length", path):
            return self._json({"ms": playable.length_ms(STATE.require_lib(), int(path.split("/")[3]))})
        if path == "/api/videos":
            lib = STATE.require_lib()
            return self._json(_cached_list(lib, "videos", self.path, params, videos.find_videos))
        if path == "/api/documents":  # the Documents tab (documents.py)
            lib = STATE.require_lib()
            return self._json(_cached_list(lib, "documents", self.path, params, documents.find))
        if path == "/api/documents/looks":  # the thumbnails of the ones on the screen, while they are being made (doclook.py)
            lib = STATE.require_lib()
            ids = [int(i) for i in (params.get("ids") or [""])[0].split(",") if i.isdigit()][:200]
            state = doclook.state_of(lib, ids)
            left = [i for i, t in state.items() if t is None]
            if left:
                look_at_documents(lib, left)
            job = STATE.doc_looks
            return self._json({"items": state, "going": bool(left and job and job.alive() and not job.stop.is_set())})
        if path == "/api/photos":
            lib = STATE.require_lib()
            return self._json(_cached_list(lib, "photos", self.path, params, search.find_photos))
        if path == "/api/facets":
            lib = STATE.require_lib()
            from . import ownfolders

            return self._json({**_cached_list(lib, "facets", self.path, params, search.facets), "unread": _unread(lib), "labels": ownfolders.used(lib)})
        if path == "/api/parse":
            return self._json({"chips": search.parse_query(STATE.require_lib(), params.get("q", [""])[0])})
        if path == "/api/suggest":  # search-box autocomplete
            return self._json({"suggestions": suggest_terms(STATE.require_lib(), params.get("q", [""])[0])})
        m = re.match(r"^/api/photo/(\d+)$", path)
        if m:
            return self._json(photo_detail(int(m.group(1))))
        if path == "/api/people":
            lib = STATE.require_lib()

            def people_list():
                people = lib.people()
                pf = faces.people_faces(lib)
                for p in people:
                    p["faces"] = pf.get(p["name"].lower())
                return {"people": people}

            return self._json(_cached(lib, "people", self.path, people_list))
        if path == "/api/people/check":
            return self._json({"suggestions": people.suggestions(STATE.require_lib())})
        if path == "/api/faces/support":  # no library needed: the exe smoke test uses this
            return self._json(faces.support())
        if path == "/api/faces/question":
            return self._json(faces_question())
        if path == "/api/faces/status":
            return self._json(faces_status())
        if path == "/api/faces/groups":
            return self._json(faces.groups(STATE.require_lib(), int((params.get("offset") or ["0"])[0]),
                                           max(1, min(40, int((params.get("limit") or ["40"])[0])))))
        m = re.match(r"^/api/faces/group/(\d+)$", path)
        if m and (params.get("ids") or [""])[0] == "1":
            return self._json({"ids": faces.group_ids(STATE.require_lib(), int(m.group(1)))})
        if m:
            return self._json({"faces": faces.group_faces(STATE.require_lib(), int(m.group(1)))})
        if path == "/api/faces/unsorted":
            return self._json(faces.unsorted_faces(STATE.require_lib(), int((params.get("offset") or ["0"])[0]),
                                                   unknown=(params.get("unknown") or [""])[0] == "1",
                                                   background=(params.get("background") or [""])[0] == "1",
                                                   strangers=(params.get("strangers") or [""])[0] == "1"))
        if path == "/api/faces/alike" and (params.get("full") or [""])[0] == "1":
            return self._json({"faces": faces.alike_faces(STATE.require_lib(), int((params.get("id") or ["0"])[0]))})
        if path == "/api/faces/alike":
            return self._json({"ids": faces.alike(STATE.require_lib(), int((params.get("id") or ["0"])[0]))})
        if path == "/api/early":
            return self._json(tooearly.listing(STATE.require_lib()))
        if path == "/api/file-dates":
            return self._json(file_dates_page())
        if path == "/api/printed":
            return self._json(printed_page())
        if path == "/api/pets":
            return self._json(pets_page(int((params.get("offset") or ["0"])[0]), (params.get("few") or ["auto"])[0], bool(params.get("every"))))
        if path == "/api/pets/pictures":
            grp = (params.get("group") or [""])[0]
            return self._json(pets.pictures(STATE.require_lib(), int(grp) if grp else None, (params.get("name") or [""])[0],
                                            int((params.get("offset") or ["0"])[0])))
        if path == "/api/people/details":
            return self._json(people.details(STATE.require_lib(), (params.get("name") or [""])[0]))
        if path == "/api/people/graph":
            return self._json(people.graph(STATE.require_lib()))
        if path == "/api/faces/look":  # where somebody tagged on a photo may be in it; saves nothing
            try:
                return self._json(faces.look_closer(STATE.require_lib(), int((params.get("photo") or ["0"])[0]), (params.get("name") or [""])[0]))
            except ValueError as e:
                raise ApiError(400, str(e))
        if path == "/api/faces/person":
            return self._json(faces.person_faces(STATE.require_lib(), (params.get("name") or [""])[0]))
        if path == "/api/review":
            lib = STATE.require_lib()
            return self._json(_cached(lib, "review", self.path,
                                      lambda: claude_tags.review_groups(
                                          lib, (params.get("grp") or [None])[0],
                                          tag_id=int(params["tag"][0]) if params.get("tag") else None)))
        if path == "/api/events":
            lib = STATE.require_lib()
            return self._json(_cached(lib, "events", self.path, lambda: {"events": events_list(params)}))
        if path == "/api/places":
            lib = STATE.require_lib()
            data = claude_tags.load_known_places(lib)
            return self._json({**data, "places": [{**p, "photos": search.place_count(lib, p["name"]), "spot": photomap.place_spot(
                lib, p["name"], p.get("location") or "", search.place_tag_ids(lib, p["name"]))} for p in data["places"]]})
        if path == "/api/map":
            return self._json(_cached_list(STATE.require_lib(), "map", self.path, params, photomap.overview))
        if path == "/api/map/spot":
            return self._json(photomap.about(STATE.require_lib(), (params.get("spot") or [""])[0]))
        if path == "/api/map/names":  # the map in the app, nothing of the library
            try:
                x0, y0, x1, y1, zoom = (float(params[k][0]) for k in ("x0", "y0", "x1", "y1", "z"))
            except (KeyError, ValueError):
                raise ApiError(400, "That part of the map couldn't be read.")
            return self._json({"names": atlas.labels(x0, y0, x1, y1, zoom)})
        if path == "/api/stories":
            lib = STATE.require_lib()
            return self._json({"stories": lib.stories((params.get("target") or [None])[0], (params.get("key") or [None])[0])})
        if path == "/api/plans":
            return self._json({"plans": list_plans()})
        if path == "/api/tags":
            lib = STATE.require_lib()
            rows = lib.conn().execute("SELECT id, grp, name FROM tags ORDER BY grp, name").fetchall()
            return self._json({"tags": [dict(r) for r in rows]})
        raise ApiError(404, "Unknown API.")

    # -- POST API
    def _post(self, path: str, body: dict):
        path = AI_ALIASES.get(path, path)
        try:
            copycheck.ask(STATE.lib, path, body)
        except copycheck.NoSecondCopy as e:  # the page asks (web/copycheck.js)
            return self._json({"error": str(e), "second_copy": e.question}, 409)
        if path.startswith("/api/ai/"):
            return self._ai_post(path, body)
        if path == "/api/second-copy/look":  # the line in a dialog: are these photos on a second copy?
            lib = STATE.require_lib()
            return self._json(copycheck.look(lib, body.get("ids") or []) if copycheck.ASK else {"files": 0, "uncovered": 0, "copy": None})
        if path == "/api/second-copy/check":
            return self._json(check_second_copy(body))
        if path == "/api/second-copy/ask-again":
            copycheck.ask_again(STATE.require_lib())
            return self._json({"ok": True})
        if path == "/api/second-copy/move":  # photos that waited for an answer go to the folder of their date
            lib = STATE.require_lib()
            n = len(filing.pending(lib))
            _finish_imports(lib)
            return self._json({"moving": n})
        if path == "/api/open":
            return self._json(open_library(body.get("volume_id", ""), anyway=body.get("anyway") is True))
        if path == "/api/library/repair":
            return self._json(repair_library(body))
        if path == "/api/drive-folder":
            return self._json(open_drive_folder())
        if path == "/api/documents/open":
            return self._json(open_document(body))
        if path == "/api/desktop-icon":  # about this computer: works without a library, and without a key
            do = {"add": desktopicon.add, "remove": desktopicon.remove, "no": desktopicon.no_thanks}.get(body.get("do"))
            if not do:
                raise ApiError(400, "Unknown choice.")
            try:
                return self._json(do())
            except (desktopicon.CantAdd, portable.CantCopy) as e:
                raise ApiError(409, str(e))
        if path == "/api/portable/copy":
            lib = STATE.require_lib()
            try:
                return self._json(portable.copy_to_drive(lib, STATE.drive))
            except portable.CantCopy as e:
                raise ApiError(409, str(e))
        if path == "/api/other-copies/close":
            closed = diag.close_other_copies()
            diag.look_for_copies_again()
            return self._json({"closed": closed, "other_copies": diag.other_copies()})
        if path == "/api/quit":  # only from a browser tab: a window has its own way to close
            if not desktop.IN_BROWSER["url"]:
                raise ApiError(409, "Close the window to close the app.")
            threading.Timer(0.5, close_app).start()
            return self._json({"closing": True})
        if path == "/api/window/stay":  # the question was closed: the next press asks again
            desktop.CLOSING["ok"] = False
            return self._json({"ok": True})
        if path == "/api/window/close":  # "Close anyway" after the question the window's own button asked
            threading.Timer(0.3, desktop.close_window).start()
            return self._json({"closing": True})
        if path == "/api/focus":
            return self._json({"focused": desktop.bring_to_front()})
        if path == "/api/update/install":
            if body.get("answer"):  # it waits for a task: "now" or "later"
                return self._json(updater.UPDATER.answer(str(body["answer"])))
            try:
                return self._json(updater.UPDATER.start_install(restart_into, must_finish))
            except RuntimeError as e:
                raise ApiError(409, str(e))
        if path.startswith("/api/account/"):
            try:
                if path == "/api/account/ask":
                    return self._json(account.ask(str(body.get("email") or ""), body.get("tips") is True))
                if path == "/api/account/cancel":
                    return self._json(account.cancel())
                if path == "/api/account/later":
                    return self._json(account.later())
                if path == "/api/account/out":
                    return self._json(account.sign_out())
            except ValueError as e:
                raise ApiError(400, str(e))
        if path.startswith("/api/licence/"):
            try:
                if path == "/api/licence/key":
                    return self._json(licensing.save_key(str(body.get("key") or "")))
                if path == "/api/licence/ask":
                    return self._json(licensing.ask_buyer(str(body.get("email") or ""), str(body.get("mine") or "")))
                if path == "/api/licence/ask/cancel":
                    return self._json(licensing.ask_cancel())
                if path == "/api/licence/drive":
                    return self._json(licensing.keep_on_drive())
                if path == "/api/licence/remove":
                    return self._json(licensing.remove_key())
                if path == "/api/licence/override":
                    return self._json(licensing.set_override(str(body.get("mode") or "")))
                if path == "/api/licence/refresh":
                    licensing.refresh_revoked(force=True)
                    return self._json(licensing.status())
            except ValueError as e:
                raise ApiError(400, str(e))
        if path == "/api/jobs/mem-limit":
            return self._json({"limit": jobs.set_mem_limit(int(body.get("limit", jobs.DEFAULT_MEM_LIMIT)))})
        if path == "/api/jobs/limit":
            return self._json({"limit": jobs.set_cpu_limit(int(body.get("limit", jobs.DEFAULT_LIMIT)))})
        m = re.match(r"^/api/jobs/([a-z_]+)/(pause|resume|stop)$", path)
        if m:
            if m.groups() == ("scan", "stop") and STATE.scan:
                STATE.scan.by_hand = True
            if m.groups() == ("vault", "stop") and STATE.vault_job:
                STATE.vault_job.by_hand = True
            try:
                return self._json(jobs.action(m.group(1), m.group(2)))
            except KeyError:
                raise ApiError(404, "That task isn't running.")
        if path == "/api/jobs/start":
            return self._json(start_tasks(body))
        if path == "/api/jobs/pause-all":
            jobs.pause_all()
            return self._json({"ok": True})
        if path == "/api/jobs/resume-all":
            jobs.resume_all()
            return self._json({"ok": True})
        if path == "/api/transcribe/setup":
            try:
                return self._json(transcribe.SETUP.start())
            except transcribe.CantTranscribe as e:
                raise ApiError(409, str(e))
        if path == "/api/transcribe/start":
            return self._json(start_transcribe())
        if path == "/api/duplicates/delete":
            lib = STATE.require_lib()
            ids = [int(i) for i in body.get("ids") or []]
            keep = int(body["keep_id"]) if body.get("keep_id") else None
            if not ids:
                raise ApiError(400, "Select at least one file.")
            if body.get("last_ok") is not True and dupes.last_copies(lib, [(ids, keep)], _being_deleted())["last"]:
                raise ApiError(400, LAST_COPY)
            try:
                return self._json(dupes.delete_files(lib, ids, keep))
            except dupes.CantDelete as e:
                raise ApiError(409, str(e))
        if path == "/api/sharpen/setup":
            try:
                return self._json(STATE.sharpen_setup.start())
            except sharpen.CantSharpen as e:
                raise ApiError(409, str(e))
        if path == "/api/sharpen":
            lib = STATE.require_lib()
            ids = [int(i) for i in body.get("ids") or []]
            if not ids:
                raise ApiError(400, "Select at least one photo.")
            if (lib.info or {}).get("stored_on") == "computer":
                raise ApiError(409, "This drive was set up so nothing on it is ever changed.")
            if not STATE.sharpen_setup.status()["installed"]:
                raise ApiError(409, "Set up AI sharpening first.")
            with STATE.lock:
                if STATE.sharpening and STATE.sharpening.state == "working":
                    raise ApiError(409, "Sharper copies are already being made. Wait for those to finish.")
                busy = STATE.moving_files(scan=False)
                if busy:
                    raise ApiError(409, busy)
                STATE.sharpening = sharpen.Job(lib, ids, archive_original=body.get("archive_original", True) is not False).start()
            return self._json(STATE.sharpening.status())
        if path == "/api/crop":
            lib = STATE.require_lib()
            busy = STATE.moving_files(scan=False)  # the photo may be moving under us
            if busy:
                raise ApiError(409, busy)
            if body.get("confirm") is not True:
                raise ApiError(400, "Check the crop and confirm it first.")
            try:
                return self._json(crop.apply(lib, int(body.get("id") or 0), body.get("box")))
            except crop.CantCrop as e:
                raise ApiError(409, str(e))
        if path == "/api/view-turn":  # turned for viewing only: remembered in the catalog, the file is untouched
            lib = STATE.require_organize()
            try:
                return self._json(crop.set_view_turns(lib, int(body.get("id") or 0), int(body.get("turns") or 0)))
            except crop.CantCrop as e:
                raise ApiError(409, str(e))
        if path == "/api/rotate":
            lib = STATE.require_lib()
            busy = STATE.moving_files(scan=False)  # the photo may be moving under us
            if busy:
                raise ApiError(409, busy)
            if body.get("confirm") is not True:
                raise ApiError(400, "Check the turned photo and confirm it first.")
            try:
                return self._json(crop.rotate(lib, int(body.get("id") or 0), int(body.get("turns") or 0)))
            except crop.CantCrop as e:
                raise ApiError(409, str(e))
        if path == "/api/crop/undo":
            lib = STATE.require_lib()
            busy = STATE.moving_files(scan=False)  # the photo may be moving under us
            if busy:
                raise ApiError(409, busy)
            try:
                return self._json(crop.undo(lib, int(body.get("id") or 0)))
            except crop.CantCrop as e:
                raise ApiError(409, str(e))
        if path == "/api/screenshots/ok":
            lib = STATE.require_lib()
            ids = [int(i) for i in body.get("ids") or []]
            if not ids:
                raise ApiError(400, "Select at least one picture.")
            return self._json(screenshots.set_ok(lib, ids, body.get("ok", True) is not False))
        if path == "/api/progress/enough":  # "Mark done" for a step, or open it again
            try:
                return self._json({"enough": progress.set_enough(STATE.require_lib(), str(body.get("step")), body.get("on") is not False, int(body.get("left") or 0))})
            except (TypeError, ValueError):
                raise ApiError(400, "Unknown step.")
        if path == "/api/damaged/ok":  # "Leave them alone", or back on the list
            lib = STATE.require_lib()
            ids = [int(i) for i in body.get("ids") or []]
            if not ids:
                raise ApiError(400, "Select at least one file.")
            return self._json(broken.set_ok(lib, ids, body.get("ok", True) is not False))
        if path == "/api/blurry/ok":
            lib = STATE.require_lib()
            ids = [int(i) for i in body.get("ids") or []]
            if not ids:
                raise ApiError(400, "Select at least one photo.")
            return self._json(blur.set_ok(lib, ids, body.get("ok", True) is not False))
        if path == "/api/thumbnails/keep":
            lib = STATE.require_lib()
            ids = [int(i) for i in body.get("ids") or []]
            if not ids:
                raise ApiError(400, "Select at least one picture.")
            return self._json(toolpics.keep(lib, ids, body.get("on", True) is not False))
        if path == "/api/thumbnails/dates":
            return self._json(thumbs_dates(STATE.require_lib()))
        if path.startswith("/api/vault"):
            return self._json(vault_post(path, body))
        if path == "/api/priority":
            lib = STATE.require_lib()
            ids = [int(i) for i in body.get("ids") or []]
            level = str(body.get("level") or "")
            if level not in search.PRIORITY:
                raise ApiError(400, "Select favorite, normal or low priority.")
            if not ids:
                raise ApiError(400, "Select at least one photo.")
            c = lib.conn()
            c.executemany("UPDATE photos SET priority=? WHERE id=?", [(search.PRIORITY[level], i) for i in ids])
            c.commit()
            return self._json({"ok": True, "level": level, "count": len(ids)})
        if path == "/api/delete/look":  # before the question: would the last copy of a picture go?
            return self._json(dupes.last_copies(STATE.require_lib(), _sets(body), _being_deleted()))
        if path in ("/api/delete", "/api/duplicates/all"):
            # what the family picked and confirmed: [{"ids": [...], "keep_id": n or null}, ...]
            # action: "delete" (for good), "archive" (into _PhotoLibrary/Archive) or "restore" (out of it)
            lib = STATE.require_lib()
            action = str(body.get("action") or "delete")
            if action not in dupes.ACTIONS:
                raise ApiError(400, "Unknown action.")
            plan = [p for p in _sets(body) if p[0]]
            if not plan:
                raise ApiError(400, "Select at least one file.")
            if body.get("confirm") is not True:
                raise ApiError(400, "Confirm the delete first." if action == "delete" else "Confirm it first.")
            check = tier = None
            disc = body.get("disc") is True  # a whole DVD that is here twice (discs.py)
            if disc and (action == "restore" or path != "/api/delete" or any(not keep for _, keep in plan)):
                raise ApiError(400, "Unknown action.")
            if path == "/api/duplicates/all":  # a whole tab, maybe thousands: a second yes, and the list is looked at once more
                tier = str(body.get("tier") or "")
                if tier not in dupes.TIERS or action not in ("delete", "archive"):
                    raise ApiError(400, "Unknown action.")
                if action == "delete" and body.get("typed") != "DELETE":
                    raise ApiError(400, "Type DELETE to confirm.")
                check = lambda own, sets: dupes.still_so(_dupes(own), tier, sets)  # noqa: E731
            with STATE.lock:
                busy = STATE.moving_files(scan=False, deleting=True, hiding=True)  # reorganizing or importing the same files
                if busy:
                    raise ApiError(409, busy)
                # a whole tab isn't refused for one set: `still_so` and `_keeper_stays` leave out each set whose kept photo wouldn't stay
                if check is None and action == "delete" and body.get("last_ok") is not True and dupes.last_copies(lib, plan, _being_deleted())["last"]:
                    raise ApiError(400, LAST_COPY)
                job, number = STATE.deleting, None
                try:
                    if job and job.running and job.lib.lib_dir == lib.lib_dir:  # done after the ones before, nobody waits for those
                        number = job.add(plan, action, check, tier, disc)
                    if number is None:
                        if job and job.running:
                            job.thread.join(5)  # it is finishing, or was stopped between two files
                        if job and job.running:
                            raise ApiError(409, "The app is still stopping what you did before. Try again in a moment.")
                        STATE.deleting = job = dupes.Deleter(lib, plan, action, check, tier, disc, after=STATE.vault_job)
                        job.start()  # known before its first photo goes, so that nobody compares everything because of it
                        number = job.batches[0].number
                except dupes.CantDelete as e:
                    raise ApiError(409, str(e))
            return self._json({**job.status(), "batch": number})
        if path == "/api/duplicates/keep-all":
            lib = STATE.require_lib()
            keys = [str(k) for k in body.get("keys") or []]
            if not keys:
                raise ApiError(400, "Select at least one set.")
            if body.get("on", True) is False:
                OTHER_CHANGES[0] += 1
            return self._json(dupes.keep_all(lib, keys, body.get("on", True) is not False))
        if path == "/api/original-folders/list":
            return self._json(folder_list())
        if path == "/api/people-look":
            return self._json(start_people_look(body))
        if path.startswith("/api/folders/"):
            return self._json(folders_post(path, body))
        if path.startswith("/api/reorganize/"):
            return self._json(reorganize_post(path, body))
        if path.startswith("/api/clone/"):
            return self._json(clone_post(path, body))
        if path.startswith("/api/phones/"):
            return self._json(phones_post(path, body))
        if path == "/api/archive/adopt-deleted":
            lib = STATE.require_lib()
            from . import archive

            try:
                return self._json(archive.adopt_deleted(lib))
            except archive.CantArchive as e:
                raise ApiError(409, str(e))
        if path == "/api/deleted/restore":
            lib = STATE.require_lib()
            try:
                return self._json(dupes.restore(lib, [int(i) for i in body.get("ids") or []]))
            except dupes.CantDelete as e:
                raise ApiError(409, str(e))
        if path == "/api/deleted/empty":
            lib = STATE.require_lib()
            if body.get("confirm") != "DELETE":
                raise ApiError(400, "Type DELETE to confirm.")
            ids = body.get("ids")
            try:
                return self._json(dupes.empty(lib, None if ids is None else [int(i) for i in ids]))
            except dupes.CantDelete as e:
                raise ApiError(409, str(e))
        if path == "/api/datefix/apply":
            lib = STATE.require_lib()
            busy = STATE.moving_files(scan=False)
            if busy:
                raise ApiError(409, busy)
            try:
                return self._json(datefix.apply(lib))
            except PermissionError as e:
                raise ApiError(409, str(e))
        if path == "/api/datefix/forget":  # undo fixed dates that are still only in the catalog
            lib = STATE.require_organize()
            ids = [int(i) for i in body.get("ids") or []]
            if body.get("all"):
                datefix.ensure_schema(lib.conn())
                ids = [r[0] for r in lib.conn().execute("SELECT photo_id FROM date_fixes")]
            out = datefix.forget(lib, ids)
            _dates_changed(lib, ids)
            return self._json(out)
        if path == "/api/datefix/undo":
            lib = STATE.require_lib()
            try:
                return self._json(datefix.undo(lib, str(body.get("run", ""))))
            except (ValueError, OSError) as e:
                raise ApiError(400, str(e))
        if path == "/api/claude/cleanup":
            lib = STATE.require_lib()
            return self._json(claude_tags.cleanup_legacy(lib, apply=bool(body.get("apply"))))
        if path == "/api/close":
            close_library()
            return self._json({"ok": True})
        if path == "/api/scan":
            return self._json(start_scan(body))
        if path == "/api/folder-labels":
            return self._json(label_folder(body))
        if path == "/api/same-folders/compare":  # only reads
            from . import samefolders

            lib = STATE.require_lib()
            a, b = (_inside_drive(str(body.get(k) or "")) for k in ("a", "b"))
            why = samefolders.check_pair(lib, a, b)
            if why:
                raise ApiError(409, why)
            with STATE.lock:
                if STATE.comparing and STATE.comparing.running():
                    raise ApiError(409, "Two folders are being compared already. Wait for that to finish.")
                busy = STATE.moving_files(scan=False)
                if busy:
                    raise ApiError(409, busy)
                STATE.comparing = samefolders.Compare(lib, a, b).start()
            return self._json(STATE.comparing.status())
        if path == "/api/scan/carry-on":
            return self._json({"started": carry_on_looking(STATE.require_lib(), asked=True)})
        if path == "/api/scan/cancel":
            if STATE.scan:
                STATE.scan.by_hand = True
                STATE.scan.cancel()
            return self._json({"ok": True})
        if path == "/api/settings":
            lib = STATE.require_lib()
            if "organize" in body:
                lib.meta_set("organize", "1" if body["organize"] else "0")
            if body.get("name"):
                lib.info["name"] = str(body["name"])[:80]
                paths.write_json(os.path.join(lib.lib_dir, "library.json"), lib.info)
            return self._json(lib.describe())
        if path == "/api/tags":
            return self._json(edit_tags(body))
        if path == "/api/together":
            return self._json(tag_together(body))
        if path == "/api/together/undo":
            return self._json(undo_together(body))
        if path == "/api/this-is":
            lib = STATE.require_organize()
            try:
                return self._json(claude_tags.this_is(
                    lib, [int(i) for i in body.get("ids", [])], body.get("name", ""), body.get("location", ""),
                    body.get("cues", ""), body.get("kind", "place"), body.get("by", ""),
                ))
            except ValueError as e:
                raise ApiError(400, str(e))
        if path == "/api/people":
            lib = STATE.require_organize()
            name = re.sub(r"\s+", " ", (body.get("name") or "").strip())
            if not name:
                raise ApiError(400, "Type a name.")
            bd = (body.get("birth_date") or "").strip()
            if bd:  # typed the way people write dates: "March 21 1985", 3/21/1985, or just 1985
                try:
                    bd = datefix.parse_typed_date(bd)
                except ValueError:
                    raise ApiError(400, "Type the birth date like March 21 1985, 3/21/1985 or just 1985.")
            if body.get("add"):
                parts = people.several_people(name)
                if parts:  # "Sam and Alex": two people, each added on their own
                    added = [p for p in parts if not people.find(lib, p)]
                    for p in added:
                        lib.set_person(p, None, "")
                    return self._json({"ok": True, "names": parts, "added": added, "split": True})
                have = people.find(lib, name)
                if have:  # would silently lose that person's birth date and nicknames
                    raise ApiError(409, f"{have} is already in the list below.")
                lib.set_person(name, bd, body.get("aliases", ""))
                return self._json({"ok": True, "name": name, "names": [name], "added": [name]})
            new = re.sub(r"\s+", " ", (body.get("rename_to") or name).strip())
            if people.several_people(new):
                raise ApiError(400, f'"{new}" looks like several names. Give each one its own; '
                                    "to fix a name like this, use Split.")
            target = people.find(lib, new)
            if target and people._key(target) != people._key(name) and not body.get("merge"):
                # renaming onto someone who already exists is a merge: the page asks first
                raise ApiError(409, f"{target} already exists. Merge {name} into {target}?")
            if people._key(new) != people._key(name) or new != name:
                name = people.merge(lib, name, new)["name"]
            existing = lib.conn().execute("SELECT aliases FROM people WHERE name=?", (name,)).fetchone()
            aliases = body.get("aliases") if "aliases" in body else (existing["aliases"] if existing else "")
            lib.set_person(name, bd, aliases)
            return self._json({"ok": True, "name": name})
        if path == "/api/people/merge":
            lib = STATE.require_organize()
            try:
                return self._json(people.merge(lib, body.get("from", ""), body.get("into", "")))
            except ValueError as e:
                raise ApiError(400, str(e))
        if path == "/api/people/split":
            lib = STATE.require_organize()
            try:
                return self._json(people.split(lib, body.get("name", ""), body.get("parts")))
            except ValueError as e:
                raise ApiError(400, str(e))
        if path == "/api/people/delete":
            lib = STATE.require_organize()
            try:
                return self._json(people.delete(lib, body.get("name", "")))
            except ValueError as e:
                raise ApiError(404, str(e))
        if path == "/api/people/not-same":
            lib = STATE.require_organize()
            people.not_the_same(lib, body.get("a", ""), body.get("b", ""))
            return self._json({"ok": True})
        if path == "/api/stories":
            lib = STATE.require_organize()
            try:
                sid = lib.save_story(body.get("target", ""), str(body.get("key", "")), body.get("body", ""),
                                     body.get("title", ""), body.get("author", ""), body.get("id"))
            except ValueError as e:
                raise ApiError(400, str(e))
            return self._json({"id": sid})
        if path == "/api/stories/delete":
            lib = STATE.require_organize()
            lib.delete_story(int(body["id"]))
            return self._json({"ok": True})
        if path in ("/api/review/remove", "/api/review/putback"):  # one tag on one photo, from the review page
            lib = STATE.require_organize()
            if path.endswith("putback") and "photo_ids" in body:  # Undo for a whole card's batch
                return self._json(claude_tags.put_back_many(lib, int(body["tag_id"]), body["photo_ids"] or []))
            fn = claude_tags.remove_tag if path.endswith("remove") else claude_tags.put_back
            return self._json(fn(lib, int(body["photo_id"]), int(body["tag_id"])))
        if path == "/api/review/rename":  # "it's not Beach, it's Lake Tahoe": all waiting photos or the picked ones
            lib = STATE.require_organize()
            try:
                return self._json(claude_tags.rename_suggestion(
                    lib, int(body["tag_id"]), body.get("grp", ""), body.get("name", ""),
                    body.get("photo_ids"), bool(body.get("all"))))
            except ValueError as e:
                raise ApiError(400, str(e))
        if path == "/api/review/rename/undo":
            lib = STATE.require_organize()
            return self._json(claude_tags.rename_undo(lib, int(body["run"])))
        if path == "/api/review":
            lib = STATE.require_organize()
            changed = claude_tags.review_decide(lib, body.get("decisions", []))
            left = claude_tags.review_count(lib.conn())
            return self._json({"changed": changed, "remaining": left})
        if path == "/api/faces/scan":
            return self._json(start_faces(bool(body.get("redo_all")), bool(body.get("refresh_only"))))
        if path == "/api/faces/answer":
            return self._json(faces_answer(body))
        if path == "/api/faces/delete":
            return self._json(faces_delete(body))
        if path == "/api/people/details":
            lib = STATE.require_organize()
            try:
                return self._json(people.save_details(lib, body.get("name", ""), body.get("fields") or {},
                                                      body.get("links")))
            except ValueError as e:
                raise ApiError(400, str(e))
        if path == "/api/faces/cancel":
            if STATE.faces:
                STATE.faces.cancel()
            return self._json({"ok": True})
        if path.startswith("/api/faces/"):
            return self._json(faces_action(path, body))
        if path.startswith("/api/early/"):
            return self._json(early_action(path, body))
        if path.startswith("/api/file-dates/"):
            return self._json(file_dates_action(path, body))
        if path.startswith("/api/printed/"):
            return self._json(printed_action(path, body))
        if path == "/api/pets/scan":
            return self._json(start_pets(redo_all=bool(body.get("redo_all"))))
        if path == "/api/pets/cancel":
            if STATE.pets:
                STATE.pets.ctl.cancel()
            return self._json({"ok": True})
        if path.startswith("/api/pets/"):
            return self._json(pets_action(path, body))
        if path == "/api/events":
            return self._json(update_event(body))
        if path == "/api/events/move":  # the family moves photos to another event, or a new one
            from .scanner import CantMove, move_to_event

            lib = STATE.require_organize()
            try:
                eid = body.get("event_id")
                new = body.get("new") or {}
                return self._json(move_to_event(lib, [int(i) for i in body.get("ids") or []],
                                                int(eid) if eid not in (None, "") else None,
                                                new.get("name"), new.get("place")))
            except CantMove as e:
                raise ApiError(400, str(e))
        if path == "/api/events/regroup":
            lib = STATE.require_lib()
            report = splitevents.split(lib, body.get("ids")) if body.get("apply") else splitevents.look(lib)
            if report["applied"] and report["events_split"]:
                claude_tags.write_work_list(lib)  # the new events go on Claude's list
            return self._json(report)
        if path == "/api/events/regroup/undo":
            lib = STATE.require_organize()
            back = splitevents.undo(lib, int(body.get("run") or 0))
            if back is None:
                raise ApiError(409, "This can't be undone here any more. Your photos are fine.")
            claude_tags.write_work_list(lib)
            return self._json(back)
        if path == "/api/events/keep-together":
            splitevents.keep_together(STATE.require_organize(), int(body.get("id") or 0), body.get("on") is not False)
            return self._json({"ok": True})
        if path == "/api/inventory":
            lib = STATE.require_organize()
            p = (body.get("path") or "").strip().strip('"')
            if not p.lower().endswith(".csv") or not os.path.isfile(p):
                raise ApiError(400, "Type where the inventory.csv file is, starting with the drive letter.")
            try:
                return self._json(inventory.import_inventory(lib, p))
            except ValueError as e:
                raise ApiError(400, str(e))
        if path.startswith("/api/share/"):
            return self._json(share_post(path, body))
        if path.startswith("/api/merge/"):
            return self._json(merge_post(path, body))
        if path == "/api/claude/import":
            lib = STATE.require_lib()
            result = claude_tags.import_pending(lib)
            claude_tags.refresh(lib, import_first=False)
            return self._json(result)
        if path == "/api/claude/worklist":
            lib = STATE.require_lib()
            claude_tags.import_pending(lib)  # count anything already finished as done first
            path_written = claude_tags.write_work_list(lib, body.get("max_events"))
            data = paths.read_json(path_written, {}) or {}
            agent_prompt.asked(lib, data.get("event_count", 0))
            return self._json({"written": path_written, "events": data.get("event_count", 0),
                               "photos": data.get("photo_count", 0)})
        raise ApiError(404, "Unknown API.")

    def _ai_post(self, path: str, body: dict):
        """AI tags (ai_tags.py): the three ways, and starting the cloud / own-key job."""
        if path == "/api/ai/settings":
            try:
                return self._json(ai_tags.save_settings(body))
            except ValueError as e:
                raise ApiError(400, str(e))
        if path in ("/api/ai/run", "/api/ai/try", "/api/ai/try/done"):
            lib = STATE.require_lib()
            try:
                if path == "/api/ai/try":
                    return self._json(ai_tags.try_one(lib, int(body.get("event_id") or 0)))
                if path == "/api/ai/try/done":
                    return self._json(ai_tags.try_done(lib, bool(body.get("keep")), bool(body.get("rest")), busy=_ai_busy))
                return self._json(ai_tags.start(lib, busy=_ai_busy))
            except ai_tags.CantRun as e:
                raise ApiError(409, str(e))
        raise ApiError(404, "Unknown API.")

    # -- files
    def _not_modified(self, etag: str) -> bool:
        """Answer 304 when the browser already has this exact image."""
        inm = self.headers.get("If-None-Match") or ""
        if etag and any(t.strip().removeprefix("W/") == etag for t in inm.split(",")):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "private, max-age=604800, immutable")
            self.end_headers()
            return True
        return False

    def _thumb(self, pid: int, size: str = "t"):
        lib = STATE.require_lib()
        r = lib.conn().execute("SELECT thumb, mtime FROM photos WHERE id=?", (pid,)).fetchone()
        if not r or not r["thumb"]:
            raise ApiError(404, "No preview.")
        large = size == "l"
        tag = hashlib.sha1(f"{lib.lib_dir}|{r['thumb']}|{r['mtime']}|{large}".encode("utf-8")).hexdigest()[:20]
        etag = f'"{tag}"'
        if self._not_modified(etag):
            return
        data = (thumbcache.cached_preview if large else thumbcache.cached_tile)(lib, r["thumb"], r["mtime"])
        if data is None:
            raise ApiError(404, "No preview.")
        self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=604800, immutable", "ETag": etag})

    def _face(self, fid: int):
        self._small(faces.read_crop(STATE.require_lib(), fid))

    def _small(self, data: bytes | None):
        """The small picture of a face, a pet or a printed date."""
        if data is None:
            raise ApiError(404, "No picture.")
        etag = '"' + hashlib.sha1(data).hexdigest()[:20] + '"'
        if self._not_modified(etag):
            return
        self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=604800, immutable", "ETag": etag})

    def _media(self, pid: int):
        lib = STATE.require_lib()
        r = lib.conn().execute("SELECT path, ext, kind, view_turns FROM photos WHERE id=?", (pid,)).fetchone()
        if not r:
            raise ApiError(404, "Not found.")
        if r["kind"] != "photo":  # a video is read for as long as it plays: background work goes on meanwhile
            self._looking.over()
        p = lib.abs_path(r["path"])
        if not os.path.isfile(p):
            raise ApiError(404, "The file isn't on this drive any more.")
        if r["kind"] == "photo" and r["view_turns"]:  # turned for viewing (the file itself isn't)
            data = crop.render_turned(p, r["view_turns"])
            if data is not None:
                return self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=3600"})
        if r["kind"] == "photo" and r["ext"] not in metadata.BROWSER_IMAGE_EXTS:
            data = metadata.render_jpeg(p)
            if data is None:
                raise ApiError(415, "This file can't be shown.")
            return self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=3600"})
        ctype = mimetypes.guess_type(p)[0] or "application/octet-stream"
        if r["kind"] == "document":
            if r["ext"] in (".txt", ".md"):  # only ever words: nothing in the file is run or loaded
                return self._send_file_range(p, documents.text_type(p), {"Content-Security-Policy": "sandbox; default-src 'none'"})
            if r["ext"] != ".pdf":  # Word, Excel and the like can't be shown on a page
                name = quote(os.path.basename(p), safe="")
                return self._send_file_range(p, "application/octet-stream", {"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})
            ctype = "application/pdf"  # (Windows can map .pdf to something else)
        if r["ext"] == ".mov":
            ctype = "video/mp4"  # most phone .mov files play fine this way in Chrome/Edge
        self._send_file_range(p, ctype)

    def _document_page(self, pid: int):
        lib = STATE.require_lib()
        try:
            data = doclook.page(documents.file_of(lib, pid))
        except documents.CantOpen as e:
            raise ApiError(404, str(e))
        except docread.Unreadable as e:
            raise ApiError(415, e.why or "This kind of file opens in its own program.")
        except OSError as e:
            diag.record("Showing a document", e)
            raise ApiError(503, "The drive didn't answer. Your document is fine. Check that it's plugged in, then try again.")
        self._send(200, data, "text/html; charset=utf-8", {"Content-Security-Policy": "sandbox allow-same-origin; default-src 'none'; img-src data:; style-src 'unsafe-inline'",
                                                           "Cache-Control": "no-store"})

    def _play(self, pid: int, t: str):
        lib = STATE.require_lib()
        r = lib.conn().execute("SELECT path FROM photos WHERE id=? AND kind='video'", (pid,)).fetchone()
        try:
            start = max(0.0, float(t))
        except ValueError:
            start = 0.0
        if not r or not math.isfinite(start):
            raise ApiError(404, "Not found.")
        self._looking.over()  # it plays for hours: background work goes on meanwhile
        p = lib.abs_path(r["path"])
        lib.close()
        if not os.path.isfile(p):
            raise ApiError(404, "The file isn't on this drive any more.")
        made = playable.stream(p, start) if self.command != "HEAD" else None
        if made is None and self.command != "HEAD":
            raise ApiError(415, "This video can't be shown.")
        self.close_connection = True  # nobody knows how long it gets: it ends when the connection does
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        try:
            self.end_headers()
            for piece in made or ():
                self.wfile.write(piece)
        finally:
            if made is not None:
                made.close()

    def _live_clip(self, pid: int):
        lib = STATE.require_lib()
        c = lib.conn()
        r = c.execute("SELECT path, kind FROM photos WHERE id=?", (pid,)).fetchone()
        clip = livephotos.clip_of(lib, r["path"], c) if r and r["kind"] == "photo" else None
        if not clip or not os.path.isfile(lib.abs_path(clip)):
            raise ApiError(404, "This photo has no Live clip.")
        f, ctype = livephotos.playable(lib, pid, lib.abs_path(clip))
        self._send_file_range(f, ctype, {"Cache-Control": "private, max-age=3600"})

    def _send_file_range(self, p: str, ctype: str, extra: dict | None = None):
        def read(start, length):
            with open(p, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(1 << 20, remaining))
                    if not chunk:
                        break
                    yield chunk
                    remaining -= len(chunk)

        self._send_range(os.path.getsize(p), read, ctype, extra)

    def _vault_part(self, entry: str, part: str):
        lib = STATE.require_lib()
        try:
            key = vault.SESSION.need(lib)
            m = vault.meta(lib, key, entry)
        except vault.VaultError as e:
            raise ApiError(403 if isinstance(e, vault.Locked) else 404, str(e))
        ext = (m["photo"].get("ext") or "").lower()
        if part == "thumb" or (m["photo"].get("kind") == "photo" and ext not in metadata.BROWSER_IMAGE_EXTS):
            if not m.get("thumb"):
                raise ApiError(404, "No preview.")
            data = vault.read_sealed(key, vault.part_path(lib, entry, "thumb"), f"{entry}/thumb")
            return self._send(200, data, "image/jpeg", {"Cache-Control": "no-store"})
        sealed = vault.part_path(lib, entry, "data")
        ctype = mimetypes.guess_type("x" + ext)[0] or "application/octet-stream"
        if ext == ".mov":
            ctype = "video/mp4"

        def read(start, length):
            yield from vault.open_sealed(key, sealed, f"{entry}/data", start, start + length - 1)

        self._send_range(vault.sealed_size(sealed), read, ctype, {"Cache-Control": "no-store"})

    def _send_range(self, size: int, read, ctype: str, extra: dict | None = None):
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                elif m.group(2):
                    start = max(0, size - int(m.group(2)))
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        extra = dict(extra or {})
        self.send_header("Cache-Control", extra.pop("Cache-Control", "private, max-age=3600"))
        for k, v in extra.items():
            self.send_header(k, v)
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD" or length <= 0:
            return
        for chunk in read(start, length):
            self.wfile.write(chunk)

    def _static(self, path: str):
        root = paths.web_dir()
        if path in ("", "/"):
            path = "/index.html"
        full = os.path.normpath(os.path.join(root, path.lstrip("/")))
        if not full.startswith(os.path.normpath(root)) or not os.path.isfile(full):
            full = os.path.join(root, "index.html")
        with open(full, "rb") as f:
            data = f.read()
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".js"):
            ctype = "text/javascript"
        elif full.endswith(".css"):
            ctype = "text/css"
        elif full.endswith(".html"):
            ctype = "text/html"
        elif full.endswith(".svg"):  # Windows can map .svg to something else in its registry
            ctype = "image/svg+xml"
        self._send(200, data, ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""),
                   {"Cache-Control": "no-cache"})


# (catalog, kind, question) -> (the catalog's generation, the answer). One answer per question: a new one takes the old
# one's place. (Kept under its generation too, every save of a background job left another copy behind; the duplicates of
# a big drive are 50 MB a piece, so the app grew to gigabytes.)
_cache: "OrderedDict[tuple, tuple]" = OrderedDict()
KEPT_ANSWERS = 100
_cache_lock = threading.Lock()
_working_out: dict = {}  # question -> [lock, how many wait]: the same slow question is worked out once, the others wait for it


_shm_open: dict[str, tuple] = {}  # path -> (which file, its descriptor)


def _wal_index_head(path: str) -> bytes | None:
    """The first bytes of the shared-memory index: change counter, last frame, salts.

    Outside Windows the file stays open here: closing it would let go of every lock SQLite holds on it in this process, and
    another program opening the catalog then starts the index over while we read it, which ends the app ("Bus error")."""
    try:
        if not hasattr(os, "pread"):  # Windows
            with open(path, "rb") as f:
                return f.read(48)
        with _cache_lock:
            st = os.stat(path)
            which, have = (st.st_dev, st.st_ino), _shm_open.get(path)
            if have is None or have[0] != which:
                if have:
                    os.close(have[1])  # that file is gone: nobody has locks on it any more
                have = _shm_open[path] = (which, os.open(path, os.O_RDONLY))
            return os.pread(have[1], 48, 0)
    except OSError:
        return None


def _catalog_generation(lib: Library) -> tuple:
    """Changes whenever anything writes to the catalog: the WAL file is touched on every commit, and the
    shared-memory index next to it counts transactions (that catches commits a coarse FAT/exFAT
    timestamp would miss). An empty WAL is the same as none: it comes and goes as connections open."""
    out = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(lib.db_path + suffix)
            out.append((st.st_mtime_ns, st.st_size) if st.st_size or not suffix else None)
        except OSError:
            out.append(None)
    if out[1] is not None:  # only a WAL with something in it has news the database file doesn't
        head = _wal_index_head(lib.db_path + "-shm")
        if head is not None:
            out.append(head)
    return tuple(out)


photomap.generation = _catalog_generation

_looks_gen: list = [None, None, 0.0]


def _looks_generation(lib: Library) -> tuple:
    """For the Similar photos index, which reads every photo's fingerprint: while background jobs save every few
    seconds, the last index is used for a few minutes instead of being made again for each photo that is opened."""
    who = (lib.db_path, USER_CHANGES[0])
    if _looks_gen[0] == who and time.monotonic() - _looks_gen[2] < 180 and _busy_writing():
        return _looks_gen[1]
    gen = _catalog_generation(lib)
    _looks_gen[:] = [who, gen, time.monotonic()]
    return gen


LAST_COPY = "Nothing was deleted, because this is the last copy of a photo on this drive. Try again, and the app asks you first."


def _being_deleted() -> set[int]:
    """Photos that will be out of the library for good once the deletes and the hiding at work are done."""
    out = STATE.deleting.going(("delete",)) if STATE.deleting and STATE.deleting.running else set()
    return out | STATE.vault_job.going() if STATE.vault_job and STATE.vault_job.running() else out


def _sets(body: dict) -> list[tuple[list[int], int | None]]:
    """What the page wants gone: [([photo ids], the one to keep or None), ...]"""
    return [([int(i) for i in (x.get("ids") or [])], int(x["keep_id"]) if x.get("keep_id") else None) for x in body.get("sets") or []]


class _bump_after:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        USER_CHANGES[0] += 1
        return False


# the answers that take seconds on a big library (duplicates and blurry photos read every photo). While a
# background job commits after every photo, every commit made them stale, so the Manage tab worked them out
# again on each visit for hours. Then the last answer is kept a little while, unless the family changed something.
SLOW_KINDS = {"progress": 5.0, "dupes": 30.0, "blurry": 30.0, "thumbs": 30.0, "folder-counts": 5.0}
_slow_last: dict = {}
USER_CHANGES = [0]  # bumped after every POST: the family's own change always shows at once
LAST_CHANGE = [-1e9]  # when the last one was: names given quickly are sent one after the other (`saveInTurn`), and an update
SAVES_QUIET = 2.0     # lets the whole row in first (`must_finish`)


def _user_gen() -> tuple:
    """Changes with everything the family did, also when a job they started (a scan, archiving...) ends."""
    return (USER_CHANGES[0], *(getattr(getattr(j, "ctl", j), "state", None)
                               for j in (STATE.scan, STATE.deleting, STATE.vault_job, STATE.reorganizing)))


def _photos_there(lib: Library) -> tuple | None:
    """Which photos the library holds, in two numbers per status. None while a scan is adding them one by one."""
    if STATE.scanning():
        return None
    return tuple(tuple(r) for r in lib.conn().execute(
        "SELECT status, COUNT(*), MAX(id) FROM photos GROUP BY status ORDER BY status"))


def _cached(lib: Library, kind: str, url: str, compute):
    """Answer repeat questions (going back to a year, the sidebar counts) from memory."""
    key = (lib.db_path, kind, url)

    def kept(gen):
        with _cache_lock:
            hit = _cache.get(key)
            if hit and hit[0] == gen:
                _cache.move_to_end(key)
                return (hit[1],)
            last = _slow_last.get(key) if kind in SLOW_KINDS else None
        # an answer that took long to work out is kept for longer, so a job that saves all day isn't slowed by it all day
        if (last and last[0] == _user_gen() and time.monotonic() - last[1] < max(SLOW_KINDS[kind], 20 * last[3])
                and _busy_writing()):
            # a scan that has finished brought or missed photos: the list from before it is wrong, not just a bit old
            there = _photos_there(lib)
            if there is None or there == last[4]:
                return (last[2],)
        return None

    hit = kept(_catalog_generation(lib))
    if hit:
        return hit[0]
    with _cache_lock:
        turn = _working_out.setdefault(key, [threading.Lock(), 0])
        turn[1] += 1
    try:
        with turn[0]:
            gen, user_gen = _catalog_generation(lib), _user_gen()
            hit = kept(gen)  # worked out while this one waited its turn
            if hit:
                return hit[0]
            began = time.monotonic()
            there = _photos_there(lib) if kind in SLOW_KINDS else None
            value = compute()
            with _cache_lock:
                _cache[key] = (gen, value)
                _cache.move_to_end(key)
                while len(_cache) > KEPT_ANSWERS:
                    _cache.popitem(last=False)
                if kind in SLOW_KINDS:
                    _slow_last[key] = (user_gen, time.monotonic(), value, time.monotonic() - began, there)
                    while len(_slow_last) > 20:
                        _slow_last.pop(next(iter(_slow_last)))
            return value
    finally:
        with _cache_lock:
            turn[1] -= 1
            if not turn[1]:
                _working_out.pop(key, None)


_summary_last: dict = {}


def library_summary(lib: Library) -> dict:
    """/api/status's library block. The page asks for it every few seconds and the counts read the whole
    catalog, so it's kept until the catalog changes. While a scan or tagging job is writing, it's
    worked out again at most every few seconds instead of on every poll."""
    gen = _catalog_generation(lib)
    last = _summary_last.get(lib.db_path)
    user = USER_CHANGES[0]  # the family's own change shows at once
    scan = STATE.scan.state if STATE.scan else None  # counts from before a scan ended would call a library that just got its photos empty
    if last and (last[0] == gen or (last[3:] == (user, scan) and time.monotonic() - last[1] < 3 and _busy_writing())):
        return last[2]
    value = lib.describe()
    _summary_last[lib.db_path] = (gen, time.monotonic(), value, user, scan)
    return value


def _busy_writing() -> bool:
    if STATE.scanning():
        return True
    if STATE.faces and STATE.faces.active:
        return True
    # background helpers that fill in previews, look hashes and sharpness scores row by row ("starting" ones only read,
    # or wait for the one before them)
    return any(getattr(job, "state", None) == "working" for job in (
        STATE.posters, STATE.doc_looks, STATE.looks, STATE.sharp, STATE.shots, STATE.tones, STATE.bestshot, STATE.people_look, STATE.transcribe, STATE.phone_sums, ai_tags.RUNNER)) or bool(STATE.pets and STATE.pets.active and STATE.pets.ctl.status()["state"] == "working") or bool(
        STATE.printed and STATE.printed.active and STATE.printed.ctl.status()["state"] == "working")


SUGGEST_KINDS = {"People": "Name", "Pets": "Pet", "Places": "Place", "Events": "Event",
                 "Activities": "Activity", "Things": "Thing", "Setting": "Setting"}


def _suggest_vocab(lib: Library) -> list[dict]:
    """Everything the search box can complete to, with photo counts. Two queries, kept until the catalog changes."""
    c = lib.conn()
    terms: dict[tuple, dict] = {}

    def put_term(kind: str, label: str, n: int, keys: list[str], detail: str | None = None) -> None:
        k = (kind, label.lower())
        t = terms.get(k)
        if t is None:
            t = terms[k] = {"label": label, "kind": kind, "count": 0, "keys": [], "detail": detail}
        t["count"] += n
        for key in keys:
            nk = search._norm(key)
            for k2 in (nk, search._fold(nk)):  # "jose" completes José too
                if k2 and k2 not in t["keys"]:
                    t["keys"].append(k2)

    rows = c.execute(
        "SELECT t.grp, t.name, COUNT(pt.photo_id) n, p.aliases FROM tags t"
        " JOIN photo_tags pt ON pt.tag_id = t.id AND pt.status != 'rejected'"
        " AND NOT EXISTS (SELECT 1 FROM photos lp WHERE lp.id=pt.photo_id AND lp.status IN ('missing','archived'))"
        " LEFT JOIN people p ON t.grp = 'People' AND p.name = t.name COLLATE NOCASE"
        " GROUP BY t.id"
    ).fetchall()
    for r in rows:
        grp, name, n = r["grp"], r["name"], r["n"]
        if grp == "Places":  # "USA/Maine/Bar Harbor" answers to "Bar Harbor", "Maine" and "USA"
            parts = [x for x in name.split("/") if x.strip()]
            for i, part in enumerate(parts):
                put_term("Place", part.strip(), n, [part], "/".join(parts[: i + 1]).replace("/", " › ") if i else None)
            continue
        kind = SUGGEST_KINDS.get(grp, "Tag")
        keys = [name] + [a for a in (r["aliases"] or "").split(",") if a.strip()]
        if grp == "Events":
            keys.append(search.YEAR_RX.sub("", name))
        put_term(kind, name, n, keys)
    for r in c.execute("SELECT name, SUM(photo_count) n FROM events WHERE name IS NOT NULL AND name != '' GROUP BY name"):
        if ("Event", r["name"].lower()) not in terms:
            put_term("Event", r["name"], r["n"] or 0, [r["name"]])
    decades: dict[int, int] = {}
    for r in c.execute("SELECT substr(taken_at, 1, 4) y, COUNT(*) n FROM photos"
                       " WHERE taken_at IS NOT NULL AND status NOT IN ('missing','archived') GROUP BY y"):
        if r["y"] and r["y"].isdigit():
            put_term("Year", r["y"], r["n"], [r["y"]])
            decades[int(r["y"]) // 10 * 10] = decades.get(int(r["y"]) // 10 * 10, 0) + r["n"]
    for d, n in decades.items():
        put_term("Decade", f"{d}s", n, [f"{d}s", str(d)])
    return list(terms.values())


def _without_overlap(head: str, label: str) -> str:
    """The words typed before a suggestion, less the ones the suggestion starts with ("Grandpa" + "Grandpa Walt")."""
    words = head.split()
    starts = search._norm(label).split()
    for k in range(min(len(words), len(starts)), 0, -1):
        if [search._norm(w) for w in words[-k:]] == starts[:k]:
            return " ".join(words[:-k])
    return head


def suggest_terms(lib: Library, q: str, limit: int = 8) -> list[dict]:
    """Complete the word (or words) being typed: "Alex bas" -> "Alex baseball". Ranked by photo count."""
    if not q.strip() or q[-1].isspace():
        return []
    ends = [i + 1 for i, ch in enumerate(q) if ch in search.QUOTES]
    if ends:  # an exact phrase stays as typed: complete only the words after its closing quote
        done, rest = q[:ends[-1]], q[ends[-1]:]
        if len(ends) % 2:
            return []
        return [{**s, "query": f"{done} {s['query']}"} for s in suggest_terms(lib, rest, limit)]
    vocab = _cached(lib, "suggest", "vocab", lambda: _suggest_vocab(lib))
    words = q.split()
    out: list[dict] = []
    seen: set[str] = set()
    for n in range(min(4, len(words)), 0, -1):  # longest typed phrase first: "bar h" before "h"
        frag = search._norm(" ".join(words[-n:]))
        if not frag:
            continue
        head = " ".join(words[:-n])
        head_n = search._norm(head)
        found = []
        for t in vocab:
            best = None
            for key in t["keys"]:
                if key.startswith(frag):
                    best = 0 if best is None else min(best, 0)
                elif (" " + frag) in key and best is None:
                    best = 1
            if best is None or (len(frag) < 2 and best):  # one letter only completes from the start
                continue
            if head_n and f" {search._norm(t['label'])} " in f" {head_n} ":
                continue  # already in the search
            found.append((best, -t["count"], t["label"].lower(), t))
        found.sort(key=lambda x: x[:3])
        for _, _, _, t in found:
            query = (_without_overlap(head, t["label"]) + " " + t["label"]).strip()
            if query.lower() in seen or search._norm(query) == search._norm(q):
                continue
            seen.add(query.lower())
            item = {"label": t["label"], "kind": t["kind"], "count": t["count"], "query": query, "typed": " ".join(words[-n:])}
            if t["detail"]:
                item["detail"] = t["detail"]
            out.append(item)
            if len(out) >= limit:
                return out
    return out

def on_this_day(lib: Library, params: dict) -> dict:
    """Photos taken on this month-day (or within 3 days of it) in earlier years, newest years first,
    with how old the children in them were.

    One small index range query per year on taken_at, so it stays fast on big libraries."""
    import datetime as _dt

    from . import lucky

    md = (params.get("md", [""])[0] or "").strip()
    today = _dt.date.today()
    try:
        month, day = (int(x) for x in md.split("-")) if md else (today.month, today.day)
        _dt.date(2000, month, day)
    except ValueError:
        raise ApiError(400, "md must look like MM-DD")
    try:
        this_year = int(params.get("y", [""])[0] or today.year)
    except ValueError:
        this_year = today.year
    per_year = 6
    max_years = 5
    c = lib.conn()
    lo, hi = c.execute(
        "SELECT MIN(taken_at), MAX(taken_at) FROM photos WHERE taken_at >= '1000' AND taken_at < '9999'"
    ).fetchone()
    several = c.execute("SELECT MIN(day), MAX(day) FROM photo_dates").fetchone()
    several = several if several[0] else None
    if several:
        lo, hi = min(lo or several[0], several[0]), max(hi or several[1], several[1])
    if not lo:
        return {"groups": [], "window": 0}
    first, last = int(lo[:4]), min(int(hi[:4]), this_year - 1)

    def find(window: int) -> list:
        groups = []
        for y in range(last, first - 1, -1):  # (a photo kept in several folders shows once: GROUP BY)
            try:
                mid = _dt.date(y, month, day)
            except ValueError:  # 29 February in a non-leap year
                mid = _dt.date(y, 2, 28)
            start = (mid - _dt.timedelta(days=window)).isoformat()
            end = (mid + _dt.timedelta(days=window + 1)).isoformat()
            rows = c.execute(
                "SELECT p.id, p.thumb, p.filename, p.taken_at, p.kind, p.date_source, p.width, p.height, p.view_turns"
                " FROM photos p"
                " WHERE p.taken_at >= ? AND p.taken_at < ? AND p.status NOT IN ('missing','archived')"
                " AND COALESCE(p.date_source, '') NOT IN ('folder', 'suspect', 'file') AND p.thumb IS NOT NULL AND p.kind!='document'"
                " GROUP BY COALESCE(p.quick_hash, p.id) ORDER BY p.taken_at LIMIT ?",
                (start, end, per_year),
            ).fetchall()
            if several:  # an album page or a tape with this day among its days
                rows = [dict(r) for r in rows]
                have = {r["id"] for r in rows}
                rows += [dict(r) for r in c.execute(
                    "SELECT p.id, p.thumb, p.filename, d.day || 'T12:00:00' AS taken_at, p.kind, p.date_source, p.width, p.height, p.view_turns"
                    " FROM photo_dates d JOIN photos p ON p.id=d.photo_id"
                    " WHERE d.day >= ? AND d.day < ? AND length(d.day)=10 AND p.status NOT IN ('missing','archived') AND p.thumb IS NOT NULL AND p.kind!='document'"
                    " GROUP BY COALESCE(p.quick_hash, p.id) ORDER BY d.day LIMIT ?", (start, end, per_year)) if r["id"] not in have]
                rows = rows[:per_year]
            if rows:
                items = [dict(r) for r in rows]
                groups.append({"year": y, "items": items, "people": lucky.children(c, items)})
                if len(groups) >= max_years:
                    break
        return groups

    groups = find(0)
    window = 0
    if not groups:
        window = 3
        groups = find(window)
    return {"groups": groups, "window": window}


AUTO_IMPORT_STOP = threading.Event()  # set when this copy hands over to an update


# POSTs that change a family file before they save the catalog: never re-run after a "database is locked"
FILE_CHANGING_POSTS = frozenset({
    "/api/crop", "/api/rotate", "/api/crop/undo", "/api/datefix/apply", "/api/datefix/undo",
    "/api/deleted/restore", "/api/deleted/empty", "/api/archive/adopt-deleted",
    "/api/duplicates/delete",
})


# AI tags: the scheduled-agent file exchange keeps its old addresses too
AI_ALIASES = {"/api/ai/worklist": "/api/claude/worklist", "/api/ai/import": "/api/claude/import",
              "/api/ai/cleanup": "/api/claude/cleanup"}


def _auto_import_loop(interval: int = 300) -> None:
    """While the app is open, pick up new AI tag files every few minutes."""
    while not AUTO_IMPORT_STOP.wait(interval):
        lib = STATE.lib
        if lib is None or (STATE.scanning()):
            continue
        if STATE.faces and STATE.faces.active:
            continue
        bg = Library(lib.drive_root, lib.lib_dir)
        try:
            claude_tags.refresh(bg)
        except Exception as e:  # a locked catalog or a bad file: try again next time, don't stop for good
            diag.record("Picking up AI tag files", e)
        finally:
            bg.close()


_FFMPEG: list = []


def _ffmpeg_name() -> str | None:
    if not _FFMPEG:
        from .scanner import find_ffmpeg

        f = find_ffmpeg()
        _FFMPEG.append(os.path.basename(f) if f else None)
    return _FFMPEG[0]


SERVER: platforms.WebServer | None = None
ON_SHUTDOWN: list = []  # e.g. close the desktop window


def drive_saved() -> bool | None:
    """Is everything on the drive, so that it could be unplugged (None: can't tell)? No task is at work, no change is on its way, and what the catalog keeps in
    its second file until later (`synchronous = NORMAL`) is written through to the drive. Quick when there is nothing to write."""
    lib = STATE.lib
    if lib is None:
        return None
    if jobs.user_waiting() or must_finish() or STATE.scanning() or any(j["state"] in ("working", "stopping") for j in jobs.all_status()):
        return False
    try:
        busy, pages, written = lib.conn().execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        return not busy and written == pages  # (both -1 when the catalog has no second file)
    except (sqlite3.Error, OSError):  # the drive is gone
        return None


def closing_stops() -> dict | None:
    """What somebody should know before the window closes: photos are being read, or something that doesn't go on by itself is at work.
    `goes_on`: it does the next time the drive opens."""
    if STATE.lib is None or STATE.closing:
        return None
    if job := _work_that_must_end():
        return {"label": job["label"], "goes_on": False}
    scan = STATE.scan_now()
    return {"label": "Reading your photos", "goes_on": True} if scan and not scan.ctl.paused else None


def _work_that_must_end() -> dict | None:
    """What was confirmed and is still at work: it wouldn't go on by itself after a restart."""
    imp, rx = STATE.phone_import, STATE.wifi
    for job, going in (
        (STATE.deleting, STATE.deleting and STATE.deleting.running),
        (STATE.vault_job, STATE.vault_job and STATE.vault_job.running()),
        (STATE.reorganizing, STATE.reorganizing and STATE.reorganizing.running()),
        (imp, imp and imp.running() and imp.result["phase"] != "adding"),
        (rx, rx and rx.phone_at_work()),
        (STATE.cloning, STATE.cloning and STATE.cloning.running()),
        (STATE.merging, STATE.merging and STATE.merging.running()),
        (STATE.comparing, STATE.comparing and STATE.comparing.running()),
        (STATE.file_dates, STATE.file_dates and STATE.file_dates.running()),
        (STATE.checking_copy, STATE.checking_copy and STATE.checking_copy.running()),
    ):
        if going:
            st = job.ctl.status()
            return {"label": st["label"], "eta_seconds": st["eta_seconds"], "paused": st["state"] == "paused"}
    return None


def must_finish() -> dict | None:
    """The task an update waits for, because the new version wouldn't go on with it by itself: what was confirmed would stay half
    done without a word. None: restart any time. Everything else carries on when the drive opens (`_open_library`): looking for
    photos, thumbnails, look-alikes, best shots, faces, pets, printed dates, speech to text, AI tags, and reading and sorting an import."""
    sharp = STATE.sharpening
    if job := _work_that_must_end():
        return job
    if jobs.user_waiting():
        LAST_CHANGE[0] = time.monotonic()  # a long one: what follows it counts from its end
    label = "Making sharper copies" if sharp and sharp.state == "working" else \
        "Setting up AI sharpening" if STATE.sharpen_setup.state == "downloading" else \
        "Setting up speech to text" if transcribe.SETUP.state == "downloading" else \
        "Saving your last change" if time.monotonic() - LAST_CHANGE[0] < SAVES_QUIET else ""
    return {"label": label, "eta_seconds": None, "paused": False} if label else None


def restart_into(new_exe: str) -> None:
    """Called by the updater once the new exe is in place: start it, then stop this copy."""
    srv = SERVER
    port = srv.server_address[1] if srv else 8765
    with STATE.lock:
        STATE.closing = True
        ahead.close()
        if STATE.warmer:
            STATE.warmer.stop.set()
            STATE.warmer = None
        for job in (STATE.posters, STATE.doc_looks, STATE.looks, STATE.sharp, STATE.shots, STATE.tones, STATE.bestshot, STATE.people_look, STATE.sharpening, STATE.keeper, STATE.ready):
            if job:
                job.stop.set()
        if STATE.transcribe:
            STATE.transcribe.halt()  # it carries on in the new version
        _keep_ai_tags()
        ai_tags.halt()  # it goes on with the next event in the new version (_resume_ai_tags)
        # face finding carries on in the new version too (it remembers it was running); a scan or a delete is
        # stopped between files. Left running, they kept this copy alive next to the new one, both saving to the
        # catalog: "database is locked"
        if STATE.faces and STATE.faces.active:
            STATE.faces.ctl.halt()
        _halt_pets()
        for scan in (STATE.scan, STATE.phone_scan):
            if scan:
                scan.cancel()
        if STATE.deleting:
            STATE.deleting.stop.set()
        if STATE.reorganizing:
            STATE.reorganizing.stop.set()
        if STATE.cloning:  # a copy stops between pieces; starting it again picks up where it left off
            STATE.cloning.stop.set()
        if STATE.merging:  # what it did so far is kept and can be undone; starting it again does the rest
            STATE.merging.stop.set()
        if STATE.comparing:
            STATE.comparing.stop.set()
        if STATE.file_dates:
            STATE.file_dates.stop.set()
        if STATE.checking_copy:  # it goes on where it was the next time
            STATE.checking_copy.stop.set()
        if STATE.vault_job:  # a hide stops between photos: each one is sealed and checked before its original goes
            STATE.vault_job.stop.set()
        if STATE.phone_import:
            STATE.phone_import.no_scan = True
            STATE.phone_import.stop.set()
        if STATE.wifi:
            STATE.wifi.stop("closed", wait=False)
        AUTO_IMPORT_STOP.set()
        _stop_comparing()
    for t in [STATE.faces and STATE.faces._thread, STATE.pets and STATE.pets.thread, STATE.printed and STATE.printed.thread, STATE.phone_sums and STATE.phone_sums.thread, STATE.phone_sums and STATE.phone_sums.reader, STATE.scan and getattr(STATE.scan, "_thread", None),
              STATE.phone_scan and STATE.phone_scan._thread,
              STATE.deleting and STATE.deleting.thread, STATE.reorganizing and STATE.reorganizing.thread,
              STATE.phone_import and STATE.phone_import.thread, STATE.vault_job and STATE.vault_job.thread,
              STATE.sharpening and STATE.sharpening.thread, ai_tags.RUNNER and ai_tags.RUNNER.thread,
              STATE.cloning and STATE.cloning.thread, STATE.merging and STATE.merging.thread,
              STATE.comparing and STATE.comparing.thread, STATE.file_dates and STATE.file_dates.thread, STATE.checking_copy and STATE.checking_copy.thread, STATE.keeper and STATE.keeper.thread]:
        if t is not None and t.is_alive():
            t.join(10)
    with STATE.lock:
        if STATE.lib:
            STATE.lib.release()
    onecopy.let_go_of_everything()
    updater.launch(new_exe, port)
    def stop():
        if srv:
            srv.shutdown()
        for fn in ON_SHUTDOWN:
            try:
                fn()
            except Exception:
                pass

    # give the page a moment to hear "restarting", then let go of the port and close the window
    threading.Timer(1.0, stop).start()
    # and make sure this copy is really gone, even if the window or a stuck thread would keep it open: two copies
    # saving to one catalog is what kept "database is locked" coming back after updates
    if getattr(sys, "frozen", False):
        t = threading.Timer(8.0, lambda: os._exit(0))
        t.daemon = True
        t.start()


def close_app() -> None:
    """The Close button in a browser tab: everything stops the way it does when a window is closed."""
    if SERVER:
        SERVER.shutdown()


def make_server(port: int = 0) -> platforms.WebServer:
    global SERVER
    srv = platforms.WebServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    SERVER = srv
    # threads take turns every 1 ms instead of 5: a photo needs a few dozen turns while long sums go on in the background
    sys.setswitchinterval(0.001)
    merge.clean_up()
    if not os.environ.get("FAMILYPHOTOS_NO_AUTOIMPORT"):
        threading.Thread(target=_auto_import_loop, daemon=True).start()
    return srv
