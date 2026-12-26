"""Spare copies of the catalog: names, tags, stories and dates survive a damaged library file.

The catalog is one SQLite file on a USB drive that gets unplugged. So about once a day, while the app is open and
nothing else is going on, a copy of it is saved:

* on the drive, in ``_PhotoLibrary/snapshots/catalog-<date>-<time>.sqlite`` (the newest ``KEEP``);
* the newest one on this computer too (``<app data>/snapshots/<library id>/``), in case the drive's folder is hurt.

Copies are made with SQLite's backup API from a connection that only reads, so nothing the family does waits for it.
A copy is checked (``quick_check``) before it takes a place in the rotation: a damaged catalog never pushes out a
good copy.

Hidden photos (vault.py) must leave nothing readable behind, and a copy made before a hide still names the photo. Each
hide gives the catalog a new mark (``meta.snapshots_mark``) and wipes every copy on the drive and on this computer. A
copy carries the mark it was made under: one that doesn't match the catalog's is wiped when the library opens (this
computer may have been elsewhere during the hide) and is never offered. The clone never takes the copies along.

Opening a library runs ``probe`` first: a few quick reads, never the whole file. When it's damaged the page offers
``copies``; ``restore`` and ``start_over`` set the damaged file aside as ``catalog.sqlite.damaged-<time>`` and never
delete it (a later hide seals it into the vault, see ``aside_files``).
"""
from __future__ import annotations

import gc
import glob
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid

from . import diag, jobs, paths, platforms
from .catalog import Library, look_again, now

DIR = "snapshots"
STATE = "state.json"  # on the drive: the mark, and what the catalog looked like when the newest copy was made
KEEP = 3
EVERY = 20 * 3600     # "about daily", so opening the app a little earlier than yesterday still counts
FIRST_WAIT = 120      # seconds after a library opens: opening and first looks come first
RETRY = 600
LONG = 3600           # while a scan goes on for hours: what it read so far is kept about this often
PAGES = 500           # 2 MB at a time
MARK = "snapshots_mark"
NAME = re.compile(r"^catalog-(\d{8}-\d{6})\.sqlite$")
TABLES = ("photos", "photo_tags", "tags", "people", "events", "stories", "meta")

SUSPECT: set[str] = set()  # library folders where a read found damage: offered for repair next time they're opened
_lock = threading.Lock()   # putting a copy in place and wiping copies never overlap

log = logging.getLogger("familyphotos")


class Again(Exception):
    """Not now (paused, busy, or the catalog keeps changing): start this copy over later."""


class CantRestore(Exception):
    pass


# --------------------------------------------------------------------------- where the copies are
def drive_dir(lib_dir: str) -> str:
    return os.path.join(lib_dir, DIR)


def pc_dir(lib_id: str | None) -> str | None:
    if not lib_id or not re.fullmatch(r"[\w-]{8,64}", lib_id):
        return None
    return os.path.join(paths.app_data_dir(), DIR, lib_id)


def _in(folder: str | None) -> list[str]:
    """The copies in a folder, newest first."""
    try:
        return sorted((os.path.join(folder, n) for n in os.listdir(folder) if NAME.match(n)), reverse=True) if folder else []
    except OSError:
        return []


def _wipe_in(folder: str | None, keep=lambda p: False) -> None:
    from .vault import wipe

    if not folder:
        return
    for p in glob.glob(os.path.join(glob.escape(folder), "catalog-*")):  # half-made ones (.part) too
        if not keep(p):
            wipe(p)


def _mark_of(path: str) -> str | None:
    """The mark a copy was made under; None when it can't be read."""
    try:
        c = sqlite3.connect(path, timeout=5)
        try:
            c.execute("PRAGMA query_only = ON")
            r = c.execute("SELECT value FROM meta WHERE key=?", (MARK,)).fetchone()
            return r[0] if r else ""
        finally:
            c.close()
    except sqlite3.Error:
        return None


def _state(lib_dir: str) -> dict:
    return paths.read_json(os.path.join(drive_dir(lib_dir), STATE), {}) or {}


def _save_state(lib_dir: str, **kw) -> None:
    os.makedirs(drive_dir(lib_dir), exist_ok=True)
    paths.write_json(os.path.join(drive_dir(lib_dir), STATE), {**_state(lib_dir), **kw})


# --------------------------------------------------------------------------- hidden photos
def new_mark(c) -> str:
    """Part of a hide's own transaction: every copy made before it is out of date from the moment it's saved."""
    mark = uuid.uuid4().hex
    c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (MARK, mark))
    return mark


