"""Manage › Check copy: does another drive (or a folder on it) hold everything that is on this one?

Every file on this drive is read from start to end and looked for on the copy: first at the same place, then anywhere (by size and the
fingerprint of the whole file), so a renamed file counts as there. It goes by what is on the drives, not by the catalog, so documents and files the
app doesn't know count too. Both drives are only read. The one step that writes is `how="fill"`: what is missing is copied over, as new files, never
over one that is there, and read back.

What was found stays in `_PhotoLibrary/checks/check.sqlite`, one row per file, so a check that was stopped (or a drive that was unplugged) goes on where
it was, and "Check those files again" reads only what changed or wasn't right. `copycheck.record` then knows which photos are safe.

A file's `state`: ok, dates (the same picture; only what is written beside it, such as its date, differs), missing, differ, unread, changed (while the
check ran). The check has passed when only the first two are left. Private folders and hidden photos (`grp`) are compared, and only ever shown as a number.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import clone, copycheck, diag, drives, jobs, labels, ownfolders, paths, safety
from .catalog import Library, now

FOLDER, FILE = "checks", "check.sqlite"
BAD = ("missing", "differ", "unread", "changed")
OWN = ("Archive", "Deleted", "Vault")  # in the app's own folder: only these hold the family's photos
ACTIVE = clone.ACTIVE
SHOWN = 100
_TOP_SKIP = {n.lower() for n in clone.SYSTEM_FILES} | clone.APP_FILES
_GOING = ".kinshelf-incoming"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS here (id INTEGER PRIMARY KEY, path TEXT UNIQUE, low TEXT, size INTEGER, mtime REAL, grp TEXT, run INTEGER,
 digest TEXT, state TEXT, twin INTEGER, why TEXT);
CREATE TABLE IF NOT EXISTS there (id INTEGER PRIMARY KEY, path TEXT UNIQUE, low TEXT, size INTEGER, mtime REAL, grp TEXT, run INTEGER,
 digest TEXT, bad TEXT);
CREATE INDEX IF NOT EXISTS ix_here_low ON here(low);
CREATE INDEX IF NOT EXISTS ix_here_state ON here(state);
CREATE INDEX IF NOT EXISTS ix_here_twin ON here(twin);
CREATE INDEX IF NOT EXISTS ix_there_low ON there(low);
CREATE INDEX IF NOT EXISTS ix_there_size ON there(size);
"""


class CantCheck(Exception):
    pass


def _low(path: str) -> str:
    """Capitals and accents are written differently from one kind of drive to the next."""
    return unicodedata.normalize("NFC", path).casefold()


def _db_path(lib: Library) -> str:
    return os.path.join(lib.lib_dir, FOLDER, FILE)


def _open(lib: Library) -> sqlite3.Connection:
    os.makedirs(os.path.join(lib.lib_dir, FOLDER), exist_ok=True)
    c = sqlite3.connect(_db_path(lib), timeout=120, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA secure_delete = ON")  # a photo that is hidden later leaves no name behind (`forget`)
    c.executescript(_SCHEMA)
    return c


def _meta(c, key: str):
    r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(r[0]) if r else None


def _set(c, key: str, value) -> None:
    c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, json.dumps(value)))


def forget(lib: Library, gone: set[str]) -> None:
    """A photo was hidden: the list of what was checked must not name it any more."""
    if not os.path.isfile(_db_path(lib)):
        return
    c = _open(lib)
    try:
        for p in gone:
            c.execute("DELETE FROM there WHERE path=? OR low=? OR id IN (SELECT twin FROM here WHERE path=?)", (p, _low(p), p))
            c.execute("DELETE FROM here WHERE path=? OR low=?", (p, _low(p)))
        c.commit()
    finally:
        c.close()


