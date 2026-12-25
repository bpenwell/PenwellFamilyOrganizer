"""What a damaged catalog still knows is read out of it, so a library never has to be made again from nothing.

A drive that is unplugged while the app saves, or that Windows repaired after that, can lose pieces of `catalog.sqlite`. SQLite then
calls all of it damaged, though nearly every row is still there. `salvage` reads each table row by row, steps over the pieces that
are gone, and writes the rest into a new catalog with the same ids. The scan after it reads only the photos that are missing from it:
a photo it knows with the same size and time isn't opened at all (`scanner.ScanJob`).

* `mend` is "Repair my library" on the drive list: the damaged file is set aside (snapshots._set_aside), never changed or deleted.
* `adopt` runs when a library opens: an earlier version, or a repair by Windows, left a damaged catalog beside a new one that starts
  from nothing, or only a spare copy. As long as nobody has named or changed anything in the new one, what the old one knows is taken back.
* `mend_marker` makes library.json again when that is what got lost.

All work is done on a copy, on this computer when there is room. The new catalog is whole and on the drive before it takes its place.
Nothing here opens, moves or changes a photo.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
import uuid

from . import catalog, diag, drives, paths, snapshots
from .catalog import Library, now

TRIED = "rescue_tried"      # meta: files set aside that were looked at already
INFO = "library_info"       # meta: what library.json says, in case that is lost
MAGIC = b"SQLite format 3\0"
FARTHEST = 1 << 40
KEEP_CURRENT = ("scan_folders", "include_documents", "last_scan", snapshots.MARK, TRIED, INFO)
HISTORY = ("origins", "file_changes", "deleted_files")  # these also speak of photos that are gone


# --------------------------------------------------------------------------- reading what is left
def _copy_readable(src: str, dst: str) -> None:
    """Copy a file; parts the drive can't read any more become zeros."""
    size = os.path.getsize(src)
    with open(src, "rb", buffering=0) as fi, open(dst, "wb") as fo:
        at = 0
        while at < size:
            for piece in (1 << 20, 4096):
                try:
                    fi.seek(at)
                    b = fi.read(min(piece, size - at))
                    break
                except OSError:
                    if not os.path.exists(src):
                        raise  # the drive is gone, not worn out
                    b = b"\0" * min(4096, size - at)
            if not b:
                break
            fo.write(b)
            at += len(b)


def _rows(c, table: str):
    """Every row of a table that can still be read, as (rowid, the row)."""
    try:  # numbers below zero are history of photos that are gone (`_tie_up`)
        for r in c.execute(f'SELECT rowid, * FROM "{table}" WHERE rowid < 0').fetchall():
            yield r[0], r[1:]
    except sqlite3.DatabaseError:
        pass
    last, start = None, 0
    while True:
        try:
            for r in c.execute(f'SELECT rowid, * FROM "{table}" WHERE rowid >= ? ORDER BY rowid', (start,)):
                if last is not None and r[0] <= last:
                    raise sqlite3.DatabaseError("rows out of order")
                last = r[0]
                yield last, r[1:]
            return
        except sqlite3.DatabaseError:
            pass
        # a piece is gone: find the first row after it that reads
        base, step = start - 1 if last is None else last, 1

        def one(x: int):
            """The first row from x on; () when there is none, None when that part can't be read."""
            try:
                return c.execute(f'SELECT rowid, * FROM "{table}" WHERE rowid >= ? ORDER BY rowid LIMIT 1', (x,)).fetchone() or ()
            except sqlite3.DatabaseError:
                return None

        while one(base + step) is None:
            step *= 2
            if step > 2 * FARTHEST:
                return
        low, high = base + step // 2, base + step
        while low + 1 < high:
            mid = (low + high) // 2
            low, high = (mid, high) if one(mid) is None else (low, mid)
        r = one(high)
        if not r or r[0] < high:
            return
        last, start = r[0], r[0] + 1  # on its own, so every turn gets further
        yield last, r[1:]


