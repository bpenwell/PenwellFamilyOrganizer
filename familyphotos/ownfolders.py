"""Manage › Folders: labels for folders (Family, Property, Work, anything), folders of your own, and photos moved into a folder by hand.

* Label: what a folder's photos are for. A folder has the label of the closest folder around it that has one, and Family when nobody said
  anything. It can have more than one ("Family" and "Work"), kept as one text with line breaks (`parts`). Copy drive takes only the labels that are ticked (`clone.py`), so a photo's label is always that of the folder it's in: there is
  nothing to keep in step, and a file moved in File Explorer counts for where it is now.
* Own folder: made in the app, or given another label than Family. Sorting (`reorganize.py`) never takes photos out of it.
  It can have a layout of its own ("Sort inside this folder"); without one everything stays where it was put.
* `own_photos`: photos moved by hand into a folder that isn't one's own. Sorting leaves each one there, and sorts the others around it.
* `to_place`: photos somebody just moved, until their files have followed (`server._move_by_hand`). They count for the new folder at once, so
  a copy made in that moment already leaves them out. Also what finishes a move that was cut off, when the drive opens again.

Which folders are in the library at all (and which are private) is said in labels.py. A folder outside the library can have a label too:
it never brings the photos in, and a copy doesn't get it (`clone._forget_left`).
"""
from __future__ import annotations

import collections
import json
import os
import re

from . import safety
from .catalog import Library, now

FAMILY = "Family"
READY = ("Property", "Work")  # offered from the start, beside Family
FOLDER_MOVE = "folder_on_its_way"  # in meta: [old, new] of a whole folder that is being moved
NAMES = "folder_label_names"  # in meta: the labels somebody made
TAKEN = {"private", "left out"}  # these say that a folder isn't in the library
MOST = 30


class CantMove(Exception):
    pass


def ensure_schema(c) -> None:
    if _has(c):
        return
    c.execute("CREATE TABLE IF NOT EXISTS own_photos (photo_id INTEGER PRIMARY KEY, folder TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS own_folders (path TEXT PRIMARY KEY COLLATE NOCASE, label TEXT, own INTEGER NOT NULL DEFAULT 0,"
              " layout TEXT, levels TEXT, at TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS to_place (photo_id INTEGER PRIMARY KEY, folder TEXT NOT NULL, at TEXT)")
    c.commit()


def _has(c) -> bool:
    return c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('own_folders','own_photos','to_place')").fetchone()[0] == 3


def _ups(rel: str):
    rel = (rel or "").strip("/").lower()
    while rel:
        yield rel
        rel = rel.rpartition("/")[0]


def parts(label: str) -> list[str]:
    """The labels of a folder that has more than one."""
    return label.split("\n")


def shown(label: str) -> str:
    return " and ".join(parts(label))


def goes(label: str, going) -> bool:
    """Does a folder with this label go along, when these are picked? None is all of them."""
    return going is None or any(x in going for x in parts(label))


class Places:
    """What the folders were said to be, read once. It holds for one task: ask again for the next one."""

    def __init__(self, lib: Library, c=None):
        c = c or lib.conn()
        self.rows: dict[str, dict] = {}
        self.going: dict[int, str] = {}
        self.by_hand: dict[int, str] = {}
        self.main = _main(lib)
        if _has(c):
            for path, label, own, layout, levels in c.execute("SELECT path, label, own, layout, levels FROM own_folders").fetchall():
                self.rows[path.lower()] = {"path": path, "label": label, "own": bool(own), "layout": layout, "levels": json.loads(levels or "[]")}
            self.going = dict(c.execute("SELECT photo_id, folder FROM to_place").fetchall())
            self.by_hand = {i: f.lower() for i, f in c.execute("SELECT photo_id, folder FROM own_photos")}
        self._labels: dict[str, str] = {}

    def label(self, folder: str) -> str:
        if not self.rows:
            return FAMILY
        if folder not in self._labels:
            self._labels[folder] = next((self.rows[p]["label"] for p in _ups(folder) if p in self.rows and self.rows[p]["label"]), FAMILY)
        return self._labels[folder]

    def said(self, folder: str) -> bool:
        """Did somebody give it a label, or a folder around it?"""
        return any(p in self.rows and self.rows[p]["label"] for p in _ups(folder))

    def own(self, folder: str) -> dict | None:
        """The folder of their own these photos are in, which sorting leaves alone."""
        shared = None  # a Family folder inside somebody's Property folder: still theirs, and not sorted away
        for p in _ups(folder) if self.rows else ():
            r = self.rows.get(p)
            if not r or (p == self.main and r["label"] in (None, FAMILY)):  # photos are sorted into the main folder, also when it was made in the app
                continue
            if r["own"] or r["label"] not in (None, FAMILY):
                return {**r, "path": shared["path"], "layout": None} if shared else r
            if r["label"] == FAMILY and not shared:
                shared = r
        return None

    def placed_here(self, pid: int, folder: str) -> bool:
        """Did somebody put this photo in the folder it's in?"""
        return self.by_hand.get(pid) == (folder or "").lower()

    def goes(self, pid: int, folder: str, archived_from: str | None, going) -> bool:
        """Does this photo go along on a copy with these labels? While it's being moved, both folders have to."""
        return going is None or (goes(self.of_photo(pid, folder, archived_from), going)
                                 and (pid not in self.going or goes(self.label(folder), going)))

    def of_photo(self, pid: int, folder: str, archived_from: str | None = None) -> str:
        """The label of one photo: where it's going, else where it is (for an archived one, where it was)."""
        return self.label(self.going.get(pid) or (archived_from.rpartition("/")[0] if archived_from else folder))

    def own_paths(self) -> list[str]:
        return [r["path"] for r in self.rows.values() if r["own"] or r["label"]]


