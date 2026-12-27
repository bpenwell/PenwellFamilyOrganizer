"""Is there a second copy? Asked before the app sorts photos, saves dates in the files, or archives or deletes a whole tab of Duplicates.

The app can't know that a copy made by hand is complete, or that there isn't one in a drawer. So it asks the other way round: a
photo counts as safe only when a copy was made or checked with every file read back, and everything else counts as "no second copy".

* `copy_checks`: one row per copy that was read back whole: made by Copy drive (`record_copy`) or checked (`secondcheck.py`).
* `copy_covers`: which photos it holds, by the fingerprint they had then. A photo the app moved or gave a date since still counts:
  its untouched original (`lineage.origins`) is on the copy. A photo that came in later doesn't.
* A drive copied by hand takes these tables along. They only count on the drive the check was made for (`_drive`), and
  `clone._catalog` leaves them out of a handed-down copy.

`guard(lib, action, ids, go_on)` is the one rule. When another drive looks like a copy nobody checked (`relatives.py`), or a check found files missing,
going on also takes a ticked box, or the DELETE that was typed for the delete itself (`_news`). `server._post` asks it for every address in `GUARDED` and answers 409 with what the
page needs for its question; the page sends the same request again with `without_copy` when somebody goes on. That answer is remembered for sorting,
dates and archiving (`GO_ON`), and never for deleting. `tests/test_copycheck.py` fails when a new address that changes files isn't
in `GUARDED` and isn't on the list with a reason (`tests/copy_question_not_asked.json`).

Deleting or archiving photos somebody picked (one set, one page: `/api/delete`) doesn't ask (the family asked for this): only the photos they
picked go, and the page says when that is the last copy on this drive (`dupes.last_copies`).

What the app starts by itself can't ask: `hold` keeps older photos where they are until somebody answered.
"""
from __future__ import annotations

import json

from . import relatives
from .catalog import Library, now

ASK = True  # off in tests that aren't about this
GO_ON = "copy_go_on"  # in meta: {"drive": id, "sort": when, "dates": when, "archive": when}
REMEMBERED = ("sort", "dates", "archive")
MANY = 20  # archiving this many or fewer doesn't ask: each is easy to put back

open_drive = lambda: None  # noqa: E731 - the drive that is open (server.py)


class NoSecondCopy(Exception):
    """Somebody has to answer first. `question` goes to the page (web/copycheck.js)."""

    def __init__(self, question: dict):
        super().__init__("The app hasn't seen a second copy of these files. Make one first, or go on without it.")
        self.question = question


def ensure_schema(c) -> None:
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='copy_covers'").fetchone():
        return
    c.executescript(
        "CREATE TABLE IF NOT EXISTS copy_checks (id INTEGER PRIMARY KEY, library_id TEXT, drive TEXT, other_drive TEXT, other_name TEXT,"
        " how TEXT, at TEXT, files INTEGER, missing INTEGER);"
        "CREATE TABLE IF NOT EXISTS copy_covers (photo_id INTEGER, check_id INTEGER, size INTEGER, quick_hash TEXT,"
        " PRIMARY KEY (photo_id, check_id)) WITHOUT ROWID;")


def _drive(lib: Library) -> str:
    """The drive the library is on now. Its own note of that (library.json) is copied along with the rest, so it's only the second choice."""
    return str((open_drive() or {}).get("volume_id") or (lib.info or {}).get("volume_id") or "")


def record_copy(lib: Library, target: dict, held: set[str], missing: int = 0) -> int:
    """A copy was finished and every file on it was read back: `held` are the paths it has. Returns how many photos that covers."""
    rows = [(r["id"], r["size"], r["quick_hash"]) for r in lib.conn().execute("SELECT id, path, size, quick_hash FROM photos WHERE status!='missing'")
            if r["path"] in held]
    return record(lib, target, rows, missing, "handed down")


