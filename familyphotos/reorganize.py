"""Reorganize: move photos and videos into a new folder layout, from Manage › Folders › Sort photos.

The family asked for this (2.7): when the drive is first set up, and again whenever new photos are copied
onto it, Hand-Down Drive can file everything into one tidy folder layout. It works like every other change to
family files:

Options (`default_options`, checked by `check_options`): `layout` (LAYOUTS), `dest`, `scope` (all / outside / folder)
and `folder`; `months` (MONTH_STYLES: "name" 2009/July, "number" 2009/07, "legacy" 2009/2009-07 July, which
options saved before month styles existed come back as, so new photos join the old folders); `decades` (1990s/1994/...);
`undated` ("folder": Date unknown/<old folder>, "stay": left where they are); `videos` ("together": photos and
videos share folders, and "Lake trip videos" or "Videos" in an old folder name is merged with "Lake trip";
"separate": a Videos folder of their own); `names` ("keep", or "date" to start file names with the date); `work` ("stay": photos in a folder that also holds documents, a web
page or a program belong to it and stay with it; "move": sort those too); `keep` and `loose`: folders never touched, see `never_move`.

Photos from Import from phone are sorted by themselves right after the import, with the options picked here (filing.py):
the same plan, moves and undo, without the preview.

1. `plan(lib, options)` works out where each photo goes and writes the whole plan to
   `_PhotoLibrary/plans/reorganize-<run>.json`. Nothing on the drive changes. The page shows a preview:
   the new folders with counts, and every move.
2. After the family confirms, `Reorganizer(lib, run)` applies that plan as a `jobs.Job` (pause, stop,
   progress). Before each file moves, a line goes into `_PhotoLibrary/plans/undo-reorganize-<run>.jsonl`
   and `lineage.record` notes where it was, so every photo still links back to its original.
3. `Reorganizer(lib, run, undo=True)` puts every file of a run back where it was.

Safety:
* Files are only ever renamed on the same drive, never copied and never deleted, and never moved over
  another file: a name already taken gets " (2)", " (3)", ...
* Only live photos and videos in the library's folders move (`labels.outside`). The main folder may be there already without
  being in the library: the page asks first, and what it holds stays out of the library (`joins`, `labels.open_for_sorting`).
* Archived photos (`_PhotoLibrary/Archive`), hidden photos (sealed in
  `_PhotoLibrary/Vault`, not in the catalog), the old Deleted folder, documents and anything else inside the
  library folder stay where they are.
* Sidecar files that belong to a photo (IMG_1.xmp, IMG_1.jpg.xmp, IMG_1.aae, MVI_1.thm, a RAW file shot with
  the JPEG) move with it.
* Before the first move, every file on the drive is listed in `plans/before-<run>.jsonl.gz`, and after the last one each is
  looked for again, documents too (safety.py). The undo lines are on the drive before the move they describe.
* The catalog row keeps its id, so tags, faces, people, events and duplicates stay linked; stories (keyed by
  path) follow the new path. Folders left empty by the move are removed (the undo makes them again).
* Libraries that keep their catalog on this computer never write to the drive, so they can't reorganize.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime

from . import diag, jobs, labels, livephotos, metadata, ownfolders, safety
from .catalog import Library, now

PLAN_PREFIX = "reorganize-"
UNDO_PREFIX = "undo-reorganize-"
META_KEY = "reorganize"
DEFAULT_DEST = "Photos"
KINDS = ("photo", "video")

LAYOUTS = {
    "year_month": {"title": "Year, then month", "example": "2009/July/IMG_1234.jpg",
                   "blurb": "A folder for each year, and a folder for each month inside it."},
    "year_event": {"title": "Year, then event", "example": "2009/July 4 Lake trip/IMG_1234.jpg",
                   "blurb": "A folder for each year, and one for each day or trip inside it."},
    "year_folder": {"title": "Year, keeping folder names", "example": "2009/Lake trip/IMG_1234.jpg",
                    "blurb": "A folder for each year. Photos keep the name of the folder they were in."},
    "year": {"title": "Year only", "example": "2009/IMG_1234.jpg",
             "blurb": "Just one folder for each year."},
    "person": {"title": "Person, then year", "example": "Alex/2009/IMG_1234.jpg",
               "blurb": "Photos of more than one person go to "
                        "\"Several people\", photos of no one named to \"No one named\"."},
    "place": {"title": "Place, then year", "example": "USA/Maine/Bar Harbor/2009/IMG_1234.jpg",
              "blurb": "Photos with no place go to \"Place unknown\"."},
    "custom": {"title": "Your own order", "example": "USA/Maine/2009/July/IMG_1234.jpg",
               "blurb": "Pick what the folders are named after, and what goes inside what."},
}
# what "Your own order" is made of, from the outside in
LEVELS = {"year": "Year", "month": "Month", "event": "Event", "person": "Person", "people": "With or without people", "place": "Place", "folder": "Folder it was in"}

# how month and day folders are named ("legacy" is how it named them at first; families who filed that way keep it)
MONTH_STYLES = {
    "name": {"title": "Month names", "example": "2009/July", "event_example": "2009/July 4 Lake trip"},
    "number": {"title": "Month numbers", "example": "2009/07", "event_example": "2009/07-04 Lake trip"},
    "legacy": {"title": "Year, number and name", "example": "2009/2009-07 July",
               "event_example": "2009/2009-07-04 Lake trip"},
}
UNDATED = ("folder", "stay")

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
NO_DATE = "Date unknown"
SEVERAL = "Several people"
NO_ONE = "No one named"
NO_PLACE = "Place unknown"
NO_EVENT = "Other photos"
WITH_PEOPLE, WITHOUT = "With people", "No people"  # one nobody looked at yet, or that might have somebody in it, is with the people
VIDEOS = "Videos"

# a photo's date that is only a guess (folder name, file date, a camera clock that was wrong) doesn't say
# which year folder it belongs in (unless the folder itself was named after a date, `_when`): those keep their old folder name under "Date unknown"
GUESSED_DATES = {"folder", "suspect", "file"}
# files that belong to a photo and move with it: edit notes, iPhone edits, video thumbnails and camera RAW
# files shot alongside a JPEG (Hand-Down Drive doesn't list RAW files, so they would be left behind), and an iPhone Live
# Photo's clip (IMG_1.MOV beside IMG_1.HEIC; livephotos.py keeps it out of the catalog, while a real video of the
# same name is in the catalog and so never taken for a sidecar)
SIDECAR_EXTS = (".xmp", ".aae", ".thm", ".moi", ".cr2", ".cr3", ".nef", ".arw", ".dng", ".orf", ".rw2", ".raf", ".nrw", ".crw", ".sr2", ".srw", ".pef",
                ".mov", ".mp4")
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_SKIP_TOP = {"system volume information", "$recycle.bin", "recycler", "found.000"}
_LEAD_DATE = re.compile(r"^\s*(19|20)\d\d([-_. ]\d\d){0,2}\s*[-_.]?\s*")
_NAME_DATE = re.compile(r"(?<!\d)(19|20)\d\d[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")
# "videos" "home movies" "pictures": words that only say what kind of file is inside. With videos kept together,
# "Lake trip videos", "Lake trip - Photos" and "Lake trip" are one folder, and a folder called just "Videos" (or a
# camera's "DCIM", "100APPLE") says nothing about the photos, so it adds no folder of its own
_MEDIA = r"(?:home\s+(?:movies?|videos?)|videos?|movies?|clips|photos|pictures|pics|images)"
_TRAIL_MEDIA = re.compile(rf"[\s\-_.,&+]*[(\[]?\s*(?<![A-Za-z0-9]){_MEDIA}\s*[)\]]?\s*$", re.IGNORECASE)
_LEAD_MEDIA = re.compile(rf"^\s*[(\[]?\s*{_MEDIA}(?![A-Za-z0-9])(?:\s+(?:of|from))?\s*[)\]]?[\s\-_.,:&+]*",
                         re.IGNORECASE)
_GENERIC = re.compile(rf"^(?:(?:my|our|the|all)\s+{_MEDIA}|{_MEDIA}|dcim|camera|camera roll|camera uploads|"
                      r"\d{3}[a-z0-9_]{5})$", re.IGNORECASE)  # 100APPLE, 101CANON, 100_PANA: a camera's own folders
_ONLY_MONTH = re.compile(r"\d{4}-\d\d")
_OUR_DATE = re.compile(r"\d{4}-\d\d-\d\d ")  # as `target_name` writes it
MAX_PATH = 259  # Windows Explorer still trips over longer paths


class CantReorganize(Exception):
    pass


# ------------------------------------------------------------------ names
def clean(name: str, fallback: str = "Untitled", limit: int = 60) -> str:
    """A folder or file name Windows accepts: no reserved characters, no trailing dots or spaces."""
    s = _BAD.sub(" ", str(name or ""))
    s = re.sub(r"\s+", " ", s).strip().strip(".").strip()
    s = s[:limit].rstrip(" .")
    if not s or s.split(".")[0].upper() in _RESERVED:
        return fallback
    return s


def _lib_rel(lib: Library) -> str | None:
    rel = os.path.relpath(lib.lib_dir, lib.drive_root).replace(os.sep, "/")
    return None if rel.startswith("..") or os.path.isabs(rel) else rel


def can_apply(lib: Library) -> str | None:
    """None when this library may move files, else why not."""
    if (lib.info or {}).get("stored_on") == "computer":
        return ("This drive was set up so nothing on it is ever changed. "
                "Its photos can't be sorted into folders.")
    if _lib_rel(lib) is None:
        return "The library folder isn't on the photos' drive, so its photos can't be sorted into folders."
    return None


def clean_dest(lib: Library, dest: str) -> str:
    """The folder everything goes into, relative to the drive root, checked."""
    parts = [p for p in re.split(r"[\\/]+", str(dest or "").strip()) if p.strip()]
    if not parts:
        raise CantReorganize("Type the name of the folder to put the photos in, like Photos.")
    if any(p.strip() in (".", "..") for p in parts) or re.match(r"^[A-Za-z]:", parts[0]):
        raise CantReorganize("Give a folder on this drive, like Photos or Family/Photos.")
    out = [clean(p, "Photos") for p in parts]
    rel = "/".join(out)
    lib_rel = (_lib_rel(lib) or "").lower()
    if out[0].lower() in _SKIP_TOP or (lib_rel and (rel.lower() == lib_rel or rel.lower().startswith(lib_rel + "/"))):
        raise CantReorganize("That folder is kept for Windows or for Hand-Down Drive. Pick another name.")
    return rel


def sorts_into(lib: Library) -> str:
    """Where a photo goes with the options picked now, as an example folder: "Photos/2024/July"."""
    o = {**default_options(), **(saved_options(lib) or {})}
    style = MONTH_STYLES.get(o["months"], MONTH_STYLES["name"])
    ex = {"year_month": style["example"], "year_event": style["event_example"]}.get(
        o["layout"], LAYOUTS.get(o["layout"], LAYOUTS["year_month"])["example"].rpartition("/")[0])
    return _join(o["dest"], ex.replace("2009", "2000s/2009", 1) if o["decades"] else ex)


def _split(rel: str) -> tuple[str, str]:
    return tuple(rel.rsplit("/", 1)) if "/" in rel else ("", rel)  # type: ignore[return-value]


def _join(*parts: str) -> str:
    return "/".join(p.strip("/") for p in parts if p and p.strip("/"))


def _strip_year(name: str, year: str) -> str:
    """'2005 Lake Trip' in a 2005 folder is just 'Lake Trip'."""
    if year and name.strip().startswith(year):
        rest = _LEAD_DATE.sub("", name, count=1).strip(" -_.")
        return rest or name
    return name


def media_folder_name(name: str) -> str:
    """A folder name without the words that only say photos or videos are in it: 'Lake trip videos',
    'Lake trip - Photos' and 'Videos (Lake trip)' are all 'Lake trip'. '' for a folder that is only such a word
    ('Videos', 'Home Movies', 'My Pictures') or a camera's own folder ('DCIM', '100APPLE')."""
    s = str(name or "").strip()
    if not s or _GENERIC.match(s):
        return ""
    for _ in range(4):
        t = _LEAD_MEDIA.sub("", _TRAIL_MEDIA.sub("", s, count=1), count=1).strip(" -_.,()[]")
        if t == s:
            break
        s = t
    return "" if not s or _GENERIC.match(s) else s


