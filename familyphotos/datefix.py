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

import filecmp
import json
import os
import re
import shutil
from datetime import datetime

from . import diag, paths, safety, platforms
from .catalog import Library, now

EXIF_TYPES = {".jpg", ".jpeg", ".jpe", ".webp"}

# a date inside a file name: 20090704, 2009-07-04, 2009_07_04, 2009.07.04 (optionally followed by a time)
NAME_DATE = re.compile(
    r"(?<!\d)(19[5-9]\d|20[0-4]\d)([-_.]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])"
    r"(?:([-_ T]?)([01]\d|2[0-3])([-_.:]?)([0-5]\d)\7([0-5]\d))?(?!\d)"
)


def ensure_schema(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS date_fixes (photo_id INTEGER PRIMARY KEY, taken_at TEXT, fixed_at TEXT,"
              " prev_taken_at TEXT, prev_source TEXT, prev_more TEXT)")
    cols = {r[1] for r in c.execute("PRAGMA table_info(date_fixes)")}
    if "prev_source" not in cols:  # before 2.3 the date a fix replaced wasn't kept
        c.execute("ALTER TABLE date_fixes ADD COLUMN prev_taken_at TEXT")
        c.execute("ALTER TABLE date_fixes ADD COLUMN prev_source TEXT")
    if "prev_more" not in cols:
        c.execute("ALTER TABLE date_fixes ADD COLUMN prev_more TEXT")
    # the other days of a photo with more than one (an album page, a sheet of stills, a tape). Its main date is photos.taken_at
    c.execute("CREATE TABLE IF NOT EXISTS photo_dates (photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,"
              " day TEXT NOT NULL, PRIMARY KEY (photo_id, day)) WITHOUT ROWID")  # YYYY, YYYY-MM or YYYY-MM-DD
    c.execute("CREATE INDEX IF NOT EXISTS ix_photo_dates_day ON photo_dates(day)")


def other_days(c, pid: int) -> list[str]:
    return [r[0] for r in c.execute("SELECT day FROM photo_dates WHERE photo_id=? ORDER BY day", (pid,))]


def set_other_days(c, pid: int, days) -> None:
    c.execute("DELETE FROM photo_dates WHERE photo_id=?", (pid,))
    c.executemany("INSERT OR IGNORE INTO photo_dates(photo_id, day) VALUES (?,?)", [(pid, d) for d in days])


def before(lib: Library, pids: list[int]) -> dict[int, tuple]:
    """The dates these photos have now, taken just before a family member changes them (for Undo)."""
    c = lib.conn()
    out = {}
    for pid in pids:
        r = c.execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone()
        if r:
            out[pid] = (r["taken_at"], r["date_source"], ",".join(other_days(c, pid)) or None)
    return out


def remember(lib: Library, pids: list[int], prev: dict[int, tuple] | None = None) -> None:
    """Called whenever a family member sets a date in the app. `prev` (from `before`) is the date the
    photo had; a second fix of the same photo keeps the first one's, so Undo goes back to the original."""
    c = lib.conn()
    ensure_schema(c)
    prev = prev or {}
    for pid in pids:
        r = c.execute("SELECT taken_at FROM photos WHERE id=?", (pid,)).fetchone()
        if r and r["taken_at"]:
            old = prev.get(pid, (None, None))
            c.execute("INSERT INTO date_fixes (photo_id, taken_at, fixed_at, prev_taken_at, prev_source, prev_more) VALUES (?,?,?,?,?,?)"
                      " ON CONFLICT(photo_id) DO UPDATE SET taken_at=excluded.taken_at, fixed_at=excluded.fixed_at",
                      (pid, r["taken_at"], now(), old[0], old[1], old[2] if len(old) > 2 else None))


def forget(lib: Library, pids: list[int]) -> dict:
    """Undo fixed dates that haven't been written into the files yet: the photo gets back the date it had
    before the fix (or, for fixes made before 2.3, the date its file gives) and leaves the waiting list."""
    from . import metadata

    c = lib.conn()
    ensure_schema(c)
    done = 0
    for pid in pids:
        f = c.execute("SELECT f.prev_taken_at, f.prev_source, f.prev_more, p.path FROM date_fixes f JOIN photos p ON p.id=f.photo_id"
                      " WHERE f.photo_id=?", (pid,)).fetchone()
        if not f:
            continue
        taken, source = f["prev_taken_at"], f["prev_source"]
        if not source:
            try:
                info = metadata.read_metadata(lib.abs_path(f["path"]), f["path"])
                taken, source = info.get("taken_at"), info.get("date_source")
            except Exception:  # the file is gone or unreadable: keep the fixed date, just stop waiting
                taken = source = None
        if source:
            c.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=?", (taken, source, pid))
            set_other_days(c, pid, [d for d in (f["prev_more"] or "").split(",") if d])
        c.execute("DELETE FROM date_fixes WHERE photo_id=?", (pid,))
        done += 1
    c.commit()
    return {"undone": done}


MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"])}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9
SEASONS = {"spring": (4, None), "summer": (7, None), "fall": (10, None), "autumn": (10, None), "winter": (1, None),
           "christmas": (12, 25), "xmas": (12, 25), "halloween": (10, 31), "new year's eve": (12, 31),
           "new years eve": (12, 31), "new year's day": (1, 1), "new years day": (1, 1), "valentine's day": (2, 14),
           "valentines day": (2, 14), "fourth july": (7, 4)}


def _year(s: str) -> int:
    y = int(s)
    if len(s) == 2:  # 7/4/98 -> 1998, 7/4/05 -> 2005
        y += 2000 if y <= datetime.now().year % 100 else 1900
    return y


def parse_typed_date(text: str) -> str:
    """A date as a family member types it -> "YYYY", "YYYY-MM" or "YYYY-MM-DD". Raises ValueError.

    Takes 1987, 1987-07, 1987-07-04, 7/4/1987 (month first; 25/12/1987 works too), 7/1987, July 1987,
    Jul 4 1987, July 4th, 1987, 4 July 1987, Summer 1987 and Christmas 1987."""
    s = (text or "").strip().lower().replace(",", " ").replace("’", "'")
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s)
    s = re.sub(r"\bof\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    y = m = d = None
    for name, (mm, dd) in sorted(SEASONS.items(), key=lambda x: -len(x[0])):
        hit = re.fullmatch(rf"{re.escape(name)} (\d{{4}})|(\d{{4}}) {re.escape(name)}", s)
        if hit:
            y, m, d = int(hit.group(1) or hit.group(2)), mm, dd
            break
    if y is None:
        if re.fullmatch(r"\d{4}", s):
            y = int(s)
        elif hit := re.fullmatch(r"(\d{4})[-/. ](\d{1,2})(?:[-/. ](\d{1,2}))?", s):
            y, m, d = int(hit.group(1)), int(hit.group(2)), hit.group(3) and int(hit.group(3))
        elif hit := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})", s):
            a, b, y = int(hit.group(1)), int(hit.group(2)), _year(hit.group(3))
            m, d = (b, a) if a > 12 >= b else (a, b)
        elif hit := re.fullmatch(r"(\d{1,2})[-/.](\d{4})", s):
            m, y = int(hit.group(1)), int(hit.group(2))
        else:
            words = s.replace(".", " ").split()
            month_words = [w for w in words if w in MONTHS]
            nums = [w for w in words if w.isdigit()]
            if len(month_words) == 1 and len(month_words) + len(nums) == len(words) and nums:
                m = MONTHS[month_words[0]]
                years = [n for n in nums if len(n) == 4]
                days = [n for n in nums if len(n) <= 2]
                if len(years) == 1 and len(days) <= 1:
                    y, d = int(years[0]), days and int(days[0])
                elif not years and len(days) == 2:  # Jul 4 98
                    y, d = _year(days[1]), int(days[0])
    if y is None:
        raise ValueError("Type a date like 1987, July 1987, July 4 1987 or 7/4/1987.")
    if not 1826 <= y <= datetime.now().year + 1:
        raise ValueError(f"{y} doesn't look like the year of a photo.")
    if m is None:
        return f"{y:04d}"
    if not 1 <= m <= 12:
        raise ValueError("That month doesn't exist. Type a date like July 1987 or 7/4/1987.")
    if not d:
        return f"{y:04d}-{m:02d}"
    try:
        datetime(y, m, d)
    except ValueError:
        raise ValueError("That day doesn't exist in that month.")
    return f"{y:04d}-{m:02d}-{d:02d}"