def add_to_copy(lib: Library, target: dict, held: set[str]) -> int:
    """A finished copy got new files, and those were read back. What was found on it before still counts."""
    from . import lineage

    c = lib.conn()
    ensure_schema(c)
    lineage.ensure_schema(c)
    args = ((lib.info or {}).get("id"), _drive(lib), str(target.get("volume_id") or ""))
    was = c.execute("SELECT id FROM copy_checks WHERE library_id IS ? AND drive=? AND other_drive=? ORDER BY id DESC LIMIT 1", args).fetchone()
    if not was:
        return record_copy(lib, target, held) if held else 0
    rows = [(r["id"], was[0], r["size"], r["quick_hash"]) for r in c.execute("SELECT id, path, size, quick_hash FROM photos WHERE status!='missing'")
            if r["path"] in held]
    c.executemany("INSERT OR REPLACE INTO copy_covers (photo_id, check_id, size, quick_hash) VALUES (?,?,?,?)", rows)
    c.execute("UPDATE copy_checks SET files=(SELECT COUNT(*) FROM copy_covers WHERE check_id=?) WHERE id=?", (was[0], was[0]))
    c.commit()
    return len(rows)


def record(lib: Library, target: dict, rows: list[tuple], missing: int, how: str) -> int:
    """`rows`: (photo id, size, quick_hash) of the photos that were found whole on the drive `target`."""
    from . import lineage

    c = lib.conn()
    ensure_schema(c)
    lineage.ensure_schema(c)
    other = str(target.get("volume_id") or "")
    name = target.get("label") or target.get("letter") or "another drive"
    # what was on that drive the last time isn't sure any more: this is what's on it now
    old = [r[0] for r in c.execute("SELECT id FROM copy_checks WHERE other_drive=?", (other,))]
    c.executemany("DELETE FROM copy_covers WHERE check_id=?", [(i,) for i in old])
    cid = c.execute("INSERT INTO copy_checks (library_id, drive, other_drive, other_name, how, at, files, missing) VALUES (?,?,?,?,?,?,?,?)",
                    ((lib.info or {}).get("id"), _drive(lib), other, name, how, now(), len(rows), missing)).lastrowid
    c.executemany("INSERT OR REPLACE INTO copy_covers (photo_id, check_id, size, quick_hash) VALUES (?,?,?,?)", [(i, cid, s, q) for i, s, q in rows])
    c.commit()
    relatives.remember(lib, _drive(lib), target)
    return len(rows)


_COVERED = """SELECT DISTINCT v.photo_id FROM copy_covers v JOIN copy_checks k ON k.id=v.check_id JOIN photos p ON p.id=v.photo_id
 LEFT JOIN origins o ON o.photo_id=p.id WHERE k.library_id IS ? AND k.drive=?
 AND ((v.size IS p.size AND v.quick_hash IS p.quick_hash) OR (o.photo_id IS NOT NULL AND v.size IS o.size AND v.quick_hash IS o.quick_hash))"""


def covered(lib: Library, ids=None) -> set[int]:
    """Which of these photos (or of all) are on a second copy that was read back."""
    from . import lineage

    c = lib.conn()
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='copy_covers'").fetchone():
        return set()
    lineage.ensure_schema(c)
    args = [(lib.info or {}).get("id"), _drive(lib)]
    if ids is None:
        return {r[0] for r in c.execute(_COVERED, args)}
    return {r[0] for r in c.execute(_COVERED + " AND v.photo_id IN (SELECT value FROM json_each(?))", [*args, json.dumps([int(i) for i in ids])])}


def last_check(lib: Library) -> dict | None:
    c = lib.conn()
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='copy_checks'").fetchone():
        return None
    r = c.execute("SELECT id, other_name name, at, how, missing FROM copy_checks WHERE library_id IS ? AND drive=? ORDER BY id DESC LIMIT 1",
                  ((lib.info or {}).get("id"), _drive(lib))).fetchone()
    return dict(r) if r else None


def _said(lib: Library) -> dict:
    """What somebody chose to do without a second copy, on this drive."""
    try:
        d = json.loads(lib.meta_get(GO_ON) or "{}")
        return {k: str(d[k]) for k in REMEMBERED if d.get(k)} if d.get("drive") == _drive(lib) else {}
    except (ValueError, TypeError, AttributeError):
        return {}


