"""iPhone Live Photos and other files that belong to one photo.

An iPhone saves a Live Photo as two files with the same name: the picture (IMG_1234.HEIC, or IMG_1234.JPG
when it was exported "most compatible") and a short clip (IMG_1234.MOV, about 3 seconds). Edits made on
the phone add IMG_1234.AAE (the edit recipe; IMG_O1234.AAE keeps the original's). The family thinks of all of
that as one photo, so Hand-Down Drive does too:

* The scan does not catalog the clip as a video. The photo gets `photos.live = 1` and a LIVE mark, and the
  viewer plays the clip (`/media/<id>/live`, turned into a plain H.264 MP4 once and kept in
  `_PhotoLibrary/live/` because many Windows computers can't play the iPhone's HEVC video).
* The clip and the .AAE are "companions": archiving, putting back, deleting, hiding and renaming the photo
  (fixed dates) take them along, named after the photo. Duplicates never see the clip.
* A clip only counts when it is short (`MAX_CLIP_MS`), so a real video that happens to share a photo's
  name stays a video.
* When the same picture is there twice (IMG_1234.HEIC and IMG_1234.JPG), the clip belongs to both. Taking
  one of them away (archive, delete, hide) leaves the clip with the other one; it only goes with the last.

Nothing here is called by the scan to change files: the scan only reads them.
"""
from __future__ import annotations

import glob
import os
import subprocess
import sys
import threading
import time

from . import safety
from .catalog import Library

STILL_EXTS = {".heic", ".heif", ".jpg", ".jpeg"}
CLIP_EXTS = {".mov", ".mp4"}
SIDE_EXTS = {".aae"}
MAX_CLIP_MS = 8_000          # Live Photo clips are about 3 s; anything longer is a real video
MAX_CLIP_BYTES = 25_000_000  # when the clip's length can't be read
CACHE_DIR = "live"           # _PhotoLibrary/live/<photo id>-<size>-<mtime>.mp4

_lock = threading.Lock()


def ensure_schema(c) -> None:
    cols = {r[1] for r in c.execute("PRAGMA table_info(photos)")}
    if "live" not in cols:  # Live Photos (v2.7)
        c.execute("ALTER TABLE photos ADD COLUMN live INTEGER NOT NULL DEFAULT 0")
        c.commit()


def _split(rel: str) -> tuple[str, str]:
    return tuple(rel.rsplit("/", 1)) if "/" in rel else ("", rel)  # type: ignore[return-value]