# ------------------------------------------------------------------ labels
def names(lib: Library) -> list[str]:
    """Every label there is: Family, the ready ones, then the ones somebody made."""
    try:
        made = [str(x) for x in json.loads(lib.meta_get(NAMES) or "[]")]
    except (ValueError, TypeError):
        made = []
    used = [x for r in Places(lib).rows.values() if r["label"] for x in parts(r["label"])]
    out: dict[str, str] = {}
    for x in (FAMILY, *READY, *made, *sorted(used)):
        out.setdefault(x.lower(), x)
    return list(out.values())


def used(lib: Library) -> list[str]:
    """The labels to filter by: Family and the ones a folder has. None when everything is Family."""
    there = {x for r in Places(lib).rows.values() if r["label"] for x in parts(r["label"])} | {FAMILY}
    return [x for x in names(lib) if x in there] if len(there) > 1 else []


def check_name(lib: Library, name: str) -> str:
    name = re.sub(r"\s+", " ", str(name or "")).strip()[:MOST]
    if not name:
        raise CantMove("Type a label, like Property.")
    if name.lower() in TAKEN:
        raise CantMove(f"“{name}” already means that a folder isn't in your library. Select another word.")
    return next((n for n in names(lib) if n.lower() == name.lower()), name)


def _row(c, path: str, **vals) -> None:
    c.execute("INSERT OR IGNORE INTO own_folders(path, at) VALUES (?,?)", (path, now()))
    c.execute(f"UPDATE own_folders SET {', '.join(f'{k}=?' for k in vals)}, at=? WHERE path=?", (*vals.values(), now(), path))


def _tidy(c) -> None:
    c.execute("DELETE FROM own_folders WHERE label IS NULL AND own=0 AND layout IS NULL")


def set_label(lib: Library, path: str, name: str | list[str], inside: bool = False) -> str:
    """This folder gets this label (or these). The folders inside follow, apart from ones with a label of their own; `inside`: those too."""
    c = lib.conn()
    ensure_schema(c)
    said = {check_name(lib, n) for n in ([name] if isinstance(name, str) else name)}
    if not said:
        raise CantMove("Select at least one label.")
    new = [n for n in said if n not in names(lib)]
    if new:
        lib.meta_set(NAMES, json.dumps([*json.loads(lib.meta_get(NAMES) or "[]"), *new]))
    name = "\n".join(n for n in names(lib) if n in said)
    c.execute("UPDATE own_folders SET label=NULL WHERE path=?", (path,))
    if inside:
        c.execute("UPDATE own_folders SET label=NULL WHERE substr(path,1,?)=? COLLATE NOCASE", (len(path) + 1, path + "/"))
    _tidy(c)
    from . import labels

    pl = Places(lib)
    # otherwise the folder around it says the same. Outside the library Family is written down too: there it isn't what every folder is
    if pl.label(path) != name or (name == FAMILY and not pl.said(path) and labels.outside(lib)(path + "/x")):
        _row(c, path, label=name)
    c.commit()
    return name