# ------------------------------------------------------------------ where the copy can be
def targets(lib: Library) -> list[dict]:
    """The other drives that are plugged in, why one can't be checked, and where on it a copy of this drive seems to be."""
    out = []
    mine = drives.disk_number(lib.drive_root)
    sample = None
    there = drives.list_drives()
    copies = {clone._norm(d["root"]) for d in there if d.get("in_folder")}
    for d in there:
        if clone._norm(d["root"]) == clone._norm(lib.drive_root):
            continue
        why, theirs = None, drives.disk_number(d["root"])
        if clone._inside(d["root"], lib.drive_root) or clone._inside(lib.drive_root, d["root"]):
            why = "This is part of the drive with your photos."
        elif mine is not None and mine == theirs:
            why = "This is on the same disk as your photos, so both would be lost together."
        guess = None
        if not why:
            sample = _sample(lib) if sample is None else sample
            guess = _guess(d["root"], sample)
            if guess and clone._norm(os.path.join(d["root"], guess)) in copies:
                guess = None  # listed by itself
        out.append({"volume_id": d["volume_id"], "root": d["root"], "letter": d["letter"], "label": d.get("label") or "", "total": d.get("total"),
                    "free": d.get("free"), "read_only": bool(d.get("read_only")), "cant": why, "guess": guess,
                    "same_disk_unknown": mine is None or theirs is None})
    return out


