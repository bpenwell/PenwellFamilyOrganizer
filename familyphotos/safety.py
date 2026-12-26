"""What keeps a family's files safe while the app moves them (docs/data-safety.md).

* `move_new` is the only way a family file is renamed: never over another file, even one that appeared this moment.
* `Journal` writes down what is about to happen, and has it on the disk (not only in the computer's memory) before it does,
  so a power cut or a pulled-out drive at any moment leaves enough behind to put everything back.
* `take_census` / `check_census`: a list of every file on the drive, documents and work files included, made before a sort
  and compared after it. Whatever the sort meant to do, no file may be gone. The list stays in `_PhotoLibrary/plans`, so
  the drive's first folder structure is on record even for files the library doesn't know.
"""
from __future__ import annotations

import filecmp
import gzip
import json
import os
import re
import shutil
import sys

from . import platforms

SYSTEM_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}  # Windows and Macs make these by themselves, again and again
SYSTEM_DIRS = {"system volume information", "$recycle.bin", "recycler", "found.000", "lost+found"}


def move_new(src: str, dst: str) -> None:
    """Rename src to dst on the same drive, never replacing a file that is already there."""
    if sys.platform == "win32":
        os.rename(src, dst)  # raises FileExistsError instead of replacing
        return
    try:
        os.link(src, dst)  # fails if dst exists, atomically
        os.remove(src)
    except FileExistsError:
        raise
    except OSError:
        if os.path.lexists(dst):
            raise FileExistsError(dst) from None
        os.rename(src, dst)


def to_disk(f) -> None:
    """Have what was written to `f` on the drive itself before going on."""
    f.flush()
    platforms.to_drive(f.fileno())


class Journal:
    """One JSON line per step, on the drive before the step is taken."""

    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        cut = False
        if os.path.exists(path) and os.path.getsize(path):
            with open(path, "rb") as f:
                f.seek(-1, os.SEEK_END)
                cut = f.read(1) != b"\n"  # a line cut short: the next one must not be glued to it
        self._f = open(path, "a", encoding="utf-8")
        if cut:
            self._f.write("\n")

    def write(self, line: dict) -> None:
        self._f.write(json.dumps(line) + "\n")
        to_disk(self._f)

    def close(self) -> None:
        self._f.close()

    def __enter__(self) -> "Journal":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def read_journal(path: str) -> list[dict]:
    """The lines of a journal; one cut short by a power cut is left out (its step was never taken)."""
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        pass
    return out


# ------------------------------------------------------------------ every file on the drive
def real_folder(path: str) -> bool:
    """Not a link to a folder somewhere else: a symbolic link, or a Windows junction (which `follow_symlinks=False` doesn't stop at)."""
    return not os.path.islink(path) and not getattr(os.path, "isjunction", lambda _p: False)(path)


def is_folder(e: os.DirEntry) -> bool:
    """The same for what `os.scandir` found: a folder that is really here."""
    return e.is_dir(follow_symlinks=False) and not getattr(e, "is_junction", lambda: False)()


def _walk(root: str, leave_out: str, step=None):
    """(path from the root, size) of every file, as `walk` finds them."""
    for p, st in walk(root, leave_out, step):
        yield p, None if st is None else st.st_size


def walk(root: str, leave_out: str, step=None):
    """(path from the root, its stat) of every file, outside `leave_out` (the library folder) and Windows' own folders.
    Links are listed, never followed. Folders that won't open come as (path, None)."""
    leave = os.path.normcase(os.path.abspath(leave_out))
    stack = [""]
    while stack:
        rel = stack.pop()
        try:
            with os.scandir(os.path.join(root, *rel.split("/")) if rel else root) as it:
                entries = list(it)
        except OSError:
            yield rel, None
            continue
        if step and not step():
            return
        for e in entries:
            p = f"{rel}/{e.name}" if rel else e.name
            try:
                if e.is_dir(follow_symlinks=False):
                    if (rel or e.name.lower() not in SYSTEM_DIRS) and os.path.normcase(os.path.abspath(e.path)) != leave \
                            and not getattr(e, "is_junction", lambda: False)():
                        stack.append(p)
                elif e.name.lower() not in SYSTEM_FILES:
                    yield p, e.stat(follow_symlinks=False)
            except OSError:
                yield p, None


def take_census(root: str, leave_out: str, path: str, step=None) -> int | None:
    """Write the list of every file to `path`. Returns how many; None when `step` said to stop (nothing is written then)."""
    tmp, n, stopped = path + ".tmp", 0, False

    def going() -> bool:
        nonlocal stopped
        stopped = stopped or bool(step and not step())
        return not stopped

    try:
        with open(tmp, "wb") as raw:
            with gzip.open(raw, "wt", encoding="utf-8", errors="surrogatepass") as f:
                for p, size in _walk(root, leave_out, going):
                    f.write(json.dumps([p, size]) + "\n")
                    n += size is not None
            to_disk(raw)
        if stopped:
            return None
        os.replace(tmp, path)
        return n
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def read_census(path: str) -> dict[str, int | None]:
    with gzip.open(path, "rt", encoding="utf-8", errors="surrogatepass") as f:
        return dict(json.loads(line) for line in f if line.strip())


