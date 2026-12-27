"""Crop a photo by hand (scans with white borders, a scanner lid, a thumb in the corner).

A family member draws the crop in the viewer and confirms it; only then is the photo file itself replaced
by the cropped picture. Before that, the original is copied to _PhotoLibrary/backups/crop-<run>/ and an undo
file is written to _PhotoLibrary/plans/, so "Put the original back" can restore it exactly.

The crop box comes in as fractions (0..1) of the picture as it is shown, i.e. after the camera's rotation
flag is applied. The saved file is upright with its rotation flag reset, and keeps its other EXIF data
(dates, camera, GPS) and colour profile.

iPhone photos (HEIC) can be read but not written: every free HEIC writer is under a licence that doesn't fit
this app. A cropped or turned one is saved as a high-quality JPG beside where it was (IMG_1.HEIC becomes
IMG_1.jpg, or "IMG_1 (1).jpg" when that name is taken), and only then does the HEIC leave its folder; its
backup has been read back and checked first. It stays the same photo in the catalog, and "Put the original back"
brings the HEIC back.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from datetime import datetime

from PIL import Image, ImageOps

from . import diag, metadata, safety  # noqa: F401  (lets Pillow open HEIC photos from iPhones)
from .catalog import Library, now

try:  # where each photo came from, for matching an edited photo to its untouched master copy (lineage.py)
    from . import lineage
except ImportError:  # pragma: no cover - until lineage.py is in this build
    lineage = None

FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".jpe": "JPEG", ".png": "PNG", ".tif": "TIFF", ".tiff": "TIFF",
           ".webp": "WEBP", ".bmp": "BMP", ".heic": "JPEG", ".heif": "JPEG"}  # the format the change is saved in
TO_JPG = {".heic", ".heif"}  # can be read, not written: these become a JPG
MIN_SIDE = 16  # pixels; anything smaller is a slip of the mouse


class CantCrop(Exception):
    pass


def ensure_schema(c) -> None:
    # orig_* describe the file as it was before the crop, so the untouched copy on a master drive can be found later
    c.execute("CREATE TABLE IF NOT EXISTS crops (id INTEGER PRIMARY KEY, photo_id INTEGER, run TEXT, path TEXT,"
              " backup TEXT, box TEXT, made TEXT, undone INTEGER NOT NULL DEFAULT 0, orig_filename TEXT,"
              " orig_size INTEGER, orig_sha1 TEXT, orig_content_key TEXT, new_path TEXT)")
    if "new_path" not in {r[1] for r in c.execute("PRAGMA table_info(crops)")}:  # where the changed photo was saved
        c.execute("ALTER TABLE crops ADD COLUMN new_path TEXT")
    c.commit()


def _split(rel: str) -> tuple[str, str]:
    folder, _, name = rel.rpartition("/")
    return folder, name


def _free_path(lib: Library, c, folder: str, stem: str, ext: str) -> str:
    """folder/stem.ext, or "stem (1).ext" and so on when a file or a photo in the catalog has that name."""
    try:
        names = {n.lower() for n in os.listdir(lib.abs_path(folder) if folder else lib.drive_root)}
    except OSError:
        names = set()
    n = 0
    while True:
        name = f"{stem} ({n}){ext}" if n else stem + ext
        rel = f"{folder}/{name}" if folder else name
        if name.lower() not in names and not c.execute("SELECT 1 FROM photos WHERE path=? COLLATE NOCASE", (rel,)).fetchone():
            return rel
        n += 1


def _new_path(lib: Library, c, r) -> str:
    """Where the changed photo is saved: over itself, or as a JPG when its own format can't be written."""
    folder, name = _split(r["path"])
    stem, ext = os.path.splitext(name)
    if ext.lower() not in TO_JPG:
        return r["path"]
    if r["status"] == "archived":
        raise CantCrop("Put this photo back from the Archive first.")
    return _free_path(lib, c, folder, stem, ".jpg")