def drop(lib: Library, mark: str) -> None:
    """Wipe every copy, on the drive and on this computer (a photo was just hidden)."""
    with _lock:
        _wipe_in(drive_dir(lib.lib_dir))
        _wipe_in(pc_dir(lib.info.get("id")))
        try:
            os.makedirs(drive_dir(lib.lib_dir), exist_ok=True)
            paths.write_json(os.path.join(drive_dir(lib.lib_dir), STATE), {"mark": mark})
        except OSError:
            pass  # the copies carry their own mark: opening the library wipes what's left


def tidy(lib: Library) -> None:
    """When a library opens: wipe copies from before a hide that didn't get wiped then, and half-made ones."""
    from . import rescue

    rescue.clean(lib.lib_dir)
    mark = lib.meta_get(MARK, "")
    with _lock:
        for folder in (drive_dir(lib.lib_dir), pc_dir(lib.info.get("id"))):
            _wipe_in(folder, keep=lambda p: bool(NAME.match(os.path.basename(p))) and _mark_of(p) == mark)


def aside_files(lib_dir: str) -> list[str]:
    """Damaged catalogs set aside by `restore` or `start_over`. They name photos too, so a hide seals them."""
    return sorted(p for p in glob.glob(os.path.join(glob.escape(lib_dir), "catalog.sqlite.*")) if not p.endswith(".part"))


def drop_aside(lib_dir: str) -> int:
    """Wipe those too: only for "Delete all face data", which says so first. What could be read of them is in the library."""
    from .vault import wipe

    n = 0
    for p in aside_files(lib_dir):
        wipe(p)
        n += 1
    return n


# --------------------------------------------------------------------------- making a copy
def _looks(lib: Library) -> list:
    """Cheap: the same as last time means nothing was saved since."""
    out = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(lib.db_path + suffix)
            out.append([st.st_size, round(st.st_mtime, 2)] if st.st_size else None)
        except OSError:
            out.append(None)
    return out


def _damage(path: str, job: jobs.Job | None = None) -> str | None:
    """What's wrong with a catalog file nobody else is using, or None. Reads all of it."""
    c = sqlite3.connect(path, timeout=5)
    try:
        c.execute("PRAGMA query_only = ON")
        if job is not None:
            c.set_progress_handler(lambda: 0 if job.checkpoint() else 1, 200_000)
        rows = [str(r[0]) for r in c.execute("PRAGMA quick_check(20)")]
        # "NULL value in…" and the like are odd rows, not a damaged file
        bad = [r for r in rows if r != "ok" and not re.match(r"(NULL|TEXT|NUMERIC|CHECK|non-)", r)]
        return bad[0] if bad else None
    except sqlite3.DatabaseError as e:
        if job is not None and job.stopping:
            raise jobs.Stopped() from e
        return str(e)
    finally:
        c.close()


def _pack(path: str, job: jobs.Job) -> None:
    c = sqlite3.connect(path, isolation_level=None)
    try:
        c.execute("PRAGMA journal_mode = OFF")  # a half-made copy: nothing to roll back to
        c.execute("PRAGMA synchronous = OFF")
        c.set_progress_handler(lambda: 0 if job.checkpoint() else 1, 200_000)
        c.execute("VACUUM")
    except sqlite3.OperationalError:
        job.check()
        raise
    finally:
        c.close()
    with open(path, "r+b") as f:
        platforms.to_drive(f.fileno())


def _backup(lib: Library, dst: str, job: jobs.Job, busy) -> None:
    src = sqlite3.connect(lib.db_path, timeout=30, isolation_level=None)
    out = sqlite3.connect(dst, isolation_level=None)
    try:
        src.execute("PRAGMA query_only = ON")  # this connection can't take the write lock
        if str(src.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal":
            # one steady view for the whole copy. Readers never hold up a save in this mode.
            src.execute("BEGIN")
            src.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        # otherwise the file is only held for one step at a time, and SQLite starts over when something is saved
        out.execute("PRAGMA synchronous = OFF")
        seen = {"left": None, "again": 0}

        def step(_status, left, total):
            if seen["left"] is not None and left > seen["left"]:
                seen["again"] += 1
            seen["left"] = left
            if job.paused or busy() or seen["again"] > 5:
                raise Again()
            job.progress(total - left, total)
            job.check()

        src.backup(out, pages=PAGES, progress=step)
        out.execute("PRAGMA journal_mode = DELETE")  # one file, nothing beside it
    finally:
        out.close()
        src.close()
    with open(dst, "r+b") as f:
        platforms.to_drive(f.fileno())


def _copy(src: str, dst: str, job: jobs.Job | None) -> None:
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            b = fi.read(1 << 21)
            if not b:
                break
            fo.write(b)
            if job is not None:
                job.check()
        fo.flush()
        platforms.to_drive(fo.fileno())


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 21), b""):
            h.update(b)
    return h.hexdigest()