def forget_label(lib: Library, name: str) -> None:
    """Take a label off the list. Only one that no folder has: its photos would become family photos, and go into copies."""
    n = sum(name in parts(r["label"] or "") and os.path.isdir(lib.abs_path(r["path"])) for r in Places(lib).rows.values())
    if n:
        raise CantMove(f"{'A folder has' if n == 1 else f'{n} folders have'} this label. Give {'it' if n == 1 else 'them'} another one first.")
    lib.meta_set(NAMES, json.dumps([x for x in json.loads(lib.meta_get(NAMES) or "[]") if x != name]))


def states(lib: Library, folders: list[str]) -> dict[str, dict]:
    """For the page: `tag`, the label of each folder; `tags_inside`, other ones further down; `own`, sorting leaves it alone;
    `tag_said`, somebody gave it that label."""
    pl = Places(lib)
    out = {}
    for f in folders:
        low, mine = f.lower() + "/", pl.label(f)
        rec = pl.own(f)
        out[f] = {"tag": shown(mine), "tags": parts(mine), "tag_said": pl.said(f), "own": rec is not None, "layout": rec["layout"] if rec and rec["path"].lower() == f.lower() else None,
                  "tags_inside": sorted({x for p, r in pl.rows.items() if r["label"] and p.startswith(low) for x in parts(r["label"])} - set(parts(mine)))}
    return out


def where(lib: Library, name: str) -> tuple[str, list]:
    """SQL for the photos `p` with this label."""
    c = lib.conn()
    pl = Places(lib)
    if not pl.rows:
        return ("1" if name == FAMILY else "0"), []
    # Family is everything that isn't something else, so the few folders are listed and not the many
    folders = {f for (f,) in c.execute("SELECT DISTINCT folder FROM photos")} | set(pl.going.values())
    family = name == FAMILY
    these = json.dumps([f for f in folders if (name in parts(pl.label(f))) != family])
    at = "COALESCE((SELECT t.folder FROM to_place t WHERE t.photo_id=p.id), p.folder)" if pl.going else "p.folder"
    return f"{at} {'NOT IN' if family else 'IN'} (SELECT value FROM json_each(?))", [these]


def counts(lib: Library) -> dict[str, int]:
    """Photos, videos and documents of each label."""
    c = lib.conn()
    pl = Places(lib)
    out = collections.Counter({n: 0 for n in names(lib)})
    for folder, n in c.execute("SELECT folder, COUNT(*) FROM photos WHERE status NOT IN ('missing','archived') GROUP BY folder"):
        out.update(dict.fromkeys(parts(pl.label(folder)), n))
    for pid, to in pl.going.items():
        r = c.execute("SELECT folder FROM photos WHERE id=? AND status NOT IN ('missing','archived')", (pid,)).fetchone()
        if r:
            out.subtract(parts(pl.label(r[0])))
            out.update(parts(pl.label(to)))
    return dict(out)


def folder_counts(lib: Library) -> dict[str, int]:
    """Photos and videos of the library in every folder, with the ones inside it. Lower case paths."""
    out: dict[str, int] = {}
    for folder, n in lib.conn().execute("SELECT folder, COUNT(*) FROM photos WHERE status NOT IN ('missing','archived') AND kind IN ('photo','video')"
                                        " GROUP BY folder"):
        for p in _ups(folder):
            out[p] = out.get(p, 0) + n
    return out


# ------------------------------------------------------------------ folders
def check_place(lib: Library, path: str, private: bool = False) -> str:
    """A folder photos may be moved into, as it's written on the drive. `private`: for a label, which a private folder can have too."""
    from . import labels, reorganize
    from .scanner import SKIP_DIRS

    parts = [p for p in re.split(r"[\\/]+", str(path or "")) if p.strip()]
    if not parts:
        raise CantMove("Select a folder. Photos can't be put at the top of the drive.")
    if any(p in (".", "..") or ":" in p for p in parts):
        raise CantMove("That folder isn't on the drive.")
    rel = "/".join(parts)
    lib_rel = (reorganize._lib_rel(lib) or "").lower()
    if any(p.lower() in SKIP_DIRS or p.startswith((".", "$")) for p in parts) or (lib_rel and (rel.lower() + "/").startswith(lib_rel + "/")):
        raise CantMove("That folder is kept for the computer or for Hand-Down Drive. Select another one.")
    if not os.path.isdir(lib.abs_path(rel)):
        raise CantMove("That folder isn't on the drive any more.")
    if not all(safety.real_folder(lib.abs_path("/".join(parts[:i]))) for i in range(1, len(parts) + 1)):
        raise CantMove("That folder is a link to another place.")
    said = safety.breaks(rel) or ("another program" if safety.in_set(rel) else None)
    if said:
        raise CantMove(f"That folder belongs to {said}, so photos can't be put into it.")
    if not private and labels.private_check(lib)(rel):
        raise CantMove("That folder is private. Select another one, or change it in Manage › Folders › Your folders.")
    return rel