def _good_photo(row: dict) -> bool:
    p = row.get("path")
    return (isinstance(p, str) and bool(p) and "\ufffd" not in p and "\0" not in p and isinstance(row.get("size"), int)
            and isinstance(row.get("mtime"), (int, float)) and row.get("kind") in ("photo", "video", "document")
            and p.rpartition("/")[2] == row.get("filename") and p.rpartition("/")[0] == row.get("folder"))


def _connect(path: str) -> sqlite3.Connection:
    c = sqlite3.connect(path, timeout=5, isolation_level=None)
    c.text_factory = lambda b: b.decode("utf-8", "replace")
    c.execute("PRAGMA writable_schema = ON")  # one unreadable line about an index doesn't close the whole file
    c.execute("PRAGMA cell_size_check = ON")
    return c


def salvage(src: str, work: str) -> str | None:
    """Read what's left of a catalog into a new one in the folder `work`. Its path, or None when there are no photos in it."""
    old, new_dir = os.path.join(work, "old.sqlite"), os.path.join(work, "new")
    _wipe(work)
    os.makedirs(new_dir)
    _copy_readable(src, old)
    if os.path.exists(src + "-wal"):
        _copy_readable(src + "-wal", old + "-wal")
    a = _connect(old)
    lib = Library(new_dir, new_dir)
    try:
        try:
            tables = {n: sql for n, sql in a.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")
                      if isinstance(n, str) and isinstance(sql, str) and not n.startswith("sqlite_") and '"' not in n}
        except sqlite3.DatabaseError:
            return None
        if "photos" not in tables:
            return None
        b = lib.conn()
        b.commit()
        b.execute("PRAGMA foreign_keys = OFF")
        b.execute("PRAGMA synchronous = OFF")
        have = {r[0] for r in b.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in sorted(tables, key=lambda x: x != "photos"):
            try:
                if t not in have:
                    b.execute(tables[t])
                cols = [r[1] for r in a.execute(f'PRAGMA table_info("{t}")')]
                there = {r[1] for r in b.execute(f'PRAGMA table_info("{t}")')}
                for r in a.execute(f'PRAGMA table_info("{t}")').fetchall():
                    if r[1] not in there:
                        b.execute(f'ALTER TABLE "{t}" ADD COLUMN "{r[1]}" {r[2]}')
                if not cols:
                    continue
                put = (f'INSERT OR IGNORE INTO "{t}"(rowid, {", ".join(chr(34) + x + chr(34) for x in cols)})'
                       f' VALUES ({", ".join("?" * (len(cols) + 1))})')
                if t == "meta":
                    put = put.replace("OR IGNORE", "OR REPLACE")
                for n, r in _rows(a, t):
                    if t != "photos" or _good_photo(dict(zip(cols, r))):
                        try:
                            b.execute(put, (n, *r))
                        except (sqlite3.IntegrityError, sqlite3.InterfaceError):
                            pass  # not a row that this table can hold
                b.commit()
            except sqlite3.DatabaseError as e:
                b.rollback()
                diag.record("Reading a damaged library file", message=f"table {t}: {e}")
        _tie_up(b)
        if not b.execute("SELECT 1 FROM photos LIMIT 1").fetchone():
            return None
        return lib.db_path
    finally:
        a.close()
        lib.close()


def _tie_up(c) -> None:
    """Rows that belong to a photo, tag or event that couldn't be read. New photos get new numbers, and must never inherit
    the face, crop or history of a photo that had the same number."""
    top = c.execute("SELECT IFNULL(MAX(id), 0) FROM photos").fetchone()[0]
    for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        if "photo_id" not in {r[1] for r in c.execute(f'PRAGMA table_info("{t}")')}:
            continue
        if t in HISTORY:
            c.execute(f'UPDATE OR IGNORE "{t}" SET photo_id=-photo_id WHERE photo_id > ?', (top,))
        else:
            c.execute(f'DELETE FROM "{t}" WHERE photo_id NOT IN (SELECT id FROM photos)')
    c.execute("DELETE FROM photo_tags WHERE tag_id NOT IN (SELECT id FROM tags)")
    c.execute("UPDATE enhanced SET source_id=NULL WHERE source_id NOT IN (SELECT id FROM photos)")
    c.execute("UPDATE photos SET event_id=NULL WHERE event_id NOT IN (SELECT id FROM events)")
    c.commit()


def _check_previews(c, lib_dir: str) -> None:
    """A preview that was lost with the rest is forgotten, so the scan makes it again."""
    there = set()
    base = os.path.join(lib_dir, "thumbs")
    try:
        for d in os.scandir(base):
            if d.is_dir():
                there |= {f"thumbs/{d.name}/{f.name}" for f in os.scandir(d.path) if f.stat().st_size}
    except OSError:
        return
    rows = c.execute("SELECT id, thumb FROM photos WHERE thumb IS NOT NULL AND status!='archived' ORDER BY id DESC").fetchall()
    gone = []
    for n, (pid, thumb) in enumerate(rows):
        bad = thumb not in there
        if not bad and n < 500:  # the last ones may have been on their way to the drive
            try:
                with open(os.path.join(lib_dir, *thumb.split("/")), "rb") as f:
                    b = f.read()
                bad = not (b.startswith(b"\xff\xd8") and b.endswith(b"\xff\xd9"))
            except OSError:
                bad = True
        if bad:
            gone.append((pid,))
    c.executemany("UPDATE photos SET thumb=NULL WHERE id=?", gone)
    c.commit()


# --------------------------------------------------------------------------- putting it in place
def _work(lib_dir: str, need: int) -> str:
    pc = paths.app_data_dir()
    return os.path.join(pc if snapshots._room(pc, need * 3) else lib_dir, "rescue.part")


def _wipe(work: str) -> None:
    """These files name photos, so nothing of them stays behind."""
    from .vault import wipe

    for d, _, names in os.walk(work, topdown=False):
        for n in names:
            wipe(os.path.join(d, n))
        try:
            os.rmdir(d)
        except OSError:
            pass


def clean(lib_dir: str) -> None:
    """What a rescue that was cut off left behind."""
    for base in (paths.app_data_dir(), lib_dir):
        _wipe(os.path.join(base, "rescue.part"))


def _in_place(lib_dir: str, made: str, label: str) -> None:
    db = os.path.join(lib_dir, "catalog.sqlite")
    c = sqlite3.connect(made)
    try:
        c.execute("PRAGMA journal_mode = DELETE")  # one file, nothing beside it
    finally:
        c.close()
    if snapshots._damage(made):
        raise snapshots.CantRestore("Your library couldn't be repaired. Your photos are fine.")
    part = db + ".part"
    try:
        snapshots._copy(made, part, None)
        moved = snapshots._set_aside(lib_dir, label)
        try:
            os.replace(part, db)
        except OSError:
            snapshots._put_back(moved)
            raise
    finally:
        if os.path.exists(part):
            os.remove(part)
    c = sqlite3.connect(db)
    try:
        c.execute("PRAGMA journal_mode = WAL")
    finally:
        c.close()
    catalog._indexed.discard(db)


def _finish(made: str, drive_root: str, lib_dir: str) -> int:
    """The new catalog's last touches. Returns how many photos and videos it knows."""
    c = sqlite3.connect(made)
    try:
        _check_previews(c, lib_dir)
        try:
            take = json.loads(c.execute("SELECT value FROM meta WHERE key='scan_folders'").fetchone()[0])["take"] or [""]
        except (TypeError, ValueError, KeyError):
            take = [""]
        tried = [_name(p) for p in _earlier(drive_root, lib_dir)]
        for k, v in (("scan_unfinished", json.dumps({"folders": take, "stopped": False})), (TRIED, json.dumps(tried))):
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (k, v))
        c.commit()
        return c.execute("SELECT COUNT(*) FROM photos WHERE kind!='document' AND status NOT IN ('missing','archived')").fetchone()[0]
    finally:
        c.close()