def _join(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def _orig_stem(stem: str) -> str | None:
    """IMG_1234 -> IMG_O1234 (the name the phone gives the original's edit recipe)."""
    i = stem.find("_")
    if i <= 0 or i == len(stem) - 1:
        return None
    return stem[:i + 1] + "O" + stem[i + 1:]


# ------------------------------------------------------------------ finding pairs (scan)
def is_clip(abs_path: str, size: int | None = None) -> bool:
    """A short clip, as an iPhone writes beside a Live Photo."""
    from .metadata import mp4_duration_ms

    try:
        ms = mp4_duration_ms(abs_path)
    except Exception:
        ms = None
    if ms:
        return ms <= MAX_CLIP_MS
    try:
        size = os.path.getsize(abs_path) if size is None else size
    except OSError:
        return False
    return size <= MAX_CLIP_BYTES


def maybe_pairs(names: list[str]) -> dict[str, list[str]]:
    """From the file names in one folder alone: videos named like a photo, and those photos. `is_clip` says which are Live clips."""
    stills: dict[str, list[str]] = {}
    for n in names:
        stem, ext = os.path.splitext(n)
        if ext.lower() in STILL_EXTS:
            stills.setdefault(stem.lower(), []).append(n)
    out = {}
    for n in names if stills else ():
        stem, ext = os.path.splitext(n)
        if ext.lower() in CLIP_EXTS and stem.lower() in stills:
            out[n] = stills[stem.lower()]
    return out


def pair_folder(names: list[str], abs_dir: str) -> tuple[set[str], set[str]]:
    """For the file names in one folder: (photos that have a Live clip, clips that belong to a photo). Opens every video that may be one."""
    clips = {n: stills for n, stills in maybe_pairs(names).items() if is_clip(os.path.join(abs_dir, n))}
    return {s for stills in clips.values() for s in stills}, set(clips)


# ------------------------------------------------------------------ the files that go with a photo
def _listdir(abs_dir: str) -> list[str]:
    try:
        return os.listdir(abs_dir)
    except OSError:
        return []


# the viewer asks clip_of for every photo it shows: stepping through a folder of thousands of phone photos
# would read the whole folder off the drive each time, so the listing is kept for a few seconds
_LIST_TTL = 10.0
_list_cache: dict[str, tuple[float, list[str]]] = {}
_list_lock = threading.Lock()


def _listdir_cached(abs_dir: str) -> list[str]:
    now = time.monotonic()
    with _list_lock:
        hit = _list_cache.get(abs_dir)
        if hit and now - hit[0] < _LIST_TTL:
            return hit[1]
    names = _listdir(abs_dir)
    with _list_lock:
        if len(_list_cache) > 64:
            _list_cache.clear()
        _list_cache[abs_dir] = (now, names)
    return names


def companions(lib: Library, rel: str, c=None, shared: bool = False, cached: bool = False) -> list[str]:
    """Drive paths of the Live clip and edit recipes that go with this photo.

    With shared=False (moving or removing the photo), nothing is returned while another live copy of the same
    picture (same name, other type) stays in the folder: the clip stays with that one."""
    folder, name = _split(rel)
    stem, ext = os.path.splitext(name)
    if ext.lower() not in STILL_EXTS:
        return []
    c = c or lib.conn()
    abs_dir = lib.abs_path(folder) if folder else lib.drive_root
    names = _listdir_cached(abs_dir) if cached else _listdir(abs_dir)
    low, o_low = stem.lower(), (_orig_stem(stem) or "").lower()
    out, siblings = [], []
    starts = (low, o_low) if o_low else low  # a quick look first: thousands of photos may go from a folder of thousands
    for n in [n for n in names if n.lower().startswith(starts)]:
        s, e = os.path.splitext(n)
        el, sl = e.lower(), s.lower()
        if n == name:
            continue
        if sl == low and el in STILL_EXTS:
            siblings.append(n)
        elif (sl == low and el in CLIP_EXTS | SIDE_EXTS) or (o_low and sl == o_low and el in SIDE_EXTS):
            out.append(_join(folder, n))
    if not out:
        return []
    # a clip that is in the catalog is a real video (too long to be a Live clip): it isn't a companion
    out = [p for p in out if not c.execute("SELECT 1 FROM photos WHERE path=?", (p,)).fetchone()]
    if not shared and siblings:
        for n in siblings:
            if c.execute("SELECT 1 FROM photos WHERE path=? AND kind='photo' AND status NOT IN ('missing','archived')",
                         (_join(folder, n),)).fetchone():
                return []
    return sorted(out)


def clip_of(lib: Library, rel: str, c=None, cached: bool = False) -> str | None:
    """The Live clip of this photo. cached=True (only for showing it): the folder listing may be a few seconds old."""
    for p in companions(lib, rel, c, shared=True, cached=cached):
        if os.path.splitext(p)[1].lower() in CLIP_EXTS:
            return p
    return None


def new_name(comp_rel: str, old_rel: str, new_rel: str) -> str:
    """Where a companion goes when its photo moves from old_rel to new_rel (named after the photo)."""
    _, comp = _split(comp_rel)
    _, old = _split(old_rel)
    new_folder, new = _split(new_rel)
    old_stem, new_stem = os.path.splitext(old)[0], os.path.splitext(new)[0]
    cs, ce = os.path.splitext(comp)
    if cs.lower() == old_stem.lower():
        name = new_stem + ce
    else:  # IMG_O1234.AAE
        name = (_orig_stem(new_stem) or f"{new_stem} (original)") + ce
    return _join(new_folder, name)


def move_with(lib: Library, comps: list[str], old_rel: str, new_rel: str) -> list[list[str]]:
    """Move (rename) the companions after their photo moved. Never over another file: one whose new name is
    taken stays where it is. Returns [[from, to], ...] of what moved, for undo files."""
    done = []
    for p in comps:
        dst = new_name(p, old_rel, new_rel)
        if dst == p:
            continue
        src_abs, dst_abs = lib.abs_path(p), lib.abs_path(dst)
        if not os.path.exists(src_abs) or (os.path.exists(dst_abs) and os.path.normcase(dst_abs) != os.path.normcase(src_abs)):
            continue
        try:
            os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
            safety.move_new(src_abs, dst_abs)
        except OSError:
            continue
        done.append([p, dst])
    return done


def move_back(lib: Library, moved: list[list[str]]) -> None:
    for src, dst in moved:
        a, b = lib.abs_path(dst), lib.abs_path(src)
        if os.path.exists(a) and not os.path.exists(b):
            try:
                os.makedirs(os.path.dirname(b), exist_ok=True)
                safety.move_new(a, b)
            except OSError:
                pass


def remove(lib: Library, comps: list[str]) -> int:
    """Delete companions for good (their photo was deleted). Returns the bytes freed."""
    freed = 0
    for p in comps:
        a = lib.abs_path(p)
        try:
            size = os.path.getsize(a)
            os.remove(a)
            freed += size
        except OSError:
            pass
    return freed


# ------------------------------------------------------------------ playing the clip
def cached_clips(lib: Library, pid: int) -> list[str]:
    return glob.glob(os.path.join(lib.lib_dir, CACHE_DIR, f"{int(pid)}-*.mp4"))


def forget_cache(lib: Library, pid: int, wipe=None) -> None:
    for p in cached_clips(lib, pid):
        try:
            (wipe or os.remove)(p)
        except OSError:
            pass


def playable(lib: Library, pid: int, clip_abs: str) -> tuple[str, str]:
    """(file to send, content type) for the clip: a cached H.264 MP4 when ffmpeg can make one, otherwise the
    clip itself (plays where the computer can play HEVC)."""
    try:
        st = os.stat(clip_abs)
    except OSError:
        return clip_abs, "video/mp4"
    out_dir = os.path.join(lib.lib_dir, CACHE_DIR)
    out = os.path.join(out_dir, f"{int(pid)}-{st.st_size}-{int(st.st_mtime)}.mp4")
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out, "video/mp4"
    from .scanner import find_ffmpeg

    ff = find_ffmpeg()
    if not ff:
        return clip_abs, "video/mp4"
    with _lock:
        if os.path.isfile(out) and os.path.getsize(out) > 0:
            return out, "video/mp4"
        for old in cached_clips(lib, pid):  # the clip changed since: drop the old copy
            try:
                os.remove(old)
            except OSError:
                pass
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError:
            return clip_abs, "video/mp4"
        tmp = out + ".part.mp4"
        flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
        try:
            subprocess.run(
                [ff, "-v", "error", "-y", "-i", clip_abs, "-map", "0:v:0", "-map", "0:a:0?",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                 "-vf", "scale='min(1280,iw)':-2", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", tmp],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, creationflags=flags,
            )
            if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                os.replace(tmp, out)
                return out, "video/mp4"
        except Exception:
            pass
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    return clip_abs, "video/mp4"