def _sha1(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for buf in iter(lambda: f.read(1 << 20), b""):
            h.update(buf)
    return h.hexdigest()


def _swap_in(lib: Library, c, r, tmp: str, new_rel: str):
    """The finished file `tmp` becomes this photo, under a new name of its own, and the old file goes away.
    Its stories and Live Photo clip follow. The caller has checked the backup. Returns the photo's new row."""
    from . import livephotos

    old_rel = r["path"]
    old_abs, new_abs = lib.abs_path(old_rel), lib.abs_path(new_rel)
    comps = livephotos.companions(lib, old_rel, c)
    try:
        # the catalog goes first: when it is busy, that shows before any file has changed
        _name_row(c, r["id"], new_rel)
        c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (new_rel, old_rel))
        if os.path.exists(new_abs):
            raise CantCrop("Another file with that name just appeared. Try again.")
        os.rename(tmp, new_abs)
        try:
            os.remove(old_abs)
        except OSError:
            os.remove(new_abs)
            raise
        livephotos.move_with(lib, comps, old_rel, new_rel)
        c.execute("UPDATE photos SET live=? WHERE id=?", (1 if livephotos.clip_of(lib, new_rel, c) else 0, r["id"]))
        c.commit()
    except BaseException:
        c.rollback()
        raise
    return c.execute("SELECT * FROM photos WHERE id=?", (r["id"],)).fetchone()


def _put_in_place(lib: Library, c, r, tmp: str, reason: str, orig_sha1: str, new_rel: str):
    """Replace the photo with its changed picture. Returns the photo's row afterwards."""
    src = lib.abs_path(r["path"])
    if new_rel != r["path"] and _sha1(src) != orig_sha1:  # the backup is about to be the only original
        raise CantCrop("The backup of the original didn't come out right, so nothing was changed. Try again.")
    if lineage:  # while the catalog row still describes the original
        lineage.record(lib, r["id"], reason, new_rel)
    if new_rel != r["path"]:
        return _swap_in(lib, c, r, tmp, new_rel)
    os.replace(tmp, src)  # the original is only replaced once the changed copy is fully written
    return r


def _exif_for(exif, fmt: str) -> bytes:
    """The EXIF data to save. A JPEG holds at most 64 KB of it, so an oversized camera maker's note is left out."""
    data = exif.tobytes()
    if fmt == "JPEG" and len(data) > 65000:
        exif.get_ifd(0x8769).pop(0x927C, None)
        data = exif.tobytes()
    return data


def _pixel_box(size: tuple[int, int], box) -> tuple[int, int, int, int]:
    try:
        x0, y0, x1, y1 = (float(v) for v in box)
    except (TypeError, ValueError):
        raise CantCrop("Draw the crop on the photo first.")
    x0, x1 = sorted((min(max(x0, 0.0), 1.0), min(max(x1, 0.0), 1.0)))
    y0, y1 = sorted((min(max(y0, 0.0), 1.0), min(max(y1, 0.0), 1.0)))
    w, h = size
    px = (round(x0 * w), round(y0 * h), round(x1 * w), round(y1 * h))
    if px[2] - px[0] < MIN_SIDE or px[3] - px[1] < MIN_SIDE:
        raise CantCrop("That crop is too small.")
    if px == (0, 0, w, h):
        raise CantCrop("The crop covers the whole photo, so there's nothing to change.")
    return px


def _save_cropped(src: str, dst: str, box) -> tuple[int, int]:
    ext = os.path.splitext(src)[1].lower()
    fmt = FORMATS.get(ext)
    if not fmt:
        raise CantCrop(f"The app can't crop {ext or 'these'} files. JPEG, HEIC, PNG, TIFF, WebP and BMP work.")
    with Image.open(src) as im:
        icc = im.info.get("icc_profile")
        exif = im.getexif()
        upright = ImageOps.exif_transpose(im)
        px = _pixel_box(upright.size, box)
        out = upright.crop(px)
        exif[0x0112] = 1  # the pixels are upright now
        kw = {}
        if icc:
            kw["icc_profile"] = icc
        if fmt in ("JPEG", "WEBP", "PNG", "TIFF"):
            kw["exif"] = _exif_for(exif, fmt)
        if fmt == "JPEG":
            if out.mode not in ("RGB", "L", "CMYK"):
                out = out.convert("RGB")
            kw.update(quality=95, optimize=True)
        elif fmt == "WEBP":
            kw.update(quality=95)
        out.save(dst, fmt, **kw)
        return out.size