def parse_typed_dates(text: str) -> list[str]:
    """Several dates in one go: "11/27/1999, 12/25/1999" or "Nov 27, 1999; Christmas 1999". The first one is the main date.
    Raises ValueError, naming the one that couldn't be read."""
    out: list[str] = []
    for part in re.split(r"[;\n&]|\band\b", text or "", flags=re.I):
        bits = [b.strip() for b in part.split(",") if b.strip()]
        while bits:
            one = bits.pop(0)
            if bits and re.fullmatch(r"\d{4}", bits[0]) and re.search(r"[a-z]", one, re.I) and not re.search(r"\d{4}", one):
                one += ", " + bits.pop(0)  # July 4, 1987
            try:
                d = parse_typed_date(one)
            except ValueError as e:
                raise ValueError(f"“{one}” couldn't be read. {e}" if out or bits else str(e)) from None
            if d not in out:
                out.append(d)
    if not out:
        return [parse_typed_date(text)]
    return out


def describe_typed(date: str) -> str:
    """"1987-07" -> "July 1987", for the dialog's "Saves as" line."""
    parts = [int(x) for x in date.split("-")]
    names = [k.capitalize() for k in list(MONTHS)[:12]]
    if len(parts) == 1:
        return str(parts[0])
    if len(parts) == 2:
        return f"{names[parts[1] - 1]} {parts[0]}"
    return f"{names[parts[1] - 1]} {parts[2]}, {parts[0]}"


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
    from . import labels

    c = lib.conn()
    ensure_schema(c)
    is_outside = labels.outside(lib)
    rows = c.execute(
        "SELECT f.photo_id, f.taken_at, f.prev_taken_at, f.prev_source, p.path, p.folder, p.filename, p.ext, p.kind,"
        " p.thumb FROM date_fixes f"
        " JOIN photos p ON p.id=f.photo_id WHERE p.status NOT IN ('missing','archived') ORDER BY p.path"
    ).fetchall()
    items = []
    taken = set()
    for r in rows:
        if is_outside(r["path"]):
            continue  # its folder isn't in the library: the date is remembered, the file isn't touched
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
            "id": r["photo_id"], "path": r["path"], "filename": r["filename"], "kind": r["kind"], "thumb": r["thumb"],
            "taken_at": r["taken_at"], "prev_taken_at": r["prev_taken_at"], "prev_source": r["prev_source"],
            "write_date": exif, "current_file_date": _exif_date(lib.abs_path(r["path"])) if exif else None,
            "new_filename": nm,
            "note": None if exif else "This kind of file can't hold a date. Hand-Down Drive remembers it instead.",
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


