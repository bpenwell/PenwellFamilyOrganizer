"""A DVD (or a video disc) that is on the drive twice: one of the two goes as a whole, or stays as a whole.

A DVD is a folder: the video in parts of 1 GB (`VTS_01_1.VOB`, `VTS_01_2.VOB`) and the menus and lists a player reads. Without one of
them it doesn't play, so Duplicates never takes a single file out (`safety.breaks`). `look` says whether every file of one is in the other
too, from names and sizes; `take_out` then reads both whole, and only when every byte is the same does the extra one go.

It goes by renaming its folder into the Archive: one step, so a power cut can't leave half a DVD behind. Every video in it is written down
first (`lineage.record`), which is what `archive.finish_moves` reads when the app was stopped before the catalog knew. Deleting for good
archives it first, then deletes it from there. The files the catalog doesn't know (menus, lists) travel in the folder, both ways (`put_back`).
"""
from __future__ import annotations

import os

from . import diag, dupes, safety
from .catalog import Library, now

ROOTS = {"video_ts", "bdmv", "avchd"}
BESIDE = ROOTS | {"audio_ts", "jacket_p", "certificate", "arabesk"}  # what a disc, or the program that burned it, puts beside those
KINDS = {"a DVD": "DVD", "a video disc": "video disc"}

NOT_THE_SAME = "The two aren't exactly the same, so both were left alone."
CANT_READ = "One of the two couldn't be read, so both were left alone."
_LIVE = "status NOT IN ('missing','archived')"


class Stays(Exception):
    """Why a disc was left alone, in words for the family."""


def kind(folder: str) -> str:
    """'DVD', 'video disc', or '' for a folder that isn't in one."""
    return KINDS.get(safety.breaks(folder) or "", "") if _split(folder) else ""


def _split(folder: str) -> tuple[str, str] | None:
    """(the folder around the disc's own folder, that folder's name): ("Dance", "VIDEO_TS")."""
    parts = folder.split("/")
    at = next((i for i, p in enumerate(parts) if p.lower() in ROOTS), None)
    return None if at is None else ("/".join(parts[:at]), parts[at])


def disc_of(folder: str) -> str:
    """The same words for every file of one disc, '' outside of one."""
    s = _split(folder) if kind(folder) else None
    return f"{s[0]}/{s[1]}".strip("/").lower() if s else ""


def _only_a_disc(path: str) -> bool:
    """Is there nothing in this folder but a disc?"""
    try:
        with os.scandir(path) as it:
            return all(e.name.lower() in (BESIDE if safety.is_folder(e) else safety.SYSTEM_FILES) for e in it)
    except OSError:
        return False


def _whole(lib: Library, folder: str) -> str:
    """The folder that goes when this disc goes: the one around VIDEO_TS when there is nothing else in it, or else VIDEO_TS itself."""
    around, name = _split(folder)
    return around if around and _only_a_disc(lib.abs_path(around)) else f"{around}/{name}".strip("/")


def _files(lib: Library, around: str, tops: list[str]) -> dict[str, tuple[str, int]]:
    """{name from `around`, in lower case: (path on the drive, size)} of everything in these folders of it."""
    out = {}

    def failed(e):
        raise e

    try:
        for top in tops:
            for d, dirs, names in os.walk(lib.abs_path(f"{around}/{top}".strip("/")), onerror=failed):
                if not all(safety.real_folder(os.path.join(d, x)) for x in [".", *dirs]):
                    raise Stays(CANT_READ)
                rel = os.path.relpath(d, lib.drive_root).replace(os.sep, "/")
                for name in names:
                    if name.lower() in safety.SYSTEM_FILES:
                        continue
                    key = f"{rel}/{name}"[len(around) + 1 if around else 0:].lower()
                    if key in out:  # two names that differ only in capitals
                        raise Stays(NOT_THE_SAME)
                    out[key] = (f"{rel}/{name}", os.path.getsize(os.path.join(d, name)))
    except OSError:
        raise Stays(CANT_READ) from None
    return out


def _tops(lib: Library, around: str) -> list[str]:
    try:
        with os.scandir(lib.abs_path(around) if around else lib.drive_root) as it:
            return sorted(e.name for e in it if e.name.lower() in BESIDE and safety.is_folder(e))
    except OSError:
        raise Stays(CANT_READ) from None


def _rows(c, folder: str, where: str = _LIVE) -> list:
    return c.execute(f"SELECT * FROM photos WHERE path>? AND path<? AND {where} ORDER BY path", (folder + "/", folder + "0")).fetchall()  # '0' comes after '/'


