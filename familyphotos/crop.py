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
    folder, filename = _split(new_rel)
    comps = livephotos.companions(lib, old_rel, c)
    try:
        # the catalog goes first: when it is busy, that shows before any file has changed
        c.execute("UPDATE photos SET path=?, folder=?, filename=?, ext=? WHERE id=?",
                  (new_rel, folder, filename, os.path.splitext(filename)[1].lower(), r["id"]))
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


def _put_in_place(lib: Library, c, r, tmp: str, reason: str, orig_sha1: str):
    """Replace the photo with its changed picture. Returns the photo's row afterwards."""
    src = lib.abs_path(r["path"])
    new_rel = _new_path(lib, c, r)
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
    run = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + f"-{pid}"
    backup = os.path.join(lib.lib_dir, "backups", f"crop-{run}", *r["path"].split("/"))
    tmp = src + ".cropping" + os.path.splitext(src)[1]
    os.makedirs(os.path.dirname(backup), exist_ok=True)
    safety.copy_checked(src, backup)
    orig_sha1 = _sha1(backup)
    orig_size = os.path.getsize(backup)
    try:
        width, height = _save_cropped(src, tmp, box)
        after = _put_in_place(lib, c, r, tmp, "crop", orig_sha1)
    except CantCrop:
        _discard(tmp, backup, src)
        raise
    except Exception as e:
        _discard(tmp, backup, src)
        raise CantCrop("The photo couldn't be cropped. " + diag.plain(e, "Try again. If it keeps happening, the file may be damaged."))
    backup_rel = os.path.relpath(backup, lib.lib_dir).replace(os.sep, "/")
    refresh_row(lib, after, width, height)
    if lineage:
        lineage.after(lib, pid)
    c.execute("INSERT INTO crops (photo_id, run, path, backup, box, made, orig_filename, orig_size, orig_sha1,"
              " orig_content_key, new_path) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (pid, run, r["path"], backup_rel, json.dumps([float(v) for v in box]), now(), r["filename"],
               orig_size, orig_sha1, r["content_key"], after["path"]))
    c.commit()
    plans = os.path.join(lib.lib_dir, "plans")
    os.makedirs(plans, exist_ok=True)
    with open(os.path.join(plans, f"undo-crop-{run}.json"), "w", encoding="utf-8") as f:
        json.dump({"run": run, "kind": "crop", "made": now(), "files": [
            {"id": pid, "path": r["path"], "new_path": after["path"], "backup": backup_rel, "orig_sha1": orig_sha1,
             "orig_content_key": r["content_key"]}]}, f, indent=1)
    return {"cropped": True, "width": width, "height": height, "backup": backup_rel,
            "path": after["path"], "filename": after["filename"]}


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
        raise CantCrop(f"The app can't rotate {ext or 'these'} files. JPEG, HEIC, PNG, TIFF, WebP and BMP work.")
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
                       "Photos on it can't be rotated from the app.")
    if int(turns) % 4 == 0:
        raise CantCrop("Turn the photo first.")
    from . import labels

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
    run = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + f"-{pid}"
    backup = os.path.join(lib.lib_dir, "backups", f"rotate-{run}", *r["path"].split("/"))
    tmp = src + ".rotating" + os.path.splitext(src)[1]
    os.makedirs(os.path.dirname(backup), exist_ok=True)
    safety.copy_checked(src, backup)
    orig_sha1 = _sha1(backup)
    orig_size = os.path.getsize(backup)
    try:
        width, height, orientation = _save_rotated(src, tmp, int(turns))
        after = _put_in_place(lib, c, r, tmp, "rotate", orig_sha1)
    except CantCrop:
        _discard(tmp, backup, src)
        raise
    except Exception as e:
        _discard(tmp, backup, src)
        raise CantCrop("The photo couldn't be rotated. " + diag.plain(e, "Try again. If it keeps happening, the file may be damaged."))
    backup_rel = os.path.relpath(backup, lib.lib_dir).replace(os.sep, "/")
    refresh_row(lib, after, width, height, orientation)
    if lineage:
        lineage.after(lib, pid)
    c.execute("INSERT INTO crops (photo_id, run, path, backup, box, made, orig_filename, orig_size, orig_sha1,"
              " orig_content_key, new_path) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (pid, run, r["path"], backup_rel, json.dumps({"rotate": int(turns) % 4}), now(), r["filename"],
               orig_size, orig_sha1, r["content_key"], after["path"]))
    c.commit()
    plans = os.path.join(lib.lib_dir, "plans")
    os.makedirs(plans, exist_ok=True)
    with open(os.path.join(plans, f"undo-rotate-{run}.json"), "w", encoding="utf-8") as f:
        json.dump({"run": run, "kind": "rotate", "made": now(), "files": [
            {"id": pid, "path": r["path"], "new_path": after["path"], "backup": backup_rel, "orig_sha1": orig_sha1,
             "orig_content_key": r["content_key"]}]}, f, indent=1)
    thumb = c.execute("SELECT thumb FROM photos WHERE id=?", (pid,)).fetchone()
    return {"rotated": True, "width": width, "height": height, "backup": backup_rel, "thumb": thumb and thumb["thumb"],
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
    if orig_ext.lower() in TO_JPG and ext.lower() not in TO_JPG:  # a JPG made from an iPhone photo: the HEIC comes back
        r = _restore_heic(lib, c, r, cr, backup, folder, stem, orig_ext)
    else:
        if lineage:
            lineage.record(lib, pid, "restore")
        safety.put_back(backup, lib.abs_path(r["path"]))
    c.execute("UPDATE crops SET undone=1 WHERE id=?", (cr["id"],))
    c.commit()
    refresh_row(lib, r, orientation=_orientation(lib.abs_path(r["path"])))
    if lineage:
        lineage.after(lib, pid)
    return {"restored": True, "path": r["path"], "filename": r["filename"]}


def _restore_heic(lib: Library, c, r, cr, backup: str, folder: str, stem: str, orig_ext: str):
    """Undo for a photo that became a JPG: the HEIC goes back next to it and the JPG goes away."""
    if r["status"] == "archived":
        raise CantCrop("Put this photo back from the Archive first.")
    if cr["new_path"] and _split(cr["new_path"])[1] == r["filename"]:  # not renamed since: the name it had
        stem = os.path.splitext(cr["orig_filename"])[0]
    target = _free_path(lib, c, folder, stem, orig_ext)
    tmp = lib.abs_path(r["path"]) + ".restoring" + orig_ext
    try:
        shutil.copy2(backup, tmp)
        if _sha1(tmp) != cr["orig_sha1"]:
            raise CantCrop("The backup of the original can't be read any more, so nothing was changed.")
        if lineage:
            lineage.record(lib, r["id"], "restore", target)
        return _swap_in(lib, c, r, tmp, target)
    except OSError as e:
        raise CantCrop("The original couldn't be put back. " + diag.plain(e, "Try again."))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