def apply(lib: Library, pid: int, box) -> dict:
    """Replace the photo file with its cropped picture (after a backup). Returns what changed."""
    if (lib.info or {}).get("stored_on") == "computer":
        raise CantCrop("This drive was set up so nothing on it is ever changed. "
                       "Photos on it can't be cropped from the app.")
    from . import labels

    c = lib.conn()
    ensure_schema(c)
    r = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not r or r["kind"] != "photo":
        raise CantCrop("Only photos can be cropped.")
    if r["status"] != "archived" and labels.outside(lib)(r["path"]):
        raise CantCrop("This photo is in a folder that isn't part of your library, so its file was left alone.")
    src = lib.abs_path(r["path"])
    if not os.path.isfile(src):
        raise CantCrop("The file isn't on this drive any more.")
    after, width, height, backup_rel, _thumb = _change(lib, c, r, src, "crop", [float(v) for v in box],
                                                       lambda tmp: (*_save_cropped(src, tmp, box), 1))
    return {"cropped": True, "width": width, "height": height, "backup": backup_rel,
            "path": after["path"], "filename": after["filename"]}


# ------------------------------------------------------------------ the change itself, written down before it's made
_changing = threading.RLock()  # one at a time, and never while `finish_changes` looks at what was left
_FAILED = {"crop": "The photo couldn't be cropped. ", "rotate": "The photo couldn't be turned. "}


def _change(*args):
    with _changing:
        return _change_now(*args)


def _change_now(lib: Library, c, r, src: str, kind: str, box, save):
    """Back the photo up, make the changed picture beside it (`save`), write down what is about to happen, swap them, and note
    it. Cut off anywhere, `finish_changes` works out how far it got. Returns (the photo's row, width, height, backup, thumb)."""
    pid = r["id"]
    run = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + f"-{pid}"
    backup = os.path.join(lib.lib_dir, "backups", f"{kind}-{run}", *r["path"].split("/"))
    tmp = src + (".cropping" if kind == "crop" else ".rotating") + os.path.splitext(src)[1]
    os.makedirs(os.path.dirname(backup), exist_ok=True)
    safety.copy_checked(src, backup)
    note = None
    try:
        orig_sha1 = _sha1(backup)
        new_rel = _new_path(lib, c, r)
        note = {"run": run, "kind": kind, "made": now(), "state": "started", "files": [
            {"id": pid, "path": r["path"], "new_path": new_rel, "backup": os.path.relpath(backup, lib.lib_dir).replace(os.sep, "/"),
             "orig_sha1": orig_sha1, "orig_size": os.path.getsize(backup), "orig_content_key": r["content_key"],
             "new_sha1": None, "box": box, "orientation": 1}]}
        _write_note(lib, note)  # first without the picture, so a half-made one isn't left beside the photo for good
        width, height, orientation = save(tmp)
        with open(tmp, "r+b") as f:
            safety.to_disk(f)
        note["files"][0].update(new_sha1=_sha1(tmp), orientation=orientation)
        _write_note(lib, note)
        after = _put_in_place(lib, c, r, tmp, kind, orig_sha1, new_rel)
    except Exception as e:
        _discard(tmp, backup, src)
        if note and os.path.isfile(src):
            _drop_note(lib, note)
        if isinstance(e, CantCrop):
            raise
        raise CantCrop(_FAILED[kind] + diag.plain(e, "Try again. If it keeps happening, the file may be damaged."))
    thumb = _note_change(lib, c, after, note, width, height)
    return after, width, height, note["files"][0]["backup"], thumb


def _note_change(lib: Library, c, r, note: dict, width: int | None = None, height: int | None = None) -> str | None:
    """The file is changed: the catalog hears of it, and "Put the original back" shows. Returns the new preview's name."""
    n = note["files"][0]
    refresh_row(lib, r, width, height, n["orientation"])
    if lineage:
        lineage.after(lib, r["id"])
    c.execute("INSERT INTO crops (photo_id, run, path, backup, box, made, orig_filename, orig_size, orig_sha1,"
              " orig_content_key, new_path) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (r["id"], note["run"], n["path"], n["backup"], json.dumps(n["box"]), note["made"], _split(n["path"])[1],
               n["orig_size"], n["orig_sha1"], n["orig_content_key"], n["new_path"]))
    c.commit()
    if note["kind"] == "crop":
        from . import faces

        faces.file_cropped(lib, r["id"], n["box"])
    note.pop("state", None)
    _write_note(lib, note)
    row = c.execute("SELECT thumb FROM photos WHERE id=?", (r["id"],)).fetchone()
    return row and row["thumb"]


def _note_path(lib: Library, note: dict) -> str:
    return os.path.join(lib.lib_dir, "plans", f"undo-{note['kind']}-{note['run']}.json")


