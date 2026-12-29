"""Manage › Folders: which folders of the drive are in the library, at any depth.

* family: its photos are in the library (the folders ticked under Folders to scan, `scanner.picked_folders`).
* work: "Left out" on the page (it was called Work until 2.74). Not in the library, so it's in no album, search, AI tag or handed-down copy. Can become family later.
* private: like work, and never offered either: not for a scan and not for a copy, until somebody changes it here.
* no label: nobody said yet. Left out too.

What the photos of a folder in the library are for (Family, Property, Work, anything) is another question: ownfolders.py.

A folder counts as what it, or the closest folder around it, was said to be. A private folder stays private when the
folder around it changes: only a change of its own opens it. The files themselves are never touched.

Because work and private photos aren't in the library at all, nothing that reads the library (search, AI tags, random photos,
sharing, copies) has to remember to leave them out.

What changes files does check (`outside`): a photo can still be listed for a moment after its folder was unticked, and the page may
show an old list. Such photos leave at the start of the next scan (`clear_out`), also when the scan is stopped after that.
"""
from __future__ import annotations

import collections
import json
import os
import sqlite3
import time
from datetime import datetime

from . import jobs, metadata, safety
from .catalog import Library
from .scanner import MIN_PHOTO_BYTES, SKIP_DIRS, SKIP_FILES, pick_folders, picked_folders

KEY = "folder_labels"  # in meta: {folder: "work" | "private"}
CHECKED = "folders_checked"  # in meta: folders somebody said yes to that are family anyway, like the folder around them
KINDS = ("family", "work", "private", "")
UNTICKED = "folders_unticked"  # in meta while photos of folders that were just unticked still have to leave the library
NEXT = "folders_next"  # in meta: folders that joined while a scan was at work, to be read after it (`server._read_later`)
OUTSIDE = "It's in a folder that isn't part of your library, so it was left alone."
KEEPER_OUTSIDE = "The photo to keep is in a folder that isn't part of your library, so this copy was left alone."


def read(lib: Library) -> dict[str, str]:
    try:
        d = json.loads(lib.meta_get(KEY) or "{}")
        return {str(k): v for k, v in d.items() if v in ("work", "private")}
    except (ValueError, TypeError, AttributeError):
        return {}


def _checked(lib: Library) -> set[str]:
    try:
        return {str(x) for x in json.loads(lib.meta_get(CHECKED) or "[]")}
    except (ValueError, TypeError):
        return set()


def _write(lib: Library, labels: dict[str, str]) -> None:
    lib.meta_set(KEY, json.dumps(labels))


def _ups(rel: str):
    """The folder itself, then the ones around it, in lower case ("" for the whole drive comes last)."""
    rel = rel.strip("/").lower()
    while rel:
        yield rel
        rel = rel.rpartition("/")[0]
    yield ""


def _inside(rel: str, folder: str) -> bool:
    return rel.lower().startswith(folder.lower() + "/")


class Picks:
    """The folders in the library: each one follows the folder it's in, until it's ticked or unticked itself."""

    def __init__(self, picked: dict):
        self.own: dict[str, bool] = {p.strip("/"): True for p in picked["take"]}
        self.own.setdefault("", not picked["take"])
        self.own.update({p: False for p in picked["skip"]})

    def on(self, rel: str) -> bool:
        low = {k.lower(): v for k, v in self.own.items()}
        return next(low[p] for p in _ups(rel) if p in low)

    def set(self, rel: str, on: bool, keep: tuple | set = ()) -> None:
        """Everything inside follows, apart from the folders in `keep` (lower case): those stay as they are."""
        stay = {k: self.on(k) for k in list(self.own) if k.lower() in keep and _inside(k, rel)}
        self.own = {k: v for k, v in self.own.items() if k.lower() != rel.lower() and not _inside(k, rel)}
        if self.on(rel) != on:
            self.own[rel] = on
        for k, v in stay.items():
            if self.on(k) != v:
                self.own[k] = v

    def picked(self) -> dict:
        around = lambda p: self.on(p.rpartition("/")[0])  # noqa: E731
        take = sorted(p for p, v in self.own.items() if v and (not p or not around(p)))
        skip = sorted(p for p, v in self.own.items() if not v and p and around(p))
        return {"take": [] if take == [""] else take or ["?"], "skip": skip}  # "?" is no folder's name: nothing picked