def _room(folder: str, need: int) -> bool:
    try:
        return shutil.disk_usage(folder).free > need * 1.2 + (300 << 20)
    except OSError:
        return False


def due(lib: Library, at: float | None = None, every: float = EVERY) -> bool:
    """A copy is wanted: none yet, or the newest is about a day old and something was saved since."""
    st = _state(lib.lib_dir)
    newest = _in(drive_dir(lib.lib_dir))
    if not newest:
        return True
    age = (at or time.time()) - (st.get("at") or 0)
    return not 0 <= age < every and st.get("looks") != _looks(lib)


def take(lib: Library, job: jobs.Job, busy=lambda: False, halfway: bool = False) -> str | None:
    """Make one copy now. Returns its path on the drive, or None when there was nothing new to keep.
    `halfway`: a scan is still going on. The next copy then takes this one's place, so the daily ones stay."""
    if not lib.conn().execute("SELECT EXISTS (SELECT 1 FROM photos) OR EXISTS (SELECT 1 FROM stories)"
                              " OR EXISTS (SELECT 1 FROM people)").fetchone()[0]:
        return None
    ddir, pdir = drive_dir(lib.lib_dir), pc_dir(lib.info.get("id"))
    os.makedirs(ddir, exist_ok=True)
    looks, size, mark = _looks(lib), os.path.getsize(lib.db_path), lib.meta_get(MARK, "")
    name = time.strftime("catalog-%Y%m%d-%H%M%S.sqlite")
    # made and checked on this computer's own disk when there's room: the drive is read once, then written once
    if pdir:
        os.makedirs(pdir, exist_ok=True)
        if not _room(pdir, size):
            pdir = None
    if not _room(ddir, size):
        log.info("spare copy: not enough room on the drive")
        return None
    first = os.path.join(pdir or ddir, name + ".part")
    parts = [first]
    try:
        for again in (False, True):
            _backup(lib, first, job, busy)
            wrong = _damage(first, job)
            if not wrong:
                break
            if lib.meta_get(MARK, "") != mark:  # a hide wiped the half-made copy under us
                raise Again()
            if again:  # the same twice: it's the catalog, not a bad copy
                SUSPECT.add(lib.lib_dir)
                diag.record("Checking the library's file", message=f"quick_check: {wrong}")
                return None
        if mark:  # something was hidden once: SQLite's free space can still hold its old rows, so leave that out
            _pack(first, job)
        sha = _sha(first)
        same = sha == _state(lib.lib_dir).get("sha") and bool(_in(ddir))  # opened and closed, nothing changed
        if pdir and not same:
            parts.append(os.path.join(ddir, name + ".part"))
            _copy(first, parts[1], job)
        with _lock:
            mark = lib.meta_get(MARK, "")
            if _mark_of(first) != mark:  # a photo was hidden while this was being made
                raise Again()
            if same:
                if pdir and not _in(pdir):
                    os.replace(first, os.path.join(pdir, name))
                _save_state(lib.lib_dir, at=time.time(), looks=looks)
                return None
            last = _in(ddir)[0] if _state(lib.lib_dir).get("halfway") and _in(ddir) else None
            done = os.path.join(ddir, name)
            os.replace(parts[-1], done)
            if pdir:
                os.replace(first, os.path.join(pdir, name))
            _save_state(lib.lib_dir, mark=mark, at=time.time(), looks=looks, sha=sha, halfway=halfway)
            if last and last != done:
                os.remove(last)
            for old in _in(ddir)[KEEP:]:
                os.remove(old)
            for old in _in(pdir)[1:]:
                os.remove(old)
        return done
    finally:
        from .vault import wipe

        for p in parts:
            if os.path.exists(p):
                wipe(p)


