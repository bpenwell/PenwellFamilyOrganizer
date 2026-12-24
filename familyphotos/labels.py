"""Manage › Family, work and private folders: what each folder on the drive is, at any depth.

* family: its photos are in the library (the folders ticked under Folders to scan, `scanner.picked_folders`).
* work: left out of the library, so it's in no album, search, AI tag or handed-down copy. Can become family later.
* private: like work, and never offered either: not for a scan and not for a copy, until somebody changes it here.
* no label: nobody said yet. Left out too.

A folder counts as what it, or the closest folder around it, was said to be. A private folder stays private when the
folder around it changes: only a change of its own opens it. The files themselves are never touched.

Because work and private photos aren't in the library at all, nothing that reads the library (search, AI tags, Surprise me,
sharing, copies) has to remember to leave them out.
"""
from __future__ import annotations

import collections
import json
import os
import sqlite3
import time
from datetime import datetime

from . import jobs, metadata
from .catalog import Library
from .scanner import MIN_PHOTO_BYTES, SKIP_DIRS, SKIP_FILES, pick_folders, picked_folders

KEY = "folder_labels"  # in meta: {folder: "work" | "private"}
CHECKED = "folders_checked"  # in meta: folders somebody said yes to that are family anyway, like the folder around them
KINDS = ("family", "work", "private", "")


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


def _app_folders(lib: Library, picks: Picks, labels: dict) -> None:
    """The folders the app itself fills (sorted photos, imports from a phone or another drive) are family, also when new
    folders wait for a yes. An import is sorted into the first choice when nobody ever picked a layout (`filing.sort_plan`)."""
    from . import phones, reorganize

    low = {k.lower() for k in labels}
    for dest in {(reorganize.saved_options(lib) or {}).get("dest") or reorganize.DEFAULT_DEST, phones.options(lib).get("dest"), phones.DRIVE_DEST}:
        dest = str(dest or "").replace("\\", "/").strip("/")
        if dest and not picks.on(dest) and not any(p in low for p in _ups(dest)) and lib.conn().execute(
                "SELECT 1 FROM photos WHERE status NOT IN ('missing','archived') AND substr(path,1,?)=? LIMIT 1",
                (len(dest) + 1, dest + "/")).fetchone():
            picks.set(dest, True)


def tidy(lib: Library) -> dict:
    """The folders in the library, with the app's own among them."""
    picks, labels = Picks(picked_folders(lib)), read(lib)
    _app_folders(lib, picks, labels)
    if picks.picked() != picked_folders(lib):
        pick_folders(lib, **picks.picked())
    return picked_folders(lib)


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
                if e.is_dir(follow_symlinks=False):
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
        subs = [f"{rel}/{e.name}" for e in os.scandir(lib.abs_path(rel)) if e.is_dir(follow_symlinks=False)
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
        raise ValueError("Pick family, work or private.")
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
        tops = [e.name for e in os.scandir(lib.drive_root) if e.is_dir(follow_symlinks=False)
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