def make(lib: Library, parent: str, name: str) -> str:
    """A new, empty folder. Photos put into it stay there when the others are sorted."""
    from . import labels, reorganize
    from .scanner import SKIP_DIRS

    why = reorganize.can_apply(lib)
    if why:
        raise CantMove(why.replace("Its photos can't be sorted into folders.", "Folders can't be made on it."))
    if not str(name or "").strip():
        raise CantMove("Type a name for the folder.")
    parent = check_place(lib, parent) if str(parent or "").strip("/\\ ") else ""
    clean = reorganize.clean(name, "")
    if not clean or clean.startswith((".", "$")) or clean.lower() in SKIP_DIRS:
        raise CantMove("A folder can't have that name. Try another one.")
    rel = f"{parent}/{clean}" if parent else clean
    try:
        os.mkdir(lib.abs_path(rel))
    except FileExistsError:
        raise CantMove(f"There is something called {clean} here already.") from None
    c = lib.conn()
    ensure_schema(c)
    _row(c, rel, own=1)
    c.commit()
    if labels.outside(lib)(rel + "/x"):  # new folders at the top wait for a yes: this is one
        labels.set_label(lib, rel, "family")
    return rel


def set_layout(lib: Library, path: str, layout: str | None, levels=()) -> None:
    c = lib.conn()
    ensure_schema(c)
    _row(c, path, own=1, layout=layout, levels=json.dumps(list(levels)) if layout == "custom" else None)
    c.commit()


# ------------------------------------------------------------------ moving photos by hand
def place(lib: Library, ids, to: str) -> tuple[str, list[int]]:
    """Somebody moved these photos into this folder. The files follow (`reorganize.plan`). Returns the folder and the photos that move."""
    to = _open(lib, to)
    return to, _going(lib, lib.conn().execute(
        "SELECT id, path, folder FROM photos WHERE id IN (SELECT value FROM json_each(?)) AND kind IN ('photo','video')"
        " AND status NOT IN ('missing','archived')", (json.dumps([int(i) for i in ids]),)).fetchall(), to, lambda r: to)


def place_folder(lib: Library, path: str, to: str) -> tuple[str, list[int]]:
    """The photos and videos in this folder, and in the ones inside it, go into a folder of the same name in `to`. Documents and other files
    stay behind. The label it had goes along. Returns the new folder and the photos that move."""
    from . import reorganize

    path = check_place(lib, path)
    to = check_place(lib, to)
    low, dest = path.lower() + "/", _main(lib)
    if (to.lower() + "/").startswith(low):
        raise CantMove("A folder can't go into itself.")
    if (dest + "/").startswith(low):
        raise CantMove(f"Your photos are sorted into {path}, so it stays where it is. Move the folders inside it instead.")
    if path.rpartition("/")[0].lower() == to.lower():
        raise CantMove("It's in that folder already.")
    to = _open(lib, to)
    new = f"{to}/{path.rpartition('/')[2]}"
    if os.path.lexists(lib.abs_path(new)) and not _hollow(lib.abs_path(new)):  # (Undo leaves an empty one behind)
        raise CantMove(f"There is a folder called {path.rpartition('/')[2]} there already. Open it, and move the photos into it.")
    c = lib.conn()
    rows = c.execute("SELECT id, path, folder FROM photos WHERE lower(substr(path,1,?))=lower(?) AND kind IN ('photo','video')"
                     " AND status NOT IN ('missing','archived')", (len(path) + 1, path + "/")).fetchall()
    if not rows:
        raise CantMove("There are no photos of your library in that folder.")
    os.makedirs(lib.abs_path(new), exist_ok=True)
    lib.meta_set(FOLDER_MOVE, json.dumps([path, new]))
    for r in list(Places(lib).rows.values()):  # the old lines stay: Undo puts the photos back under them
        if (r["path"].lower() + "/").startswith(low):
            c.execute("INSERT OR REPLACE INTO own_folders(path, label, own, layout, levels, at) SELECT ?, label, own, layout, levels, ? FROM own_folders"
                      " WHERE path=?", (new + r["path"][len(path):], now(), r["path"]))
    _row(c, new, own=1)
    return new, _going(lib, rows, new, lambda r: new + r["folder"][len(path):])