def _write_note(lib: Library, note: dict) -> None:
    """On the drive itself, whole or not at all."""
    path = _note_path(lib, note)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(note, f, indent=1)
        safety.to_disk(f)
    os.replace(path + ".tmp", path)


def _drop_note(lib: Library, note: dict) -> None:
    try:
        os.remove(_note_path(lib, note))
    except OSError:
        pass


def finish_changes(lib: Library) -> int:
    """The app stopped in the middle of a crop, a turn, or putting an iPhone photo back: the note made first says what was going
    on, and the files say how far it got. Either it is finished here, or it never happened. Runs when a library opens."""
    plans = os.path.join(lib.lib_dir, "plans")
    try:
        names = sorted(n for n in os.listdir(plans) if n.startswith(("undo-crop-", "undo-rotate-", "undo-restore-")) and n.endswith(".json"))
    except OSError:
        return 0
    done = 0
    for name in names:
        try:
            with open(os.path.join(plans, name), encoding="utf-8") as f:
                text = f.read()
            if '"state"' not in text:
                continue
            note = json.loads(text)
            if note.get("state") != "started" or not note.get("files"):
                continue
            with _changing:
                done += _finish_one(lib, note)
        except Exception as e:  # noqa: BLE001 - one that can't be finished mustn't keep the library shut; it's tried again next time
            diag.record("Finishing a crop or a turn", e)
            lib.conn().rollback()
    return done


def _finish_one(lib: Library, note: dict) -> bool:
    from . import livephotos

    c = lib.conn()
    ensure_schema(c)
    n = note["files"][0]
    old, new, restore = n["path"], n["new_path"], note["kind"] == "restore"
    old_abs, new_abs = lib.abs_path(old), lib.abs_path(new)
    r = c.execute("SELECT * FROM photos WHERE id=?", (n["id"],)).fetchone()
    if not r or r["path"] not in (old, new):  # hidden, deleted or moved since: nothing here to finish
        _drop_note(lib, note)
        return False
    if not restore and c.execute("SELECT 1 FROM crops WHERE run=?", (note["run"],)).fetchone():  # all but the note itself
        note.pop("state")
        _write_note(lib, note)
        return False
    leftovers = [old_abs + end + os.path.splitext(new if restore else old)[1] for end in (".cropping", ".rotating", ".restoring")]
    if old != new:
        both = os.path.isfile(old_abs) and os.path.isfile(new_abs)
        if both and _sha1(new_abs) == n["new_sha1"]:
            os.remove(new_abs)  # the changed copy was there, the first file not yet gone: as it was
        changed = not os.path.isfile(old_abs) and os.path.isfile(new_abs)
    else:
        changed = os.path.isfile(old_abs) and _sha1(old_abs) == n["new_sha1"]
    if not changed:
        if old != new and r["path"] == new and os.path.isfile(old_abs):
            _name_row(c, r["id"], old)
            c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (old, new))
            c.commit()
        for p in leftovers:
            if os.path.isfile(p):
                os.remove(p)
        if not restore and os.path.isfile(old_abs) and _sha1(old_abs) == n["orig_sha1"]:
            _discard(old_abs + ".none", os.path.join(lib.lib_dir, *n["backup"].split("/")), old_abs)
        _drop_note(lib, note)
        return False
    if old != new:
        livephotos.move_with(lib, livephotos.companions(lib, old, c), old, new)
        _name_row(c, r["id"], new)
        c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (new, old))
        c.execute("UPDATE photos SET live=? WHERE id=?", (1 if livephotos.clip_of(lib, new, c) else 0, r["id"]))
        c.commit()
        r = c.execute("SELECT * FROM photos WHERE id=?", (n["id"],)).fetchone()
    if restore:
        _note_restored(lib, c, r, n["crop_id"])
        _drop_note(lib, note)
    else:
        _note_change(lib, c, r, note)
    return True


def _name_row(c, pid: int, rel: str) -> None:
    folder, filename = _split(rel)
    c.execute("UPDATE photos SET path=?, folder=?, filename=?, ext=? WHERE id=?", (rel, folder, filename, os.path.splitext(filename)[1].lower(), pid))


# ------------------------------------------------------------------ rotating
# EXIF orientation after turning a picture 90° clockwise, for the four flags that only rotate
_CW = {1: 6, 6: 3, 3: 8, 8: 1}