def private_check(lib: Library):
    """is_private(rel): a function for one folder or file of the drive."""
    labels = {k.lower(): v for k, v in read(lib).items()}
    take = {p.strip("/").lower() for p in picked_folders(lib)["take"]}

    def is_private(rel: str) -> bool:
        for p in _ups(rel.replace("\\", "/")):
            if p and p in take:
                return False  # somebody said this one is family, inside a private folder
            if p in labels:
                return labels[p] == "private"
        return False

    is_private.any = "private" in labels.values()
    return is_private


def left_out(lib: Library) -> set[str]:
    """Folders a scan walks past, in lower case: the ones left out, and every private one."""
    return {f.lower() for f in picked_folders(lib)["skip"]} | {k.lower() for k, v in read(lib).items() if v == "private"}


def after_picking(lib: Library, before: dict) -> None:
    """Folders were picked for a scan. Private ones stay out (they're only opened on their own page), also the folders inside them
    that weren't in the library before. A work folder that was ticked is family now."""
    labels = read(lib)
    now_, was = Picks(picked_folders(lib)), Picks(before)
    private = [k for k, v in labels.items() if v == "private"]
    for p in sorted(private, key=len):
        for q in [q for q, v in now_.own.items() if v and _inside(q, p) and not was.on(q)]:
            del now_.own[q]
        mine = {q: v for q, v in now_.own.items() if v and _inside(q, p)}
        if now_.on(p):
            now_.own = {q: v for q, v in now_.own.items() if q.lower() != p.lower()}
            if now_.on(p):
                now_.own[p] = False
            now_.own.update(mine)
    pick_folders(lib, **now_.picked())
    _write(lib, {k: v for k, v in labels.items() if v == "private" or not now_.on(k)})
    for k, v in now_.own.items():
        if v and not was.on(k):
            _let_in(lib, k)
    if picked_folders(lib) != before:
        lib.meta_set(UNTICKED, "1")


def _app_folders(lib: Library, picks: Picks, labels: dict) -> None:
    """The folders the app itself fills (sorted photos, imports from a phone or another drive) are family, also when new
    folders wait for a yes. An import is sorted into the first choice when nobody ever picked a layout (`filing.sort_plan`)."""
    from . import phones, reorganize

    if lib.meta_get(UNTICKED):
        return  # the folders were picked a moment ago: photos still listed in there are on their way out
    low = {k.lower() for k in labels}
    for dest in {(reorganize.saved_options(lib) or {}).get("dest") or reorganize.DEFAULT_DEST, phones.options(lib).get("dest"), phones.DRIVE_DEST, phones.DOC_DEST}:
        dest = str(dest or "").replace("\\", "/").strip("/")
        if dest and not picks.on(dest) and not any(p in low for p in _ups(dest)) and lib.conn().execute(
                "SELECT 1 FROM photos WHERE status NOT IN ('missing','archived') AND path>? AND path<? LIMIT 1",
                (dest + "/", dest + "0")).fetchone():  # ("0" comes right after "/")
            picks.set(dest, True)


def tidy(lib: Library) -> dict:
    """The folders in the library, with the app's own among them."""
    picks, labels = Picks(picked_folders(lib)), read(lib)
    _app_folders(lib, picks, labels)
    if picks.picked() != picked_folders(lib):
        pick_folders(lib, **picks.picked())
    return picked_folders(lib)


def outside(lib: Library):
    """is_outside(rel): is this file of the drive outside the folders in the library? Asked before anything changes a file.
    It holds for one task: ask again for the next one."""
    picks = Picks(picked_folders(lib))
    _app_folders(lib, picks, read(lib))
    own = {k.lower(): v for k, v in picks.own.items()}
    private = private_check(lib)
    seen: dict[str, bool] = {}

    def is_outside(rel: str) -> bool:
        folder = rel.replace("\\", "/").rpartition("/")[0].lower()
        if folder not in seen:
            seen[folder] = not next(own[p] for p in _ups(folder) if p in own) or private(folder)
        return seen[folder]

    return is_outside


def clear_out(lib: Library) -> int:
    """Photos outside the folders in the library leave it (the files stay where they are). Runs first in every scan, so a scan that
    is stopped, or a drive unplugged half way, can't leave them listed."""
    is_outside = outside(lib)
    rows = [r for r in lib.conn().execute("SELECT id, path, folder, thumb FROM photos WHERE status NOT IN ('missing','archived')")
            if is_outside(r["path"])]
    leave(lib, rows)
    if lib.meta_get(UNTICKED):
        lib.meta_set(UNTICKED, "")
    return len(rows)