def look(lib: Library, go_id: int, keep_id: int, is_outside=None) -> dict:
    """The disc that `go_id` is part of, beside the one `keep_id` is part of. Raises Stays when it can't go."""
    from . import labels

    c = lib.conn()
    go, keep = (c.execute(f"SELECT * FROM photos WHERE id=? AND {_LIVE}", (i,)).fetchone() for i in (go_id, keep_id))
    if not go or not keep:
        raise Stays(dupes.CHANGED)
    if not kind(go["folder"] or "") or not kind(keep["folder"] or ""):
        raise Stays("Both have to be part of a DVD.")
    if disc_of(go["folder"]) == disc_of(keep["folder"]):
        raise Stays("Both files are part of the same DVD, so they stay.")
    folder, other = _whole(lib, go["folder"]), _whole(lib, keep["folder"])
    if safety.under(folder, [other]) or safety.under(other, [folder]):
        raise Stays("One of the two is inside the other, so both stay.")
    why = dupes.scope_problem(is_outside or labels.outside(lib), go, keep_id, c)
    if why:
        raise Stays(why)
    around, name = _split(go["folder"])
    here = _files(lib, around, _tops(lib, around) if folder == around else [name])
    k_around, _ = _split(keep["folder"])
    there = _files(lib, k_around, _tops(lib, k_around))
    if any(k not in there or there[k][1] != n for k, (_, n) in here.items()):
        raise Stays(NOT_THE_SAME)
    ids = {r["path"]: r["id"] for r in _rows(c, other)}
    pairs = {}  # what goes -> what gets its names, tags and stories
    for r in _rows(c, folder):
        twin = there.get(r["path"][len(around) + 1 if around else 0:].lower())
        pairs[r["id"]] = ids.get(twin[0]) if twin else None
        if pairs[r["id"]] is None:
            raise Stays("Your library doesn't have all of the one to keep, so both stay. Use Manage › Import › Refresh, then come back.")
    return {"kind": kind(go["folder"]), "folder": folder, "keep_folder": other, "files": len(here), "bytes": sum(n for _, n in here.values()),
            "ids": sorted(pairs), "pairs": pairs, "same": [(p, there[k][0]) for k, (p, _) in sorted(here.items())]}


def _compare(lib: Library, d: dict, job) -> bool:
    """Read both whole. False: stopped. Raises Stays when a byte differs."""
    read, before = 0, job.done if job is not None else 0
    if job is not None:
        job.note = f"Comparing the two {d['kind']}s"
    try:
        for p, q in d["same"]:
            a, b = lib.abs_path(p), lib.abs_path(q)
            if dupes._same_file(a, b):
                raise Stays("Both are the same files under two names, so nothing would be freed. They were left alone.")
            with open(a, "rb") as f, open(b, "rb") as g:
                while True:
                    if job is not None and not job.checkpoint():
                        return False
                    x, y = f.read(1 << 22), g.read(1 << 22)
                    if x != y:
                        raise Stays(NOT_THE_SAME)
                    if not x:
                        break
                    read += len(x)
                    if job is not None:
                        job.progress(before + len(d["ids"]) * 0.98 * read / max(1, d["bytes"]))
    except OSError:
        raise Stays(CANT_READ) from None
    finally:
        if job is not None:
            job.note = ""
    return True


def take_out(lib: Library, ids: list[int], keep_id: int, action: str, job=None, is_outside=None) -> dict:
    """Archive or delete one whole disc that is on the drive twice. `ids`: every video of it, as the page showed it."""
    out = {"archived": 0, "deleted": 0, "bytes": 0, "freed": 0, "errors": []}
    c = lib.conn()
    end = (job.done if job is not None else 0) + len(ids)
    try:
        d = look(lib, ids[0], keep_id, is_outside)
        if d["ids"] != sorted(ids):
            raise Stays(dupes.CHANGED)
        if not _compare(lib, d, job):
            return out
        _into_archive(lib, d)
    except (Stays, OSError) as e:
        why = str(e) if isinstance(e, Stays) else diag.plain(e)
        r = c.execute("SELECT path FROM photos WHERE id=?", (ids[0],)).fetchone()
        out["errors"] = [{"path": r["path"] if r else "", "error": why}] * len(ids)
        if job is not None:
            job.progress(end)
        return out
    if action == "delete":  # out of the Archive: it was compared a moment ago, and its tags are with the one that stays
        r = dupes.delete_files(lib, ids, is_outside=is_outside)
        out.update(deleted=r["deleted"], freed=r["freed"], errors=r["errors"])
    else:
        out.update(archived=len(ids), bytes=d["bytes"])
    if job is not None:
        job.progress(end)
    return out