def _orientation(path: str) -> int:
    try:
        with Image.open(path) as im:
            return int(im.getexif().get(0x0112, 1) or 1)
    except Exception:
        return 1


def _save_rotated(src: str, dst: str, turns: int) -> tuple[int, int, int]:
    """Write the photo turned `turns` x 90° clockwise to dst. Returns (width, height, orientation flag).

    A JPEG keeps its picture data untouched: only its rotation flag changes (lossless, and it still matches
    its copies as a duplicate). Other files, and JPEGs with a mirrored flag, are saved turned upright."""
    ext = os.path.splitext(src)[1].lower()
    fmt = FORMATS.get(ext)
    if not fmt:
        raise CantCrop(f"The app can't turn {ext or 'these'} files. JPEG, HEIC, PNG, TIFF, WebP and BMP work.")
    turns %= 4
    o = _orientation(src)
    if fmt == "JPEG" and ext not in TO_JPG and o in _CW:
        import piexif

        new = o
        for _ in range(turns):
            new = _CW[new]
        shutil.copy2(src, dst)
        try:
            exif = piexif.load(dst)
        except Exception:
            exif = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
        exif["0th"][piexif.ImageIFD.Orientation] = new
        exif.pop("thumbnail", None)
        exif["1st"] = {}
        piexif.insert(piexif.dump(exif), dst)
        with Image.open(dst) as im:
            w, h = ImageOps.exif_transpose(im).size
        return w, h, new
    with Image.open(src) as im:
        icc = im.info.get("icc_profile")
        exif = im.getexif()
        out = ImageOps.exif_transpose(im).rotate(-90 * turns, expand=True)
        exif[0x0112] = 1
        kw = {}
        if icc:
            kw["icc_profile"] = icc
        if fmt in ("JPEG", "WEBP", "PNG", "TIFF"):
            kw["exif"] = _exif_for(exif, fmt)
        if fmt == "JPEG":
            if out.mode not in ("RGB", "L", "CMYK"):
                out = out.convert("RGB")
            kw.update(quality=95, optimize=True)
        elif fmt == "WEBP":
            kw.update(quality=95)
        out.save(dst, fmt, **kw)
        return out.size[0], out.size[1], 1


def rotate(lib: Library, pid: int, turns: int) -> dict:
    """Turn the photo file by 90° steps (1 = clockwise, -1 = counter-clockwise), after a backup, with an
    undo file; "Put the original back" in the viewer undoes it like a crop."""
    if (lib.info or {}).get("stored_on") == "computer":
        raise CantCrop("This drive was set up so nothing on it is ever changed. "
                       "Photos on it can't be turned from the app.")
    if int(turns) % 4 == 0:
        raise CantCrop("Turn the photo first.")
    from . import faces, labels

    c = lib.conn()
    ensure_schema(c)
    r = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not r or r["kind"] != "photo":
        raise CantCrop("Only photos can be rotated.")
    if r["status"] != "archived" and labels.outside(lib)(r["path"]):
        raise CantCrop("This photo is in a folder that isn't part of your library, so its file was left alone.")
    src = lib.abs_path(r["path"])
    if not os.path.isfile(src):
        raise CantCrop("The file isn't on this drive any more.")
    after, width, height, backup_rel, thumb = _change(lib, c, r, src, "rotate", {"rotate": int(turns) % 4},
                                                      lambda tmp: _save_rotated(src, tmp, int(turns)))
    faces.file_turned(lib, pid, int(turns), r["quick_hash"])
    return {"rotated": True, "width": width, "height": height, "backup": backup_rel, "thumb": thumb,
            "path": after["path"], "filename": after["filename"]}


def _discard(tmp: str, backup: str, src: str) -> None:
    # the backup only goes while the photo itself is still in its place
    for p in (tmp, backup) if os.path.isfile(src) else (tmp,):
        try:
            os.remove(p)
        except OSError:
            pass
    try:
        os.rmdir(os.path.dirname(backup))
    except OSError:
        pass


