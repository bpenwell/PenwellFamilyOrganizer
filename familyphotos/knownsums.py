"""Which photos on this drive a phone doesn't have to send: the list the Immich app gets (`immich.Seen`), made from the drive itself.

The app compares SHA-1 fingerprints of whole files. The list used to hold only what Immich had sent to this very computer, so on another computer,
or for photos that came by cable, LocalSend or an old backup, the phone sent everything once more just to hear that it was here. Now the
fingerprints are in the catalog, so they go with the drive:

* `photos.sha1`: the scan works it out for every photo it reads (scanner.read_file). `Listing` does it for the photos from before and for videos.
* `origins.sha1`: the file as it was before the app changed it (a date saved in it, a crop). That is the one the phone still has.
* `phone_sums`: what a phone sent that was recognised as a photo here though the file is another one (an iPhone photo a cable turned into a JPG).

Only what may be on a phone is read (`MAYBE`): no scans of old prints, no photos of real cameras. One that was left out is sent once, and known after.
`fold` puts a photo on the list only while its file is there: a phone can be cleared of what is on it. What was deleted or hidden here leaves the list."""
from __future__ import annotations

import base64
import hashlib
import os
import sqlite3
import threading

from . import diag, drives, jobs, lineage
from .catalog import Library, now

WANTED = "phone_sums"  # meta: "1" once a phone signed in with Immich, "0" after Stop
PIECE = 1 << 20
MAKERS = ("apple", "samsung", "google", "huawei", "honor", "xiaomi", "redmi", "poco", "oneplus", "oppo", "vivo", "realme", "motorola", "lg", "htc",
          "nokia", "hmd", "fairphone", "nothing", "asus", "zte", "tcl")
LIVE = "p.kind IN ('photo','video') AND p.status NOT IN ('missing','damaged')"
MAYBE = ("((COALESCE(p.taken_at,'9')>='2007' AND (TRIM(COALESCE(p.camera_make,''))='' OR "
         + " OR ".join(f"p.camera_make LIKE '{m}%'" for m in MAKERS)
         + ")) OR p.path IN (SELECT path FROM phone_imports WHERE path IS NOT NULL AND device NOT LIKE 'drive:%'))")
TODO = f" FROM photos p WHERE {LIVE} AND p.sha1 IS NULL AND {MAYBE}"


def ensure_schema(c, db_path: str = "") -> None:
    from . import phones

    phones.ensure_schema(c, db_path)
    lineage.ensure_schema(c)
    c.execute("CREATE TABLE IF NOT EXISTS phone_sums (photo_id INTEGER NOT NULL, sha1 TEXT NOT NULL, at TEXT, PRIMARY KEY (photo_id, sha1))")


def wanted(lib: Library) -> bool:
    return lib.meta_get(WANTED, "") == "1"


def left(lib: Library) -> tuple[int, int]:
    """(photos and videos to read, their bytes)"""
    c = lib.conn()
    ensure_schema(c, lib.db_path)
    return tuple(c.execute("SELECT COUNT(*), COALESCE(SUM(p.size),0)" + TODO).fetchone())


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


class _Ctl(jobs.Job):
    def __init__(self, db_path: str, *a, **k):
        super().__init__(*a, **k)
        self.db_path = db_path

    def cancel(self) -> None:  # Stop: not again by itself until a phone comes to the next import
        over = self.stop.is_set()  # (the drive was closed)
        super().cancel()
        if over:
            return
        try:
            c = sqlite3.connect(self.db_path, timeout=10)
            with c:
                c.execute("INSERT OR REPLACE INTO meta VALUES (?, '0')", (WANTED,))
            c.close()
        except sqlite3.Error as e:
            diag.record("Stopping the list for phones", e)


class Listing:
    """First what is known already, so a phone that is here can have it at once (`folded`); then the files nobody has read yet, newest first."""

    def __init__(self, lib: Library, busy=lambda: False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.stop, self.folded = threading.Event(), threading.Event()
        self.ctl = _Ctl(lib.db_path, "phonesums", "Finding photos your phone can skip", stop=self.stop, unit="bytes", busy=busy)
        self.unread = 0
        self.thread = threading.Thread(target=self._run, name="phone-sums", daemon=True)

    def start(self) -> "Listing":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.thread.is_alive() and not self.stop.is_set()

    @property
    def state(self) -> str:
        return self.ctl.status()["state"]

    def _run(self) -> None:
        from .immich import Seen, library_id

        seen = None
        try:
            seen = Seen()
            lib_id = library_id(self.lib)
            fold(self.lib, seen, lib_id, lambda: not self.stop.is_set())
            self.folded.set()
            self._read(seen, lib_id)
            self.ctl.finish("stopped" if self.stop.is_set() else "done")
        except jobs.Stopped:
            self.ctl.finish("stopped")
        except Exception as e:  # noqa: BLE001 - the phone sends more than it has to, as before
            diag.record("Finding photos a phone can skip", e)
            self.ctl.finish("failed", diag.plain(e))
        finally:
            self.folded.set()
            if seen:
                seen.close()
            self.lib.close()

    def _read(self, seen, lib_id: str) -> None:
        lib, c = self.lib, self.lib.conn()
        ids = [tuple(r) for r in c.execute("SELECT p.id, COALESCE(p.size,0)" + TODO + " ORDER BY p.taken_at IS NULL, p.taken_at DESC")]
        total = sum(s for _, s in ids)
        done = 0
        self.ctl.progress(0, total)

        def read(item):
            if not self.ctl.checkpoint():
                return item, None, None
            r = lib.conn().execute("SELECT path, size, quick_hash, kind, taken_at FROM photos WHERE id=?", (item[0],)).fetchone()
            if r is None:
                return item, None, None
            try:
                path = lib.abs_path(r["path"])
                if os.path.getsize(path) != r["size"]:  # changed by another program: the next scan reads it
                    return item, r, None
                return item, r, of_file(path, lambda: self.ctl.checkpoint())
            except OSError:
                return item, r, None

        for item, r, sha1 in jobs.prefetch(read, ids, self.ctl, workers=4 if drives.spins(lib.drive_root) is False else 1):
            self.ctl.check()
            if sha1:
                kept = c.execute("UPDATE photos SET sha1=? WHERE id=? AND sha1 IS NULL AND path=? AND size IS ? AND quick_hash IS ?",
                                 (sha1, item[0], r["path"], r["size"], r["quick_hash"])).rowcount
                c.commit()
                if kept:
                    seen.on_drive(lib_id, [(_b64(sha1), r["kind"], r["taken_at"])])
            elif r is not None:
                if not os.path.isdir(lib.lib_dir):
                    raise OSError("the photo drive is gone")
                self.unread += 1  # moved meanwhile, or the drive didn't give it: the next time
            done += item[1]
            self.ctl.progress(done)
