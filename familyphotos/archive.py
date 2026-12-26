"""Archive: photos set aside instead of deleted, in _PhotoLibrary/Archive on the same drive.

The family asked for this (2.1): from any review in Manage they can either archive photos or delete them
for good. Archiving moves the file into the library folder's Archive sub-folder, keeping its folders
underneath (`_PhotoLibrary/Archive/<where it was>`), so it is easy to find and nothing is lost:

* the photo keeps its catalog row, tags, faces, people and look fingerprint; `photos.status` becomes
  'archived', `archived_from` keeps the path it came from and `archived_at` when.
* `lineage.record` notes the move first (reason "archive"), so the photo still links back to its
  untouched original on the master drive.
* archived photos are left out of searches, the Photos views, events, people and every count. They still
  show up in the viewer's Similar photos (marked as archived), and on the Archive tab, which can put them back
  where they were or delete them for good. Duplicates never lists them.

Files that older versions moved to _PhotoLibrary/Deleted (`deleted_files`) can be moved into the Archive
in one go (`adopt_deleted`), so there is one place for everything set aside.

Archiving and restoring run as a `dupes.Deleter` job (pause, stop, progress) and commit after every photo.
"""
from __future__ import annotations

import json
import os
import shutil
import sys

from . import diag, livephotos, safety
from .catalog import Library, now

FOLDER = "Archive"


class CantArchive(Exception):
    pass


def ensure_schema(c) -> None:
    cols = {r[1] for r in c.execute("PRAGMA table_info(photos)")}
    if "archived_from" not in cols:
        c.execute("ALTER TABLE photos ADD COLUMN archived_from TEXT")
    if "archived_at" not in cols:
        c.execute("ALTER TABLE photos ADD COLUMN archived_at TEXT")
    c.execute("CREATE INDEX IF NOT EXISTS ix_photos_archived ON photos(archived_at) WHERE status='archived'")
    c.commit()


def _lib_rel(lib: Library) -> str:
    """The library folder, relative to the drive root (photo paths are relative to the drive root)."""
    if (lib.info or {}).get("stored_on") == "computer":
        raise CantArchive("This drive was set up so nothing on it is ever changed. "
                          "Photos on it can't be archived from the app.")
    rel = os.path.relpath(lib.lib_dir, lib.drive_root).replace(os.sep, "/")
    if rel.startswith("..") or os.path.isabs(rel):
        raise CantArchive("The library folder isn't on the photos' drive, so photos can't be archived into it.")
    return rel


def archive_rel(lib: Library) -> str:
    return f"{_lib_rel(lib)}/{FOLDER}"


def _free_slot(lib: Library, rel: str) -> str:
    """rel, or 'name (2).jpg', 'name (3).jpg', ... if something is already there."""
    if not os.path.exists(lib.abs_path(rel)):
        return rel
    stem, ext = os.path.splitext(rel)
    n = 2
    while os.path.exists(lib.abs_path(f"{stem} ({n}){ext}")):
        n += 1
    return f"{stem} ({n}){ext}"


MAX_PATH = 259 if sys.platform == "win32" else 4000  # longer ones fail on Windows, with a message about a missing file


def _place(lib: Library, base: str, r) -> str | None:
    """Where this photo goes in the Archive: under the folders it was in, or, when that gets too long for Windows, in a short
    folder of its own (`archived_from` knows where it belongs). None: even that is too long."""
    room = MAX_PATH - len(os.path.abspath(lib.drive_root).rstrip("\\/")) - 1
    for rel in (r["path"], f"Long names/{r['id']}/{r['filename']}"):
        dst = _free_slot(lib, f"{base}/{rel}")
        if len(dst) <= room:
            return dst
    return None


def _split(rel: str) -> tuple[str, str]:
    return tuple(rel.rsplit("/", 1)) if "/" in rel else ("", rel)  # type: ignore[return-value]


def _recount(c, event_id) -> None:
    if event_id:
        c.execute("UPDATE events SET photo_count=(SELECT COUNT(*) FROM photos WHERE event_id=?"
                  " AND status NOT IN ('missing','archived')) WHERE id=?", (event_id, event_id))