def refresh_row(lib: Library, r, width: int | None = None, height: int | None = None, orientation: int = 1) -> None:
    """The file's bytes and picture changed: new preview, fingerprints and sharpness."""
    from . import metadata
    from .blur import SCORE_VERSION, sharpness_of_file
    from .dupes import content_key, dhash, look
    from .scanner import quick_hash
    from .thumbcache import drive_store, make_tile

    src = lib.abs_path(r["path"])
    st = os.stat(src)
    if width is None:
        with Image.open(src) as im:
            width, height = ImageOps.exif_transpose(im).size
    # a new preview name, so browsers that kept the old one fetch this one
    key = hashlib.sha1(f"{r['path']}|{st.st_mtime_ns}".encode("utf-8")).hexdigest()[:16]
    thumb_rel = f"thumbs/{key[:2]}/{key}.jpg"
    thumb_abs = os.path.join(lib.lib_dir, *thumb_rel.split("/"))
    ok = metadata.make_thumbnail(src, thumb_abs)
    tile = sharp = dh = lk = None
    if ok:
        with open(thumb_abs, "rb") as f:
            tile = make_tile(f.read())
        if tile:
            drive_store(lib).put(thumb_rel, tile)
            dh = dhash(tile)
            lk = look(tile)
        sharp = sharpness_of_file(thumb_abs)
    c = lib.conn()
    c.execute("UPDATE photos SET width=?, height=?, size=?, mtime=?, quick_hash=?, sha1=NULL, content_key=?,"
              " thumb=?, dhash=?, look=?, sharpness=?, sharp_v=?, orientation=?, view_turns=0 WHERE id=?",
              (width, height, st.st_size, st.st_mtime, quick_hash(src, st.st_size), content_key(src),
               thumb_rel if ok else None, dh, lk, -1 if sharp is None else sharp, SCORE_VERSION, orientation, r["id"]))
    c.commit()
    old = r["thumb"]
    if old:
        from .thumbcache import forget

        forget(lib, old)
    if ok and old and old != thumb_rel:
        try:
            os.remove(os.path.join(lib.lib_dir, *old.split("/")))
        except OSError:
            pass


def set_view_turns(lib: Library, pid: int, turns: int) -> dict:
    """Remember how a photo should be turned for viewing (0-3 quarter turns clockwise) without touching the
    file: the catalog keeps the turn and the photo's preview is made again turned, so the grid, the viewer and
    every list show it the right way up from now on. "Save rotation to the file" still turns the file itself."""
    from . import metadata
    from .thumbcache import drive_store, forget, make_tile

    turns = int(turns) % 4
    c = lib.conn()
    r = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not r or r["kind"] != "photo":
        raise CantCrop("Only photos can be turned.")
    if (r["view_turns"] or 0) == turns and r["thumb"]:
        return {"thumb": r["thumb"], "view_turns": turns}
    src = lib.abs_path(r["path"])
    if not os.path.isfile(src):
        raise CantCrop("The file isn't on this drive any more.")
    st = os.stat(src)
    key = hashlib.sha1(f"{r['path']}|{st.st_mtime_ns}|turn{turns}".encode("utf-8")).hexdigest()[:16]
    thumb_rel = f"thumbs/{key[:2]}/{key}.jpg"
    thumb_abs = os.path.join(lib.lib_dir, *thumb_rel.split("/"))
    if not metadata.make_thumbnail(src, thumb_abs):
        raise CantCrop("The photo couldn't be read.")
    if turns:
        with Image.open(thumb_abs) as im:
            turned = im.rotate(-90 * turns, expand=True)
        turned.save(thumb_abs, "JPEG", quality=82, optimize=True)
    with open(thumb_abs, "rb") as f:
        tile = make_tile(f.read())
    if tile:
        drive_store(lib).put(thumb_rel, tile)
    c.execute("UPDATE photos SET view_turns=?, thumb=? WHERE id=?", (turns, thumb_rel, pid))
    c.commit()
    old = r["thumb"]
    if old and old != thumb_rel:
        forget(lib, old)
        try:
            os.remove(os.path.join(lib.lib_dir, *old.split("/")))
        except OSError:
            pass
    return {"thumb": thumb_rel, "view_turns": turns}


def render_turned(path: str, turns: int, max_side: int = 3000) -> bytes | None:
    """The full photo turned for viewing (see set_view_turns), as a JPEG in memory."""
    import io

    try:
        with Image.open(path) as im:
            out = ImageOps.exif_transpose(im).convert("RGB")
            out.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            out = out.rotate(-90 * (int(turns) % 4), expand=True)
            buf = io.BytesIO()
            out.save(buf, "JPEG", quality=90)
            return buf.getvalue()
    except Exception:
        return None