def _folder_leaf(folder: str, together: bool) -> str:
    """The name the old folder lends a new one. With videos kept together, media words are left out, and a folder
    called just 'Videos' or 'DCIM' lends its parent's name ('Lake trip/Videos' is 'Lake trip')."""
    parts = [p for p in (folder or "").split("/") if p]
    if not together:
        return parts[-1] if parts else ""
    for p in reversed(parts[-4:]):
        leaf = media_folder_name(p)
        if leaf:
            return leaf
    return ""


# ------------------------------------------------------------------ options
def default_options() -> dict:
    return {"layout": "year_month", "dest": DEFAULT_DEST, "scope": "all", "folder": "",
            "videos": "together", "names": "keep", "months": "name", "decades": False, "undated": "folder",
            "work": "stay", "keep": [], "loose": [], "levels": ["place", "year", "month"], "within": ""}


def check_levels(levels) -> list[str]:
    out = [x for x in dict.fromkeys(str(x) for x in (levels if isinstance(levels, (list, tuple)) else [])) if x in LEVELS]
    if not out:
        raise CantReorganize("Pick at least one thing to name the folders after.")
    return out


ARCHIVE_DOCS = 100  # a top folder with this many documents is somebody's filing system, not a photo folder


def never_move(lib: Library, o: dict | None = None) -> list[str]:
    """Folders nothing is ever moved out of: the ones the family picked (`keep`), and top folders full of documents until
    somebody says otherwise (`loose`). Kept to by every sort, also the ones that run by themselves."""
    o = o if o is not None else (saved_options(lib) or {})
    loose = {str(f).lower() for f in o.get("loose") or []}
    own = {str(o.get("dest") or DEFAULT_DEST).lower(), (_lib_rel(lib) or "").lower()}
    n: dict[str, list] = {}
    for (folder,) in lib.conn().execute("SELECT folder FROM photos WHERE kind='document' AND status NOT IN ('missing','archived') AND folder!=''"):
        top = folder.split("/")[0]
        n.setdefault(top.lower(), [top, 0])[1] += 1
    auto = [top for low, (top, k) in n.items() if k >= ARCHIVE_DOCS and low not in loose and low not in own]
    keep = [str(f).strip("/") for f in o.get("keep") or [] if str(f).strip("/")]
    return sorted({f.lower(): f for f in auto + keep}.values(), key=str.lower)


def never_moves(lib: Library, o: dict | None = None):
    """path -> is it in a folder that is never touched? The folder said last on the way down counts, so one inside can be let go."""
    o = o if o is not None else (saved_options(lib) or {})
    kept, loose = never_move(lib, o), [str(f) for f in o.get("loose") or []]
    return lambda path: bool(kept) and safety.nearest(path, kept, loose)


def set_never(lib: Library, keep, loose) -> list[str]:
    """The family ticked folders: kept at once, also for sorting that runs by itself, whether or not they sort now."""
    save_options(lib, {**(saved_options(lib) or default_options()), "keep": _folder_list(keep), "loose": _folder_list(loose)})
    return never_move(lib)


def _folder_list(v) -> list[str]:
    return ["/".join(p for p in re.split(r"[\\/]+", str(f)) if p.strip()) for f in (v if isinstance(v, list) else [])][:500]


def check_options(lib: Library, opts: dict | None) -> dict:
    o = {**default_options(), **{k: v for k, v in (opts or {}).items() if v is not None}}
    if o["layout"] not in LAYOUTS:
        raise CantReorganize("Pick how the folders should look.")
    if o["scope"] not in ("all", "outside", "folder"):
        raise CantReorganize("Pick which photos to move.")
    if o["videos"] not in ("together", "separate"):
        o["videos"] = "together"
    if o["names"] not in ("keep", "date"):
        o["names"] = "keep"
    if o["months"] not in MONTH_STYLES:
        o["months"] = "name"
    if o["undated"] not in UNDATED:
        o["undated"] = "folder"
    if o["work"] not in ("stay", "move"):
        o["work"] = "stay"
    for k in ("keep", "loose"):
        o[k] = _folder_list(o[k])
    o["levels"] = check_levels(o["levels"]) if o["layout"] == "custom" else default_options()["levels"]
    o["within"] = "/".join(p for p in re.split(r"[\\/]+", str(o["within"] or "")) if p.strip())
    if o["within"]:  # sorting inside one folder: nothing leaves it, and nothing else comes in
        o.update(dest=o["within"], scope="folder", folder=o["within"])
    o["decades"] = o["decades"] is True or str(o["decades"]).lower() in ("1", "true", "yes", "on")
    o["dest"] = clean_dest(lib, o["dest"])
    o["folder"] = "/".join(p for p in re.split(r"[\\/]+", str(o.get("folder") or "")) if p.strip())
    if o["scope"] == "folder" and not o["folder"]:
        raise CantReorganize("Pick the folder whose photos should be moved.")
    return {k: o[k] for k in default_options()}