def _date_file(path: str, taken_at: str, orig: dict | None) -> None:
    """Write the date into a copy, check that the picture in it is the same, and only then let it take the file's place."""
    from .dupes import content_key

    tmp = path + ".dating" + os.path.splitext(path)[1]
    try:
        shutil.copy2(path, tmp)
        _write_exif(tmp, taken_at, orig)
        if content_key(tmp) != content_key(path):
            raise OSError("The picture didn't come out the same, so the file was left alone.")
        with open(tmp, "r+b") as f:
            platforms.to_drive(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


_RUNNING = ""  # the run being written now: not one to pick up


def apply(lib: Library) -> dict:
    """Write every pending fix. Returns the run id (for undo) and what happened."""
    global _RUNNING
    try:
        return _apply(lib)
    finally:
        _RUNNING = ""


def _apply(lib: Library) -> dict:
    if (lib.info or {}).get("stored_on") == "computer":
        raise PermissionError("This drive was set up so nothing on it is ever changed.")
    p = plan(lib)
    c = lib.conn()
    run = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_root = os.path.join(lib.lib_dir, "backups", f"dates-{run}")
    undo = {"run": run, "kind": "date-fix", "made": now(), "files": []}
    done, errors = 0, []
    plans = os.path.join(lib.lib_dir, "plans")
    journal = os.path.join(plans, f"undo-dates-{run}.jsonl")
    if not p["items"]:
        return {"run": run, "done": 0, "errors": [], "backup_folder": os.path.relpath(backup_root, lib.drive_root)}
    global _RUNNING
    _RUNNING = run
    log = safety.Journal(journal)  # if the app stops half way, `runs` still finds what to undo
    for it in p["items"]:
        src = lib.abs_path(it["path"])
        if not os.path.isfile(src):
            errors.append({"path": it["path"], "error": "The file isn't on the drive any more."})
            continue
        backup = os.path.join(backup_root, *it["path"].split("/"))
        try:
            os.makedirs(os.path.dirname(backup), exist_ok=True)
            safety.copy_checked(src, backup)
            from . import lineage, livephotos

            folder = it["path"].rsplit("/", 1)[0] if "/" in it["path"] else ""
            new_rel = "/".join(x for x in (folder, it["new_filename"] or it["path"].rsplit("/", 1)[-1]) if x)
            comps = livephotos.companions(lib, it["path"], c) if it["new_filename"] else []  # a Live Photo's clip is renamed with it
            entry = {"id": it["id"], "old_path": it["path"], "new_path": new_rel, "prev_taken_at": it["prev_taken_at"],
                     "prev_source": it["prev_source"], "backup": os.path.relpath(backup, lib.lib_dir).replace(os.sep, "/"),
                     "companions": [[x, livephotos.new_name(x, it["path"], new_rel)] for x in comps]}
            log.write(entry)

            reason = "date-write" + ("+rename" if it["new_filename"] else "")
            orig = lineage.record(lib, it["id"], reason, commit=False)
            if it["write_date"]:
                _date_file(src, it["taken_at"], orig)
            comps_moved = []
            if it["new_filename"]:
                safety.move_new(src, lib.abs_path(new_rel))
                comps_moved = livephotos.move_with(lib, comps, it["path"], new_rel)
        except Exception as e:
            c.rollback()  # forget the half-done record for this file
            # put this one back as it was
            try:
                if os.path.exists(backup) and os.path.exists(src) and not filecmp.cmp(backup, src, shallow=False):
                    safety.put_back(backup, src)
            except OSError:
                pass
            errors.append({"path": it["path"], "error": diag.plain(e)})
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
        undo["files"].append({**entry, "companions": comps_moved})
        done += 1
    log.close()
    paths.write_json(os.path.join(plans, f"undo-dates-{run}.json"), undo)
    os.remove(journal)
    return {"run": run, "done": done, "errors": errors, "backup_folder": os.path.relpath(backup_root, lib.drive_root)}


def _adopt(d: str) -> None:
    """A run the app didn't get to finish (closed, or the power went): its journal becomes an undo file like any other."""
    for n in os.listdir(d):
        if n.startswith("undo-dates-") and n.endswith(".jsonl") and not os.path.exists(os.path.join(d, n[:-1])):
            run = n[len("undo-dates-"):-len(".jsonl")]
            files = [x for x in safety.read_journal(os.path.join(d, n)) if x.get("id") and x.get("backup")]
            if files and run != _RUNNING:
                paths.write_json(os.path.join(d, n[:-1]), {"run": run, "kind": "date-fix", "made": now(), "cut_off": True, "files": files})


def runs(lib: Library) -> list[dict]:
    d = os.path.join(lib.lib_dir, "plans")
    if os.path.isdir(d):
        _adopt(d)
    out = []
    if os.path.isdir(d):
        for n in sorted(os.listdir(d), reverse=True):
            if n.startswith("undo-dates-") and n.endswith(".json"):
                try:
                    u = json.load(open(os.path.join(d, n), encoding="utf-8"))
                except Exception:
                    continue
                if not u.get("undone"):
                    out.append({"run": u["run"], "made": u.get("made"), "files": len(u.get("files", [])),
                                "ids": [f["id"] for f in u.get("files", [])[:24]]})
    c = lib.conn()
    for r in out[:5]:  # the page shows the last few runs with their photos
        r["photos"] = [dict(x) for x in c.execute(
            "SELECT id, thumb, filename, taken_at, kind FROM photos WHERE id IN (%s)" % ",".join("?" * len(r["ids"])), r["ids"])]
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
            row = c.execute("SELECT path FROM photos WHERE id=?", (f["id"],)).fetchone()
            # an app that stopped before the rename left the photo itself under its old name
            if f["new_path"] != f["old_path"] and os.path.exists(old) and (os.path.exists(cur) or not row or row[0] != f["old_path"]):
                raise FileExistsError("Another file now has the original name.")
            from . import lineage

            lineage.record(lib, f["id"], "undo-date-write", f["old_path"], commit=False)
            safety.put_back(backup, old)
            if f["new_path"] != f["old_path"] and os.path.exists(cur):
                os.remove(cur)
            if f.get("companions"):
                from . import livephotos

                livephotos.move_back(lib, f["companions"])
        except Exception as e:
            errors.append({"path": f["old_path"], "error": diag.plain(e)})
            continue
        from .scanner import quick_hash

        st = os.stat(old)
        folder, filename = (f["old_path"].rsplit("/", 1) if "/" in f["old_path"] else ("", f["old_path"]))
        c.execute("UPDATE photos SET path=?, folder=?, filename=?, size=?, mtime=?, quick_hash=?, sha1=NULL WHERE id=?",
                  (f["old_path"], folder, filename, st.st_size, st.st_mtime, quick_hash(old, st.st_size), f["id"]))
        c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (f["old_path"], f["new_path"]))
        lineage.after(lib, f["id"], commit=False)
        ensure_schema(c)
        r = c.execute("SELECT taken_at FROM photos WHERE id=?", (f["id"],)).fetchone()
        if r:  # the catalog keeps the fixed date; it can be written again later
            c.execute("INSERT OR REPLACE INTO date_fixes (photo_id, taken_at, fixed_at, prev_taken_at, prev_source)"
                  " VALUES (?,?,?,?,?)", (f["id"], r["taken_at"], now(), f.get("prev_taken_at"), f.get("prev_source")))
        c.commit()
        done += 1
    u["undone"] = now()
    paths.write_json(path, u)
    return {"restored": done, "errors": errors}