def _hollow(folder: str) -> bool:
    """No file in it, however deep."""
    return os.path.isdir(folder) and safety.real_folder(folder) and not any(names for _, _, names in os.walk(folder))


def _main(lib: Library) -> str:
    """The folder photos are sorted into, in lower case."""
    from . import reorganize

    return str((reorganize.saved_options(lib) or {}).get("dest") or reorganize.DEFAULT_DEST).lower()


def _open(lib: Library, to: str) -> str:
    """Photos are about to go into this folder: it has to be one of the library."""
    from . import labels, reorganize

    why = reorganize.can_apply(lib)
    if why:
        raise CantMove(why.replace("sorted into folders", "moved"))
    ensure_schema(lib.conn())
    to = check_place(lib, to)
    if labels.outside(lib)(to + "/x"):
        if any(v == "work" and (to.lower() + "/").startswith(k.lower() + "/") for k, v in labels.read(lib).items()):
            raise CantMove("That folder is left out of your library. Select another one, or change it in Manage › Folders › Your folders.")
        labels.open_for_sorting(lib, [to])  # what's in it now stays out of the library
    return to


def _going(lib: Library, rows: list, to: str, folder_of) -> list[int]:
    from . import labels

    c = lib.conn()
    pl, is_outside = Places(lib), labels.outside(lib)
    go = [r for r in rows if pl.going.get(r["id"], r["folder"]).lower() != folder_of(r).lower() and not is_outside(r["path"])]
    ids = [r["id"] for r in go]
    if go and to.lower() != _main(lib) and pl.own(to) is None and not _in_use(c, to, ids):
        _row(c, to, own=1)  # an empty folder that gets its first photos by hand is one's own
    # in any other folder it's only these photos that stay where they were put, and the ones beside them are sorted like before
    c.executemany("INSERT OR REPLACE INTO own_photos(photo_id, folder) VALUES (?,?)", [(r["id"], folder_of(r)) for r in go if folder_of(r).lower() != _main(lib)])
    c.executemany("INSERT OR REPLACE INTO to_place(photo_id, folder, at) VALUES (?,?,?)", [(r["id"], folder_of(r), now()) for r in go])
    c.commit()
    return ids


def _in_use(c, to: str, ids: list[int]) -> bool:
    """There are other photos of the library in this folder, or further down in it. One photo put into "Pictures" must not stop everything
    in there from being sorted."""
    return c.execute("SELECT 1 FROM photos WHERE (folder=? COLLATE NOCASE OR substr(folder,1,?)=? COLLATE NOCASE) AND status NOT IN ('missing','archived')"
                     " AND id NOT IN (SELECT value FROM json_each(?)) LIMIT 1", (to, len(to) + 1, to + "/", json.dumps(ids))).fetchone() is not None


def waiting(lib: Library) -> dict[str, list[int]]:
    """Photos whose files haven't followed yet, by the folder they go to."""
    out: dict[str, list[int]] = {}
    for pid, to in Places(lib).going.items():
        out.setdefault(to, []).append(pid)
    return out


def left_empty(lib: Library, path: str) -> None:
    """A folder that was moved: take the empty ones away that it leaves behind. One with a document in it stays."""
    from . import reorganize

    top = lib.abs_path(path)
    for d, _dirs, _names in os.walk(top, topdown=False):
        reorganize._rmdirs(lib, os.path.relpath(d, lib.drive_root).replace(os.sep, "/"), {path.rpartition("/")[0].lower(), ""})


def placed(lib: Library, went: dict[int, str]) -> None:
    """Their files are where they belong (or can't get there): nothing is on its way any more. {photo: folder}: one that was sent somewhere
    else meanwhile is still on its way there."""
    c = lib.conn()
    if _has(c):
        c.executemany("DELETE FROM to_place WHERE photo_id=? AND folder=?", list(went.items()))
        c.commit()