def mend(drive_root: str, lib_dir: str) -> int | None:
    """Make the damaged catalog whole again with everything that can still be read. How many photos and videos that is,
    or None when there is nothing to read (nothing was changed then)."""
    db = os.path.join(lib_dir, "catalog.sqlite")
    for src in [db, *_earlier(drive_root, lib_dir)]:
        try:
            size = os.path.getsize(src)
        except OSError:
            continue
        work = _work(lib_dir, size)
        try:
            made = salvage(src, work) if size else None
            if made:
                n = _finish(made, drive_root, lib_dir)
                _in_place(lib_dir, made, "damaged")
                snapshots.keep_newest(lib_dir)
                snapshots.SUSPECT.discard(lib_dir)
                _mark_tried(drive_root, lib_dir)
                return n
        finally:
            _wipe(work)
    return None


# --------------------------------------------------------------------------- a library that was started over
def _aside(lib_dir: str) -> list[str]:
    """Catalogs that were set aside, newest first."""
    return sorted((p for p in snapshots.aside_files(lib_dir) if re.search(r"\.(damaged|kept)-[\d-]+$", p)), key=lambda p: p[-15:], reverse=True)


def _found(drive_root: str, lib_dir: str) -> list[str]:
    """Catalogs among the pieces that Windows' repair put in FOUND.000. Not when photos were ever hidden: a piece could
    be from before that and name them."""
    if snapshots._state(lib_dir).get("mark") or os.path.exists(os.path.join(lib_dir, "Vault", "vault.json")):
        return []
    out = []
    for top in glob.glob(os.path.join(glob.escape(drive_root), "[Ff][Oo][Uu][Nn][Dd].[0-9][0-9][0-9]")):
        for d, _, names in os.walk(top):
            for n in names:
                p = os.path.join(d, n)
                try:
                    with open(p, "rb") as f:
                        if f.read(16) != MAGIC:
                            continue
                    c = sqlite3.connect(f"file:{p.replace(os.sep, '/').replace('?', '%3f').replace('#', '%23')}?mode=ro&immutable=1", uri=True)
                    try:
                        if {"photos", "photo_tags", "meta"} <= {r[0] for r in c.execute("SELECT name FROM sqlite_master")}:
                            out.append(p)
                    finally:
                        c.close()
                except (OSError, sqlite3.Error):
                    continue
    return sorted(out, key=os.path.getsize, reverse=True)[:3]