class Keeper:
    """Makes the daily copy in the background while a library is open."""

    def __init__(self, lib: Library, busy=lambda: False, scanning=lambda: False):
        """`busy`: anything at all is going on. `scanning`: that is a scan, which may take days."""
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.busy = busy
        self.scanning = scanning
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="spare-copy", daemon=True)

    def start(self) -> "Keeper":
        self.thread.start()
        return self

    def _loop(self) -> None:
        wait = FIRST_WAIT
        while not self.stop.wait(wait):
            wait = self.run_once()

    def run_once(self) -> float:
        """Make a copy if one is due. Returns the seconds to wait before looking again."""
        halfway = bool(self.scanning())
        busy = (lambda: False) if halfway else self.busy
        if busy() or self.lib.lib_dir in SUSPECT or not os.path.isfile(self.lib.db_path):
            return RETRY
        job = None
        try:
            if not due(self.lib, every=LONG if halfway or _state(self.lib.lib_dir).get("halfway") else EVERY):
                return RETRY
            job = jobs.register(jobs.Job("snapshot", "Saving a spare copy of your names and tags", stop=threading.Event(),
                                         unit="pages", busy=busy))
            t = threading.Thread(target=self._pass_on_stop, args=(job,), daemon=True)
            t.start()
            take(self.lib, job, busy, halfway)
            job.finish()
            return RETRY
        except Again:
            again = 30 if job.paused else RETRY
            while job.paused and not self.stop.wait(1.0) and not job.stopping:
                pass
            job.finish("stopped")
            return again
        except jobs.Stopped:  # the family pressed Stop: not again until tomorrow
            job.finish("stopped")
            return EVERY
        except (OSError, sqlite3.Error) as e:
            log.info("spare copy: %s", e)  # the drive was pulled out, or it's full: the next look tries again
            if is_damage(e):
                SUSPECT.add(self.lib.lib_dir)
            if job:
                job.finish("failed")
            return RETRY
        finally:
            self.lib.close()

    def _pass_on_stop(self, job: jobs.Job) -> None:
        """The library was closed: stop the copy being made."""
        while job.finished_at is None:
            if self.stop.wait(0.5):
                job.halt()
                return


# --------------------------------------------------------------------------- a damaged library
def is_damage(e: BaseException) -> bool:
    text = str(e).lower()
    return isinstance(e, sqlite3.DatabaseError) and ("malformed" in text or "not a database" in text)


def probe(lib_dir: str) -> sqlite3.Connection | None:
    """A quick look at a catalog before it's opened: raises sqlite3.DatabaseError when it's damaged. The connection
    is handed back so the caller closes it once the library is open (the last one to close tidies files, slowly)."""
    db = os.path.join(lib_dir, "catalog.sqlite")
    if not os.path.exists(db) or not os.path.getsize(db):
        info = paths.read_json(os.path.join(lib_dir, "library.json"), {}) or {}
        if _in(drive_dir(lib_dir)) or _in(pc_dir(info.get("id"))):  # gone, though there was one: opening would quietly start an empty library
            raise sqlite3.DatabaseError("database disk image is malformed: the file is missing or empty")
        return None
    try:
        return look_again(lambda: _first_reads(db), db)
    except sqlite3.DatabaseError as e:
        if is_damage(e):
            SUSPECT.add(lib_dir)
        raise


def _first_reads(db: str) -> sqlite3.Connection:
    c = sqlite3.connect(db, timeout=30)
    try:
        c.execute("PRAGMA query_only = ON")
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in TABLES:
            if t in have:
                for end in ("ASC", "DESC"):
                    c.execute(f"SELECT * FROM {t} ORDER BY rowid {end} LIMIT 1").fetchall()
        if "photos" in have:
            c.execute("SELECT COUNT(*) FROM photos").fetchone()
        return c
    except BaseException:
        c.close()
        raise


def copies(lib_dir: str) -> list[dict]:
    """The copies that can take a damaged catalog's place, newest first: [{"id", "at", "where"}]."""
    info = paths.read_json(os.path.join(lib_dir, "library.json"), {}) or {}
    st = _state(lib_dir)
    # without the drive's note of the last hide, a copy is only safe if nothing was ever hidden
    if "mark" not in st and os.path.exists(os.path.join(lib_dir, "Vault", "vault.json")):
        return []
    out, seen = [], set()
    for where, folder in (("drive", drive_dir(lib_dir)), ("computer", pc_dir(info.get("id")))):
        for p in _in(folder):
            n = os.path.basename(p)
            if n in seen:
                continue
            mark = _mark_of(p)
            if mark is None or mark != st.get("mark", mark):
                continue
            seen.add(n)
            s = NAME.match(n).group(1)
            out.append({"id": f"{where}:{n}", "where": where,
                        "at": f"{s[:4]}-{s[4:6]}-{s[6:8]}T{s[9:11]}:{s[11:13]}:{s[13:15]}"})
    return sorted(out, key=lambda x: x["at"], reverse=True)