def check_census(root: str, leave_out: str, path: str, moved: dict[str, str]) -> dict:
    """Is every file of the list still on the drive, where it was or where `moved` (old path -> new path) put it, with the
    same size? Returns {"files": how many were looked for, "lost": [paths from before]}."""
    here = {p.lower(): size for p, size in _walk(root, leave_out)}
    shut = tuple(p + "/" if p else "" for p, size in here.items() if size is None)
    n, lost = 0, []
    with gzip.open(path, "rt", encoding="utf-8", errors="surrogatepass") as f:  # line by line: a drive can hold a million files
        for line in f:
            p, size = json.loads(line)
            if size is None:
                continue
            n += 1
            at = moved.get(p, p).lower()
            if here.get(at, -1) != size and not (shut and at.startswith(shut)) and here.get(at, 0) is not None:
                lost.append(p)
    return {"files": n, "lost": lost}


# ------------------------------------------------------------------ copies that are counted on
def copy_checked(src: str, dst: str) -> None:
    """Copy a file (with its dates), have it on the drive, and read it back: raises OSError unless it is the same.
    For backups: the original is about to be changed, so the backup has to be right."""
    shutil.copy2(src, dst)
    with open(dst, "r+b") as f:
        platforms.to_drive(f.fileno())
    if not filecmp.cmp(src, dst, shallow=False):
        raise OSError("The backup didn't come out the same as the file.")


def put_back(backup: str, dst: str) -> None:
    """The backup becomes `dst` again, whole or not at all."""
    tmp = dst + ".restoring"
    try:
        copy_checked(backup, tmp)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


# ------------------------------------------------------------------ work files kept together
# files that say a folder is somebody's work, a website or a program: its pictures belong to it
WORK_EXTS = {".doc", ".docx", ".docm", ".dot", ".dotx", ".odt", ".ods", ".odp", ".rtf", ".wpd", ".xls", ".xlsx", ".xlsm", ".xlsb", ".csv",
             ".ppt", ".pptx", ".pptm", ".pps", ".ppsx", ".vsd", ".vsdx", ".mpp", ".pub", ".one", ".mdb", ".accdb", ".pdf", ".psd", ".ai",
             ".indd", ".dwg", ".dxf", ".step", ".stp", ".sldprt", ".sldasm", ".slddrw", ".iam", ".ipt", ".idw", ".ipj", ".prt",
             ".kicad_pcb", ".kicad_pro", ".sch", ".brd", ".pst", ".tex", ".msg", ".eml"}
PROGRAM_EXTS = {".htm", ".html", ".php", ".css", ".js", ".exe", ".dll", ".msi", ".jar", ".class", ".sln", ".vcxproj", ".py", ".java",
                ".c", ".cpp", ".h", ".swf"}
_SETS = {"mobilesync", "video_ts", "audio_ts", "bdmv", "avchd", "iphoto library", "photos library", "aperture library"}
# Apple photo libraries, saved web pages, Mac apps: folders that a program reads as one thing
_SET_ENDS = ("_files", ".app", ".photoslibrary", ".photolibrary", ".migratedphotolibrary", ".aplibrary", ".lrdata", ".git")


# a folder for the pictures of the document beside it ("Report.docx" and "images/")
_ASSETS = {"images", "image", "img", "imgs", "fig", "figs", "figure", "figures", "graphics", "assets", "media", "res", "resources"}


def in_set(folder: str) -> bool:
    """Inside something a program reads as one thing: an Apple photo library, a phone's backup, a DVD, a saved web page, an app."""
    return any(p.lower() in _SETS or p.lower().endswith(_SET_ENDS) for p in folder.split("/"))


# what stops working when one file is taken out, even a copy: the program that reads it counts on every file
_BREAKS = {"mobilesync": "a phone backup", "video_ts": "a DVD", "audio_ts": "a DVD", "bdmv": "a video disc", "avchd": "a video disc"}
_BREAK_ENDS = {".app": "a program", ".lrdata": "a program", ".git": "a program"}
_PHOTO_LIBS = {"iphoto library", "photos library", "aperture library"}
_PHOTO_LIB_ENDS = (".photoslibrary", ".photolibrary", ".migratedphotolibrary", ".aplibrary")


def breaks(folder: str) -> str | None:
    """What this folder is part of, when that would stop working without one of its files. An Apple photo library or a saved
    page isn't in here: it only misses that one picture, so an extra copy may go from there like from any folder."""
    for p in folder.lower().split("/"):
        what = _BREAKS.get(p) or next((w for end, w in _BREAK_ENDS.items() if p.endswith(end)), None)
        if what:
            return what
    return None