def _spares(drive_root: str, lib_dir: str) -> list[str]:
    """Spare copies from before this library was made: Windows' repair can take the catalog and library.json away and leave
    those, on the drive or on this computer. A copy that is younger than the library is its own, and never comes here."""
    info = paths.read_json(os.path.join(lib_dir, drives.MARKER), {}) or {}
    made = re.sub(r"\D", "", str(info.get("created") or ""))[:14]
    if len(made) != 14 or info.get("cloned_from"):
        return []
    mark = snapshots._state(lib_dir).get("mark") or ""
    if not mark and os.path.exists(os.path.join(lib_dir, "Vault", "vault.json")):
        return []
    older = lambda p: snapshots.NAME.match(os.path.basename(p)).group(1).replace("-", "") < made  # noqa: E731
    out = [p for p in snapshots._in(snapshots.drive_dir(lib_dir)) if older(p) and (snapshots._mark_of(p) or "") == mark]
    here = os.path.join(paths.app_data_dir(), snapshots.DIR)
    for folder in glob.glob(os.path.join(glob.escape(here), "*")):
        out += [p for p in snapshots._in(folder) if older(p) and (snapshots._mark_of(p) or "") == mark and _of_this_drive(p, drive_root, info)]
    return out


def _of_this_drive(copy: str, drive_root: str, info: dict) -> bool:
    """A copy on this computer of a library that isn't known any more: is it about the photos on this drive?"""
    try:
        def ask(c):
            r = c.execute("SELECT value FROM meta WHERE key=?", (INFO,)).fetchone()
            return json.loads(r[0]) if r else {}, c.execute(
                "SELECT path, size FROM photos WHERE status='ok' ORDER BY RANDOM() LIMIT 100").fetchall()
        said, some = _look(copy, ask)
    except (sqlite3.Error, ValueError):
        return False
    if said and said.get("volume_id") != info.get("volume_id"):
        return False

    def there(path: str, size: int) -> bool:
        try:
            return os.path.getsize(os.path.join(drive_root, *path.split("/"))) == size
        except OSError:
            return False

    return len(some) >= 5 and sum(there(*x) for x in some) >= 0.95 * len(some)