# ------------------------------------------------------------------ sorting into a folder that isn't in the library
def _table(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS kept_out (path TEXT PRIMARY KEY COLLATE NOCASE)")


def kept_out(lib: Library) -> set[str]:
    """Files (lower case) that were in a folder before the app sorted photos into it. The folder is in the library now, they aren't."""
    c = lib.conn()
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='kept_out'").fetchone():
        return set()
    # one was deleted or renamed in File Explorer since, and a photo of the library got its name: that one belongs
    c.execute("DELETE FROM kept_out WHERE path IN (SELECT path FROM photos WHERE status NOT IN ('missing','archived'))")
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='to_sort'").fetchone():  # imported a moment ago
        c.execute("DELETE FROM kept_out WHERE path IN (SELECT path FROM to_sort)")
    c.commit()
    return {r[0].lower() for r in c.execute("SELECT path FROM kept_out")}


def _let_in(lib: Library, rel: str) -> None:
    """Somebody said this folder is family: that goes for everything in it."""
    c = lib.conn()
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='kept_out'").fetchone():
        c.execute("DELETE FROM kept_out WHERE ?='' OR lower(substr(path,1,?))=lower(?)", (rel, len(rel) + 1, rel + "/"))
        c.commit()


def closed_to(lib: Library, dest: str):
    """closed(folder): photos are about to be sorted into this folder inside `dest`. None when it's in the library, else
    (the folder to open for them, what that one was said to be: "work", "private" or "")."""
    picks, labels = Picks(picked_folders(lib)), {k.lower(): v for k, v in read(lib).items()}
    _app_folders(lib, picks, labels)
    own = {k.lower(): v for k, v in picks.own.items()}

    def closed(folder: str) -> tuple[str, str] | None:
        said = next(p for p in _ups(folder) if p in own or p in labels)
        if own.get(said, False):
            return None
        return folder[:len(said)] if _inside(said, dest) else dest, labels.get(said, "")

    return closed


def forget_path(c, path: str) -> None:
    """A photo with this name is hidden: nothing may name it (the caller commits)."""
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='kept_out'").fetchone():
        c.execute("DELETE FROM kept_out WHERE path=?", (path,))


def _files_in(lib: Library, rel: str, picks: Picks) -> list[str]:
    """The files a scan would take from this folder, apart from the folders inside it that are in the library already."""
    out = []
    lib_dir = os.path.normcase(os.path.abspath(lib.lib_dir))
    for d, dirs, names in os.walk(lib.abs_path(rel)):  # links to other folders aren't followed
        here = os.path.relpath(d, lib.drive_root).replace(os.sep, "/")
        dirs[:] = [x for x in dirs if x.lower() not in SKIP_DIRS and not x.startswith(".")
                   and os.path.normcase(os.path.abspath(os.path.join(d, x))) != lib_dir]
        if not picks.on(here):
            out += [f"{here}/{n}" for n in names if metadata.kind_for(n) and n.lower() not in SKIP_FILES and not n.startswith("._")]
    return out


def already_in(lib: Library, roots) -> dict[str, int]:
    """How many files each of these folders holds that aren't in the library."""
    picks = Picks(picked_folders(lib))
    n = {r: len(_files_in(lib, r, picks)) for r in roots}
    return {r: k for r, k in n.items() if k}


def open_for_sorting(lib: Library, roots) -> int:
    """These folders are about to get sorted photos, so they join the library. What is in them now doesn't: each file is
    noted, and a scan walks past it until somebody says the folder is family."""
    c = lib.conn()
    _table(c)
    n = 0
    for root in sorted(roots, key=len):
        picks, said = Picks(picked_folders(lib)), read(lib)
        if picks.on(root):
            continue
        files = _files_in(lib, root, picks)
        c.executemany("INSERT OR IGNORE INTO kept_out(path) VALUES (?)", [(f,) for f in files])
        c.commit()  # before the folder is ticked: cut off in between, nothing joins the library
        inside = [k for k in said if _inside(k, root)]
        picks.set(root, True, {k.lower() for k in picks.own} | {k.lower() for k in inside})
        for k in inside:  # a work or private folder in there stays one
            if picks.on(k) and k.lower() not in {q.lower() for q in picks.own}:
                picks.own[k] = False
        have = {f.lower() for f in files}
        gone = [r for r in lib.conn().execute(
            "SELECT id, path, folder, thumb FROM photos WHERE status NOT IN ('missing','archived') AND lower(substr(path,1,?))=lower(?)",
            (len(root) + 1, root + "/")) if r["path"].lower() in have]
        pick_folders(lib, **picks.picked())
        leave(lib, gone)
        n += len(files)
    return n


def states(lib: Library, folders: list[str]) -> dict[str, dict]:
    """What each folder is, for the page: `label`, if that was said of the folder itself (`own`), and what else is inside it."""
    labels = {k.lower(): v for k, v in read(lib).items()}
    picks = Picks(picked_folders(lib))
    left = {k.lower() for k, v in picks.own.items() if k}
    # only left out isn't an answer: nobody said yet what it is
    said = set(labels) | {k.lower() for k, v in picks.own.items() if k and v} | {k.lower() for k in _checked(lib)}

    def of(rel: str) -> str:
        if picks.on(rel):
            return "family"
        return next((labels[p] for p in _ups(rel) if p in labels), "")

    marked = said | left
    return {f: {"label": of(f), "own": f.lower() in said,
                "inside": sorted({of(m) or "none" for m in marked if _inside(m, f)} - {of(f) or "none"})} for f in folders}


PEEK_FILES = 20_000  # a look inside is for deciding, not for counting a million files
PEEK_SECONDS = 4.0


def peek(lib: Library, rel: str, pictures: int = 8) -> dict:
    """What a folder holds, read from the drive as it is: how much of what, from when, and a few of its pictures and file names."""
    is_private = private_check(lib)
    until = time.monotonic() + PEEK_SECONDS
    n = {"photo": 0, "video": 0, "document": 0, "other": 0}
    shots: list[str] = []
    names: list[str] = []
    years: set[int] = set()
    seen, size, more, closed = 0, 0, False, 0
    todo = collections.deque([rel])
    while todo and not more:
        d = todo.popleft()  # the folder itself first, then the ones inside
        try:
            entries = sorted(os.scandir(lib.abs_path(d)), key=lambda e: e.name.lower())
        except OSError:
            closed += 1
            continue
        found = []
        for e in entries:
            low = e.name.lower()
            if low.startswith((".", "$")) or low in SKIP_FILES:
                continue
            path = f"{d}/{e.name}"
            try:
                if safety.is_folder(e):
                    if low not in SKIP_DIRS and not is_private(path):
                        todo.append(path)
                    continue
                if not e.is_file(follow_symlinks=False):
                    continue
                st = e.stat()
            except OSError:
                continue
            seen += 1
            size += st.st_size
            kind = metadata.kind_for(e.name) or "other"
            n[kind] += 1
            if kind == "photo" and st.st_size >= MIN_PHOTO_BYTES:
                found.append(path)
            elif kind in ("document", "other") and len(names) < 5:
                names.append(e.name)
            if kind in ("photo", "video"):
                years.add(datetime.fromtimestamp(st.st_mtime).year)
            if seen >= PEEK_FILES or time.monotonic() > until:
                more = True
                break
        shots += found[:: max(1, len(found) // 3)][:3]  # a few from each folder, so one long day doesn't fill the page
    step = max(1, len(shots) // pictures)
    return {"path": rel, "counts": n, "size": size, "more": more or bool(closed and not seen), "closed": closed,
            "pictures": shots[::step][:pictures], "names": names, "years": [min(years), max(years)] if years else []}


def picture(lib: Library, rel: str) -> bytes | None:
    """One small picture for that look. Only photos inside the drive, and never one in a private folder."""
    p = lib.abs_path(rel)
    root = os.path.realpath(lib.drive_root)
    if metadata.kind_for(rel) != "photo" or private_check(lib)(rel) or not os.path.isfile(p) \
            or os.path.commonpath([root, os.path.realpath(p)]) != root:
        return None
    return metadata.render_jpeg(p, 360)


def to_check(lib: Library, rel: str) -> list[str]:
    """The folders right inside one that nothing was said about yet, in the order they're gone through."""
    try:
        subs = [f"{rel}/{e.name}" for e in os.scandir(lib.abs_path(rel)) if safety.is_folder(e)
                and not e.name.startswith((".", "$")) and e.name.lower() not in SKIP_DIRS]
    except OSError:
        return []
    said = states(lib, subs)
    return sorted((s for s in subs if not said[s]["own"]), key=str.lower)


def _under(lib: Library, rel: str, picks: Picks) -> list:
    """Photos in the library inside a folder that isn't family any more."""
    return [r for r in lib.conn().execute(
        "SELECT id, path, folder, thumb FROM photos WHERE status NOT IN ('missing','archived') AND lower(substr(path,1,?))=lower(?)",
        (len(rel) + 1, rel + "/")) if not picks.on(r["folder"])]


def set_label(lib: Library, rel: str, label: str) -> dict:
    """Say what a folder is. Returns how many photos left the library, and the folder to scan when one comes in."""
    if label not in KINDS or not rel:
        raise ValueError("Select family, work or private.")
    labels, picks = read(lib), Picks(picked_folders(lib))
    _app_folders(lib, picks, labels)
    private = {k.lower() for k, v in labels.items() if v == "private" and _inside(k, rel)}
    # what was said of a private folder inside, and of the folders in it, stands
    stay = private | {k.lower() for k in picks.own if any(_inside(k, p) for p in private)}
    labels = {k: v for k, v in labels.items() if k.lower() != rel.lower() and (not _inside(k, rel) or k.lower() in private)}
    if label in ("work", "private"):
        labels[rel] = label
    picks.set(rel, label == "family", stay)
    if label == "family":
        for p in private:
            if picks.on(p):
                picks.own[next(k for k in labels if k.lower() == p)] = False
    checked = {k for k in _checked(lib) if k.lower() != rel.lower() and not _inside(k, rel)} | ({rel} if label == "family" else set())
    with jobs.user_action():
        _write(lib, labels)
        lib.meta_set(CHECKED, json.dumps(sorted(checked)))
        pick_folders(lib, **picks.picked())
        if label == "family":
            _let_in(lib, rel)
        gone = _under(lib, rel, picks)
        leave(lib, gone, for_good=label == "private")
    return {"left": len(gone), "scan": rel if label == "family" else None, "kept_private": len(private)}


def hold_back(lib: Library, rel: str) -> dict:
    """Before going through a folder that's in the library: the folders inside that nobody said anything about leave it until they're answered."""
    picks = Picks(picked_folders(lib))
    gone: list = []
    with jobs.user_action():
        for f in to_check(lib, rel):
            if picks.on(f):
                picks.set(f, False, {k.lower() for k, v in picks.own.items() if v} | {k.lower() for k in read(lib)})
                gone += _under(lib, f, picks)
        pick_folders(lib, **picks.picked())
        leave(lib, gone)
    return {"left": len(gone)}


def new_folders_wait(lib: Library, on: bool | None = None) -> bool:
    """Does a new folder at the top of the drive wait for a yes? Changing it leaves what every folder there is now as it is."""
    picks = Picks(picked_folders(lib))
    if on is not None and on == picks.own[""]:
        tops = [e.name for e in os.scandir(lib.drive_root) if safety.is_folder(e)
                and not e.name.startswith((".", "$")) and e.name.lower() not in SKIP_DIRS]
        now_ = {t: picks.on(t) for t in tops}
        picks.own[""] = not on
        for t, v in now_.items():
            if picks.on(t) != v:
                picks.own[t] = v
            elif t in picks.own and v == picks.own[""]:
                del picks.own[t]
        pick_folders(lib, **picks.picked())
    return not picks.own[""]


def leave(lib: Library, rows: list, for_good: bool = False) -> None:
    """Photos leave the library: they're no longer listed, their small pictures leave the tile store (which goes into a copy as one
    file), and no work list names them. for_good (private): the previews go too, and are made again if the folder is ever opened.
    What the family wrote about them stays in the catalog, so it's back when the folder is."""
    from . import scanner, vault

    if not rows:
        return
    c = lib.conn()
    c.executemany("UPDATE photos SET status='missing' WHERE id=?", [(r["id"],) for r in rows])
    if for_good:
        c.executemany("UPDATE photos SET thumb=NULL WHERE id=?", [(r["id"],) for r in rows])
    c.executemany("UPDATE pets SET crop=NULL WHERE photo_id=?", [(r["id"],) for r in rows])  # cut out of the preview again when the folder is back
    c.commit()
    scanner.build_events(lib)
    faces: dict[int, list[int]] = {}
    try:
        for pid, fid in c.execute("SELECT photo_id, id FROM faces"):
            faces.setdefault(pid, []).append(fid)
    except sqlite3.Error:
        pass  # faces were never looked for here
    vault._forget_previews_of(lib, [r["thumb"] for r in rows if r["thumb"]], [f for r in rows for f in faces.get(r["id"], [])])
    if for_good:
        for r in rows:
            if r["thumb"]:
                vault.wipe(os.path.join(lib.lib_dir, *r["thumb"].split("/")))
    vault._scrub_json_files(lib, {r["path"] for r in rows})
