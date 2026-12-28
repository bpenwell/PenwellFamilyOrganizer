"""Which photos on this drive a phone doesn't have to send: the list the Immich app gets (`immich.Seen`), made from the drive itself.

The app compares SHA-1 fingerprints of whole files. The list used to hold only what Immich had sent to this very computer, so on another computer,
or for photos that came by cable, LocalSend or an old backup, the phone sent everything once more just to hear that it was here. Now the
fingerprints are in the catalog, so they go with the drive:

* `photos.sha1`: the scan works it out for every photo it reads (scanner.read_file). For photos from before and for videos, `Listing.ahead` does it,
  but only where the phone is: see below.
* `origins.sha1`: the file as it was before the app changed it (a date saved in it, a crop). That is the one the phone still has.
* `phone_sums`: what a phone sent that was recognised as a photo here though the file is another one (an iPhone photo a cable turned into a JPG).

**Reading ahead of the phone.** The fingerprint takes the whole file. The app used to read every file a phone may have, once, before it was any use: hours
on a big drive, longer than the phone needs to send everything. A phone sends its newest photo first and looks at our list once more right before each one
(docs/import-with-immich.md), so now nothing is read until it sends a photo that is on the drive already. Then the next older ones on the drive are read,
`FIRST` bytes, and twice as much each time the phone turns out to have those too. Reading is quicker than sending, so it stays ahead, and nobody waits for it.
A phone with only new photos costs nothing.

Only what may be on a phone is read (`MAYBE`): no scans of old prints, no photos of real cameras. One that was left out is sent once, and known after.
`fold` puts a photo on the list only while its file is there: a phone can be cleared of what is on it. What was deleted or hidden here leaves the list."""
from __future__ import annotations

import base64
import hashlib
import os
import sqlite3
import threading
import time

from . import diag, drives, jobs, lineage
from .catalog import Library, now

WANTED = "phone_sums"  # meta: "1" once a phone signed in with Immich
PIECE = 1 << 20
FIRST = 10 ** 9        # how far to read ahead when a phone sends the first photo that is here: ten seconds or so on a hard disk ...
FURTHEST = 8 * FIRST   # ... and at most, where it had everything so far
MAKERS = ("apple", "samsung", "google", "huawei", "honor", "xiaomi", "redmi", "poco", "oneplus", "oppo", "vivo", "realme", "motorola", "lg", "htc",
          "nokia", "hmd", "fairphone", "nothing", "asus", "zte", "tcl")
LIVE = "p.kind IN ('photo','video') AND p.status NOT IN ('missing','damaged')"
MAYBE = ("((COALESCE(p.taken_at,'9')>='2007' AND (TRIM(COALESCE(p.camera_make,''))='' OR "
         + " OR ".join(f"p.camera_make LIKE '{m}%'" for m in MAKERS)
         + ")) OR p.path IN (SELECT path FROM phone_imports WHERE path IS NOT NULL AND device NOT LIKE 'drive:%'))")
TODO = (f" FROM photos p WHERE {LIVE} AND p.sha1 IS NULL AND {MAYBE} AND p.id NOT IN (SELECT photo_id FROM phone_sums)"
        " AND p.taken_at <= ? ORDER BY p.taken_at DESC")


def ensure_schema(c, db_path: str = "") -> None:
    from . import phones

    phones.ensure_schema(c, db_path)
    lineage.ensure_schema(c)
    c.execute("CREATE TABLE IF NOT EXISTS phone_sums (photo_id INTEGER NOT NULL, sha1 TEXT NOT NULL, at TEXT, PRIMARY KEY (photo_id, sha1))")


def wanted(lib: Library) -> bool:
    return lib.meta_get(WANTED, "") == "1"


def of_file(path: str, going=lambda: True) -> str | None:
    h = hashlib.sha1()
    with open(path, "rb", buffering=0) as f:
        while piece := f.read(PIECE):
            if not going():
                return None
            h.update(piece)
    return h.hexdigest()