def _earlier(drive_root: str, lib_dir: str) -> list[str]:
    return _aside(lib_dir) + _found(drive_root, lib_dir) + _spares(drive_root, lib_dir)


def _touched(c) -> bool:
    """Did anybody (or the app, on their behalf) do more in this catalog than look for photos?"""
    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    asks = ["SELECT 1 FROM photo_tags WHERE source!='file' LIMIT 1",
            "SELECT 1 FROM events WHERE status!='untagged' OR source!='auto' OR name IS NOT NULL LIMIT 1",
            "SELECT 1 FROM photos WHERE status='archived' OR date_source IN ('user','claude') OR IFNULL(priority,0)!=0"
            " OR IFNULL(view_turns,0)!=0 OR IFNULL(blur_ok,0)!=0 LIMIT 1",
            "SELECT 1 FROM people WHERE birth_date IS NOT NULL OR aliases IS NOT NULL OR notes IS NOT NULL LIMIT 1"]
    asks += [f"SELECT 1 FROM {t} LIMIT 1" for t in ("file_changes", "date_fixes", "crops", "deleted_files", "person_links", "vault_wipe",
                                                    "merge_runs", "dupe_keep_all", "transcript_segments", "enhanced") if t in have]
    asks += [f"SELECT 1 FROM {t} WHERE person_source='user' OR status!='ok' LIMIT 1" for t in ("faces",) if t in have]
    from . import labels

    asks.append(f"SELECT 1 FROM meta WHERE key IN ('{labels.KEY}','{labels.CHECKED}') AND value NOT IN ('', '{{}}', '[]') LIMIT 1")
    return any(c.execute(q).fetchone() for q in asks)


def _add_current(made: str, db: str) -> None:
    """Photos the new catalog read already, and what was imported since, go along."""
    c = sqlite3.connect(made)
    try:
        c.execute("ATTACH DATABASE ? AS cur", (db,))
        cols = lambda s, t: [r[1] for r in c.execute(f"PRAGMA {s}.table_info({t})")]  # noqa: E731
        both = [x for x in cols("main", "photos") if x in cols("cur", "photos") and x not in ("id", "event_id")]
        names = ", ".join(both)
        c.execute(f"INSERT OR IGNORE INTO main.photos({names}) SELECT {names} FROM cur.photos ORDER BY id")
        c.execute("INSERT OR IGNORE INTO main.tags(grp, name) SELECT grp, name FROM cur.tags")
        c.execute("INSERT OR IGNORE INTO main.photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                  " SELECT mp.id, mt.id, pt.source, pt.confidence, pt.status, pt.note, pt.updated_at FROM cur.photo_tags pt"
                  " JOIN cur.photos cp ON cp.id=pt.photo_id JOIN cur.tags ct ON ct.id=pt.tag_id"
                  " JOIN main.photos mp ON mp.path=cp.path JOIN main.tags mt ON mt.grp=ct.grp AND mt.name=ct.name")
        c.execute("INSERT OR IGNORE INTO main.people(name) SELECT name FROM cur.people")
        c.execute("INSERT INTO main.stories(target, target_key, title, body, author, created_at, updated_at)"
                  " SELECT target, target_key, title, body, author, created_at, updated_at FROM cur.stories s WHERE target!='event' AND NOT EXISTS"
                  " (SELECT 1 FROM main.stories m WHERE m.target=s.target AND m.target_key=s.target_key AND m.body=s.body)")
        for (t, sql) in c.execute("SELECT name, sql FROM cur.sqlite_master WHERE type='table' AND name IN ('phone_imports','to_sort')").fetchall():
            if not cols("main", t):
                c.execute(sql)
            same = ", ".join(x for x in cols("main", t) if x in cols("cur", t))
            c.execute(f"INSERT OR IGNORE INTO main.{t}({same}) SELECT {same} FROM cur.{t}")
        c.execute(f"INSERT OR REPLACE INTO main.meta(key, value) SELECT key, value FROM cur.meta WHERE key IN ({','.join('?' * len(KEEP_CURRENT))})",
                  KEEP_CURRENT)
        c.commit()
    finally:
        c.close()


