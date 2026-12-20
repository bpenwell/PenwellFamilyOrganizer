"""Write dates the family fixed in the app into the photo files themselves.

The app saves a fixed date in the catalog at once. It also remembers the fix in `date_fixes` so
it can later be written to the file, as one batch the family previews and applies:
  * JPEG / WebP: DateTimeOriginal, DateTimeDigitized and DateTime are written into the EXIF block
    without re-compressing the picture (piexif swaps the metadata segment only)
  * a file name that holds a date (IMG_20090704_153012.jpg, 2009-07-04 party.jpg) gets the new date
  * other types (PNG, HEIC, videos) keep the date in the catalog only; their name is still fixed
Before anything is changed, the original is copied to _PhotoLibrary/backups/<run>/ and an undo file
is written to _PhotoLibrary/plans/. `undo(run)` puts every file back.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime

from .catalog import Library, now

EXIF_TYPES = {".jpg", ".jpeg", ".jpe", ".webp"}

# a date inside a file name: 20090704, 2009-07-04, 2009_07_04, 2009.07.04 (optionally followed by a time)
NAME_DATE = re.compile(
    r"(?<!\d)(19[5-9]\d|20[0-4]\d)([-_.]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])"
    r"(?:([-_ T]?)([01]\d|2[0-3])([-_.:]?)([0-5]\d)\7([0-5]\d))?(?!\d)"
)


def ensure_schema(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS date_fixes (photo_id INTEGER PRIMARY KEY, taken_at TEXT, fixed_at TEXT)")


def remember(lib: Library, pids: list[int]) -> None:
    """Called whenever a family member sets a date in the app."""
    c = lib.conn()
    ensure_schema(c)
    for pid in pids:
        r = c.execute("SELECT taken_at FROM photos WHERE id=?", (pid,)).fetchone()
        if r and r["taken_at"]:
            c.execute("INSERT OR REPLACE INTO date_fixes VALUES (?,?,?)", (pid, r["taken_at"], now()))


def new_name(filename: str, taken_at: str) -> str | None:
    """The file name with its date (and time, if it has one) replaced, or None if it holds no date."""
    stem, ext = os.path.splitext(filename)
    m = NAME_DATE.search(stem)
    if not m:
        return None
    dt = datetime.fromisoformat(taken_at[:19])
    sep = m.group(2)
    rep = f"{dt:%Y}{sep}{dt:%m}{sep}{dt:%d}"
    if m.group(6):
        tsep = m.group(7)
        rep += f"{m.group(5)}{dt:%H}{tsep}{dt:%M}{tsep}{dt:%S}"
    out = stem[:m.start()] + rep + stem[m.end():] + ext
    return out if out != filename else None


def _exif_date(path: str) -> str | None:
    try:
        import piexif

        d = piexif.load(path)
        v = d.get("Exif", {}).get(piexif.ExifIFD.DateTimeOriginal)
        return v.decode("ascii", "replace") if v else None
    except Exception:
        return None


def plan(lib: Library) -> dict:
    c = lib.conn()
    ensure_schema(c)
    rows = c.execute(
        "SELECT f.photo_id, f.taken_at, p.path, p.folder, p.filename, p.ext, p.kind FROM date_fixes f"
        " JOIN photos p ON p.id=f.photo_id WHERE p.status NOT IN ('missing','archived') ORDER BY p.path"
    ).fetchall()
    items = []
    taken = set()
    for r in rows:
        exif = r["ext"] in EXIF_TYPES
        nm = new_name(r["filename"], r["taken_at"])
        if nm:
            target = f"{r['folder']}/{nm}" if r["folder"] else nm
            n = 1
            while target in taken or (os.path.exists(lib.abs_path(target)) and target != r["path"]):
                stem, ext = os.path.splitext(nm)
                cand = f"{stem} ({n}){ext}"
                target = f"{r['folder']}/{cand}" if r["folder"] else cand
                n += 1
            taken.add(target)
            nm = target.rsplit("/", 1)[-1]
        items.append({
            "id": r["photo_id"], "path": r["path"], "taken_at": r["taken_at"],
            "write_date": exif, "current_file_date": _exif_date(lib.abs_path(r["path"])) if exif else None,
            "new_filename": nm,
            "note": None if exif else "This file type has no date field the app can write; the catalog keeps the date.",
        })
    return {"items": items, "count": len(items),
            "writes": sum(1 for i in items if i["write_date"]), "renames": sum(1 for i in items if i["new_filename"])}


def _write_exif(path: str, taken_at: str, orig: dict | None = None) -> None:
    import piexif

    stamp = datetime.fromisoformat(taken_at[:19]).strftime("%Y:%m:%d %H:%M:%S").encode()
    try:
        d = piexif.load(path)
    except Exception:
        d = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
    d.setdefault("0th", {})[piexif.ImageIFD.DateTime] = stamp
    d.setdefault("Exif", {})[piexif.ExifIFD.DateTimeOriginal] = stamp
    d["Exif"][piexif.ExifIFD.DateTimeDigitized] = stamp
    if orig:  # the original's name and picture fingerprint travel inside the file, for linking drives later
        d["0th"].setdefault(piexif.ImageIFD.DocumentName, str(orig.get("orig_path") or "").encode("utf-8", "replace"))
        if orig.get("content_key"):
            d["Exif"].setdefault(piexif.ExifIFD.ImageUniqueID, str(orig["content_key"]).encode("ascii"))
    try:
        blob = piexif.dump(d)
    except Exception:  # odd maker notes or thumbnails can't be re-encoded: drop just those
        d["Exif"].pop(piexif.ExifIFD.MakerNote, None)
        d["thumbnail"], d["1st"] = None, {}
        blob = piexif.dump(d)
    piexif.insert(blob, path)


def apply(lib: Library) -> dict:
    """Write every pending fix. Returns the run id (for undo) and what happened."""
    if (lib.info or {}).get("stored_on") == "computer":
        raise PermissionError("This library keeps its catalog on this computer so the drive is never written to.")
    p = plan(lib)
    c = lib.conn()
    run = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_root = os.path.join(lib.lib_dir, "backups", f"dates-{run}")
    undo = {"run": run, "kind": "date-fix", "made": now(), "files": []}
    done, errors = 0, []
    for it in p["items"]:
        src = lib.abs_path(it["path"])
        if not os.path.isfile(src):
            errors.append({"path": it["path"], "error": "File not found."})
            continue
        backup = os.path.join(backup_root, *it["path"].split("/"))
        try:
            os.makedirs(os.path.dirname(backup), exist_ok=True)
            shutil.copy2(src, backup)
            from . import lineage

            reason = "date-write" + ("+rename" if it["new_filename"] else "")
            orig = lineage.record(lib, it["id"], reason, commit=False)
            if it["write_date"]:
                _write_exif(src, it["taken_at"], orig)
            new_rel = it["path"]
            if it["new_filename"]:
                folder = it["path"].rsplit("/", 1)[0] if "/" in it["path"] else ""
                new_rel = f"{folder}/{it['new_filename']}" if folder else it["new_filename"]
                os.replace(src, lib.abs_path(new_rel))
        except Exception as e:
            c.rollback()  # forget the half-done record for this file
            # put this one back as it was
            try:
                if os.path.exists(backup):
                    shutil.copy2(backup, src)
            except OSError:
                pass
            errors.append({"path": it["path"], "error": str(e)})
            continue
        from .dupes import content_key
        from .scanner import quick_hash

        dst = lib.abs_path(new_rel)
        st = os.stat(dst)
        folder, filename = (new_rel.rsplit("/", 1) if "/" in new_rel else ("", new_rel))
        # the bytes changed, so the file fingerprints change; content_key (the picture) does not
        c.execute("UPDATE photos SET path=?, folder=?, filename=?, size=?, mtime=?, quick_hash=?, sha1=NULL,"
                  " content_key=COALESCE(content_key, ?) WHERE id=?",
                  (new_rel, folder, filename, st.st_size, st.st_mtime, quick_hash(dst, st.st_size),
                   content_key(dst), it["id"]))
        if new_rel != it["path"]:
            c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (new_rel, it["path"]))
        lineage.after(lib, it["id"], commit=False)
        c.execute("DELETE FROM date_fixes WHERE photo_id=?", (it["id"],))
        c.commit()
        undo["files"].append({"id": it["id"], "old_path": it["path"], "new_path": new_rel,
                              "backup": os.path.relpath(backup, lib.lib_dir).replace(os.sep, "/")})
        done += 1
    plans = os.path.join(lib.lib_dir, "plans")
    os.makedirs(plans, exist_ok=True)
    with open(os.path.join(plans, f"undo-dates-{run}.json"), "w", encoding="utf-8") as f:
        json.dump(undo, f, indent=1)
    return {"run": run, "done": done, "errors": errors, "backup_folder": os.path.relpath(backup_root, lib.drive_root)}


def runs(lib: Library) -> list[dict]:
    d = os.path.join(lib.lib_dir, "plans")
    out = []
    if os.path.isdir(d):
        for n in sorted(os.listdir(d), reverse=True):
            if n.startswith("undo-dates-") and n.endswith(".json"):
                try:
                    u = json.load(open(os.path.join(d, n), encoding="utf-8"))
                except Exception:
                    continue
                if not u.get("undone"):
                    out.append({"run": u["run"], "made": u.get("made"), "files": len(u.get("files", []))})
    return out


def undo(lib: Library, run: str) -> dict:
    """Put the files of one run back exactly as they were (from the backups)."""
    if not re.fullmatch(r"\d{8}-\d{6}", run or ""):
        raise ValueError("Unknown run.")
    path = os.path.join(lib.lib_dir, "plans", f"undo-dates-{run}.json")
    u = json.load(open(path, encoding="utf-8"))
    c = lib.conn()
    done, errors = 0, []
    for f in u["files"]:
        backup = os.path.join(lib.lib_dir, *f["backup"].split("/"))
        cur, old = lib.abs_path(f["new_path"]), lib.abs_path(f["old_path"])
        try:
            if f["new_path"] != f["old_path"] and os.path.exists(old):
                raise FileExistsError("Another file now has the original name.")
            from . import lineage

            lineage.record(lib, f["id"], "undo-date-write", f["old_path"], commit=False)
            shutil.copy2(backup, old)
            if f["new_path"] != f["old_path"] and os.path.exists(cur):
                os.remove(cur)
        except Exception as e:
            errors.append({"path": f["old_path"], "error": str(e)})
            continue
        from .scanner import quick_hash

        st = os.stat(old)
        folder, filename = (f["old_path"].rsplit("/", 1) if "/" in f["old_path"] else ("", f["old_path"]))
        c.execute("UPDATE photos SET path=?, folder=?, filename=?, size=?, mtime=?, quick_hash=? WHERE id=?",
                  (f["old_path"], folder, filename, st.st_size, st.st_mtime, quick_hash(old, st.st_size), f["id"]))
        c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (f["old_path"], f["new_path"]))
        lineage.after(lib, f["id"], commit=False)
        ensure_schema(c)
        r = c.execute("SELECT taken_at FROM photos WHERE id=?", (f["id"],)).fetchone()
        if r:  # the catalog keeps the fixed date; it can be written again later
            c.execute("INSERT OR REPLACE INTO date_fixes VALUES (?,?,?)", (f["id"], r["taken_at"], now()))
        c.commit()
        done += 1
    u["undone"] = now()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(u, fh, indent=1)
    return {"restored": done, "errors": errors}