def moved_outside(lib: Library, old: str, new: str) -> None:
    """A scan found a photo under another folder. When its folder was renamed or moved in File Explorer, what was said of the folder goes
    along: a Property folder that is called something else now must not turn into family photos. The caller commits."""
    c = lib.conn()
    if not _has(c):
        return
    was, at = old.rpartition("/")[0], new.rpartition("/")[0]
    for r in c.execute("SELECT * FROM own_folders").fetchall():
        if not (was.lower() + "/").startswith(r["path"].lower() + "/") or os.path.isdir(lib.abs_path(r["path"])):
            continue
        rest = was[len(r["path"]):]  # the folders between it and the photo, which kept their names
        if not at or (rest and not at.lower().endswith(rest.lower())):
            continue
        to = at[:len(at) - len(rest)] if rest else at
        if to.rpartition("/")[2].lower() != r["path"].rpartition("/")[2].lower() and c.execute(
                "SELECT 1 FROM photos WHERE folder=? COLLATE NOCASE AND path!=? AND status NOT IN ('missing','archived') LIMIT 1", (at, new)).fetchone():
            continue  # another name, and there were photos already: the photos went there one by one, not their folder
        if to and os.path.isdir(lib.abs_path(to)):
            if not c.execute("SELECT 1 FROM own_folders WHERE path=? AND label IS NOT NULL", (to,)).fetchone():
                c.execute("INSERT OR REPLACE INTO own_folders(path, label, own, layout, levels, at) VALUES (?,?,?,?,?,?)",
                          (to, r["label"], r["own"], r["layout"], r["levels"], now()))


# ------------------------------------------------------------------ copies
def for_copy(lib: Library, out, going: set[str]) -> None:
    """The catalog of a copy with only some labels: nothing in it says that there were others."""
    out.execute("DELETE FROM meta WHERE key=?", (FOLDER_MOVE,))
    if not _has(out):
        return
    pl = Places(lib)
    for r in pl.rows.values():
        if not goes(pl.label(r["path"]), going):
            out.execute("DELETE FROM own_folders WHERE path=?", (r["path"],))
        elif r["label"]:
            out.execute("UPDATE own_folders SET label=? WHERE path=?", (_only(r["label"], going), r["path"]))
    out.execute("DELETE FROM to_place")
    out.execute("DELETE FROM own_photos WHERE NOT EXISTS (SELECT 1 FROM photos p WHERE p.id=photo_id AND p.folder=own_photos.folder COLLATE NOCASE)")
    row = out.execute("SELECT value FROM meta WHERE key=?", (NAMES,)).fetchone()
    if row:
        out.execute("UPDATE meta SET value=? WHERE key=?", (json.dumps([x for x in json.loads(row[0]) if x in going]), NAMES))


def _only(label: str, going) -> str:
    return "\n".join(x for x in parts(label) if going is None or x in going)


def stayed(lib: Library, copy_id: str, ids) -> None:
    """Which photos a copy doesn't have because of their label. An update brings the ones along whose label goes by then (clone_update.py):
    nothing else tells them from photos that were taken off the copy on purpose."""
    c = lib.conn()
    c.execute("CREATE TABLE IF NOT EXISTS copy_apart (copy_id TEXT NOT NULL, photo_id INTEGER NOT NULL, PRIMARY KEY (copy_id, photo_id))")
    c.execute("DELETE FROM copy_apart WHERE copy_id=?", (copy_id,))
    c.executemany("INSERT INTO copy_apart VALUES (?,?)", [(copy_id, i) for i in ids])
    c.commit()


def stayed_from(lib: Library, copy_id: str | None) -> set[int]:
    c = lib.conn()
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='copy_apart'").fetchone():
        return set()
    return {i for (i,) in c.execute("SELECT photo_id FROM copy_apart WHERE copy_id=?", (copy_id,))}


def join(src: Library, dst: Library, folders, going=None) -> None:
    """New photos came onto a copy: their folders have the label and the layout there that they have here."""
    pl = Places(src)
    rows = {p: pl.rows[p] for f in folders for p in _ups(f) if p in pl.rows and (not pl.rows[p]["label"] or goes(pl.rows[p]["label"], going))}
    if not rows:
        return
    c = dst.conn()
    ensure_schema(c)
    for r in rows.values():
        c.execute("INSERT OR IGNORE INTO own_folders(path, label, own, layout, levels, at) VALUES (?,?,?,?,?,?)",
                  (r["path"], _only(r["label"], going) if r["label"] else None, int(r["own"]), r["layout"], json.dumps(r["levels"]), now()))
    c.commit()
