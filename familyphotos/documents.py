"""The Documents tab: PDFs, Word files, spreadsheets, slides and text files that are in the library.

They are rows in `photos` with kind='document', like before the tab. What's here answers the tab's own questions from
the index `ix_photos_documents` (catalog.py), so a library with 140,000 photos is never read through to list its letters.
The kind is written into the SQL as it stands (`kind='document'`): SQLite only uses that index when it is.
Reading only, apart from `open_here`, which asks this computer to open a file and changes nothing."""
from __future__ import annotations

import codecs
import os
import re
import subprocess
import sys

from . import metadata, search
from .catalog import Library

# what each kind of file is called in the sidebar, and which files belong to it
TYPES = {
    "pdf": (".pdf",),
    "word": (".doc", ".docx", ".odt", ".rtf", ".wpd", ".wps", ".pages"),
    "sheet": (".xls", ".xlsx", ".ods", ".numbers"),
    "slides": (".ppt", ".pptx", ".odp"),
    "text": (".txt", ".md"),
}
TYPE_OF = {ext: k for k, exts in TYPES.items() for ext in exts}
ORDERS = {
    "desc": "p.taken_at IS NULL, p.taken_at DESC, p.filename COLLATE NOCASE, p.id",
    "asc": "p.taken_at IS NULL, p.taken_at, p.filename COLLATE NOCASE, p.id",
    "name": "p.filename COLLATE NOCASE, p.id",
}
MAX_FOLDERS = 200
# text files that came with a program, not from somebody
_NOT_OURS = re.compile(r"(?:read ?me|license|licence|eula|change ?log|notices?|third[ -]party[ -]notices|requirements|thumbs|release ?notes)\b", re.I)
SNIFF_BYTES = 1 << 20


def worth_bringing(name: str, beside_program: bool = False) -> bool:
    """A document somebody would miss, for an import from another drive: not what a program put there, or Word's lock files."""
    stem, ext = os.path.splitext(name)
    if ext.lower() not in metadata.DOC_EXTS or ext.lower() == ".md" or name.startswith(("~$", ".")):
        return False
    return not _NOT_OURS.match(stem.replace("_", " ")) and not (beside_program and ext.lower() in (".txt", ".rtf"))


def _one(params: dict, key: str) -> str:
    return (params.get(key) or [""])[0]


def _inside(folder: str, parent: str) -> bool:
    return folder == parent or folder.startswith(parent + "/")


def find(lib: Library, params: dict) -> dict:
    """One page of documents, and the sidebar's counts. Each part of the sidebar is counted with the other filters on but
    not its own, so the other years stay in the list after one is picked."""
    c = lib.conn()
    chips = search.parse_query(lib, _one(params, "q"))
    where, args = search.build_where(lib, {"leaving": params.get("leaving")}, chips)
    where = "p.kind='document' AND " + where
    kind, year, folder = _one(params, "type"), _one(params, "year"), _one(params, "folder")
    types: dict[str, int] = {}
    years: dict[str, int] = {}
    holds: dict[str, int] = {}  # documents in a folder and everything under it
    direct: set[str] = set()
    total = 0
    for f, ext, y, n in c.execute(
            f"SELECT p.folder, p.ext, substr(p.taken_at,1,4) y, COUNT(*) FROM photos p WHERE {where} GROUP BY p.folder, p.ext, y", args):
        t = TYPE_OF.get(ext, "text")
        is_t, is_y, is_f = not kind or t == kind, not year or y == year, not folder or _inside(f, folder)
        if is_t and is_y and is_f:
            total += n
        if is_y and is_f:
            types[t] = types.get(t, 0) + n
        if y and is_t and is_f:
            years[y] = years.get(y, 0) + n
        if f and is_t and is_y:
            direct.add(f)
            parts = f.split("/")
            for k in range(1, len(parts) + 1):
                up = "/".join(parts[:k])
                holds[up] = holds.get(up, 0) + n
    if kind:
        exts = TYPES.get(kind, ())
        where += f" AND p.ext IN ({','.join('?' * len(exts))})"
        args = args + list(exts)
    if year:
        where += " AND p.taken_at >= ? AND p.taken_at < ?"
        args = args + [year, year + "~"]  # "~" sorts after every digit and dash
    if folder:
        where += " AND (p.folder = ? OR substr(p.folder, 1, ?) = ?)"
        args = args + [folder, len(folder) + 1, folder + "/"]
    limit = max(1, min(int(_one(params, "limit") or 200), 1000))
    offset = max(0, int(_one(params, "offset") or 0))
    order = ORDERS.get(_one(params, "order"), ORDERS["desc"])
    # which ones first, inside the index; then only this page's rows are read
    ids = [r[0] for r in c.execute(f"SELECT p.id FROM photos p WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?", args + [limit, offset])]
    rows: dict[int, dict] = {}
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        for r in c.execute("SELECT id, path, folder, filename, ext, kind, size, mtime, taken_at, date_source, thumb, status FROM photos"
                           f" WHERE id IN ({','.join('?' * len(part))})", part):
            rows[r["id"]] = {**dict(r), "type": TYPE_OF.get(r["ext"], "text")}
    shown = sorted(direct | ({folder} if folder in holds else set()), key=lambda f: (-holds[f], f.lower()))
    return {
        "total": total, "offset": offset, "items": [rows[i] for i in ids if i in rows], "chips": chips,
        "types": [{"type": t, "n": types[t]} for t in TYPES if types.get(t)],
        "years": [{"y": y, "n": n} for y, n in sorted(years.items(), reverse=True)],
        "folders": [{"folder": f, "n": holds[f]} for f in shown[:MAX_FOLDERS]],
    }