def _name(p: str) -> str:
    """A file set aside keeps its name; pieces from two repairs can have the same one."""
    return f"{os.path.basename(p)}:{os.path.getsize(p)}"


def _mark_tried(drive_root: str, lib_dir: str) -> None:
    db = os.path.join(lib_dir, "catalog.sqlite")
    c = sqlite3.connect(db, timeout=10)
    try:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (TRIED, json.dumps([_name(p) for p in _earlier(drive_root, lib_dir)])))
        c.commit()
    finally:
        c.close()


def _look(db: str, ask):
    c = sqlite3.connect(db, timeout=10)
    try:
        return ask(c)
    finally:
        c.close()


def waiting(drive_root: str, lib_dir: str) -> list[str]:
    """Earlier catalogs worth reading: nobody looked at them, and nothing in the current one could be lost. Quick."""
    db = os.path.join(lib_dir, "catalog.sqlite")
    if not os.path.isfile(db) or not os.path.getsize(db):
        return _earlier(drive_root, lib_dir)

    def ask(c):
        if _touched(c):  # nearly every library: nothing else is looked at then
            return []
        r = c.execute("SELECT value FROM meta WHERE key=?", (TRIED,)).fetchone()
        tried = set(json.loads(r[0])) if r else set()
        return [p for p in _earlier(drive_root, lib_dir) if _name(p) not in tried]

    try:
        return _look(db, ask)
    except (sqlite3.Error, ValueError, OSError):
        return []


def adopt(drive_root: str, lib_dir: str) -> int:
    """Take back what an earlier catalog of this library knows. Nothing may have the current one open.
    Returns how many photos and videos came back that the current one didn't know."""
    db = os.path.join(lib_dir, "catalog.sqlite")
    old = waiting(drive_root, lib_dir)
    if not old:
        return 0
    current = os.path.isfile(db) and os.path.getsize(db) > 0
    count = "SELECT COUNT(*) FROM photos WHERE kind!='document'"
    before = _look(db, lambda c: c.execute(count).fetchone()[0]) if current else 0
    best, most = None, 0
    size = max(os.path.getsize(p) for p in old)
    work = _work(lib_dir, size * 2)
    try:
        for n, p in enumerate(old[:3]):
            made = salvage(p, os.path.join(work, str(n)))
            k = _look(made, lambda c: c.execute(count).fetchone()[0]) if made else 0
            if k > most:
                best, most = made, k
        if not best:
            if current:
                _mark_tried(drive_root, lib_dir)
            return 0
        if current:
            _add_current(best, db)
        n = _look(best, lambda c: c.execute(count).fetchone()[0])
        _finish(best, drive_root, lib_dir)
        _in_place(lib_dir, best, "replaced")
        _mark_tried(drive_root, lib_dir)
        return n - before
    finally:
        _wipe(work)


# --------------------------------------------------------------------------- library.json
def remember_marker(lib: Library) -> None:
    said = json.dumps(lib.info, sort_keys=True)
    if lib.info.get("id") and lib.meta_get(INFO) != said:
        lib.meta_set(INFO, said)


def mend_marker(d: dict) -> None:
    """library.json is gone or unreadable: write it again from what the catalog remembers, or else as for a new library."""
    marker = os.path.join(d["library"], drives.MARKER)
    if (paths.read_json(marker, {}) or {}).get("id"):
        return
    info = {}
    try:
        db = os.path.join(d["library"], "catalog.sqlite")
        if os.path.isfile(db) and os.path.getsize(db):
            r = _look(db, lambda c: c.execute("SELECT value FROM meta WHERE key=?", (INFO,)).fetchone())
            info = json.loads(r[0]) if r else {}
    except (sqlite3.Error, ValueError):
        pass
    if not info.get("id"):
        on = "drive" if os.path.normcase(d["library"]).startswith(os.path.normcase(d["root"])) else "computer"
        info = {"app": "Kinshelf", "id": str(uuid.uuid4()), "name": drives.library_name(d["label"]), "created": now(),
                "version": catalog.SCHEMA_VERSION, "volume_id": d["volume_id"], "stored_on": on}
    paths.write_json(marker, info)
    d["library_info"] = info