def _sample(lib: Library, n: int = 30) -> list[tuple[str, int]]:
    """A few photos from all over the drive, under the names they had when the app first saw them: a copy made before that has those."""
    from . import lineage

    c = lib.conn()
    lineage.ensure_schema(c)
    rows = c.execute("SELECT COALESCE(o.orig_path, p.path) path, COALESCE(o.size, p.size) size FROM photos p LEFT JOIN origins o ON o.photo_id=p.id"
                     " WHERE p.status NOT IN ('missing','archived') ORDER BY p.id").fetchall()
    return [(r["path"], r["size"]) for r in rows[::max(1, len(rows) // n)][:n]]


def _guess(root: str, sample: list[tuple[str, int]]) -> str | None:
    """The folder on that drive ("" is the whole drive) that holds most of the sample at the same place. None: no copy was recognised."""
    if not sample:
        return None
    tops = {p.split("/")[0].lower() for p, _ in sample}

    def names(folder: str) -> list[os.DirEntry]:
        try:
            with os.scandir(folder) as it:
                return list(it)
        except OSError:
            return []

    first = names(root)
    best, most = None, 0
    for rel in [""] + [e.name for e in first if clone._is_dir(e) and e.name.lower() not in clone.SYSTEM_TOP][:200]:
        inside = first if not rel else names(os.path.join(root, rel))
        if not tops & {e.name.lower() for e in inside}:
            continue
        n = 0
        for p, size in sample:
            try:
                n += os.path.getsize(os.path.join(root, rel, *p.split("/"))) == size
            except OSError:
                pass
        if n > most:
            best, most = rel, n
    return best if most * 2 >= len(sample) else None


# ------------------------------------------------------------------ the check
_TWIN = "EXISTS (SELECT 1 FROM there t WHERE t.low=here.low AND t.size=here.size)"
_TO_READ = ("SELECT COALESCE(SUM(size),0) FROM here WHERE state IS NULL",
            f"SELECT COALESCE(SUM(size),0) FROM there WHERE digest IS NULL AND size IN (SELECT size FROM here WHERE state IS NULL AND NOT {_TWIN})")


class Check:
    """how: "new" reads everything, "again" only what changed or wasn't right the last time (a stopped check goes on this way too),
    "fill" first copies over what was missing."""

    def __init__(self, lib: Library, target: dict, folder: str = "", how: str = "new"):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.target, self.folder, self.how = target, folder.strip("/"), how
        self.root = os.path.join(target["root"], *self.folder.split("/")) if self.folder else target["root"]
        self.name = target.get("label") or target.get("letter") or "the other drive"
        self.stop = threading.Event()
        self.ctl = jobs.Job("secondcheck", "Checking your second copy", stop=self.stop, unit="bytes", light=True)
        self.phase = "list"
        self.ctl.note = "Starting"  # without a total yet, this is what puts it in the bottom bar
        self.files = self.of = self.copied = 0
        self.failed: list[dict] = []
        self.error_id = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Check":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.ctl.state in ACTIVE

    def status(self) -> dict:
        return {**self.ctl.status(), "volume_id": self.target.get("volume_id"), "name": self.name, "folder": self.folder, "phase": self.phase,
                "files": self.files, "of": self.of, "copied": self.copied, "failed": self.failed[:SHOWN], "error_id": self.error_id}

    def about(self) -> dict:
        """Which two places this is about. The list was maybe copied along with the whole drive, and then says nothing about that one."""
        return {"library": (self.lib.info or {}).get("id"), "drive": copycheck._drive(self.lib), "other": self.target.get("volume_id"),
                "other_folder": self.folder, "name": self.name}

    def _run(self) -> None:
        self.c = self.pool = None
        try:
            with jobs.awake():
                self.c = _open(self.lib)
                self.pool = ThreadPoolExecutor(1)
                self._begin()
                if self.how == "fill":
                    self._fill()
                self._list_both()
                self._compare()
                self._wrap_up()
            self.ctl.finish("done", self._words())
        except jobs.Stopped:
            self.ctl.finish("stopped", "Stopped. Go on any time: what was checked stays checked.")
        except Exception as e:  # noqa: BLE001
            if isinstance(e, OSError):
                try:
                    self._plugged_in()
                except CantCheck as gone:
                    e = gone
            if not isinstance(e, CantCheck):
                self.error_id = diag.record("Checking the second copy", e)
            self.ctl.finish("failed", str(e) if isinstance(e, CantCheck) else diag.plain(e))
        finally:
            if self.pool:
                self.pool.shutdown()
            if self.c:
                self.c.commit()
                self.c.close()
            self.lib.close()

    def _begin(self) -> None:
        c, about = self.c, self.about()
        was = _meta(c, "about") or {}
        same = all(was.get(k) == about[k] for k in ("library", "drive", "other", "other_folder"))
        if self.how == "new" or not same:
            if self.how == "fill":
                raise CantCheck("The list of missing files is about another drive. Check this one first.")
            c.execute("DELETE FROM here")
            c.execute("DELETE FROM there")
            c.execute("DELETE FROM meta")
            _set(c, "started", now())
        _set(c, "about", about)
        c.execute("DELETE FROM meta WHERE key='result'")
        c.commit()

    def _plugged_in(self) -> None:
        if not os.path.isdir(self.lib.drive_root) or not os.path.isdir(self.lib.lib_dir):
            raise CantCheck("The drive with your photos was unplugged. Plug it back in, then go on with the check.")
        if not os.path.isdir(self.root):
            raise CantCheck(f"{self.name} was unplugged. Plug it back in, then go on with the check.")

    # ---- whose copy it is
    def _who(self) -> None:
        """A copy made for somebody with only some labels: what stayed here isn't missing there, and is never copied over to them."""
        info = paths.read_json(os.path.join(self.root, drives.LIB_DIR, drives.MARKER), {}) or {}
        mine = info.get("cloned_from") and info.get("cloned_from") == (self.lib.info or {}).get("id")
        self.going = info.get("labels") if mine else None
        self.private, self.outside = labels.private_check(self.lib), labels.outside(self.lib)
        self.places, self.apart = ownfolders.Places(self.lib), Counter()
        at = {r["id"]: r["path"] for r in self.lib.conn().execute(
            "SELECT id, path FROM photos WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(list(self.places.going)),))}
        self.moving = {at[i].lower(): to for i, to in self.places.going.items() if i in at}

    # ---- what is on both drives
    def _list_both(self) -> None:
        self.phase = "list"
        self.ctl.progress(0, 0, "")
        c = self.c
        run = (_meta(c, "run") or 0) + 1
        _set(c, "run", run)
        self._who()
        for table, root, own in (("here", self.lib.drive_root, self.lib.lib_dir), ("there", self.root, os.path.join(self.root, drives.LIB_DIR))):
            batch, n, said = [], 0, 0.0
            where = "the drive with your photos" if table == "here" else self.name
            for row in self._walk(root, own):
                n += 1
                if time.monotonic() - said > 0.3:
                    self.ctl.note = f"Listing the files on {where}: {n:,} so far"
                    said = time.monotonic()
                batch.append((*row, run))
                if len(batch) >= 2000:
                    self._put(table, batch)
                    batch = []
            self._put(table, batch)
            self._plugged_in()  # a drive that went away looks like an empty one
            if table == "there" and not n:
                raise CantCheck("There are no files in that folder." if self.folder else "There are no files on that drive.")
            c.execute(f"DELETE FROM {table} WHERE run!=?", (run,))
            c.commit()
        self.ctl.note = "Getting ready to compare"
        # what was fine stays fine as long as the file it was found in is still the same
        c.execute("UPDATE here SET state=NULL, twin=NULL, why=NULL WHERE state IS NOT NULL AND (state NOT IN ('ok','dates') OR NOT EXISTS"
                  " (SELECT 1 FROM there t WHERE t.id=here.twin AND t.digest IS NOT NULL))")
        c.execute("UPDATE there SET bad=NULL WHERE size IS NOT NULL")
        c.execute("UPDATE here SET state='unread' WHERE size IS NULL")
        c.commit()

    def _put(self, table: str, rows: list) -> None:
        more = ", state=CASE WHEN {same} THEN here.state END" if table == "here" else ""
        same = f"{table}.size IS excluded.size AND {table}.mtime IS excluded.mtime"
        self.c.executemany(
            f"INSERT INTO {table} (path, low, size, mtime, grp, run) VALUES (?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET run=excluded.run,"
            f" grp=excluded.grp, digest=CASE WHEN {same} THEN {table}.digest END{more.format(same=same)}, size=excluded.size, mtime=excluded.mtime", rows)
        self.c.commit()

    def _stays(self, path: str) -> str | None:
        """Why this file isn't for that copy: its label, or "" for one that is hidden, private or not in the library. None: it is."""
        arch = f"{drives.LIB_DIR}/Archive/"
        if self.going is None:
            return None
        if path.startswith(arch):
            path = path[len(arch):]
        elif path.startswith(drives.LIB_DIR + "/") or self.private(path) or self.outside(path):
            return ""
        for folder in (path.rpartition("/")[0], self.moving.get(path.lower())):  # on its way to another folder: both have to go
            if folder is not None and not ownfolders.goes(self.places.label(folder), self.going):
                return ownfolders.shown(self.places.label(folder))
        return None

    def _walk(self, root: str, own: str):
        """(path, path to compare by, size, time, group) of every file that counts. A folder that won't open and a file that can't be looked at have no size."""
        table_here = root == self.lib.drive_root

        def step() -> bool:
            self.ctl.check()
            return True

        places = [(root, "", own)] + [(os.path.join(own, x), f"{drives.LIB_DIR}/{x}/", "") for x in OWN if os.path.isdir(os.path.join(own, x))]
        for base, at, leave in places:
            for rel, st in safety.walk(base, leave or os.path.join(base, drives.LIB_DIR), step):
                if not rel and not at:
                    self._plugged_in()
                    raise CantCheck("The drive with your photos wouldn't open." if root == self.lib.drive_root else f"{self.name} wouldn't open.")
                name = rel.rpartition("/")[2].lower()
                if (name in _TOP_SKIP and "/" not in rel and not at) or _GOING in rel.split("/") or name.endswith(clone.PART):
                    continue
                path = at + rel
                if "/" not in path and clone.is_start_here(os.path.join(root, path)):
                    continue
                if st and stat.S_ISLNK(st.st_mode):
                    try:
                        st = os.stat(os.path.join(base, rel))
                    except OSError:
                        st = None
                if st and not stat.S_ISREG(st.st_mode):
                    continue
                group = "hidden" if at.endswith("/Vault/") else "private" if self.private.any and self.private(path) else ""
                label = self._stays(path) if table_here else None
                if label is not None:
                    self.apart[label] += 1
                    continue
                path = path.encode("utf-8", "replace").decode("utf-8")  # a name that can't be written down can't be opened again: not read, never passed
                yield path, _low(path), st.st_size if st else None, st.st_mtime if st else None, group

    # ---- reading
    def _at(self, table: str, path: str) -> str:
        if table == "here":
            if path.startswith(drives.LIB_DIR + "/"):
                return os.path.join(self.lib.lib_dir, *path.split("/")[1:])
            return os.path.join(self.lib.drive_root, *path.split("/"))
        return os.path.join(self.root, *path.split("/"))

    def _digest(self, table: str, row, count: bool = False) -> str | None:
        """The fingerprint of the whole file as it is on the drive. None: it isn't the file that was listed any more."""
        path = self._at(table, row["path"])
        clone._forget_cached(path)  # from the drive, not from what the computer remembers of it
        h = hashlib.blake2b(digest_size=16)
        with open(clone._long(path), "rb") as f:
            while buf := f.read(clone.CHUNK):
                h.update(buf)
                if count:
                    self.done += len(buf)
                    self.ctl.progress(self.done)
                self.ctl.check()
        st = os.stat(clone._long(path))
        return h.hexdigest() if (st.st_size, st.st_mtime) == (row["size"], row["mtime"]) else None

    def _read_there(self, t, count: bool = False) -> str | None:
        """The fingerprint of a file on the copy, kept. None when it can't be read."""
        if t["digest"] or t["bad"]:
            return t["digest"]
        try:
            got, bad = self._digest("there", t, count), None
        except OSError as e:
            self._plugged_in()
            got, bad = None, diag.plain(e)
        return self._keep_there(t, got, bad)

    def _keep_there(self, t, got: str | None, bad: str | None) -> str | None:
        self.c.execute("UPDATE there SET digest=?, bad=? WHERE id=?", (got, bad or (None if got else "It changed during the check."), t["id"]))
        return got

    def _read_here(self, r, count: bool = True) -> str | None:
        """The same for a file on this drive. When it can't be read, that is what's written down about it."""
        if r["digest"]:
            if count:
                self.done += r["size"]
            return r["digest"]
        try:
            got = self._digest("here", r, count)
        except OSError as e:
            self._plugged_in()
            self._say(r, "unread", why=diag.plain(e))
            return None
        if got is None:
            self._say(r, "changed")
            return None
        self.c.execute("UPDATE here SET digest=? WHERE id=?", (got, r["id"]))
        return got

    def _say(self, r, state: str, twin: int | None = None, why: str | None = None) -> None:
        self.c.execute("UPDATE here SET state=?, twin=?, why=? WHERE id=?", (state, twin, why, r["id"]))

    def _pending(self, where: str = "1"):
        last = 0
        while True:
            rows = self.c.execute(f"SELECT * FROM here WHERE state IS NULL AND id>? AND {where} ORDER BY id LIMIT 500", (last,)).fetchall()
            if not rows:
                return
            for r in rows:
                self.ctl.check()
                if time.monotonic() - self.saved > 2:
                    self.c.commit()
                    self.saved = time.monotonic()
                self.ctl.progress(self.done, detail="" if r["grp"] else r["path"])
                yield r
                self.files += 1
            last = rows[-1]["id"]

    def _compare(self) -> None:
        self.phase = "check"
        c = self.c
        self.saved = time.monotonic()
        self.done = 0
        self.files = 0
        twin = _TWIN
        self.of = c.execute("SELECT COUNT(*) FROM here WHERE state IS NULL").fetchone()[0]
        self.ctl.progress(0, sum(c.execute(q).fetchone()[0] for q in _TO_READ), "")
        self.ctl.note = ""
        # first at the same place on both drives, reading both at once
        again = 0  # differed at the same place: maybe it's somewhere else on the copy
        for r in self._pending(twin):
            t = self._same_place(r, sized=True)
            theirs = None if t["digest"] or t["bad"] else self.pool.submit(self._digest, "there", t)
            try:
                mine = self._read_here(r)
            finally:  # never two reads of one drive at the same time
                if theirs and theirs.exception() is None:
                    self._keep_there(t, theirs.result(), None)
            if theirs and theirs.exception():
                e = theirs.exception()
                if not isinstance(e, OSError):
                    raise e
                self._plugged_in()
                self._keep_there(t, None, diag.plain(e))
            t = c.execute("SELECT * FROM there WHERE id=?", (t["id"],)).fetchone()
            if mine and t["digest"] == mine:
                self._say(r, "ok", t["id"])
            elif mine:
                again += 1
        self.files -= again
        # then anywhere on the copy
        for r in self._pending():
            mine = self._read_here(r, count=r["digest"] is None)
            if mine:
                self._elsewhere(r, mine)
        c.commit()

    def _same_place(self, r, sized: bool = False):
        return self.c.execute("SELECT * FROM there WHERE low=?" + (" AND size=?" if sized else "") + " ORDER BY path!=? LIMIT 1",
                              (r["low"], *([r["size"]] if sized else []), r["path"])).fetchone()

    def _elsewhere(self, r, mine: str) -> None:
        c = self.c
        shut = None
        for t in c.execute("SELECT * FROM there WHERE size=? ORDER BY digest IS NULL, id", (r["size"],)).fetchall():
            self.ctl.check()
            got = self._read_there(t, count=True)
            if got == mine:
                return self._say(r, "ok", t["id"])
            shut = shut or (got is None)
        t = self._same_place(r)
        if t and (t["bad"] or t["size"] is None):
            return self._say(r, "unread", why="It's on the copy, but it can't be read there.")
        was = self._first_place(r["path"])
        for other in (t, was):
            if other and self._read_there(other) and self._same_picture(r, other):
                return self._say(r, "dates", other["id"])
        if t:
            return self._say(r, "differ", t["id"])
        if shut:  # one of the files that couldn't be read may be this one: nobody can say
            return self._say(r, "unread", why="A file of this size on the copy can't be read, so nobody can tell if it's this one.")
        self._say(r, "missing")

    def _first_place(self, path: str):
        """Where this photo was when the app first saw it: an older copy still has it there."""
        o = self.lib.conn().execute("SELECT o.orig_path FROM photos p JOIN origins o ON o.photo_id=p.id WHERE p.path=?", (path,)).fetchone()
        return o and self.c.execute("SELECT * FROM there WHERE low=? AND size IS NOT NULL LIMIT 1", (_low(o[0]),)).fetchone()

    def _same_picture(self, r, t) -> bool:
        """A JPEG whose date was saved in the file on one side: everything from the start of the picture on is the same, to the last byte."""
        try:
            a = _picture(self._at("here", r["path"]), self.ctl.check)
            return a is not None and a == _picture(self._at("there", t["path"]), self.ctl.check)
        except OSError:
            self._plugged_in()
            return False

    # ---- what came out
    def _wrap_up(self) -> None:
        c = self.c
        self.ctl.note = "Almost done: writing down what was found"
        res = _count(c)
        res.update(apart=sum(self.apart.values()), apart_labels=sorted(x for x in self.apart if x), at=now(), started=_meta(c, "started"), same_disk_unknown=bool(self.target.get("same_disk_unknown")))
        _set(c, "result", res)
        c.commit()
        copycheck.record(self.lib, self.target, self._safe(), sum(res[k] for k in BAD), "checked")
        self.result = res

    def _safe(self) -> list[tuple[int, int, str]]:
        """The photos that are whole on the copy: with their moving part, edits and notes beside them."""
        bad = set()
        for (low,) in self.c.execute(f"SELECT low FROM here WHERE state IS NULL OR state IN ({','.join('?' * len(BAD))})", BAD):
            bad |= {low, os.path.splitext(low)[0]}
        good = {p for (p,) in self.c.execute("SELECT path FROM here WHERE state IN ('ok','dates')")}
        out = []
        for r in self.lib.conn().execute("SELECT id, path, size, quick_hash FROM photos WHERE status!='missing'"):
            low = _low(r["path"])
            if r["path"] in good and low not in bad and os.path.splitext(low)[0] not in bad:
                out.append((r["id"], r["size"], r["quick_hash"]))
        return out

    def _words(self) -> str:
        r = self.result
        n = sum(r[k] for k in BAD)
        return f"Your second copy on {self.name} has everything{' you picked' if r.get('apart') else ''}." if not n else f"{diag.n_of(n, 'file')} on {self.name} {'needs' if n == 1 else 'need'} a look."

    # ---- copying over what is missing
    def _fill(self) -> None:
        self.phase = "fill"
        c = self.c
        self._who()  # a folder may have got another label since the check
        rows = c.execute("SELECT * FROM here WHERE state='missing' ORDER BY path").fetchall()
        rows = [r for r in rows if self._stays(r["path"]) is None]
        need = sum(r["size"] for r in rows)
        free = shutil.disk_usage(self.root).free
        if need + clone.HEADROOM > free:
            raise CantCheck(f"The missing files need {clone._gb(need + clone.HEADROOM)} and {self.name} has {clone._gb(free)} free.")
        self.of, self.done, done = len(rows), 0, 0
        self.ctl.note = ""
        self.ctl.progress(0, need, "")
        for r in rows:
            self.ctl.check()
            self.ctl.progress(done, detail="" if r["grp"] else r["path"])
            try:
                self._copy(r, done)
                self.copied += 1
            except OSError as e:
                self._plugged_in()
                if not r["grp"]:
                    self.failed.append({"path": r["path"], "error": diag.plain(e)})
            c.commit()
            self.files += 1
            done += r["size"]

    def _copy(self, r, done: int) -> None:
        src, dst = clone._long(self._at("here", r["path"])), clone._long(self._at("there", r["path"]))
        if os.path.lexists(dst):  # there now: the check that follows looks at it
            return
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        part = dst + clone.PART
        h = hashlib.blake2b(digest_size=16)
        try:
            with open(src, "rb") as fi, open(part, "wb") as fo:
                while buf := fi.read(clone.CHUNK):
                    fo.write(buf)
                    h.update(buf)
                    done += len(buf)
                    self.ctl.progress(done)
                    self.ctl.check()
                safety.to_disk(fo)
            try:
                shutil.copystat(src, part)
            except OSError:  # a date that drive can't hold: the file itself is all there
                pass
            clone._forget_cached(part)
            back = hashlib.blake2b(digest_size=16)
            with open(part, "rb") as f:
                while buf := f.read(clone.CHUNK):
                    back.update(buf)
                    self.ctl.check()
            if back.digest() != h.digest():
                raise OSError("It didn't copy correctly.")
            safety.move_new(part, dst)
        finally:
            if os.path.exists(part):
                clone._remove(part)
        st = os.stat(dst)
        self.c.execute("INSERT OR REPLACE INTO there (path, low, size, mtime, grp, run, digest) VALUES (?,?,?,?,?,0,?)",
                       (r["path"], r["low"], st.st_size, st.st_mtime, r["grp"], h.hexdigest()))


def _picture(path: str, check) -> str | None:
    """The fingerprint of a JPEG from where the picture itself starts to the end of the file (`dupes.content_key` reads only its two ends)."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            return None
        pos = 2
        while True:
            f.seek(pos)
            m = f.read(4)
            if len(m) < 4 or m[0] != 0xFF or pos >= size:
                return None
            if m[1] == 0xDA:
                break
            pos += 2 + int.from_bytes(m[2:4], "big")
        f.seek(pos)
        h = hashlib.blake2b(digest_size=16)
        while buf := f.read(clone.CHUNK):
            h.update(buf)
            check()
        return h.hexdigest()


# ------------------------------------------------------------------ for the page
_EXTRA = ("FROM there t WHERE t.size IS NOT NULL AND NOT EXISTS (SELECT 1 FROM here h WHERE h.twin=t.id)"
          " AND NOT EXISTS (SELECT 1 FROM here h WHERE h.low=t.low)")


def _count(c) -> dict:
    out = {k: 0 for k in ("ok", "dates", *BAD)}
    out.update(files=0, bytes=0, missing_bytes=0, private={}, hidden={})
    for r in c.execute("SELECT state, grp, COUNT(*) n, COALESCE(SUM(size),0) b FROM here GROUP BY state, grp"):
        k = r["state"] or "unread"
        out[k] += r["n"]
        out["files"] += r["n"]
        out["bytes"] += r["b"]
        if k == "missing":
            out["missing_bytes"] += r["b"]
        if r["grp"] and k in BAD:
            out[r["grp"]][k] = r["n"]
    out["extra"] = c.execute("SELECT COUNT(*) " + _EXTRA).fetchone()[0]
    out["shut"] = c.execute("SELECT COUNT(*) FROM there WHERE size IS NULL").fetchone()[0]
    out["passed"] = not any(out[k] for k in BAD)
    return out


def last(lib: Library) -> dict | None:
    """The last check of this drive: finished ("result") or stopped on the way. None for one that was made for another drive and copied along."""
    if not os.path.isfile(_db_path(lib)):
        return None
    c = _open(lib)
    try:
        about = _meta(c, "about")
        if not about or about["library"] != (lib.info or {}).get("id") or about["drive"] != copycheck._drive(lib):
            return None
        return {**about, "started": _meta(c, "started"), "result": _meta(c, "result")}
    finally:
        c.close()


def bytes_left(lib: Library) -> int:
    """How much a check that was stopped on the way still has to read, on both drives. 0: none was."""
    was = last(lib)
    if not was or was["result"]:
        return 0
    c = _open(lib)
    try:
        return sum(c.execute(q).fetchone()[0] for q in _TO_READ)
    finally:
        c.close()


def names(lib: Library, kind: str, start: int = 0) -> dict:
    """The files of one kind, a page at a time. Files in private folders and hidden photos aren't in it."""
    if kind not in (*BAD, "dates", "extra") or not last(lib):
        return {"files": [], "total": 0}
    c = _open(lib)
    try:
        if kind == "extra":
            q, args = _EXTRA + " AND t.grp=''", []
            cols = "t.path path, t.size size, NULL why"
        else:
            q, args, cols = "FROM here WHERE state=? AND grp=''", [kind], "path, size, why"
        return {"files": [dict(r) for r in c.execute(f"SELECT {cols} {q} ORDER BY path LIMIT ? OFFSET ?", (*args, SHOWN, start))],
                "total": c.execute(f"SELECT COUNT(*) {q}", args).fetchone()[0]}
    finally:
        c.close()
