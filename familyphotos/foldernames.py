"""The names a family gave its folders ("Fargo trip", "PEI trip") stay on the photos when the files are sorted into other folders.

Sorting moves a photo to a year and month, and its old folder's name would be gone from everything the family sees. So
when a photo is moved for the first time, or comes in from another drive (`phones.DriveSource`), the names in its first
folder become tags: the closest one an Events tag, the ones around it Keywords. Names that say nothing ("Pictures", "DCIM",
"2014", "07 July", "New folder") are left out. The tags count as coming from the file: nothing the family set or took off
is touched. The whole old path is kept as well (`lineage.origins`, and `file_changes` for a photo that was in two places).

`catch_up` does the same once for photos that were sorted before the app did this.
"""
from __future__ import annotations

import re

from . import lineage, metadata, phones
from .catalog import Library, now

_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
# a date at the start: 1994, 1994-07, 2014_07_19, 07-04-1994, 20140719
_DATE = re.compile(r"^(?:(?:19|20)\d{2}(?:[-_. ]?[01]?\d(?:[-_. ]?[0-3]?\d)?)?|[0-3]?\d[-_.][0-3]?\d[-_.](?:19|20)?\d{2})(?=$|[\s\-_,.])[\s\-_,.]*")
_ONLY_DATE = re.compile(rf"^(?:[\s\-_,.]*(?:{_MONTH}|\d+(?:st|nd|rd|th)?|(?:19|20)\d0'?s|\d0'?s|q[1-4]|to|and|&))+[\s\-_,.]*$", re.I)
_PLAIN = re.compile(
    r"^(?:(?:my|all|our|the|old|new|family|other|more|misc|random|digital|phone|iphone|android|camera|cell|google|icloud|raw|sorted|unsorted)[\s_-]*)*"
    r"(?:photos?|pictures?|pics?|images?|img|videos?|movies?|media|dcim|camera(?:\s*roll)?|downloads?|desktop|documents?|docs|folders?|files?|stuff|"
    r"misc(?:ellaneous)?|other|others|temp|tmp|originals?|edited|edits|exports?|imports?|scans?|scanned|backups?|copy|copies|archive|untitled|uploads?|"
    r"takeout|onedrive|dropbox|drive|users?|public|data|sorted|unsorted|no date|date unknown|undated|no one named|place unknown|jpe?gs?|raw|heic|mov|mp4|"
    r"iphone|android|phone|screenshots?|whatsapp|private|m4root|clip|stream|avchd|bdmv)"
    r"(?:[\s_-]*(?:\(\d+\)|\d+|backup|copy|folder|files?|from|old|new))*$", re.I)
_CAMERA = re.compile(r"^\d{3}[a-z_\d]{3,5}$|^[a-z]{0,4}[_-]?\d+$", re.I)


def whole_name(name: str) -> bool:
    """"2008 - Maybe - Lake" and "1970-1980 Farm" stay as they were written: without the years, or the doubt about them, they'd say
    something else."""
    said = metadata.vague_date(name)
    return bool(said) and not re.fullmatch(r"\d{4}'?s", said, re.I)


def clean(name: str) -> str | None:
    """What a folder's name says, without a date in front; None when it says nothing about the photos."""
    if whole_name(name):
        return re.sub(r"\s+", " ", name.replace("_", " ")).strip()[:80]
    s = _DATE.sub("", name.strip()).strip(" -_,.")
    s = re.sub(r"\s+", " ", s.replace("_", " ")).strip()
    if metadata.WRAPPER.search(name):
        return None  # "2020-3-9 PC Data" names a copied computer, not anything in its photos
    if len(s) < 2 or _ONLY_DATE.match(s) or _PLAIN.match(s) or _CAMERA.match(s) or not re.search(r"[^\W\d_]", s):
        return None
    return s[:80]


def names(folder: str) -> list[str]:
    """The telling names in a folder's path, closest first."""
    parts = [p for p in (folder or "").split("/") if p]
    top = parts[0].lower() if parts else ""
    if top == phones.DRIVE_DEST.lower():
        parts = parts[2:]  # ...and the name of the drive
    elif top == phones.DEFAULT_DEST.lower():
        return []  # a phone's own folders are the app's
    out: list[str] = []
    for p in reversed(parts):
        n = clean(p)
        if n and n.lower() not in {x.lower() for x in out}:
            out.append(n)
    return out


def tag(lib: Library, photo_id: int, folder: str) -> int:
    """Put the names in `folder` on this photo (the caller commits). One it has already, in any state, stays as it is."""
    c = lib.conn()
    n = 0
    event = True
    for name in names(folder):
        # the family may have it already as a person, a place or an occasion: once is enough
        if c.execute("SELECT 1 FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=? AND t.name=? COLLATE NOCASE",
                     (photo_id, name)).fetchone():
            continue
        years = bool(_ONLY_DATE.match(name))  # "1970-1980" says when, not what
        tid = lib.tag_id("Events" if event and not years else "Keywords", name.replace("/", " "))
        event = event and years
        n += c.execute("INSERT OR IGNORE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                       " VALUES (?,?,'file',1.0,'ok','folder name',?)", (photo_id, tid, now())).rowcount
    return n


def also_in(lib: Library, path: str, old_path: str) -> bool:
    """A photo on another drive is here already: its folder there is remembered too, as a tag and with its whole path."""
    c = lib.conn()
    lineage.ensure_schema(c)
    r = c.execute("SELECT id FROM photos WHERE path=? AND status!='missing'", (path,)).fetchone()
    if not r:
        return False
    if not c.execute("SELECT 1 FROM file_changes WHERE photo_id=? AND reason='also in' AND from_path=?", (r[0], old_path)).fetchone():
        c.execute("INSERT INTO file_changes(photo_id, reason, from_path, to_path, at) VALUES (?,'also in',?,?,?)", (r[0], old_path, path, now()))
    tag(lib, r[0], old_path.rpartition("/")[0])
    c.commit()
    return True


VERSION = "1"


def catch_up(lib: Library) -> int:
    """Once: photos the app sorted before it kept folder names."""
    if lib.meta_get("folder_names", "") == VERSION:
        return 0
    c = lib.conn()
    lineage.ensure_schema(c)
    n = 0
    for k, r in enumerate(c.execute("SELECT o.photo_id, o.orig_folder FROM origins o JOIN photos p ON p.id=o.photo_id"
                                    " WHERE p.status!='missing' AND p.kind IN ('photo','video') AND o.orig_folder IS NOT p.folder").fetchall()):
        n += tag(lib, r[0], r[1] or "") > 0
        c.commit()
    lib.meta_set("folder_names", VERSION)
    return n