def sent(lib: Library, path: str, sha1: bytes) -> None:
    """A phone sent this file, and it is the photo at `path`."""
    c = lib.conn()
    try:
        ensure_schema(c, lib.db_path)
        c.execute("INSERT OR IGNORE INTO phone_sums SELECT id, ?, ? FROM photos WHERE path=? AND sha1 IS NOT ?", (sha1.hex(), now(), path, sha1.hex()))
        c.commit()
    except sqlite3.Error as e:  # then it is sent and recognised once more on another computer
        c.rollback()
        diag.record("Remembering what a phone sent", e)


def _here(lib: Library, going):
    """(sha1, kind, taken_at) of every photo whose file is on the drive now. Folders are listed once each instead of asking for every file."""
    c = lib.conn()
    # (an id can be used again after a delete: what was noted before this photo came is about another one)
    rows = c.execute(f"SELECT p.path, p.size, p.kind, p.taken_at, p.sha1, (SELECT o.sha1 FROM origins o WHERE o.photo_id=p.id AND o.recorded_at>=p.added_at),"
                     f" (SELECT GROUP_CONCAT(s.sha1) FROM phone_sums s WHERE s.photo_id=p.id AND s.at>=p.added_at) FROM photos p WHERE {LIVE} ORDER BY p.path")
    folder, files = None, {}
    while part := rows.fetchmany(500):
        if not going():
            return
        for path, size, kind, taken, *sums in part:
            sums = {s for x in sums if x for s in x.split(",")}
            if not sums:
                continue
            at, _, name = path.rpartition("/")
            if at != folder:
                folder, files = at, {}
                try:
                    with os.scandir(lib.abs_path(at) if at else lib.drive_root) as entries:
                        files = {e.name: e.stat().st_size for e in entries if e.is_file()}
                except OSError:
                    pass
            if files.get(name) == size:
                for s in sums:
                    yield s, kind, taken


def _b64(sha1: str) -> str:
    return base64.b64encode(bytes.fromhex(sha1)).decode()


def fold(lib: Library, seen, lib_id: str, going=lambda: True) -> int:
    """Bring the phones' list up to date with the drive. Returns how many photos the drive answers for."""
    ensure_schema(lib.conn(), lib.db_path)
    mark, n, batch = seen.next_mark(lib_id), 0, []
    for s, kind, taken in _here(lib, going):
        batch.append((_b64(s), kind, taken))
        n += 1
        if len(batch) >= 500:
            seen.on_drive(lib_id, batch, mark)
            batch = []
    if batch:
        seen.on_drive(lib_id, batch, mark)
    if going() and os.path.isdir(lib.lib_dir):  # (a drive that was pulled out has none of its files)
        seen.forget_others(lib_id, mark)
    return n


