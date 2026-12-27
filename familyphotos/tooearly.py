"""Photos dated before somebody in them was born: the date is wrong (or the name, or the birth date).

Only people the family confirmed count: a name set by hand or a face named by hand, never a face the app only recognized. Manage › Dates
lists what `listing` finds, each with a better date where one can be found (`_Better`), and nobody's date changes until somebody
presses the button (`use`). It's then an ordinary fixed date (`date_source='user'`) that can be undone. "The date is right" is kept
in `early_ok` for as long as the photo has that date.

`who` answers the same question for one date, so Fix the date, printed dates and AI tags never offer a day before somebody was born.
"""
from __future__ import annotations

import bisect
import calendar
import collections
import os
import re
from datetime import date, datetime, timedelta

from . import datefix, lineage, metadata
from .catalog import Library

SLACK = timedelta(days=1)    # a camera set to another time zone
FRESH = timedelta(days=2)
SHOWN = 60
NEAR = 3                     # photos looked at on each side in the folder
DOUBT_MIN, DOUBT_SHARE = 5, 0.5  # this many of somebody's photos, and this share: more likely the birth date is wrong
LIVE = "p.status NOT IN ('missing','archived') AND p.kind IN ('photo','video')"
CONFIRMED = ("pt.status='ok' AND (pt.source='user' OR (pt.source='face' AND pt.confidence>=1) OR EXISTS (SELECT 1 FROM faces f"
             " WHERE f.photo_id=pt.photo_id AND f.status='ok' AND f.person_source='user' AND f.person=t.name COLLATE NOCASE))")
PEOPLE = (" FROM people pe JOIN tags t ON t.grp='People' AND t.name=pe.name COLLATE NOCASE JOIN photo_tags pt ON pt.tag_id=t.id"
          f" JOIN photos p ON p.id=pt.photo_id WHERE COALESCE(pe.birth_date,'')!='' AND {CONFIRMED}")