def saved_options(lib: Library) -> dict | None:
    """The options of the last reorganize. Ones applied before month styles existed filed months as
    '2009-07 July': they come back as "legacy", so new photos go into the same folders as the old ones."""
    try:
        v = lib.meta_get(META_KEY)
        o = json.loads(v) if v else None
    except (ValueError, TypeError):
        return None
    if isinstance(o, dict) and o.get("applied") and "months" not in o:
        o["months"] = "legacy"
    return o if isinstance(o, dict) else None


def save_options(lib: Library, opts: dict) -> None:
    lib.meta_set(META_KEY, json.dumps(opts))


def out_of_place(lib: Library) -> int:
    """How many photos and videos aren't where the options in use put them: sorted another way before, sorting was
    stopped halfway, or copied onto the drive by hand. 0 when the family never sorted."""
    o = saved_options(lib)
    if not o or not o.get("applied") or can_apply(lib):
        return 0
    try:
        return len(plan(lib, {**o, "scope": "all", "folder": ""}, write=False)["moves"])
    except CantReorganize:  # the main folder was marked as work or private since
        return 0


def waiting(lib: Library) -> int | None:
    """After a first reorganize: how many live photos and videos are still outside the chosen folder
    (new photos copied onto the drive since). None when the family never reorganized."""
    o = saved_options(lib)
    if not o or not o.get("applied"):
        return None
    dest = o.get("dest") or ""
    if not dest:
        return None
    lib_rel = _lib_rel(lib) or "\x00"
    pl = ownfolders.Places(lib)
    inside = tuple(x.lower() + "/" for x in (dest, lib_rel))
    return sum(n for folder, n in lib.conn().execute(
        "SELECT folder, COUNT(*) FROM photos WHERE status NOT IN ('missing','archived') AND kind IN ('photo','video') GROUP BY folder")
        if not (folder.lower() + "/").startswith(inside) and pl.own(folder) is None)