def archive_files(lib: Library, ids: list[int], keep_id: int | None = None, job=None, is_outside=None) -> dict:
    """Move these photos into the Archive. With keep_id, their tags, stories and best date are copied to
    that photo first (like a delete), so the photo kept has everything."""
    from . import labels, lineage
    from .dupes import _merge_into, keeper_problem, scope_problem, set_problem

    is_outside = is_outside or labels.outside(lib)
    base = archive_rel(lib)
    c = lib.conn()
    ensure_schema(c)
    done, errors, size = 0, [], 0
    for pid in ids:
        if pid == keep_id:
            continue
        if job is not None and not job.checkpoint():
            break
        r = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
        if not r or r["status"] == "archived":
            if job is not None:
                job.progress(job.done + 1)
            continue
        dst = _place(lib, base, r)
        if dst is None:
            errors.append({"path": r["path"], "error": "Its name is too long for the Archive on this drive. Give the file a shorter name first."})
            if job is not None:
                job.progress(job.done + 1)
            continue
        src_abs, dst_abs = lib.abs_path(r["path"]), lib.abs_path(dst)
        if not os.path.exists(src_abs):
            errors.append({"path": r["path"], "error": "The file isn't on the drive any more."})
            if job is not None:
                job.progress(job.done + 1)
            continue
        why = keeper_problem(lib, keep_id, r["path"], c) if keep_id else None  # never set aside the only copy left
        why = scope_problem(is_outside, r, keep_id, c) or set_problem(r["folder"] or "", "archived") or why
        if why:
            errors.append({"path": r["path"], "error": why})
            if job is not None:
                job.progress(job.done + 1)
            continue
        comps = livephotos.companions(lib, r["path"], c)  # a Live Photo's clip and edit files go along
        lineage.record(lib, pid, "archive" + (f" (kept {keep_id})" if keep_id else ""), dst)  # saved first: `finish_moves` reads it
        noted = lineage.last_change(c, pid)
        try:
            os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
            safety.move_new(src_abs, dst_abs)
        except OSError as e:
            c.rollback()
            lineage.unrecord(lib, noted)
            errors.append({"path": r["path"], "error": diag.plain(e)})
            if job is not None:
                job.progress(job.done + 1)
            continue
        livephotos.move_with(lib, comps, r["path"], dst)
        if keep_id:
            _merge_into(c, pid, keep_id)  # also hands this photo's stories to the one kept
        else:
            c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (dst, r["path"]))
        folder, filename = _split(dst)
        c.execute("UPDATE photos SET path=?, folder=?, filename=?, status='archived', archived_from=?, archived_at=?"
                  " WHERE id=?", (dst, folder, filename, r["path"], now(), pid))
        _recount(c, r["event_id"])
        c.commit()  # one photo at a time: never hold the catalog's write lock across the batch
        done += 1
        size += r["size"] or 0
        if job is not None:
            job.progress(job.done + 1, detail=r["filename"])
    return {"archived": done, "bytes": size, "errors": errors}


def restore_files(lib: Library, ids: list[int], job=None) -> dict:
    """Put archived photos back where they were, with everything they had."""
    from . import discs, lineage

    _lib_rel(lib)
    c = lib.conn()
    ensure_schema(c)
    done, errors = 0, []
    for pid in ids:
        if job is not None and not job.checkpoint():
            break
        r = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
        if not r or r["status"] != "archived" or not r["archived_from"]:
            if job is not None:
                job.progress(job.done + 1)
            continue
        orig = r["archived_from"]
        src_abs, dst_abs = lib.abs_path(r["path"]), lib.abs_path(orig)
        try:
            whole = discs.put_back(lib, r)  # a DVD comes back in one piece, with its menus
        except OSError as e:
            errors.append({"path": orig, "error": diag.plain(e)})
            if job is not None:
                job.progress(job.done + 1)
            continue
        if whole:
            done += whole
            if job is not None:
                job.progress(job.done + 1, detail=r["filename"])
            continue

        def fail(msg):
            errors.append({"path": orig, "error": msg})
            if job is not None:
                job.progress(job.done + 1)

        if os.path.exists(dst_abs) or c.execute("SELECT 1 FROM photos WHERE path=? AND id!=?", (orig, pid)).fetchone():
            fail("Another file is in its place already.")
            continue
        if not os.path.exists(src_abs):
            fail("The archived file isn't in the Archive folder any more.")
            continue
        comps = livephotos.companions(lib, r["path"], c, shared=True)
        lineage.record(lib, pid, "restore from archive", orig)
        noted = lineage.last_change(c, pid)
        try:
            os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
            safety.move_new(src_abs, dst_abs)
        except OSError as e:
            c.rollback()
            lineage.unrecord(lib, noted)
            fail(diag.plain(e))
            continue
        livephotos.move_with(lib, comps, r["path"], orig)
        folder, filename = _split(orig)
        c.execute("UPDATE photos SET path=?, folder=?, filename=?, status='ok', archived_from=NULL, archived_at=NULL"
                  " WHERE id=?", (orig, folder, filename, pid))
        c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (orig, r["path"]))
        _recount(c, r["event_id"])
        c.commit()
        done += 1
        if job is not None:
            job.progress(job.done + 1, detail=filename)
    return {"restored": done, "errors": errors}