def _into_archive(lib: Library, d: dict) -> None:
    from . import archive

    base, folder = archive.archive_rel(lib), d["folder"]
    archive.ensure_schema(lib.conn())
    room = archive.MAX_PATH - len(os.path.abspath(lib.drive_root).rstrip("\\/")) - 1
    longest = max(len(p) - len(folder) for p, _ in d["same"])
    for rel in (folder, f"Long names/{d['ids'][0]}/{folder.rpartition('/')[2]}"):
        dst = archive._free_slot(lib, f"{base}/{rel}")
        if len(dst) + longest <= room:
            break
    else:
        raise Stays("Its name is too long for the Archive on this drive. Give the folder a shorter name first.")
    _move(lib, folder, dst, _rows(lib.conn(), folder), d["pairs"])


def _move(lib: Library, src: str, dst: str, rows: list, pairs: dict | None) -> None:
    """Rename the folder, with every video in it written down before and noted after. `pairs`: into the Archive; None: back out of it."""
    from . import archive, lineage

    c = lib.conn()
    noted = []
    for r in rows:
        lineage.record(lib, r["id"], f"archive (kept {pairs[r['id']]})" if pairs else "restore from archive", dst + r["path"][len(src):])
        noted.append(lineage.last_change(c, r["id"]))
    try:
        os.makedirs(os.path.dirname(lib.abs_path(dst)), exist_ok=True)
        if os.path.lexists(lib.abs_path(dst)):  # (elsewhere than on Windows, a rename would replace an empty folder)
            raise FileExistsError(dst)
        os.rename(lib.abs_path(src), lib.abs_path(dst))
    except OSError:
        c.rollback()
        for n in noted:
            lineage.unrecord(lib, n)
        raise
    for r in rows:
        new = dst + r["path"][len(src):]
        if pairs:
            dupes._merge_into(c, r["id"], pairs[r["id"]])
        else:
            c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (new, r["path"]))
        parent, _, name = new.rpartition("/")
        c.execute("UPDATE photos SET path=?, folder=?, filename=?, status=?, archived_from=?, archived_at=? WHERE id=?",
                  (new, parent, name, "archived" if pairs else "ok", r["path"] if pairs else None, now() if pairs else None, r["id"]))
    for e in {r["event_id"] for r in rows}:
        archive._recount(c, e)
    c.commit()


def _archived(lib: Library, r):
    """Where the disc of this archived video is in the Archive, and where it came from: the widest folder that is only a disc first."""
    from . import archive

    orig = r["archived_from"] or ""
    folder = orig.rpartition("/")[0]
    if not kind(folder):
        return
    around, name = _split(folder)
    for was in ([around] if around else []) + [f"{around}/{name}".strip("/")]:
        inner = orig[len(was):]
        src = r["path"][:-len(inner)]
        if r["path"].endswith(inner) and src.startswith(archive.archive_rel(lib) + "/") and os.path.isdir(lib.abs_path(src)) \
                and (was != around or _only_a_disc(lib.abs_path(src))):
            yield src, was


def put_back(lib: Library, r) -> int:
    """Put the whole disc this archived video is part of back where it was. 0: that can't be done in one go, or it isn't a disc."""
    c = lib.conn()
    for src, was in _archived(lib, r):
        rows = _rows(c, src, "status!='missing'")
        if os.path.lexists(lib.abs_path(was)) or _rows(c, was, "1") or any(x["archived_from"] != was + x["path"][len(src):] for x in rows):
            continue
        _move(lib, src, was, rows, None)
        return len(rows)
    return 0


def sweep(lib: Library, r) -> int:
    """The last video of an archived disc was deleted for good: its menus and lists go too. Returns the bytes freed."""
    c = lib.conn()
    for src, _ in _archived(lib, r):
        if _rows(c, src, "1"):
            continue
        freed = 0
        for d, dirs, names in os.walk(lib.abs_path(src), topdown=False):
            try:
                for name in names:
                    p = os.path.join(d, name)
                    size = os.path.getsize(p)
                    os.remove(p)
                    freed += size
                os.rmdir(d)
            except OSError:  # in use: it stays in the Archive, where it harms nobody
                pass
        return freed
    return 0