def _like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ------------------------------------------------------------------ where each photo goes
class _Facts:
    """What the layouts need to know, read in a few queries instead of one per photo."""

    def __init__(self, lib: Library, ids: list[int], layouts: set[str]):
        """`layouts`: the layouts in use, and the levels of the ones that are made of those."""
        c = lib.conn()
        self.people: dict[int, list[str]] = {}
        self.places: dict[int, list[str]] = {}
        self.events: dict[int, dict] = {}
        self.orig_folder: dict[int, str] = {}
        self.sorted_to: dict[int, str] = {}  # where the app's own last sort put each photo
        self.undated_name: dict[int, tuple[str, str]] = {}  # photos this put a date in front of: (that name, before)
        try:
            for r in c.execute("SELECT photo_id, from_path, to_path FROM file_changes WHERE reason='reorganize' ORDER BY id"):
                self.sorted_to[r[0]] = r[2]
                was, now_ = _split(r[1])[1], _split(r[2])[1]
                if _OUR_DATE.match(now_) and not _OUR_DATE.match(was):
                    self.undated_name[r[0]] = (now_, was)
        except Exception:  # noqa: BLE001 - nothing was ever moved
            pass
        if "person" in layouts:
            for r in c.execute("SELECT pt.photo_id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                               " WHERE t.grp='People' AND pt.status='ok' ORDER BY t.name"):
                self.people.setdefault(r[0], []).append(r[1])
        self.nobody: set[int] = set()
        self.not_looked: set[int] = set()
        if "people" in layouts:
            from . import bestshot

            bestshot.ensure_schema(c)
            # (an app that can't look for people calls every photo one without: here that has to have been seen)
            for i, level, seen in c.execute(f"SELECT p.id, {bestshot.level_sql(c)}, EXISTS (SELECT 1 FROM people_hint h WHERE h.photo_id=p.id) FROM photos p WHERE p.status NOT IN ('missing','archived') AND p.kind IN ('photo','video')"):
                if level == bestshot.NO and seen:
                    self.nobody.add(i)
                elif level in (bestshot.NO, bestshot.NOT_YET):
                    self.not_looked.add(i)
        if "place" in layouts:
            for r in c.execute("SELECT pt.photo_id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                               " WHERE t.grp='Places' AND pt.status='ok'"):
                self.places.setdefault(r[0], []).append(r[1])
        if layouts & {"year_event", "event", "place"}:
            for r in c.execute("SELECT id, name, place, folder, start_at FROM events"):
                self.events[r["id"]] = dict(r)
        try:
            for r in c.execute("SELECT photo_id, orig_folder FROM origins"):
                self.orig_folder[r[0]] = r[1] or ""
        except Exception:  # noqa: BLE001 - no origins table until the first change
            pass


def _dated(r) -> bool:
    return bool(r["taken_at"]) and (r["date_source"] or "") not in GUESSED_DATES


def _when(r, facts: _Facts) -> tuple[int, int | None, int | None] | None:
    """The year, month and day to file a photo under, without the parts nobody knows. When only its folder says when it
    was taken ("1994-07 Lake"), that counts, unless the folder is about a download or a scan."""
    if _dated(r):
        m, d = r["taken_at"][5:7], r["taken_at"][8:10]
        return int(r["taken_at"][:4]), int(m) if m.isdigit() and 1 <= int(m) <= 12 else None, int(d) if d.isdigit() else None
    if r["taken_at"] and r["date_source"] == "folder":
        return metadata.folder_date(facts.orig_folder.get(r["id"], r["folder"]) or "")
    return None


def _undated_folder(r, facts: _Facts, together: bool = True) -> str:
    """'Date unknown/<the folder it came from>', so photos without a sure date keep their context."""
    orig = facts.orig_folder.get(r["id"], r["folder"]) if facts.orig_folder else r["folder"]
    leaf = clean(_folder_leaf(orig or "", together), "")
    return _join(NO_DATE, leaf) if leaf and leaf != NO_DATE else NO_DATE


def _year_dir(year: str, decades: bool) -> str:
    """'1994', or '1990s/1994' with decade folders."""
    return _join(f"{year[:3]}0s", year) if decades and year[:3].isdigit() else year


def _month_label(year: str, m: int, style: str) -> str:
    if style == "number":
        return f"{m:02d}"
    if style == "legacy":
        return f"{year}-{m:02d} {MONTHS[m - 1]}"
    return MONTHS[m - 1]


def _day_label(day: str, style: str) -> str:
    """The date part of an event folder: 'July 4', '07-04' or '2009-07-04'."""
    if style == "legacy" or not re.fullmatch(r"\d{4}-\d\d-\d\d", day or "") or not 1 <= int(day[5:7]) <= 12:
        return day
    if style == "number":
        return day[5:10]
    return f"{MONTHS[int(day[5:7]) - 1]} {int(day[8:10])}"


def target_folder(r, layout, facts: _Facts) -> str:
    """The folder (relative to the destination) one photo belongs in. `layout` is the checked options (or, as
    before, just the layout's key, with every other option at its default)."""
    o = {**default_options(), **(layout if isinstance(layout, dict) else {"layout": layout})}
    layout, style, together = o["layout"], o["months"], o["videos"] != "separate"
    when = _when(r, facts)
    year = f"{when[0]:04d}" if when else ""
    ydir = _year_dir(year, o["decades"]) if year else ""
    if layout == "person":
        return _join(_who(r, facts), ydir or NO_DATE)
    if layout == "place":
        return _join(_where(r, facts), ydir or NO_DATE)
    if layout == "custom":
        return _by_levels(r, o, facts, when, ydir)
    if not when:
        return _undated_folder(r, facts, together)
    if layout == "year":
        return ydir
    if layout == "year_month":
        return _join(ydir, _month_label(year, when[1], style)) if when[1] else ydir
    if layout == "year_folder":
        orig = facts.orig_folder.get(r["id"], r["folder"]) or ""
        leaf = clean(_strip_year(_folder_leaf(orig, together), year), "") if orig else ""
        return _join(ydir, leaf) if leaf and leaf != year else ydir
    # year_event
    label = _event_label(r, facts, when, style, together)
    return _join(ydir, label) if label else ydir


def _who(r, facts: _Facts) -> str:
    names = facts.people.get(r["id"]) or []
    return clean(names[0], NO_ONE) if len(names) == 1 else SEVERAL if names else NO_ONE


def _where(r, facts: _Facts) -> str:
    places = facts.places.get(r["id"]) or []
    place = max(places, key=lambda p: (p.count("/"), len(p))) if places else \
        ((facts.events.get(r["event_id"]) or {}).get("place") or "")
    parts = [clean(p, "") for p in re.split(r"[/|]", place) if p.strip()] if place else []
    return _join(*([p for p in parts if p][:6] or [NO_PLACE]))


def _by_levels(r, o: dict, facts: _Facts, when, ydir: str) -> str:
    """The folder for "Your own order". A photo without a sure date has "Date unknown" once, in place of its year and month."""
    style, together, year = o["months"], o["videos"] != "separate", f"{when[0]:04d}" if when else ""
    out: list[str] = []
    for level in o["levels"]:
        if level in ("year", "month") and not when:
            part = "" if NO_DATE in out else NO_DATE
        elif level == "year":
            part = ydir
        elif level == "month":
            part = _month_label(year, when[1], style) if when[1] else ""
        elif level == "event":
            part = _event_label(r, facts, when, style, together) if when else NO_EVENT
        elif level == "person":
            part = _who(r, facts)
        elif level == "people":
            part = WITHOUT if r["id"] in facts.nobody else WITH_PEOPLE
        elif level == "place":
            part = _where(r, facts)
        else:
            orig = facts.orig_folder.get(r["id"], r["folder"]) or ""
            leaf = _folder_leaf(orig, together)
            part = clean(_strip_year(leaf, year) if year and "year" in o["levels"] else leaf, "")
        if part:
            out.append(part)
    return _join(*out)


def _event_label(r, facts: _Facts, when, style: str, together: bool) -> str:
    """The folder of an event: 'July 4 Lake trip'. '' when nothing is known that the year doesn't say."""
    ev = facts.events.get(r["event_id"]) if r["event_id"] else None
    if not ev:
        return NO_EVENT
    year = f"{when[0]:04d}"
    day = (ev.get("start_at") or r["taken_at"])[:10]
    name = ev.get("name") or _folder_leaf(ev.get("folder") or "", together)
    if _ONLY_MONTH.fullmatch(name):  # Import from phone's own month folders name no event
        name = ""
    name = clean(_strip_year(name, year), "") if name else ""
    if name and name.startswith(day):
        name = clean(name[len(day):], "")
    if _dated(r) or when[2]:
        start = _day_label(day, style)
    else:  # only the folder's name says when: no day that nobody knows
        start = _month_label(year, when[1], style) if when[1] else ""
    label = f"{start} {name}".strip()
    return clean(label, start or NO_EVENT) if label else ""


def target_name(r, names: str, facts: _Facts | None = None) -> str:
    fn = r["filename"]
    named, before = (facts.undated_name.get(r["id"]) if facts else None) or (None, None)
    if named == fn:  # an earlier sort put the date there: start from the name it had, so a change of mind reaches it too
        fn = before
    if names != "date" or not _dated(r) or _NAME_DATE.search(fn):
        return fn
    return f"{r['taken_at'][:10]} {fn}"


# ------------------------------------------------------------------ the plan
class _Disk:
    """What's in each folder, listed once (names lower-cased: Windows doesn't care about case)."""

    def __init__(self, lib: Library):
        self.lib = lib
        self._seen: dict[str, dict[str, str]] = {}
        self._shut: set[str] = set()

    def names(self, folder_rel: str) -> dict[str, str]:
        k = folder_rel.lower()
        if k not in self._seen:
            try:
                self._seen[k] = {n.lower(): n for n in os.listdir(self.lib.abs_path(folder_rel) if folder_rel
                                                                    else self.lib.drive_root)}
            except FileNotFoundError:
                self._seen[k] = {}
            except OSError:
                self._seen[k] = {}
                self._shut.add(k)
        return self._seen[k]

    def shut(self, folder_rel: str) -> bool:
        """The folder is there, but it won't open."""
        self.names(folder_rel)
        return folder_rel.lower() in self._shut

    def exists(self, rel: str) -> bool:
        folder, name = _split(rel)
        return name.lower() in self.names(folder)


def _sidecars(disk: _Disk, r, catalog_paths: dict[str, int], taken: set[str]) -> list[str]:
    """Sidecar files next to this photo (IMG_1.xmp, IMG_1.jpg.xmp, IMG_1.aae): names in its folder."""
    folder, fn = _split(r["path"])
    stem = os.path.splitext(fn)[0].lower()
    want = {fn.lower() + e for e in SIDECAR_EXTS} | {stem + e for e in SIDECAR_EXTS}
    o_stem = livephotos._orig_stem(stem)
    if o_stem:  # IMG_O1.AAE: the iPhone's recipe for the unedited photo
        want.add(o_stem + ".aae")
    want.add("._" + fn.lower())  # a Mac's note about this file
    out = []
    for low, real in disk.names(folder).items():
        rel = _join(folder, real)
        if low in want and rel.lower() not in catalog_paths and rel.lower() not in taken:
            out.append(real)
    return sorted(out)


FOLDER_FILE = ".picasa.ini"  # Picasa's names, crops and stars for a whole folder: goes along when the whole folder does


def _with_folder_file(disk: _Disk, moves: list[dict], rows, ids) -> int:
    """Give a folder's Picasa file to its last photo, where every photo of the folder goes to the same new one."""
    if ids is not None:
        return 0  # only some photos are looked at
    went: dict[str, list] = {}
    for m in moves:
        went.setdefault(_split(m["from"])[0], []).append(m)
    here: dict[str, int] = {}
    for r in rows:
        here[r["folder"] or ""] = here.get(r["folder"] or "", 0) + 1
    n = 0
    for folder, ms in went.items():
        name = disk.names(folder).get(FOLDER_FILE)
        to = {_split(m["to"])[0] for m in ms}
        if not name or len(to) != 1 or len(ms) != here.get(folder) or any(_split(m["from"])[1] != _split(m["to"])[1] for m in ms):
            continue  # it names its photos: with some gone or renamed it would be wrong there too
        new = to.pop()
        if disk.names(new) or sum(_split(x["to"])[0] == new for x in moves) != len(ms):
            continue  # photos from elsewhere are there too, maybe with a file of their own
        ms[-1]["sidecars"].append([_join(folder, name), _join(new, name)])
        n += 1
    return n


def _sidecar_name(sidecar: str, old_name: str, new_name: str) -> str:
    if sidecar.lower() == FOLDER_FILE:
        return sidecar
    if sidecar.lower() == "._" + old_name.lower():
        return sidecar[:2] + new_name
    if (livephotos._orig_stem(os.path.splitext(old_name)[0]) or "\0").lower() == os.path.splitext(sidecar)[0].lower():
        return livephotos.new_name(sidecar, old_name, new_name)
    if sidecar.lower().startswith(old_name.lower()):
        return new_name + sidecar[len(old_name):]
    old_stem, new_stem = os.path.splitext(old_name)[0], os.path.splitext(new_name)[0]
    return new_stem + sidecar[len(old_stem):]


def new_run() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]


def plan(lib: Library, options: dict | None = None, write: bool = True, ids: set[int] | None = None, quiet: bool = False,
         run: str | None = None, into: str | None = None) -> dict:
    """Work out every move for these options. Writes the plan file (unless write=False); changes nothing else.
    `ids`: only these photos, whatever the options' scope says (filing.py sorts an import this way). `quiet`: photos following
    a date someone fixed: not a sort of its own on the page, changing the date back moves them back. `into`, `run`: these photos were moved
    into that folder by hand (ownfolders.place), and the page knows the run by this name."""
    if ids is not None:
        options = {**(options or {}), "scope": "all", "folder": ""}
    o = check_options(lib, options)
    c = lib.conn()
    lib_rel = (_lib_rel(lib) or "\x00").lower()
    dest_l = o["dest"].lower()
    rows = c.execute(
        "SELECT id, path, folder, filename, kind, taken_at, date_source, event_id, size, thumb FROM photos"
        " WHERE status NOT IN ('missing','archived') AND kind IN ('photo','video') ORDER BY taken_at, path").fetchall()
    catalog_paths = _catalog_paths(c)
    is_outside = labels.outside(lib)
    shut_to: dict[str, object] = {}

    def closed(base: str, folder: str):
        if base not in shut_to:
            shut_to[base] = labels.closed_to(lib, base)
        return shut_to[base](folder)

    said = (closed(o["dest"], o["dest"]) or ("", ""))[1]
    if said and not into:
        raise CantReorganize(f"You marked {o['dest']} as {said}, so your photos can't be sorted into it. Pick another main folder under More options.")

    def in_scope(r) -> bool:
        p = r["path"].lower()
        if ids is not None and r["id"] not in ids:
            return False
        if p.startswith(lib_rel + "/") or p.split("/", 1)[0] in _SKIP_TOP:
            return False  # Archive, Vault, Deleted, backups: never moved from here
        if o["scope"] == "outside":
            return not p.startswith(dest_l + "/")
        if o["scope"] == "folder":
            f = o["folder"].lower()
            return p.startswith(f + "/")
        return True

    everyone = rows
    rows = [r for r in rows if in_scope(r)]
    asked = len(rows)
    rows = [r for r in rows if not is_outside(r["path"])]  # its folder was unticked: not a photo to move
    left_outside = asked - len(rows)
    moving = {r["id"] for r in rows}
    twins = {((r["folder"] or "").lower(), os.path.splitext(r["filename"])[0].lower()) for r in everyone if r["id"] not in moving} if ids is not None else set()
    places = ownfolders.Places(lib)
    places.main = dest_l  # the folder everything is sorted into isn't left alone because it was made in the app
    used = [(o["layout"], o["levels"])] + [(x["layout"], x["levels"]) for x in places.rows.values() if x["layout"]]
    facts = _Facts(lib, [r["id"] for r in rows], {k for k, _ in used} | {x for k, lv in used if k == "custom" for x in lv})
    disk = _Disk(lib)
    taken: set[str] = set()       # lower-cased paths claimed by this plan (photos and sidecars)
    sidecar_src: set[str] = set()  # sidecars already given to a photo
    moves, skipped, unchanged, renamed, sidecar_n, size, left_undated = [], [], 0, 0, 0, 0, 0
    work = safety.WorkFolders(lambda folder: None if disk.shut(folder) else disk.names(folder).values())
    left_work: dict[str, int] = {}
    kept, never, left_kept = never_move(lib, o), never_moves(lib, o), 0
    # where an earlier sort put them: a document dropped in there later doesn't pin the photos down
    ours = facts.sorted_to
    left_own: dict[str, int] = {}  # folders of their own, which sorting leaves alone
    opens: set[str] = set()  # folders photos go into that aren't in the library yet
    root_len = len(os.path.abspath(lib.drive_root).rstrip("\\/")) + 1

    def free(rel: str, me: int) -> bool:
        low = rel.lower()
        if low in taken:
            return False
        owner = catalog_paths.get(low)
        if owner is not None:
            return owner == me
        return not disk.exists(rel)

    for r in rows:
        goes = places.going.get(r["id"])  # moved by hand: that's where it goes, whatever the layout says
        mine = places.own(goes or r["folder"] or "")
        if goes and mine and mine["path"].lower() != goes.lower():
            mine = {**mine, "layout": None}  # a folder further down, picked on purpose
        # this is the folder being sorted, or it's in one that is left alone otherwise
        inside = o["within"] and mine and (o["within"].lower() + "/").startswith(mine["path"].lower() + "/")
        put = not goes and not o["within"] and places.placed_here(r["id"], r["folder"])  # by hand, just this photo
        by = {**o, "layout": mine["layout"], "levels": mine["levels"]} if mine and mine["layout"] and not inside else o
        if put or (not goes and mine and not inside and not mine["layout"]):
            own = r["folder"] if put else mine["path"]
            left_own[own] = left_own.get(own, 0) + 1
            taken.add(r["path"].lower())
            continue
        base = o["dest"] if inside or not mine else mine["path"]
        straight = goes if goes and goes.lower() != o["dest"].lower() and not (mine and mine["layout"]) else None  # just there
        if not goes and o["undated"] == "stay" and not _when(r, facts):
            left_undated += 1  # no sure date: left where it is
            taken.add(r["path"].lower())
            continue
        if not goes and never(r["path"]):
            left_kept += 1
            taken.add(r["path"].lower())
            continue
        at = r["folder"] or ""
        if r["path"] != ours.get(r["id"]) and (safety.in_set(at) or (not goes and o["work"] == "stay" and work.belongs(at))):
            left_work[r["folder"]] = left_work.get(r["folder"], 0) + 1  # part of somebody's work: left with it
            if goes:
                skipped.append({"id": r["id"], "path": r["path"], "why": "It belongs to another program or a saved web page, which would break without it."})
            taken.add(r["path"].lower())
            continue
        if straight:
            folder, name = straight, r["filename"]
        else:
            sub = target_folder(r, by, facts)
            if o["videos"] == "separate" and r["kind"] == "video":
                sub = _join(VIDEOS, sub)
            folder = _join(base, sub)
            name = target_name(r, o["names"], facts)
        if _join(folder, name).lower() == r["path"].lower():
            unchanged += 1
            taken.add(r["path"].lower())
            continue
        if not goes and never(folder):  # nothing is taken out of it, and nothing is put into it
            left_kept += 1
            taken.add(r["path"].lower())
            continue
        # house photos are never sorted among the family's. The other way round, somebody gave a folder that sorting fills ("Duluth/No people") a label
        if not goes and places.label(folder) != places.label(r["folder"] or "") and places.label(r["folder"] or "") != ownfolders.FAMILY:
            skipped.append({"id": r["id"], "path": r["path"],
                            "why": f"{folder} has the label {ownfolders.shown(places.label(folder))}, so photos with another label aren't sorted into it."})
            taken.add(r["path"].lower())
            continue
        shut = closed(base if not straight else straight, folder)
        if shut and shut[1]:
            skipped.append({"id": r["id"], "path": r["path"], "why": f"You marked {shut[0]} as {shut[1]}, so nothing is sorted into it."})
            taken.add(r["path"].lower())
            continue
        cars = _sidecars(disk, r, catalog_paths, sidecar_src)
        if ((r["folder"] or "").lower(), os.path.splitext(r["filename"])[0].lower()) in twins:  # IMG_1.HEIC stays: what's shared stays with it
            cars = [x for x in cars if x.lower().removeprefix("._").startswith(r["filename"].lower())]
        stem, ext = os.path.splitext(name)
        n = 1
        while True:
            cand = name if n == 1 else f"{stem} ({n}){ext}"
            dst = _join(folder, cand)
            car_dsts = [_join(folder, _sidecar_name(s, r["filename"], cand)) for s in cars]
            if dst.lower() == r["path"].lower() or (free(dst, r["id"]) and all(free(x, -1) for x in car_dsts)):
                break
            n += 1
        if dst.lower() == r["path"].lower():
            unchanged += 1
            taken.add(dst.lower())
            continue
        if root_len + len(dst) > MAX_PATH:
            skipped.append({"id": r["id"], "path": r["path"], "why": "The folder and file names together would be too long for Windows."})
            continue
        if shut:
            opens.add(shut[0])
        renamed += n > 1
        taken.add(dst.lower())
        src_folder = _split(r["path"])[0]
        car_pairs = []
        for s, d in zip(cars, car_dsts):
            taken.add(d.lower())
            sidecar_src.add(_join(src_folder, s).lower())
            car_pairs.append([_join(src_folder, s), d])
        sidecar_n += len(car_pairs)
        size += r["size"] or 0
        moves.append({"id": r["id"], "from": r["path"], "to": dst, "sidecars": car_pairs, "kind": r["kind"],
                      "thumb": r["thumb"], "taken_at": r["taken_at"]})

    sidecar_n += _with_folder_file(disk, moves, everyone if into else rows, None if into else ids)
    run = _check_run(run) if run else new_run()
    out = {"run": run, "made": now(), "kind": "reorganize", "options": o, "considered": len(rows),
           "moves": moves, "unchanged": unchanged, "skipped": skipped, "renamed": renamed,
           "sidecars": sidecar_n, "bytes": size, "left_undated": left_undated,
           "kept": kept, "left_kept": left_kept, "left_outside": left_outside,
           "opens": sorted(opens), "joins": [{"folder": f, "files": n} for f, n in labels.already_in(lib, sorted(opens)).items()] if write else [],
           "left_work": sum(left_work.values()), "work_folders": sorted(left_work, key=lambda f: (-left_work[f], f))[:200],
           "not_looked": len(facts.not_looked & moving),
           "left_own": sum(left_own.values()), "own_folders": sorted(left_own, key=lambda f: (-left_own[f], f))[:200],
           "auto": ids is not None, "quiet": quiet, **({"into": into} if into else {})}
    if write and (moves or ids is None):
        d = os.path.join(lib.lib_dir, "plans")
        os.makedirs(d, exist_ok=True)
        _prune_previews(d)
        with open(os.path.join(d, f"{PLAN_PREFIX}{run}.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, indent=0)
    return out


def _prune_previews(d: str, keep: int = 3) -> None:
    """Previews that were never applied pile up; keep the last few."""
    old = sorted(n for n in os.listdir(d) if n.startswith(PLAN_PREFIX) and n.endswith(".json"))
    unapplied = []
    for n in old:
        try:
            with open(os.path.join(d, n), encoding="utf-8") as f:
                head = f.read(400)
            if '"applied"' not in head and not os.path.exists(os.path.join(d, UNDO_PREFIX + n[len(PLAN_PREFIX):-5] + ".jsonl")):
                unapplied.append(n)
        except OSError:
            continue
    for n in unapplied[:-keep] if len(unapplied) > keep else []:
        try:
            os.remove(os.path.join(d, n))
        except OSError:
            pass


def _by_date(name: str) -> tuple:
    """Month folders in calendar order: 'July 4 Lake trip' before 'August'."""
    first, _, rest = name.partition(" ")
    if first in MONTHS:
        day = rest.split(" ", 1)[0]
        return (MONTHS.index(first) + 1, int(day) if day.isdigit() else 0, name.lower())
    return (0 if name[:1].isdigit() else 13, 0, name.lower())


class _Thumbs:
    """Up to `n` pictures for a folder's preview: photos with a preview first, then videos, then the rest."""

    def __init__(self, n: int = 4):
        self.n = n
        self.ranks: list[list[dict]] = [[], [], []]

    def add(self, m: dict) -> None:
        rank = 2 if not m.get("thumb") else 0 if m.get("kind") == "photo" else 1
        if len(self.ranks[rank]) < self.n:
            self.ranks[rank].append({"id": m["id"], "thumb": m.get("thumb")})

    def list(self) -> list[dict]:
        return [t for r in self.ranks for t in r][:self.n]


def summary(p: dict, limit: int = 300) -> dict:
    """What the preview page shows: the new folders with counts, a few pictures from each, and the first moves."""
    tree: dict[str, dict] = {}
    sources: dict[str, int] = {}
    for m in p["moves"]:
        top = m["from"].split("/", 1)[0] if "/" in m["from"] else ""
        sources[top] = sources.get(top, 0) + 1
    dest = p["options"]["dest"]
    folders = set()
    for m in p["moves"]:
        rel = m["to"][len(dest) + 1:] if m["to"].lower().startswith(dest.lower() + "/") else m["to"]
        parts = rel.split("/")[:-1]
        folders.add(_split(m["to"])[0].lower())
        top = parts[0] if parts else "(top)"
        t = tree.setdefault(top, {"name": top, "count": 0, "children": {}, "thumbs": _Thumbs()})
        t["count"] += 1
        t["thumbs"].add(m)
        if len(parts) > 1:
            ch = t["children"].setdefault(parts[1], {"name": parts[1], "count": 0, "thumbs": _Thumbs()})
            ch["count"] += 1
            ch["thumbs"].add(m)
    tree_list = [{"name": t["name"], "count": t["count"], "thumbs": t["thumbs"].list(),
                  "children": [{"name": c["name"], "count": c["count"], "thumbs": c["thumbs"].list()}
                               for c in sorted(t["children"].values(), key=lambda x: _by_date(x["name"]))]}
                 for t in sorted(tree.values(), key=lambda x: x["name"])]
    return {"run": p["run"], "made": p["made"], "options": p["options"], "considered": p["considered"],
            "count": len(p["moves"]), "unchanged": p["unchanged"], "skipped": p["skipped"][:50],
            "skipped_count": len(p["skipped"]), "renamed": p["renamed"], "sidecars": p["sidecars"],
            "left_undated": p.get("left_undated", 0), "left_work": p.get("left_work", 0),
            "kept": p.get("kept", []), "left_kept": p.get("left_kept", 0),
            "work_folders": p.get("work_folders", [])[:20], "left_own": p.get("left_own", 0), "own_folders": p.get("own_folders", [])[:20],
            "not_looked": p.get("not_looked", 0), "left_outside": p.get("left_outside", 0), "joins": p.get("joins", []),
            "sources": [{"folder": f, "count": n} for f, n in sorted(sources.items(), key=lambda x: (-x[1], x[0].lower()))],
            "bytes": p["bytes"], "folders": len(folders), "tree": tree_list,
            "moves": [{k: m[k] for k in ("id", "from", "to", "kind", "thumb", "taken_at")} for m in p["moves"][:limit]]}


# ------------------------------------------------------------------ files on disk
def _plans_dir(lib: Library) -> str:
    return os.path.join(lib.lib_dir, "plans")


def _check_run(run: str) -> str:
    if not re.fullmatch(r"\d{8}-\d{6}-\d{3}", run or ""):
        raise CantReorganize("Unknown plan.")
    return run


def load_plan(lib: Library, run: str) -> dict:
    path = os.path.join(_plans_dir(lib), f"{PLAN_PREFIX}{_check_run(run)}.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        raise CantReorganize("That preview isn't there any more. Make a new one.") from None


def _save_plan(lib: Library, p: dict) -> None:
    path = os.path.join(_plans_dir(lib), f"{PLAN_PREFIX}{p['run']}.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p, f, indent=0)
        safety.to_disk(f)
    os.replace(tmp, path)


def _undo_lines(lib: Library, run: str) -> list[dict]:
    """The moves of a run, without the line at the top that says where the run sorted to."""
    return [x for x in _journal(lib, run) if x.get("id")]


def _journal(lib: Library, run: str) -> list[dict]:
    return safety.read_journal(os.path.join(_plans_dir(lib), f"{UNDO_PREFIX}{_check_run(run)}.jsonl"))


def _plan_of_run(lib: Library, run: str) -> dict:
    """The plan of a run that moved files. When that file is lost or damaged, the undo file knows enough to go back."""
    try:
        p = load_plan(lib, run)
        if isinstance(p, dict) and isinstance(p.get("options"), dict):
            return p
    except CantReorganize:
        pass
    lines = _journal(lib, run)
    if not any(x.get("id") for x in lines):
        raise CantReorganize("Nothing was moved that time, so there's nothing to put back.")
    head = next((x for x in lines if x.get("run")), {})
    return {"run": run, "made": head.get("made"), "applied": head.get("made"), "moves": [], "auto": head.get("auto", False),
            "quiet": head.get("quiet", False), **({"into": head["into"]} if head.get("into") else {}),
            "options": {**default_options(), **{k: head[k] for k in ("layout", "dest") if head.get(k)}}}


def runs(lib: Library) -> list[dict]:
    """Reorganizes that moved files, newest first, for the Undo list."""
    d = _plans_dir(lib)
    out = []
    if not os.path.isdir(d):
        return out
    for n in sorted(os.listdir(d), reverse=True):
        if not (n.startswith(UNDO_PREFIX) and n.endswith(".jsonl")):
            continue
        run = n[len(UNDO_PREFIX):-6]
        try:
            p = _plan_of_run(lib, run)
        except CantReorganize:
            continue
        if p.get("quiet"):
            continue
        moved = len(_undo_lines(lib, run))
        out.append({"run": run, "by_hand": bool(p.get("into")), "made": p.get("applied") or p.get("made"), "moved": moved,
                    "layout": "Moved by hand" if p.get("into") else LAYOUTS.get(p["options"]["layout"], {}).get("title", ""),
                    "dest": p.get("into") or p["options"]["dest"],
                    "undone": p.get("undone"), "result": p.get("result")})
    return out


# An import (phones.Placer) makes a folder and puts a photo in it while this may be clearing empty folders away:
# each holds this meanwhile, so the folder can't go in between.
GATE = threading.RLock()


def _rmdirs_up(lib: Library, folder_rel: str, stop_at: set[str]) -> None:
    """Remove this folder and its parents while they are empty (never the drive's top or the library)."""
    with GATE:
        _rmdirs(lib, folder_rel, stop_at)


_SYSTEM_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}


def _rmdirs(lib: Library, folder_rel: str, stop_at: set[str]) -> None:
    lib_rel = (_lib_rel(lib) or "\x00").lower()
    while folder_rel and folder_rel.lower() not in stop_at and not folder_rel.lower().startswith(lib_rel):
        try:
            d = lib.abs_path(folder_rel)
            left = os.listdir(d)
            if left and any(s and folder_rel.lower().startswith(s + "/") for s in stop_at) and all(n.lower() in _SYSTEM_FILES for n in left):
                # one of the folders sorting made, with only what Windows or a Mac put there by itself
                for n in left:
                    os.remove(os.path.join(d, n))
            os.rmdir(d)
        except OSError:
            return
        folder_rel = _split(folder_rel)[0]


def _move(lib: Library, src: str, dst: str) -> None:
    """Rename on the same drive, never over another file."""
    s, d = lib.abs_path(src), lib.abs_path(dst)
    if os.path.lexists(d) and os.path.normcase(os.path.abspath(s)) != os.path.normcase(os.path.abspath(d)):
        raise FileExistsError("Another file already has that name.")
    with GATE:
        os.makedirs(os.path.dirname(d), exist_ok=True)
        if os.path.normcase(os.path.abspath(s)) == os.path.normcase(os.path.abspath(d)):
            os.rename(s, d)  # only upper and lower case differ: the same file
        else:
            safety.move_new(s, d)


def _catalog_paths(c) -> dict[str, int]:
    """Every path in the catalog, lower-cased (Windows doesn't care about case), to its photo id."""
    return {r[1].lower(): r[0] for r in c.execute("SELECT id, path FROM photos")}


def _free_slot(lib: Library, paths: dict[str, int], rel: str, me: int) -> str:
    """rel, or 'name (2).jpg' ... if a file or another catalog photo has it now (things changed since the preview)."""
    stem, ext = os.path.splitext(rel)
    n, cand = 1, rel
    while True:
        other = paths.get(cand.lower())
        if not os.path.lexists(lib.abs_path(cand)) and (other is None or other == me):
            return cand
        n += 1
        cand = f"{stem} ({n}){ext}"


def in_group(lib: Library, run: str, top: str) -> list[int]:
    """The photos a preview puts into one of the folders it shows, to move them somewhere else instead."""
    p = load_plan(lib, run)
    start = p["options"]["dest"].lower() + "/"
    return [m["id"] for m in p["moves"] if ((m["to"][len(start):] if m["to"].lower().startswith(start) else m["to"]).split("/")[:-1] or ["(top)"])[0] == top]


def finish_cut_off(lib: Library) -> int:
    """The power went, or the app was closed, right after a photo was moved: what belongs to it follows, and the catalog hears of it.
    Only the last line of a run can be such a move. Returns how many there were."""
    from . import lineage

    c, n = lib.conn(), 0
    d = _plans_dir(lib)
    names = sorted((x for x in (os.listdir(d) if os.path.isdir(d) else []) if x.startswith(UNDO_PREFIX) and x.endswith(".jsonl")), reverse=True)
    for name in names[:5]:
        lines = _undo_lines(lib, name[len(UNDO_PREFIX):-6])
        m = lines[-1] if lines else None
        r = c.execute("SELECT path FROM photos WHERE id=?", (m["id"],)).fetchone() if m else None
        to = lib.abs_path(m["to"]) if m else ""
        if not r or r["path"] != m["from"] or os.path.lexists(lib.abs_path(m["from"])) or not os.path.isfile(to) or m.get("size") not in (None, os.path.getsize(to)):
            continue
        lineage.record(lib, m["id"], "reorganize", m["to"], commit=False)
        for s, t in m.get("sidecars") or []:
            if os.path.isfile(lib.abs_path(s)) and not os.path.lexists(lib.abs_path(t)):
                _move(lib, s, t)
        folder, filename = _split(m["to"])
        c.execute("UPDATE photos SET path=?, folder=?, filename=? WHERE id=?", (m["to"], folder, filename, m["id"]))
        c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (m["to"], m["from"]))
        c.commit()
        n += 1
    return n


# ------------------------------------------------------------------ the job
ACTIVE = ("working", "paused", "waiting", "stopping")


class Reorganizer:
    """Apply a plan (or undo one) in the background: one file at a time, committed after each, with an undo
    line written before every move. Job key "reorganize"; one runs at a time."""

    def __init__(self, lib: Library, run: str, undo: bool = False):
        why = can_apply(lib)
        if why:
            raise CantReorganize(why)
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.run_id = _check_run(run)
        self.undo = undo
        self.plan = _plan_of_run(lib, run) if undo else load_plan(lib, run)
        if undo:
            if self.plan.get("undone"):
                raise CantReorganize("That was already undone.")
            self.items = list(reversed(_undo_lines(lib, run)))
            if not self.items:
                raise CantReorganize("Nothing was moved that time, so there's nothing to put back.")
        else:
            if self.plan.get("applied") or os.path.exists(self._undo_path()):
                raise CantReorganize("That preview was already used. Make a new one to move more photos.")
            self.items = self.plan["moves"]
        self.stop = threading.Event()
        self.moved: dict[str, str] = {}  # where each file was -> where it is now
        self.ctl = jobs.Job("reorganize", "Putting folders back" if undo else "Moving photos to their new date" if self.plan.get("quiet")
                            else f"Moving photos into {self.plan['into'].rpartition('/')[2]}" if self.plan.get("into")
                            else "Sorting the new photos into your folders" if self.plan.get("auto") else "Sorting into folders",
                            stop=self.stop, unit="files")
        self.ctl.total = len(self.items)
        self.result = {"run": self.run_id, "undo": undo, "moved": 0, "errors": [], "changed": 0,
                       "checked": 0, "lost": []}
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _undo_path(self) -> str:
        return os.path.join(_plans_dir(self.lib), f"{UNDO_PREFIX}{self.run_id}.jsonl")

    def start(self) -> "Reorganizer":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.ctl.state in ACTIVE

    def status(self) -> dict:
        return {**self.ctl.status(), **self.result}

    def _fail(self, path: str, msg: str) -> None:
        if len(self.result["errors"]) < 200:
            self.result["errors"].append({"path": path, "error": msg})

    def _run(self) -> None:
        state = "done"
        try:
            if self.undo:
                self._put_back()
            else:
                self._apply()
            if self.stop.is_set():
                state = "stopped"
        except Exception as e:  # noqa: BLE001
            self.result["error_id"] = diag.record("Sorting into folders", e)
            self._fail("", diag.plain(e))
            state = "failed"
        finally:
            res = {"moved": self.result["moved"], "errors": len(self.result["errors"]), "state": state, "at": now()}
            try:
                p = _plan_of_run(self.lib, self.run_id)
                if self.undo:
                    if state == "done" and not self.result["errors"]:  # with some left, it can be tried again
                        p["undone"] = now()
                    p["undo_result"] = res
                else:
                    p["result"] = res
                _save_plan(self.lib, p)
            except (CantReorganize, OSError):
                pass  # the undo lines are what count; the plan file only remembers how it went
            if self.result["moved"]:
                from . import folderlist

                folderlist.refresh(self.lib)
            word = "Put back" if self.undo else "Moved"
            self.ctl.finish(state, f"{word} {diag.n_of(self.result['moved'], 'file')}")
            self.lib.close()

    # -- forwards
    def _apply(self) -> None:
        from . import foldernames, lineage

        lib, c = self.lib, self.lib.conn()
        p = load_plan(lib, self.run_id)
        census = None if p.get("auto") else self._census_path()
        if census:  # every file on the drive, listed before the first one moves
            self.ctl.progress(0, detail="Making a list of everything on the drive")
            if safety.take_census(lib.drive_root, lib.lib_dir, census, self.ctl.checkpoint) is None:
                return  # stopped: nothing has moved, and the preview can still be used
            safety.prune_censuses(_plans_dir(lib))
        p["applied"] = now()
        _save_plan(lib, p)
        if not p.get("auto"):  # sorting an import follows what the family picked, and never changes it
            if p["options"].get("within"):
                ownfolders.set_layout(lib, p["options"]["within"], p["options"]["layout"], p["options"]["levels"])
            else:
                opts = dict(p["options"])
                opts["applied"] = now()
                save_options(lib, opts)
        if p.get("opens"):
            labels.open_for_sorting(lib, p["opens"])
        is_outside = labels.outside(lib)
        within, by_label = p["options"].get("within"), ownfolders.Places(lib)
        stop_at = {"", p["options"]["dest"].lower()} | {x.lower() for x in ownfolders.Places(lib).own_paths()}
        paths = _catalog_paths(c)
        with safety.Journal(self._undo_path()) as undo:
            undo.write({"run": self.run_id, "made": p["applied"], "layout": p["options"]["layout"], "dest": p["options"]["dest"],
                        **({"into": p["into"]} if p.get("into") else {}), "auto": bool(p.get("auto")), "quiet": bool(p.get("quiet"))})
            for i, m in enumerate(self.items):
                if not self.ctl.checkpoint():
                    break
                self.ctl.progress(i, detail=_split(m["from"])[1])
                r = c.execute("SELECT path, status FROM photos WHERE id=?", (m["id"],)).fetchone()
                if not r or r["path"] != m["from"] or r["status"] in ("missing", "archived"):
                    self.result["changed"] += 1
                    self._fail(m["from"], "It changed since the preview (moved, archived or hidden), so it was left alone.")
                    continue
                if is_outside(m["from"]):
                    self._fail(m["from"], labels.OUTSIDE)
                    continue
                if not p.get("into") and not within:
                    said = ownfolders.Places(lib, c)  # somebody may give a folder a label while this is at work
                    said.main = p["options"]["dest"].lower()
                    was, own = said.label(_split(m["from"])[0]), said.own(_split(m["from"])[0])
                    if (was != ownfolders.FAMILY and was != said.label(_split(m["to"])[0])) or (own and not own["layout"]) or said.placed_here(m["id"], _split(m["from"])[0]):
                        self._fail(m["from"], "You said meanwhile that it belongs in this folder, so it stays there.")
                        continue
                if not os.path.isfile(lib.abs_path(m["from"])):
                    self._fail(m["from"], "The file isn't on the drive any more.")
                    continue
                dst = _free_slot(lib, paths, m["to"], m["id"])
                cars = [[s, _join(_split(dst)[0], _sidecar_name(_split(s)[1], _split(m["from"])[1], _split(dst)[1]))]
                        for s, _d in m.get("sidecars") or [] if os.path.isfile(lib.abs_path(s))]
                cars = [[s, d] for s, d in cars if not os.path.lexists(lib.abs_path(d))]
                # the undo line goes down first: if the power goes mid-move, the undo still knows
                undo.write({"id": m["id"], "from": m["from"], "to": dst, "sidecars": cars,
                            "size": os.path.getsize(lib.abs_path(m["from"]))})
                first = lineage.record(lib, m["id"], "reorganize", dst, commit=False)
                try:
                    size = os.path.getsize(lib.abs_path(m["from"]))
                    _move(lib, m["from"], dst)
                    if os.path.getsize(lib.abs_path(dst)) != size:
                        raise OSError("The file isn't the same size after the move.")
                except OSError as e:
                    c.rollback()
                    self._fail(m["from"], diag.plain(e))
                    continue
                for s, d in cars:
                    try:
                        _move(lib, s, d)
                        self.moved[s] = d
                    except OSError as e:
                        self._fail(s, f"Its editing file stayed behind. {diag.plain(e)}")
                folder, filename = _split(dst)
                c.execute("UPDATE photos SET path=?, folder=?, filename=? WHERE id=?", (dst, folder, filename, m["id"]))
                c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (dst, m["from"]))
                if not p.get("into") or by_label.label(_split(m["from"])[0]) == by_label.label(folder):  # out of the house's folder, it's no house photo any more
                    foldernames.tag(lib, m["id"], (first or {}).get("orig_folder") or _split(m["from"])[0])  # "Fargo trip" stays with it
                c.commit()  # one file at a time: never hold the catalog's write lock across the batch
                paths.pop(m["from"].lower(), None)
                paths[dst.lower()] = m["id"]
                self.moved[m["from"]] = dst
                self.result["moved"] += 1
                if not p.get("into"):  # moved by hand, the folder stays, like in File Explorer
                    _rmdirs_up(lib, _split(m["from"])[0], stop_at)
            else:
                self.ctl.progress(len(self.items))
        if census:
            self._check(census)

    def _census_path(self) -> str:
        return os.path.join(_plans_dir(self.lib), f"before-{self.run_id}.jsonl.gz")

    def _check(self, census: str) -> None:
        """Every file that was on the drive before is still there, documents and all."""
        lib = self.lib
        if not os.path.isdir(lib.lib_dir):
            return  # the drive was unplugged: nothing to compare with
        seen = safety.check_census(lib.drive_root, lib.lib_dir, census, self.moved)
        self.result["checked"] = seen["files"]
        self.result["lost"] = seen["lost"][:200]
        if seen["lost"]:
            word = "undo" if self.undo else "sort"
            self.result["error_id"] = diag.record("Sorting into folders", RuntimeError(f"{len(seen['lost'])} files not found after the {word}"))
            self._fail("", f"{diag.n_of(len(seen['lost']), 'file')} that {'was' if len(seen['lost']) == 1 else 'were'} on the drive before "
                           "can't be found where expected. " + ("Somebody may have moved or changed files meanwhile." if self.undo else
                                                                "If nobody else moved or changed files meanwhile, undo this sort."))

    # -- backwards
    def _put_back(self) -> None:
        lib, census = self.lib, None
        if not self.plan.get("auto"):  # every file on the drive, listed before the first one goes back
            census = os.path.join(_plans_dir(lib), f"undo-check-{self.run_id}.jsonl.gz")
            self.ctl.progress(0, detail="Making a list of everything on the drive")
            try:
                if safety.take_census(lib.drive_root, lib.lib_dir, census, self.ctl.checkpoint) is None:
                    return  # stopped: nothing has moved
            except OSError as e:  # a full drive, say: an undo is never refused for want of the list
                diag.record("Listing the drive before an undo", e)
                census = None
        try:
            self._put_all_back()
            if census:
                self._check(census)
        finally:
            if census and os.path.exists(census):
                os.remove(census)  # only for this check: the list from before the sort is the one to keep

    def _put_all_back(self) -> None:
        from . import lineage

        lib, c = self.lib, self.lib.conn()
        stop_at = {"", self.plan["options"]["dest"].lower()} | {x.lower() for x in ownfolders.Places(lib).own_paths()}
        paths = _catalog_paths(c)
        for i, m in enumerate(self.items):
            if not self.ctl.checkpoint():
                break
            self.ctl.progress(i, detail=_split(m["to"])[1])
            r = c.execute("SELECT path FROM photos WHERE id=?", (m["id"],)).fetchone()
            if not r or r["path"] not in (m["from"], m["to"]):
                # a library made anew numbers its photos again, or doesn't have this one yet. The undo line knows both places
                # and the size, which is enough to put the file back
                here = c.execute("SELECT id, path FROM photos WHERE path IN (?,?)", (m["to"], m["from"])).fetchone()
                on_disk = lib.abs_path(m["to"])
                if (here or not r) and os.path.isfile(on_disk) and m.get("size") in (None, os.path.getsize(on_disk)):
                    m = {**m, "id": here["id"] if here else 0}
                    r = here or {"path": m["to"]}
            if not os.path.isfile(lib.abs_path(m["to"])):
                if os.path.isfile(lib.abs_path(m["from"])) and r and r["path"] == m["from"]:
                    continue  # never moved (the app stopped between the undo line and the move)
                if os.path.isfile(lib.abs_path(m["from"])) and r and r["path"] == m["to"]:
                    self._note_back(c, m, paths)  # an undo that was cut off had put the file back, not yet noted it
                    continue
                self._fail(m["to"], "The file isn't where the app put it any more.")
                continue
            # still the old path in the catalog: the app stopped after the move, before it could note it
            cut_off = bool(r) and r["path"] == m["from"] and not os.path.lexists(lib.abs_path(m["from"]))
            if not r or (r["path"] != m["to"] and not cut_off):
                self._fail(m["to"], "It was moved again since, so it was left where it is.")
                continue
            if os.path.lexists(lib.abs_path(m["from"])) or paths.get(m["from"].lower(), m["id"]) != m["id"]:
                self._fail(m["from"], "Another file is in its old place now.")
                continue
            lineage.record(lib, m["id"], "undo reorganize", m["from"], commit=False)
            try:
                _move(lib, m["to"], m["from"])
            except OSError as e:
                c.rollback()
                self._fail(m["to"], diag.plain(e))
                continue
            self._note_back(c, m, paths)
            _rmdirs_up(lib, _split(m["to"])[0], stop_at)
        else:
            self.ctl.progress(len(self.items))
        if self.result["moved"] and not self.stop.is_set() and not self.result["errors"]:
            o = saved_options(lib) or {}
            others = [r for r in runs(lib) if r["run"] != self.run_id and not r["undone"]]
            if o.get("applied") and not others:
                o.pop("applied", None)  # back to before: no "new photos to file" count until it's used again
                save_options(lib, o)

    def _note_back(self, c, m: dict, paths: dict[str, int]) -> None:
        """The photo is back in its old place: its sidecars follow and the catalog hears of it."""
        lib = self.lib
        for s, d in m.get("sidecars") or []:
            try:
                if os.path.isfile(lib.abs_path(d)):
                    _move(lib, d, s)
                    self.moved[d] = s
            except OSError as e:
                self._fail(d, f"Its editing file stayed behind. {diag.plain(e)}")
        folder, filename = _split(m["from"])
        c.execute("UPDATE photos SET path=?, folder=?, filename=? WHERE id=?", (m["from"], folder, filename, m["id"]))
        c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (m["from"], m["to"]))
        c.commit()
        paths.pop(m["to"].lower(), None)
        paths[m["from"].lower()] = m["id"]
        self.moved[m["to"]] = m["from"]
        self.result["moved"] += 1