def ensure_schema(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS early_ok (photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE, taken_at TEXT)")


# --------------------------------------------------------------------------- one date and one birth date
def last_day(when: str) -> date | None:
    """The last day a date can mean. "1994" and "1994-07" are a whole year and month, and so is the first day that stands for one
    in the catalog (its time is midnight or noon)."""
    m = re.match(r"(\d{4})(?:-(\d\d))?(?:-(\d\d))?(?:T(\d\d:\d\d:\d\d))?", when or "")
    if not m:
        return None
    y, mo, d = int(m[1]), int(m[2] or 0), int(m[3] or 0)
    if d == 1 and m[4] in ("00:00:00", "12:00:00"):
        mo, d = (0 if mo == 1 else mo), 0
    try:
        return date(y, mo or 12, d or calendar.monthrange(y, mo or 12)[1])
    except ValueError:
        return None


def first_day(birth: str) -> date | None:
    """The first day somebody can have been born: only the year may be known."""
    n = [int(x) for x in re.findall(r"\d+", birth or "")[:3]]
    try:
        return date(*(n + [1, 1])[:3]) if n else None
    except ValueError:
        return None


def before_birth(when: str | None, birth: str | None) -> bool:
    day, born = last_day(when or ""), first_day(birth or "")
    return bool(day and born and day < born - SLACK)


def born(c, pid: int) -> list[dict]:
    """The confirmed people in this photo whose birth date is known, the youngest first."""
    rows = [{"name": r["name"], "birth_date": r["birth_date"], "born": datefix.describe_typed(r["birth_date"])}
            for r in c.execute("SELECT DISTINCT t.name, pe.birth_date" + PEOPLE + " AND p.id=?", (pid,)) if first_day(r["birth_date"])]
    return sorted(rows, key=lambda r: first_day(r["birth_date"]), reverse=True)


def who(c, pid: int, when: str | None) -> list[dict]:
    """Who in this photo wasn't born yet on that date."""
    return [r for r in born(c, pid) if before_birth(when, r["birth_date"])]


def on_page(c, pid: int, taken_at: str | None) -> list[dict]:
    """The same for the photo's own page: not once somebody said that the date is right, or when another of its days fits."""
    early = who(c, pid, taken_at)
    if early and (c.execute("SELECT 1 FROM early_ok WHERE photo_id=? AND taken_at=?", (pid, taken_at)).fetchone()
                  or any(not before_birth(d, p["birth_date"]) for d in datefix.other_days(c, pid) for p in early)):
        return []
    return early


# --------------------------------------------------------------------------- the list on the Dates page
def _found(c) -> dict[int, list]:
    """photo id -> the confirmed people in it who weren't born yet, the youngest first."""
    out: dict[int, dict] = collections.defaultdict(dict)
    dates = {}
    for r in c.execute("SELECT p.id, p.taken_at, t.name, pe.birth_date, ok.taken_at AS ok" + PEOPLE.replace(
            " WHERE ", " LEFT JOIN early_ok ok ON ok.photo_id=p.id WHERE ", 1) + f" AND p.taken_at<pe.birth_date AND {LIVE}"):
        if r["ok"] != r["taken_at"] and before_birth(r["taken_at"], r["birth_date"]):
            out[r["id"]][r["name"]] = r["birth_date"]
            dates[r["id"]] = r["taken_at"]
    if out:  # an album page or a tape with several days: one of the others can be the day they were there
        for r in c.execute("SELECT DISTINCT photo_id, day FROM photo_dates").fetchall():
            if r["photo_id"] in out and not any(before_birth(r["day"], b) for b in out[r["photo_id"]].values()):
                del out[r["photo_id"]]
    return {pid: sorted(names.items(), key=lambda x: first_day(x[1]), reverse=True) for pid, names in out.items()}


def waiting(lib: Library) -> int:
    return len(_found(lib.conn()))


def _doubtful(c, found: dict[int, list]) -> dict[str, dict]:
    """People with so many photos from before they were born that the birth date is the likelier mistake."""
    count = collections.Counter(name for people in found.values() for name, _ in people)
    birth = {name: b for people in found.values() for name, b in people}
    out = {}
    for name, n in count.items():
        if n >= DOUBT_MIN:
            all_ = c.execute("SELECT COUNT(DISTINCT p.id)" + PEOPLE + f" AND t.name=? COLLATE NOCASE AND p.taken_at IS NOT NULL AND {LIVE}", (name,)).fetchone()[0]
            if n > all_ * DOUBT_SHARE:
                out[name] = {"name": name, "n": n, "of": all_, "born": datefix.describe_typed(birth[name])}
    return out


def listing(lib: Library, limit: int = SHOWN) -> dict:
    c = lib.conn()
    found = _found(c)
    doubt = _doubtful(c, found)
    ids = sorted(found)[:limit]
    lineage.ensure_schema(c)
    rows = {r["id"]: r for r in c.execute(
        "SELECT p.id, p.path, p.folder, p.filename, p.thumb, p.kind, p.taken_at, p.date_source, p.quick_hash, p.content_key, p.added_at,"
        " COALESCE(o.orig_path, p.path) AS orig_path FROM photos p LEFT JOIN origins o ON o.photo_id=p.id"
        f" WHERE p.id IN ({','.join('?' * len(ids))})", ids)}
    better = _Better(lib, list(rows.values()))
    out = []
    for pid in ids:
        r, people = rows[pid], found[pid]
        date_, why, sure = better.of(r)
        out.append({**{k: r[k] for k in ("id", "path", "filename", "thumb", "kind", "taken_at", "date_source")},
                    "people": [{"name": n, "born": datefix.describe_typed(b)} for n, b in people],
                    "date": date_, "label": datefix.describe_typed(date_) if date_ else None, "why": why,
                    # ticked from the start. Not over a date somebody set by hand, nor when the birth date looks wrong
                    "sure": bool(sure and r["date_source"] != "user" and not any(n in doubt for n, _ in people))})
    return {"waiting": len(found), "photos": out, "doubt": list(doubt.values())}


class _Better:
    """A better date for each of these photos: the first of these that isn't before somebody in it was born."""

    def __init__(self, lib: Library, rows: list):
        self.lib, self.c = lib, lib.conn()
        folders = sorted({r["orig_path"].rpartition("/")[0] for r in rows})
        self.beside: dict[str, list] = collections.defaultdict(list)  # folder as it was first seen -> (name, date) of the sure ones in it
        for i in range(0, len(folders), 500):
            part = folders[i:i + 500]
            marks = ",".join("?" * len(part))
            for r in self.c.execute(
                    "SELECT o.orig_folder AS folder, o.orig_filename AS name, p.taken_at, p.date_source FROM origins o JOIN photos p ON p.id=o.photo_id"
                    f" WHERE o.orig_folder IN ({marks}) AND {LIVE} UNION ALL SELECT p.folder, p.filename, p.taken_at, p.date_source FROM photos p"
                    f" WHERE p.folder IN ({marks}) AND {LIVE} AND NOT EXISTS (SELECT 1 FROM origins o WHERE o.photo_id=p.id)", part * 2):
                if r["taken_at"] and r["date_source"] not in metadata.UNCERTAIN_SOURCES:
                    self.beside[r["folder"]].append(((r["name"] or "").lower(), r["taken_at"]))
        for x in self.beside.values():
            x.sort()

    def of(self, r) -> tuple[str | None, str | None, bool]:
        """(the date as YYYY, YYYY-MM or YYYY-MM-DD, where it's from, sure enough to be ticked)"""
        births = [p["birth_date"] for p in born(self.c, r["id"])]
        latest = date.today() + timedelta(days=1)
        for find in (self._printed, self._copy, self._near, self._folder, self._file):
            for when, why, sure in find(r, births):
                if when and not any(before_birth(when, b) for b in births) and first_day(when) <= latest:
                    return when, why, sure
        return None, None, False

    def _printed(self, r, births):
        d = self.c.execute("SELECT date, other, score FROM printed_dates WHERE photo_id=? AND date IS NOT NULL AND answer IS NULL", (r["id"],)).fetchone()
        if d:
            from .printed import SURE_SCORE

            for x in (d["date"], d["other"]):
                yield x, "Printed on the photo" if r["kind"] == "photo" else "Printed in the video", (d["score"] or 0) >= SURE_SCORE and not d["other"]

    def _copy(self, r, births):
        for col in ("quick_hash", "content_key"):
            if r[col]:
                for x in self.c.execute(f"SELECT taken_at, date_source FROM photos p WHERE {col}=? AND id!=? AND status!='missing' AND taken_at IS NOT NULL", (r[col], r["id"])):
                    if x["date_source"] not in metadata.UNCERTAIN_SOURCES:
                        yield x["taken_at"][:10], "From a copy of this photo", True

    def _near(self, r, births):
        folder, _, name = r["orig_path"].rpartition("/")
        rows = [x for x in self.beside.get(folder, []) if x[0] != name.lower() and not any(before_birth(x[1], b) for b in births)]
        at = bisect.bisect(rows, (name.lower(), ""))
        left, right = [w for _, w in rows[max(0, at - NEAR):at]], [w for _, w in rows[at:at + NEAR]]
        near = left + right
        for size in (10, 7, 4):  # the same day, else the same month, else the same year
            if near and len({w[:size] for w in near}) == 1:
                yield near[0][:size], "From the photos next to it", bool(left and right)
                return

    def _folder(self, r, births):
        d = metadata.folder_date(r["orig_path"].rpartition("/")[0])
        if d:
            yield "-".join(f"{x:02d}" for x in d if x), "From the name of its folder", True

    def _file(self, r, births):
        """When the file was last saved: often only the day it was copied, so never ticked, and not offered from around the day it came in here."""
        try:
            saved = datetime.fromtimestamp(os.path.getmtime(self.lib.abs_path(r["path"])))
            if not r["added_at"] or saved < datetime.fromisoformat(r["added_at"]) - FRESH:
                yield saved.date().isoformat(), "The day the file was saved", False
        except (OSError, ValueError, OverflowError):
            return


# --------------------------------------------------------------------------- the answers
def use(lib: Library, items) -> list[int]:
    """The family says these are the right dates. Kept like dates typed by hand, so they can be undone."""
    c = lib.conn()
    want = {int(x["id"]): datefix.parse_typed_date(str(x["date"])) for x in items}
    ids = [i for i in want if c.execute(f"SELECT 1 FROM photos p WHERE p.id=? AND {LIVE}", (i,)).fetchone()]
    prev = datefix.before(lib, ids)
    c.executemany("UPDATE photos SET taken_at=?, date_source='user' WHERE id=?", [(want[i] + "-01-01"[len(want[i]) - 4:] + "T12:00:00", i) for i in ids])
    datefix.remember(lib, ids, prev)
    c.commit()
    return ids


def date_is_right(lib: Library, ids) -> int:
    c = lib.conn()
    n = c.executemany("INSERT OR REPLACE INTO early_ok(photo_id, taken_at) SELECT id, taken_at FROM photos WHERE id=?", [(int(i),) for i in ids]).rowcount
    c.commit()
    return n