def _set_aside(lib_dir: str, label: str = "damaged") -> dict:
    """Rename the catalog out of the way (never deleted). Returns {new name: old name}."""
    db = os.path.join(lib_dir, "catalog.sqlite")
    aside = f"{db}.{label}-{time.strftime('%Y%m%d-%H%M%S')}"
    moved: dict = {}
    for suffix in ("-shm", "-wal", ""):
        if not os.path.exists(db + suffix):
            continue
        for left in range(20, -1, -1):  # on Windows a file some thread is still letting go of can't be renamed yet
            try:
                os.rename(db + suffix, aside + suffix)
                moved[aside + suffix] = db + suffix
                break
            except OSError:
                if not left:
                    _put_back(moved)
                    raise CantRestore("Your library's file is still in use. Close Hand-Down Drive, open it again, "
                                      "then try once more.")
                gc.collect()
                time.sleep(0.25)
    return moved


def _put_back(moved: dict) -> None:
    for new, old in moved.items():
        try:
            os.rename(new, old)
        except OSError:
            pass


def restore(lib_dir: str, copy_id: str) -> None:
    """Put a copy in the damaged catalog's place. The copy itself stays where it is."""
    if copy_id not in {c["id"] for c in copies(lib_dir)}:
        raise CantRestore("That copy isn't there any more. Pick another one.")
    where, name = copy_id.split(":", 1)
    info = paths.read_json(os.path.join(lib_dir, "library.json"), {}) or {}
    src = os.path.join(drive_dir(lib_dir) if where == "drive" else pc_dir(info.get("id")), name)
    db = os.path.join(lib_dir, "catalog.sqlite")
    part = os.path.join(lib_dir, "catalog.sqlite.part")
    try:
        _copy(src, part, None)
        if _damage(part):
            raise CantRestore("That copy is damaged too. Pick another one, or start over.")
        moved = _set_aside(lib_dir)
        try:
            os.replace(part, db)
        except OSError:
            _put_back(moved)
            raise
    finally:
        if os.path.exists(part):
            os.remove(part)
    try:
        c = sqlite3.connect(db)
        c.execute("PRAGMA journal_mode = WAL")  # as when the library was made: reading and saving at the same time
        # files a hide hadn't wiped yet back then: by now a photo put back may be at that path, so none is wiped
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='vault_wipe'").fetchone():
            c.execute("DELETE FROM vault_wipe")
            c.commit()
        c.close()
    except sqlite3.Error:
        pass
    SUSPECT.discard(lib_dir)
    log.info("library put back from the copy %s", copy_id)


def start_over(lib_dir: str) -> None:
    """Nothing in the damaged catalog could be read (rescue.py), so scan again: it and its newest copy are set aside, so later copies can't push that one out."""
    _set_aside(lib_dir)
    keep_newest(lib_dir)
    SUSPECT.discard(lib_dir)


def keep_newest(lib_dir: str) -> None:
    for p in _in(drive_dir(lib_dir))[:1]:
        os.rename(p, os.path.join(lib_dir, "catalog.sqlite.kept-" + NAME.match(os.path.basename(p)).group(1)))


def bring_back_stories(lib: Library) -> int:
    """After `start_over`: stories have a plain copy of their own (stories.json), keyed by path, person or place."""
    data = paths.read_json(os.path.join(lib.lib_dir, "stories.json"), {}) or {}
    c = lib.conn()
    mark = _state(lib.lib_dir).get("mark")
    if mark:  # the copies made before are still good
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (MARK, mark))
    n = 0
    for s in data.get("stories") or []:
        if s.get("target") in ("photo", "person", "place") and s.get("target_key") and s.get("body") and not c.execute(
                "SELECT 1 FROM stories WHERE target=? AND target_key=? AND body=?", (s["target"], s["target_key"], s["body"])).fetchone():
            c.execute("INSERT INTO stories(target, target_key, title, body, author, created_at, updated_at)"
                      " VALUES (?,?,?,?,?,?,?)", (s["target"], s["target_key"], s.get("title"), s["body"], s.get("author"),
                                                  s.get("created_at") or now(), s.get("updated_at")))
            n += 1
    c.commit()
    return n