def _news(lib: Library) -> dict | None:
    """What makes the question a stop: another drive looks like a copy nobody checked, this drive is itself a second copy, or the last
    check found files that aren't on it. `key` names it, so an answer holds until there is something new."""
    drive = _drive(lib)
    known = set()
    c = lib.conn()
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='copy_checks'").fetchone():
        known = {r[0] for r in c.execute("SELECT other_drive FROM copy_checks WHERE library_id IS ? AND drive=?", ((lib.info or {}).get("id"), drive))}
    me = relatives.copy_of(drive)
    found = [{"why": "is a copy", "key": f"of {me['volume_id']}", **me}] if me else []
    found += [{"why": "unchecked", "key": f"drive {d['volume_id']}", **d} for d in relatives.related(lib, drive)
              if d["volume_id"] not in known and not (me and d["volume_id"] == me["volume_id"])]
    last = last_check(lib)
    if last and last["missing"]:
        found.append({"why": "problems", "key": f"check {last['id']}", "name": last["name"], "how": last["how"]})
    knew = _knew(lib)
    return next((x for x in found if x["key"] not in knew), found[0] if found else None)


def notice(lib: Library) -> dict | None:
    """The app may know more than when somebody chose to go on: then that answer doesn't hold any more, for what moves by itself either."""
    if _never(lib):
        return None
    news = _news(lib)
    if news and _said(lib) and news["key"] not in _knew(lib):
        ask_again(lib)
    return news


def notice_if_said(lib: Library) -> None:
    """When a drive opens. The other drives are only looked at when there is an answer that could be out of date."""
    if _said(lib):
        notice(lib)


def _knew(lib: Library) -> list[str]:
    try:
        return [str(x) for x in json.loads(lib.meta_get(GO_ON) or "{}").get("knew") or []]
    except (ValueError, TypeError, AttributeError):
        return []


def ask_again(lib: Library) -> None:
    lib.meta_set(GO_ON, "")


def _never(lib: Library) -> bool:
    return not ASK or (lib.info or {}).get("stored_on") == "computer"  # nothing on such a drive is ever changed


def look(lib: Library, ids, extra: int = 0) -> dict:
    """How many of these files aren't on a second copy. `extra`: files that aren't photos of the library, so nobody knows."""
    ids = {int(i) for i in ids}
    left = len(ids - covered(lib, ids)) + extra
    return {"files": len(ids) + extra, "uncovered": left, "copy": last_check(lib)}


def _here() -> dict:
    """The drive that is about to change, so the question can say it's this one and not the other."""
    d = open_drive() or {}
    return {"name": d.get("label") or d.get("letter") or "", "letter": d.get("letter") or ""}


def guard(lib: Library, action: str, ids, go_on: bool = False, extra: int = 0, sure: bool = False) -> None:
    """Raises NoSecondCopy when somebody has to answer before `action` ("sort", "dates", "archive", "delete") is done to these photos.
    `sure`: they ticked the box (or typed DELETE for the delete itself), which going on takes when there is `_news`."""
    if _never(lib) or (action == "archive" and len(ids) <= MANY):
        return
    seen = look(lib, ids, extra)
    if not seen["uncovered"]:
        return
    news = notice(lib)
    if action in _said(lib):
        return
    if not go_on or (news and not sure):
        raise NoSecondCopy({"action": action, "remembered": action in REMEMBERED, "stop": news, "here": _here(), **seen})
    if action in REMEMBERED:
        knew = sorted({*_knew(lib), *([news["key"]] if news else [])}) if _said(lib) else [news["key"]] if news else []
        lib.meta_set(GO_ON, json.dumps({**_said(lib), "drive": _drive(lib), action: now(), "knew": knew}))


# ------------------------------------------------------------------ which addresses ask, and about which photos
def _sort(lib: Library, body: dict):
    from . import reorganize

    if body.get("confirm") is not True:
        return None
    try:
        return "sort", [m["id"] for m in reorganize.load_plan(lib, str(body.get("run") or ""))["moves"]], 0
    except reorganize.CantReorganize:
        return None  # the address itself says what's wrong


def _delete(lib: Library, body: dict):
    action = str(body.get("action") or "delete")
    if body.get("confirm") is not True or action not in ("delete", "archive"):
        return None
    return action, [int(i) for s in body.get("sets") or [] for i in s.get("ids") or [] if i != s.get("keep_id")], 0