def last_crop(lib: Library, pid: int) -> dict | None:
    c = lib.conn()
    ensure_schema(c)
    r = c.execute("SELECT id, made, backup, box FROM crops WHERE photo_id=? AND undone=0 ORDER BY id DESC LIMIT 1",
                  (pid,)).fetchone()
    if not r or not os.path.isfile(os.path.join(lib.lib_dir, *r["backup"].split("/"))):
        return None
    return {"id": r["id"], "made": r["made"], "kind": "rotate" if '"rotate"' in (r["box"] or "") else "crop"}


def undo(lib: Library, pid: int) -> dict:
    """Put the photo back exactly as it was before its last crop."""
    with _changing:
        return _undo(lib, pid)


def _undo(lib: Library, pid: int) -> dict:
    c = lib.conn()
    ensure_schema(c)
    cr = c.execute("SELECT * FROM crops WHERE photo_id=? AND undone=0 ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    r = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not cr or not r:
        raise CantCrop("This photo hasn't been cropped in the app.")
    backup = os.path.join(lib.lib_dir, *cr["backup"].split("/"))
    if not os.path.isfile(backup):
        raise CantCrop("The backup of the original isn't there any more.")
    folder, name = _split(r["path"])
    stem, ext = os.path.splitext(name)
    orig_ext = os.path.splitext(backup)[1]
    note = None
    if orig_ext.lower() in TO_JPG and ext.lower() not in TO_JPG:  # a JPG made from an iPhone photo: the HEIC comes back
        r, note = _restore_heic(lib, c, r, cr, backup, folder, stem, orig_ext)
    else:
        if lineage:
            lineage.record(lib, pid, "restore")
        safety.put_back(backup, lib.abs_path(r["path"]))  # cut off after this, the button is still there and does it again
    _note_restored(lib, c, r, cr["id"])
    if note:
        _drop_note(lib, note)
    return {"restored": True, "path": r["path"], "filename": r["filename"]}


def _note_restored(lib: Library, c, r, crop_id: int) -> None:
    refresh_row(lib, r, orientation=_orientation(lib.abs_path(r["path"])))
    if lineage:
        lineage.after(lib, r["id"])
    was = c.execute("SELECT box, undone FROM crops WHERE id=?", (crop_id,)).fetchone()
    c.execute("UPDATE crops SET undone=1 WHERE id=?", (crop_id,))  # last: until then the button is there to do it again
    c.commit()
    box = json.loads(was["box"] or "null") if was and not was["undone"] else None
    from . import faces

    if isinstance(box, list):
        faces.file_cropped(lib, r["id"], box, undo=True)
    elif isinstance(box, dict) and box.get("rotate"):
        faces.file_turned(lib, r["id"], -box["rotate"], r["quick_hash"])


def _restore_heic(lib: Library, c, r, cr, backup: str, folder: str, stem: str, orig_ext: str):
    """Undo for a photo that became a JPG: the HEIC goes back next to it and the JPG goes away."""
    if r["status"] == "archived":
        raise CantCrop("Put this photo back from the Archive first.")
    if cr["new_path"] and _split(cr["new_path"])[1] == r["filename"]:  # not renamed since: the name it had
        stem = os.path.splitext(cr["orig_filename"])[0]
    target = _free_path(lib, c, folder, stem, orig_ext)
    tmp = lib.abs_path(r["path"]) + ".restoring" + orig_ext
    note = None
    try:
        note = {"run": cr["run"], "kind": "restore", "made": now(), "state": "started", "files": [
            {"id": r["id"], "path": r["path"], "new_path": target, "backup": cr["backup"], "new_sha1": cr["orig_sha1"], "crop_id": cr["id"]}]}
        _write_note(lib, note)
        shutil.copy2(backup, tmp)
        with open(tmp, "r+b") as f:
            safety.to_disk(f)
        if _sha1(tmp) != cr["orig_sha1"]:
            raise CantCrop("The backup of the original can't be read any more, so nothing was changed.")
        if lineage:
            lineage.record(lib, r["id"], "restore", target)
        return _swap_in(lib, c, r, tmp, target), note
    except (OSError, CantCrop) as e:
        if note and os.path.isfile(lib.abs_path(r["path"])):
            _drop_note(lib, note)
        if isinstance(e, CantCrop):
            raise
        raise CantCrop("The original couldn't be put back. " + diag.plain(e, "Try again."))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
