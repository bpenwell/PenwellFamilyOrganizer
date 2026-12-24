"""Manage › Original folders: every folder as it was when the app first saw it, with its own name and place, also after the photos were
sorted into others, renamed or thrown out as copies. Nothing moves and nothing is written.

A photo's first folder is `lineage.origins` (written before the app's first change to it), or else the one it's in. Three more ways into a
folder, so that a set stays whole: a photo that was deleted as a copy is stood in for by the one that was kept (the same picture:
`content_key`); a photo that was on another drive too is in its folder there (`also in`); and a merge of two drives keeps both.
"""
from __future__ import annotations

from . import lineage
from .catalog import Library

LIVE = "p.status NOT IN ('missing','archived') AND p.kind IN ('photo','video')"


def folders(lib: Library) -> dict[str, list[tuple]]:
    """{first folder: [(first file name, photo id, moved)]}, in the order the files had there."""
    c = lib.conn()
    lineage.ensure_schema(c)
    out: dict[str, dict[int, tuple]] = {}
    live, by_key = set(), {}
    for pid, folder, filename, key, o_folder, o_name, o_key in c.execute(
            "SELECT p.id, p.folder, p.filename, p.content_key, o.orig_folder, o.orig_filename, o.content_key"
            f" FROM photos p LEFT JOIN origins o ON o.photo_id=p.id WHERE {LIVE}"):
        live.add(pid)
        for k in (key, o_key):
            if k:
                by_key.setdefault(k, pid)
        first = folder if o_folder is None else o_folder
        out.setdefault(first, {})[pid] = (o_name or filename, pid, first != folder)
    # copies that were deleted: the picture that was kept was in their folder too. Only gone rows count: an archived or missing photo isn't
    # a copy that was thrown out, it's just not in the album.
    for folder, name, key in c.execute(
            "SELECT o.orig_folder, o.orig_filename, o.content_key FROM origins o LEFT JOIN photos p ON p.id=o.photo_id"
            " WHERE p.id IS NULL AND o.content_key IS NOT NULL"):
        if key in by_key:
            out.setdefault(folder or "", {}).setdefault(by_key[key], (name, by_key[key], True))
    for pid, path in c.execute("SELECT photo_id, from_path FROM file_changes WHERE reason='also in'"):
        if pid in live and path:
            folder, _, name = path.rpartition("/")
            out.setdefault(folder, {}).setdefault(pid, (name, pid, True))
    return {f: sorted(rows.values(), key=lambda r: ((r[0] or "").lower(), r[1])) for f, rows in out.items()}


def tree(lib: Library) -> dict[str, dict]:
    """Every folder, also the ones with only folders in them: how many photos are in it and below, how many of them moved, and four to show."""
    out: dict[str, dict] = {"": {"count": 0, "moved": 0, "show": []}}
    for folder, rows in sorted(folders(lib).items(), key=lambda x: x[0].lower()):
        parts = folder.split("/") if folder else []
        for n in range(len(parts) + 1):
            f = out.setdefault("/".join(parts[:n]), {"count": 0, "moved": 0, "show": []})
            f["count"] += len(rows)
            f["moved"] += sum(r[2] for r in rows)
            if len(f["show"]) < 4:
                f["show"] += [r[1] for r in rows[:4 if n == len(parts) else 1]][:4 - len(f["show"])]
        out[folder]["rows"] = rows
    return out


COLS = "id, path, filename, kind, taken_at, date_source, width, height, thumb, status, view_turns, priority, live"


def _photos(lib: Library, ids: list[int]) -> dict[int, dict]:
    out = {}
    for n in range(0, len(ids), 500):
        part = ids[n:n + 500]
        out.update({r["id"]: dict(r) for r in lib.conn().execute(f"SELECT {COLS} FROM photos WHERE id IN ({','.join('?' * len(part))})", part)})
    return out


def _cards(lib: Library, t: dict, paths: list[str]) -> list[dict]:
    pics = _photos(lib, [i for p in paths for i in t[p]["show"]])
    return [{"path": p, "name": p.rpartition("/")[2], "count": t[p]["count"], "moved": t[p]["moved"],
             "show": [{"id": i, "thumb": pics[i]["thumb"]} for i in t[p]["show"] if i in pics and pics[i]["thumb"]]} for p in paths]


def page(lib: Library, t: dict, path: str = "", start: int = 0, limit: int = 200) -> dict | None:
    """One folder: the folders in it, and its own photos in the order they had. A folder that only holds one other opens that one's list too."""
    path = path.strip("/")
    if path not in t:
        path = next((p for p in t if p.lower() == path.lower()), None)
        if path is None:
            return None
    inside = sorted((p for p in t if p and p != path and p.rpartition("/")[0] == path), key=str.lower)
    rows = t[path].get("rows") or []
    part = rows[start:start + limit]
    pics = _photos(lib, [r[1] for r in part])
    items = [{**pics[r[1]], "first_name": r[0], "moved": r[2]} for r in part if r[1] in pics]
    return {"path": path, "count": t[path]["count"], "moved": t[path]["moved"], "own": len(rows), "start": start,
            "folders": _cards(lib, t, inside) if not start else [], "items": items}


def find(lib: Library, t: dict, words: str, limit: int = 60) -> dict:
    """Folders by name: every word has to be in the folder's own name."""
    want = words.lower().split()
    hits = [p for p in t if p and all(w in p.rpartition("/")[2].lower() for w in want)]
    return {"total": len(hits), "folders": _cards(lib, t, sorted(hits, key=lambda p: (p.count("/"), p.lower()))[:limit])}