def _whole_tab(lib: Library, body: dict):  # the typed word comes first: without it nothing would go
    return None if body.get("action") == "delete" and body.get("typed") != "DELETE" else _delete(lib, body)


def _deleted_folder(lib: Library, body: dict):
    from . import dupes

    if body.get("confirm") != "DELETE":
        return None
    ids = body.get("ids")
    n = len(ids) if ids is not None else len(dupes.list_deleted(lib))
    return "delete", [], n


def _dates(lib: Library, body: dict):
    from . import datefix

    return "dates", [i["id"] for i in datefix.plan(lib)["items"]], 0


def _sharpen(lib: Library, body: dict):  # the originals go to the Archive
    return ("archive", [int(i) for i in body.get("ids") or []], 0) if body.get("archive_original", True) is not False else None


GUARDED = {
    "/api/reorganize/apply": _sort,
    "/api/duplicates/all": _whole_tab,
    "/api/deleted/empty": _deleted_folder,
    "/api/datefix/apply": _dates,
    "/api/sharpen": _sharpen,
    "/api/second-copy/move": lambda lib, body: ("sort", waiting(lib), 0),
}


def ask(lib: Library | None, path: str, body: dict) -> None:
    """Before an address does its work (`server._post`)."""
    which = GUARDED.get(path)
    if lib is None or which is None or _never(lib):
        return
    about = which(lib, body)
    if about and (about[1] or about[2]):
        sure = "DELETE" in (body.get("typed"), body.get("confirm")) if about[0] == "delete" else body.get("understood") is True
        guard(lib, about[0], about[1], go_on=body.get("without_copy") is True, extra=about[2], sure=sure)


# ------------------------------------------------------------------ what the app moves by itself
def hold(lib: Library, paths: list[str]) -> tuple[list[str], list[str]]:
    """(photos that may be sorted now, photos that wait for an answer). What an import just brought is new on this drive, so it's
    sorted. An older photo whose date changed stays where it is until somebody said that sorting is fine."""
    from . import lineage

    if _never(lib) or not paths or "sort" in _said(lib):
        return paths, []
    c = lib.conn()
    lineage.ensure_schema(c)
    fresh = set()
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='phone_imports'").fetchone():
        fresh = {r[0] for r in c.execute("SELECT path FROM phone_imports WHERE outcome='added' AND path IN (SELECT value FROM json_each(?))",
                                         (json.dumps(paths),))}
    older = {r["path"]: r["id"] for r in c.execute("SELECT id, path FROM photos WHERE path IN (SELECT value FROM json_each(?))", (json.dumps(paths),))
             if r["path"] not in fresh or c.execute("SELECT 1 FROM origins WHERE photo_id=?", (r["id"],)).fetchone()}
    safe = covered(lib, older.values())
    wait = [p for p in paths if p in older and older[p] not in safe]
    return [p for p in paths if p not in set(wait)], wait


def waiting(lib: Library) -> list[int]:
    """Photos that would go to the folder of their new date if somebody said so."""
    from . import filing

    wait = hold(lib, filing.pending(lib))[1]
    return [r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE status NOT IN ('missing','archived') AND path IN"
                                             " (SELECT value FROM json_each(?))", (json.dumps(wait),))] if wait else []


def summary(lib: Library) -> dict | None:
    """What Manage shows on its rows for Check copy and Folders. None: there's nothing to say."""
    if _never(lib):
        return None
    c = lib.conn()
    total = c.execute("SELECT COUNT(*) FROM photos WHERE status NOT IN ('missing','archived') AND kind IN ('photo','video')").fetchone()[0]
    if not total:
        return None
    copy = last_check(lib)
    left = total
    if copy:
        safe = covered(lib)
        left = sum(r[0] not in safe for r in c.execute("SELECT id FROM photos WHERE status NOT IN ('missing','archived') AND kind IN ('photo','video')"))
    return {"copy": copy, "total": total, "uncovered": left, "went_on": sorted(_said(lib)), "waiting": len(waiting(lib))}