def in_photo_library(folder: str) -> bool:
    """Inside an Apple photo library (Photos, iPhoto, Aperture)."""
    return any(p in _PHOTO_LIBS or p.endswith(_PHOTO_LIB_ENDS) for p in folder.lower().split("/"))


def under(path: str, folders) -> bool:
    """Is this path one of the folders, or inside one?"""
    low = path.lower() + "/"
    return any(low.startswith(f.lower().rstrip("/") + "/") for f in folders if f)


def nearest(path: str, yes, no) -> bool:
    """Is this path in one of the `yes` folders, and not in a `no` folder deeper inside it?"""
    low = path.lower() + "/"
    deep = lambda folders: max((len(f.rstrip("/")) for f in folders if f and low.startswith(f.lower().rstrip("/") + "/")), default=0)  # noqa: E731
    return deep(yes) > deep(no)


class WorkFolders:
    """Which folders hold pictures that belong to something else: beside documents, in a saved web page, a program or a disc.
    `names(folder)` gives the file names in a folder, or None when it won't open. Folders are looked at once."""

    def __init__(self, names):
        self._names = names
        self._kind: dict[str, tuple[bool, bool]] = {}

    def _look(self, folder: str) -> tuple[bool, bool]:
        k = folder.lower()
        if k not in self._kind:
            names = self._names(folder)
            if names is None:  # nobody knows what's in there: leave it be
                self._kind[k] = (True, True)
                return self._kind[k]
            exts = {os.path.splitext(n)[1].lower() for n in names if not n.startswith(("~$", "._"))}
            self._kind[k] = (bool(exts & WORK_EXTS), bool(exts & PROGRAM_EXTS))
        return self._kind[k]

    def belongs(self, folder: str) -> bool:
        parts = [p for p in folder.split("/") if p]
        if in_set(folder):
            return True
        if not parts:
            return False  # loose files at the top of the drive say nothing about each other
        if any(self._look("/".join(parts))):
            return True
        # site/index.html with its pictures in site/images: a page or program one folder up
        docs, pages = self._look("/".join(parts[:-1])) if len(parts) > 1 else (False, False)
        return pages or (docs and parts[-1].lower() in _ASSETS)


# ------------------------------------------------------------------ hidden photos
_PATH_KEYS = ("path", "from", "to", "old_path", "new_path")


_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')


def as_json(names) -> set[str]:
    """The names as they are written in a JSON file, for `says_any`."""
    return {json.dumps(n, ensure_ascii=e) for n in names for e in (True, False)}


def says_any(text: str, keys: set[str]) -> bool:
    """Is one of these (`as_json`) in the JSON text? One pass, however many there are."""
    return any(m.group() in keys for m in _STRING.finditer(text))


def forget(plans: str, gone: set[str]) -> None:
    """A photo was hidden: the lists, plans and undo files here must not name it any more."""
    gone = {g for g in gone if g}
    if not gone or not os.path.isdir(plans):
        return
    keys = as_json(gone)

    def names_it(d) -> bool:
        return isinstance(d, dict) and any(d.get(k) in gone for k in _PATH_KEYS)

    def clean(x):
        if isinstance(x, list):
            return [clean(i) for i in x if not names_it(i)]
        return {k: clean(v) for k, v in x.items()} if isinstance(x, dict) else x

    for name in sorted(os.listdir(plans)):
        p = os.path.join(plans, name)
        tmp = p + ".tmp"
        try:
            if name.endswith(".jsonl.gz"):
                found = False
                with gzip.open(p, "rt", encoding="utf-8", errors="surrogatepass") as f, \
                        gzip.open(tmp, "wt", encoding="utf-8", errors="surrogatepass", compresslevel=3) as out:
                    for line in f:
                        if line[1:].rpartition(", ")[0] in keys:
                            found = True
                        else:
                            out.write(line)
                if not found:
                    os.remove(tmp)
                    continue
            elif name.endswith((".json", ".jsonl")):
                with open(p, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                if not says_any(text, keys):
                    continue
                with open(tmp, "w", encoding="utf-8") as f:
                    if name.endswith(".jsonl"):
                        f.writelines(json.dumps(d) + "\n" for d in read_journal(p) if not names_it(d))
                    else:
                        json.dump(clean(json.loads(text)), f)
                    to_disk(f)
            else:
                continue
            os.replace(tmp, p)
        except (OSError, ValueError, EOFError):
            if os.path.exists(tmp):
                os.remove(tmp)


def prune_censuses(plans: str, keep: int = 3) -> None:
    """The first list (how the drive was before anything moved) and the newest ones stay."""
    old = sorted(n for n in os.listdir(plans) if n.startswith("before-") and n.endswith(".jsonl.gz"))
    for n in old[1:-(keep - 1)] if len(old) > keep else []:
        try:
            os.remove(os.path.join(plans, n))
        except OSError:
            pass