class CantOpen(Exception):
    """A document that can't be opened, in words for the family."""


def file_of(lib: Library, pid: int) -> str:
    """The document's file, only when it is one: the row says so, and the file is on this drive and of a kind that only
    holds words and numbers. The page sends a number, never a path."""
    r = lib.conn().execute(
        "SELECT path, ext FROM photos WHERE id=? AND kind='document' AND status NOT IN ('missing','archived')", (pid,)).fetchone()
    if not r:
        raise CantOpen("That document isn't in your library any more.")
    p = os.path.realpath(lib.abs_path(r["path"]))
    root = os.path.realpath(lib.drive_root)
    try:
        here = os.path.normcase(os.path.commonpath([p, root])) == os.path.normcase(root)
    except ValueError:  # on another drive
        here = False
    if not here or os.path.splitext(p)[1].lower() not in metadata.DOC_EXTS:
        raise CantOpen("That document can't be opened from here.")
    if not os.path.isfile(p):
        raise CantOpen("The document isn't on your drive any more. Use Manage › Settings and help › Refresh to bring the list up to date.")
    return p


def open_here(lib: Library, pid: int, how: str = "program") -> None:
    """Open a document in this computer's own program, or show it in its folder. The app only ever answers this computer."""
    _open(file_of(lib, pid), how == "folder")


def show_file(p: str) -> None:
    """Show a file of the app's own in its folder (sharefile.py)."""
    _open(p, True)


def _open(p: str, folder: bool) -> None:
    if sys.platform == "win32":
        if folder:
            subprocess.Popen(f'explorer /select,"{p}"')  # noqa: S603 (Explorer reads its own quotes; a file name can't hold one)
        else:
            os.startfile(p)  # noqa: S606 (a document that's in the library, checked above)
        return
    if sys.platform == "darwin":
        cmd = ["open", "-R", p] if folder else ["open", p]
    else:
        cmd = ["xdg-open", os.path.dirname(p) if folder else p]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603


def text_type(path: str) -> str:
    """How a text file is written: files from older Windows programs aren't UTF-8, and their é and “ came out as question marks."""
    try:
        with open(path, "rb") as f:
            head = f.read(SNIFF_BYTES)
    except OSError:
        head = b""
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "text/plain; charset=utf-16"
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head)  # (a letter cut in two at the end is fine)
        return "text/plain; charset=utf-8"
    except UnicodeDecodeError:
        return "text/plain; charset=windows-1252"