class Listing:
    """The list for phones of the drive that is open. `look` brings it up to date with what is known already, so a phone that is here can have it at once
    (`folded`); `ahead` reads more files where a phone turns out to send what is here."""

    def __init__(self, lib: Library, busy=lambda: False):
        self.lib, self.busy = Library(lib.drive_root, lib.lib_dir), busy
        self.stop, self.folded = threading.Event(), threading.Event()
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None   # looks
        self.reader: threading.Thread | None = None   # reads ahead
        self.wants: dict[str, tuple[str, int]] = {}   # phone -> (the date to go on from, how many bytes)
        self.been: dict[str, tuple[str, str, int]] = {}  # phone -> what was read for it last: (from this date, back to this one, how many bytes)
        self.helped = 0.0                             # when a phone last sent something that is here
        self.ctl = self._ctl()
        self.ctl.finish()

    def _ctl(self) -> jobs.Job:
        return jobs.Job("phonesums", "Telling your phone what it can skip", stop=self.stop, unit="bytes", busy=self.busy)

    def look(self) -> "Listing":
        with self.lock:
            if not self.stop.is_set() and not (self.thread and self.thread.is_alive()):
                self.thread = threading.Thread(target=self._look, name="phone-sums", daemon=True)
                self.thread.start()
        return self

    def join(self, seconds: float | None = None) -> None:
        for t in (self.thread, self.reader):
            if t:
                t.join(seconds)

    @property
    def state(self) -> str:
        return self.ctl.status()["state"]

    def skipping(self) -> bool:
        """Is a phone sending photos that are here, and hearing which ones it can leave out?"""
        return not self.stop.is_set() and (self.ctl.state == "working" or time.time() - self.helped < 60)

    def _look(self) -> None:
        self._with_list(lambda seen, lib_id: fold(self.lib, seen, lib_id, lambda: not self.stop.is_set()))
        self.folded.set()

    def _with_list(self, work) -> bool:
        from .immich import Seen, library_id

        seen = None
        try:
            seen = Seen()
            work(seen, library_id(self.lib))
            return True
        except jobs.Stopped:
            return True
        except Exception as e:  # noqa: BLE001 - the phone sends more than it has to, that is all
            diag.record("Finding photos a phone can skip", e)
            return False
        finally:
            if seen:
                seen.close()
            self.lib.close()

    def ahead(self, phone: str, path: str, size: int) -> None:
        """`phone` just sent the very file that is at `path` already: it may have the ones before it too."""
        c = self.lib.conn()
        try:
            r = c.execute("SELECT taken_at, size FROM photos WHERE path=?", (path,)).fetchone()
        except sqlite3.Error as e:
            diag.record("Finding photos a phone can skip", e)
            return
        finally:
            self.lib.close()  # (the thread of this one photo)
        if not r or not r[0] or r[1] != size:  # no date to go by, or another file of the same photo: then the ones beside it are other files too
            return
        with self.lock:
            if self.stop.is_set():
                return
            self.helped = time.time()
            since, back, many = self.been.get(phone, ("", "", 0))
            if back <= r[0] <= since:
                return  # it left the phone before that one heard of it
            self.wants[phone] = r[0], min(FURTHEST, 2 * many) if many and r[0] < back else FIRST
            if self.ctl.state != "working":
                self.ctl = jobs.register(self._ctl())
                self.reader = threading.Thread(target=self._run, args=(self.ctl,), name="phone-sums-ahead", daemon=True)
                self.reader.start()

    def _run(self, ctl: jobs.Job) -> None:
        ok = self._with_list(lambda seen, lib_id: self._read_wanted(ctl, seen, lib_id))
        with self.lock:
            ctl.finish("stopped" if self.stop.is_set() else "done" if ok else "failed")

    def _read_wanted(self, ctl: jobs.Job, seen, lib_id: str) -> None:
        while True:
            with self.lock:
                if not self.wants or self.stop.is_set():
                    ctl.finish("stopped" if self.stop.is_set() else "done")  # (in the lock: whoever asks next starts another one)
                    return
                phone, (since, many) = self.wants.popitem()
            self._read(ctl, seen, lib_id, phone, since, many)

    def _read(self, ctl: jobs.Job, seen, lib_id: str, phone: str, since: str, many: int) -> None:
        lib, c = self.lib, self.lib.conn()
        ensure_schema(c, lib.db_path)
        items, total, back = [], 0, ""  # ("": as far back as there is anything)
        for r in c.execute("SELECT p.id, p.path, p.size, p.quick_hash, p.kind, p.taken_at" + TODO, (since,)):
            if total >= many:
                break
            items.append(r)
            total += r["size"] or 0
            back = r["taken_at"]
        else:
            back = ""
        with self.lock:
            self.been[phone] = since, back, many
        done = 0
        ctl.progress(0, total)

        def read(r):
            if not ctl.checkpoint() or phone in self.wants:
                return r, None
            try:
                path = lib.abs_path(r["path"])
                if os.path.getsize(path) != r["size"]:  # changed by another program: the next scan reads it
                    return r, None
                return r, of_file(path, ctl.checkpoint)
            except OSError:
                return r, None

        for r, sha1 in jobs.prefetch(read, items, ctl, workers=4 if drives.spins(lib.drive_root) is False else 1):
            ctl.check()
            if phone in self.wants:
                return  # it is somewhere else by now: go on there
            if sha1:
                kept = c.execute("UPDATE photos SET sha1=? WHERE id=? AND sha1 IS NULL AND path=? AND size IS ? AND quick_hash IS ?",
                                 (sha1, r["id"], r["path"], r["size"], r["quick_hash"])).rowcount
                c.commit()
                if kept:
                    seen.on_drive(lib_id, [(_b64(sha1), r["kind"], r["taken_at"])])
            elif not os.path.isdir(lib.lib_dir):
                raise OSError("the photo drive is gone")
            done += r["size"] or 0
            ctl.progress(done)