def finish_moves(lib: Library) -> int:
    """The app stopped between moving a file (into the Archive or back) and noting it: the catalog still has the old place.
    The move was written down first, so the photo is found again. Runs when a library opens."""
    from . import lineage

    c = lib.conn()
    ensure_schema(c)
    lineage.ensure_schema(c)
    n = 0
    for r in c.execute("SELECT p.id, p.path, p.status, p.event_id, f.from_path, f.to_path, f.reason FROM file_changes f JOIN photos p ON p.id=f.photo_id"
                       " WHERE f.id=(SELECT MAX(id) FROM file_changes WHERE photo_id=p.id) AND f.from_path=p.path"
                       " AND f.to_path!=p.path AND f.to_path!='' AND (f.reason LIKE 'archive%' OR f.reason='restore from archive')").fetchall():
        old, new = r["from_path"], r["to_path"]
        into = r["reason"].startswith("archive")
        if into == (r["status"] == "archived") or os.path.lexists(lib.abs_path(old)) or not os.path.isfile(lib.abs_path(new)) \
                or c.execute("SELECT 1 FROM photos WHERE path=?", (new,)).fetchone():
            continue
        livephotos.move_with(lib, livephotos.companions(lib, old, c), old, new)
        folder, filename = _split(new)
        c.execute("UPDATE photos SET path=?, folder=?, filename=?, status=?, archived_from=?, archived_at=? WHERE id=?",
                  (new, folder, filename, "archived" if into else "ok", old if into else None, now() if into else None, r["id"]))
        c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (new, old))
        _recount(c, r["event_id"])
        c.commit()
        n += 1
    return n


SORTS = {"newest": "archived_at DESC, id DESC", "oldest": "archived_at, id", "taken": "taken_at DESC, id DESC",
         "biggest": "size DESC, id"}


def listing(lib: Library, offset: int = 0, limit: int = 60, sort: str = "newest", ids_only: bool = False, leaving=()) -> dict:
    """One page of the Archive. `leaving`: photos being deleted or put back right now, which are left out."""
    from .search import not_leaving

    c = lib.conn()
    ensure_schema(c)
    here, args = not_leaving(leaving)
    here = f"p.status='archived' AND {here}"
    if ids_only:
        return {"ids": [r[0] for r in c.execute(f"SELECT p.id FROM photos p WHERE {here}", args)]}
    n, size = c.execute(f"SELECT COUNT(*), COALESCE(SUM(p.size),0) FROM photos p WHERE {here}", args).fetchone()
    rows = c.execute(
        "SELECT id, path, filename, kind, thumb, taken_at, date_source, width, height, size, archived_from, archived_at"
        f" FROM photos p WHERE {here} ORDER BY {SORTS.get(sort, SORTS['newest'])} LIMIT ? OFFSET ?",
        [*args, max(1, min(500, limit)), max(0, offset)]).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["archived"] = True
        items.append(d)
    out = {"items": items, "total": n, "bytes": size, "folder": None, "can_change": True, "old_deleted": 0}
    try:
        out["folder"] = archive_rel(lib)
    except CantArchive:
        out["can_change"] = False
    try:
        du = shutil.disk_usage(lib.drive_root)
        out["disk"] = {"free": du.free, "total": du.total, "used": du.used}
    except OSError:
        out["disk"] = None
    try:
        out["old_deleted"] = c.execute("SELECT COUNT(*) FROM deleted_files").fetchone()[0]
    except Exception:  # noqa: BLE001 - table made on first use
        pass
    return out


def adopt_deleted(lib: Library) -> dict:
    """Move what older versions put in _PhotoLibrary/Deleted into the Archive, as archived photos."""
    from . import lineage
    from .dupes import _row_back, ensure_schema as dupes_schema

    base = archive_rel(lib)
    c = lib.conn()
    dupes_schema(c)
    ensure_schema(c)
    moved, errors = 0, []
    for r in c.execute("SELECT * FROM deleted_files ORDER BY id").fetchall():
        src = os.path.join(lib.lib_dir, *r["trash_path"].split("/"))
        if not os.path.exists(src):
            errors.append({"path": r["orig_path"], "error": "The file isn't in the Deleted folder any more."})
            continue
        dst = _free_slot(lib, f"{base}/{r['orig_path']}")
        try:
            os.makedirs(os.path.dirname(lib.abs_path(dst)), exist_ok=True)
            safety.move_new(src, lib.abs_path(dst))
        except OSError as e:
            errors.append({"path": r["orig_path"], "error": diag.plain(e)})
            continue
        folder, filename = _split(dst)
        pid = _row_back(c, json.loads(r["row_json"]), r["tags_json"], path=dst, folder=folder, filename=filename,
                        status="archived", archived_from=r["orig_path"], archived_at=r["deleted_at"] or now())
        lineage.ensure_schema(c)
        c.execute("INSERT INTO file_changes (photo_id, reason, from_path, to_path, at) VALUES (?,?,?,?,?)",
                  (pid, "moved from Deleted to Archive", r["orig_path"], dst, now()))
        c.execute("DELETE FROM deleted_files WHERE id=?", (r["id"],))
        c.commit()
        moved += 1
    return {"moved": moved, "errors": errors}
