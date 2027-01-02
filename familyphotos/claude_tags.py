"""Exchange files between the app and AI tagging runs (the module keeps its old name, from when Claude
ran every tagging run, so old drives and their claude-work/claude-tags folders keep working).

The AI never edits the catalog directly. It reads a work list the app writes
(claude-work/next-events.json plus thumbnails), and writes its answers as JSON
files into claude-tags/. The app imports those files: confident tags are applied,
uncertain ones go to the Review screen. See docs/claude-tags-format.md.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
import threading

from . import diag, paths, tagkinds, tooearly
from .catalog import Library, now

AUTO_APPLY = 0.8  # at or above: applied; below: sent to Review
GROUPS = set(tagkinds.KINDS)


# ------------------------------------------------------------------ import

_IMPORTING: dict[str, threading.Lock] = {}  # one import for each library at a time: at start two threads look for new files


def _import_lock(lib: Library) -> threading.Lock:
    return _IMPORTING.setdefault(os.path.normcase(os.path.abspath(lib.lib_dir)), threading.Lock())


def import_pending(lib: Library) -> dict:
    """Import every claude-tags/*.json not imported before."""
    with _import_lock(lib):
        return _import_pending(lib)


def _import_pending(lib: Library) -> dict:
    c = lib.conn()
    done = {r[0] for r in c.execute("SELECT filename FROM imports")}
    results = {"files": 0, "applied": 0, "review": 0, "events": 0, "dates": 0, "skipped": 0, "errors": []}
    folder = os.path.join(lib.lib_dir, "claude-tags")
    for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        name = os.path.basename(path)
        if name in done:
            continue
        stamp = _stamp(path)
        data = paths.read_json(path)
        if not isinstance(data, dict):
            results["errors"].append(f"{name}: not valid JSON")
            _BAD[path] = (stamp, "it isn't valid JSON, or it isn't an object")
            continue
        try:
            r = import_batch(lib, data)
        except (TypeError, ValueError, AttributeError, KeyError, sqlite3.InterfaceError, sqlite3.ProgrammingError, sqlite3.DataError,
                sqlite3.IntegrityError) as e:  # an agent's slip (a word where a number goes): the other files still come in
            results["errors"].append(f"{name}: {e}")
            _BAD[path] = (stamp, f"it doesn't follow the format ({type(e).__name__}: {e})")
            continue
        _BAD.pop(path, None)
        c.execute(
            "INSERT OR REPLACE INTO imports(filename, imported_at, summary) VALUES (?,?,?)",
            (name, now(), json.dumps(r)),
        )
        c.commit()
        results["files"] += 1
        for k in ("applied", "review", "events", "dates", "skipped"):
            results[k] += r[k]
    return results


_BAD: dict[str, tuple] = {}  # tag files that couldn't be read: path -> (what the file was like then, why)


def _stamp(path: str):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def unreadable(lib: Library) -> dict[str, str]:
    """Tag files the last import couldn't read, by name, until they are changed or gone."""
    folder = os.path.join(lib.lib_dir, "claude-tags")
    return {os.path.basename(p): why for p, (stamp, why) in list(_BAD.items())
            if os.path.dirname(p) == folder and stamp and _stamp(p) == stamp}


def _status_for(conf: float) -> str:
    return "ok" if conf >= AUTO_APPLY else "review"


def _clean_group(g: str) -> str | None:
    g = tagkinds.kind((g or "").strip().title())  # older tag files say Occasions
    return g if g in GROUPS else None


# Keywords that are really remarks about the picture, not something to search for.
# 'private medical record' / 'private document' are real keywords and stay.
NOTE_KEYWORDS = re.compile(
    r"^(low[ -]value|blurry|blurred|out of focus|dark|too dark|underexposed|overexposed|rotated|sideways|upside down"
    r"|near[ -]duplicate.*|duplicate.*|possible duplicate.*|similar to .*|same as .*|screenshot of .*|poor quality|low quality"
    r"|motion blur|accidental.*|test shot)$",
    re.I,
)


def is_note_keyword(name: str) -> bool:
    return bool(NOTE_KEYWORDS.match((name or "").strip()))


def import_batch(lib: Library, data: dict) -> dict:
    """Save one tag file's answers. When it fails partway, what isn't committed is taken back, so the catalog is never left locked."""
    try:
        return _import_batch(lib, data)
    except BaseException:
        lib.undo_unsaved()
        raise


def _import_batch(lib: Library, data: dict) -> dict:
    c = lib.conn()
    r = {"applied": 0, "review": 0, "events": 0, "dates": 0, "skipped": 0}
    ids_by_path = {}

    def photo_id(path: str):
        if path not in ids_by_path:
            rel = path.replace("\\", "/").lstrip("/")
            row = c.execute("SELECT id FROM photos WHERE path=?", (rel,)).fetchone()
            if not row:  # moved since the work list was written (a reorganize, a date-write rename)
                try:
                    row = c.execute("SELECT photo_id FROM file_changes WHERE from_path=? ORDER BY id DESC LIMIT 1",
                                    (rel,)).fetchone()
                except sqlite3.OperationalError:  # no file_changes table until the first change
                    row = None
            ids_by_path[path] = row[0] if row else None
        return ids_by_path[path]

    def event_tag(pid: int, name: str, conf: float, note=None) -> str:
        """An Events tag from the AI. The same one may come twice, as the event's name and as an occasion: being unsure the
        second time doesn't send one that is already on the photo back to be checked."""
        st = _status_for(conf)
        if st == "review":
            tid = lib.tag_id("Events", name, create=False)
            if tid and c.execute("SELECT 1 FROM photo_tags WHERE photo_id=? AND tag_id=? AND status='ok'", (pid, tid)).fetchone():
                return "ok"
        lib.set_tag(pid, "Events", name, "claude", conf, st, note)
        return st

    for ev in data.get("events", []) or []:
        eid = ev.get("event_id")
        row = c.execute("SELECT id, status FROM events WHERE id=?", (eid,)).fetchone() if eid else None
        if not row:
            r["skipped"] += 1
            continue
        if row["status"] == "confirmed":  # the family already settled this event
            continue
        members = [x[0] for x in c.execute("SELECT id FROM photos WHERE event_id=? AND status NOT IN ('missing','archived')", (eid,))]
        if ev.get("complete") is False:
            # the run stopped partway (e.g. usage limit): keep any photo tags, but leave the event untagged
            r["partial"] = r.get("partial", 0) + 1
            continue
        name, name_conf = ev.get("name"), float(ev.get("name_confidence", ev.get("confidence", 0.5)))
        place, place_conf = ev.get("place"), float(ev.get("place_confidence", 0.5))
        c.execute(
            "UPDATE events SET name=COALESCE(?, name), place=COALESCE(?, place), source='claude', status=? WHERE id=?",
            (name, place, "tagged" if min(name_conf, place_conf if place else 1) >= AUTO_APPLY else "review", eid),
        )
        for pid in members:
            if name and name_conf >= AUTO_APPLY:
                # an unsure name stays on the event (Events tab: "Needs a check") instead of one Review item per photo
                lib.set_tag(pid, "Events", name, "claude", name_conf, "ok")
            if place:
                lib.set_tag(pid, "Places", place, "claude", place_conf, _status_for(place_conf))
            for setting in re.split(r"\s*[;,]\s*", ev.get("general_place") or ""):
                if setting:  # "home; school" is two settings, and only a guess for the whole event
                    lib.set_tag(pid, "Setting", setting, "claude", 0.7, "review")
            for occ in ev.get("occasions", []) or []:
                oc_name, oc_conf = (occ, 0.85) if isinstance(occ, str) else (occ.get("name"), float(occ.get("confidence", 0.8)))
                if oc_name:
                    event_tag(pid, oc_name, oc_conf)  # "Christmas", next to the event's own name
        if ev.get("date_estimate"):
            r["dates"] += _apply_date_estimate(lib, members, ev["date_estimate"])
        r["events"] += 1
        c.commit()  # one event at a time: never keep the catalog locked for a whole batch file

    for ph in data.get("photos", []) or []:
        pid = photo_id(ph.get("path", ""))
        if not pid:
            r["skipped"] += 1
            continue
        for t in ph.get("tags", []) or []:
            grp = _clean_group(t.get("group"))
            nm = (t.get("name") or "").strip()
            if not grp or not nm:
                r["skipped"] += 1
                continue
            if grp == "Keywords" and is_note_keyword(nm):
                r["notes"] = r.get("notes", 0) + 1  # a remark, not a tag
                continue
            conf = float(t.get("confidence", 0.7))
            note = t.get("note")
            if note is not None and not isinstance(note, str):  # an agent wrote a list where a sentence goes
                note = json.dumps(note, ensure_ascii=False)
            if grp == "Events":
                st = event_tag(pid, nm, conf, note)
            else:
                st = _status_for(conf)
                lib.set_tag(pid, grp, nm, "claude", conf, st, note)
            r["applied" if st == "ok" else "review"] += 1
        if ph.get("date_estimate"):
            r["dates"] += _apply_date_estimate(lib, [pid], ph["date_estimate"])
        c.commit()  # importing again is harmless, so a photo at a time keeps family edits from waiting
    c.commit()
    return r


def _apply_date_estimate(lib: Library, pids: list[int], est: dict) -> int:
    """Only replaces dates we already consider uncertain (folder / file-modified dates)."""
    c = lib.conn()
    date = est.get("date")
    if not date and est.get("year"):
        date = f"{int(est['year']):04d}-{int(est.get('month', 1)):02d}-01"
    if not date or not re.match(r"^\d{4}-\d{2}-\d{2}", str(date)):
        return 0
    if float(est.get("confidence", 0.5)) < 0.5:
        return 0
    n = 0
    for pid in pids:
        if tooearly.who(c, pid, str(date)[:10]):
            continue  # somebody in it wasn't born yet
        cur = c.execute(
            "UPDATE photos SET taken_at=?, date_source='claude' WHERE id=? AND date_source IN ('folder','suspect','file')",
            (str(date)[:10] + "T12:00:00", pid),
        )
        n += cur.rowcount
    return n


# ------------------------------------------------------------------ work list for Claude

WORK_FILE = "next-events.json"


def work_list_path(lib: Library) -> str:
    return os.path.join(lib.lib_dir, "claude-work", WORK_FILE)


def _slim(d: dict) -> dict:
    """Drop empty fields so a full list of tens of thousands of photos stays small."""
    return {k: v for k, v in d.items() if v not in (None, [], "")}


_ANSWERS: dict[str, tuple] = {}  # tag file -> (what it was like then, the events it answers): asked every few seconds by the page


def answered_event_ids(lib: Library) -> set[int]:
    """Events named in any claude-tags file, imported or not: the job already did them."""
    done: set[int] = set()
    for path in glob.glob(os.path.join(lib.lib_dir, "claude-tags", "*.json")):
        stamp = _stamp(path)
        known = _ANSWERS.get(path)
        if not known or not stamp or known[0] != stamp:
            data = paths.read_json(path)
            evs = data.get("events") if isinstance(data, dict) else None
            known = (stamp, frozenset(
                ev["event_id"] for ev in (evs if isinstance(evs, list) else [])
                if isinstance(ev, dict) and isinstance(ev.get("event_id"), int) and ev.get("complete") is not False))
            _ANSWERS[path] = known
        done |= known[1]
    return done


def write_work_list(lib: Library, max_events: int | None = None) -> str:
    """Write claude-work/next-events.json: every untagged event (or the first max_events) with thumbnails.

    This overwrites the file. After that, the tagging job owns it and removes events as it finishes them.
    """
    c = lib.conn()
    events = c.execute(
        "SELECT * FROM events e WHERE status='untagged' AND photo_count > 0 AND EXISTS (SELECT 1 FROM photos p"
        " WHERE p.event_id=e.id AND p.kind!='document') ORDER BY start_at LIMIT ?",
        (max_events if max_events else -1,),
    ).fetchall()
    answered = answered_event_ids(lib)
    events = [e for e in events if e["id"] not in answered]
    people = {r["name"]: r["birth_date"] for r in c.execute("SELECT name, birth_date FROM people")}
    out = {
        "generated": now(),
        "mode": "full" if not max_events else "batch",
        "written_by": "app",
        "library_id": lib.info.get("id"),
        "event_count": len(events),
        "instructions": "Copy the prompt under Manage › Family, events and tags › AI tags › Your own AI agent: it says what to do. Answers go in claude-tags/, always in a new file.",
        "known_places_file": "known-places.json",
        "people": people,
        "events": [],
    }
    for ev in events:
        photos = c.execute(
            "SELECT id, path, taken_at, date_source, thumb, lat, lon FROM photos WHERE event_id=? AND status NOT IN ('missing','archived')"
            " AND kind!='document' ORDER BY taken_at",
            (ev["id"],),
        ).fetchall()
        out["events"].append({
            "event_id": ev["id"],
            "stories": [s["body"] for s in lib.stories("event", str(ev["id"]))],
            "folder": ev["folder"],
            "start": ev["start_at"],
            "end": ev["end_at"],
            "photo_count": len(photos),
            "photos": [
                _slim({
                    "path": p["path"], "thumb": p["thumb"], "taken_at": p["taken_at"],
                    "date_source": p["date_source"], "gps": [p["lat"], p["lon"]] if p["lat"] is not None else None,
                    "tags": [f"{t['grp']}/{t['name']}" for t in lib.photo_tags(p["id"]) if t["status"] != "rejected"],
                    "stories": [s["body"] for s in lib.stories("photo", p["path"])],
                })
                for p in photos
            ],
        })
    out["photo_count"] = sum(e["photo_count"] for e in out["events"])
    dest = work_list_path(lib)
    paths.write_json(dest, out)
    return dest


# ------------------------------------------------------------------ known places ("This is...")

def known_places_path(lib: Library) -> str:
    return os.path.join(lib.lib_dir, "known-places.json")


def load_known_places(lib: Library) -> dict:
    data = paths.read_json(known_places_path(lib)) or {}
    data.setdefault("version", 1)
    data.setdefault("places", [])
    return data


def this_is(lib: Library, photo_ids: list[int], name: str, location: str = "", cues: str = "",
            kind: str = "place", by: str = "") -> dict:
    """The family says 'these photos are <name>'. Tag them and remember the place for AI tagging."""
    name = name.strip()
    location = location.strip().strip("/")
    if not name or not photo_ids:
        raise ValueError("Select some photos and type a name.")
    c = lib.conn()
    tag_name = f"{location}/{name}" if location and kind == "place" else name
    grp = {"place": "Places", "event": "Events", "person": "People"}.get(kind, "Places")
    rows = c.execute(
        "SELECT id, path, taken_at, event_id FROM photos WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps([int(i) for i in photo_ids]),),
    ).fetchall()
    for r in rows:
        lib.set_tag(r["id"], grp, tag_name, "user", 1.0, "ok", note=f"This is... {by}".strip())
    c.commit()
    if grp != "Places":
        return {"tagged": len(rows), "tag": tag_name}
    years = sorted({int(r["taken_at"][:4]) for r in rows if r["taken_at"]})
    data = load_known_places(lib)
    entry = next((p for p in data["places"] if p["name"].lower() == name.lower()), None)
    if entry is None:
        entry = {"name": name, "location": location, "tag": tag_name, "years": [], "confirmed_photos": [],
                 "visual_cues": "", "notes": [], "added": now()}
        data["places"].append(entry)
    if location:
        entry["location"] = location
        entry["tag"] = tag_name
    if years:
        allyears = sorted(set(entry.get("years", [])) | {years[0], years[-1]})
        entry["years"] = [allyears[0], allyears[-1]]
    paths_list = entry.setdefault("confirmed_photos", [])
    for r in rows:
        if r["path"] not in paths_list:
            paths_list.append(r["path"])
    if cues:
        entry["visual_cues"] = (entry.get("visual_cues", "") + "; " + cues).strip("; ")
    entry["updated"] = now()
    entry.setdefault("notes", []).append({"at": now(), "by": by or "app", "photos": len(rows)})
    paths.write_json(known_places_path(lib), data)
    return {"tagged": len(rows), "tag": tag_name, "place": entry}


# ------------------------------------------------------------------ review queue

# Archived and missing photos are out of the review queue (and its counts): the family set them aside or
# deleted them, so asking about their tags again only confuses.
LIVE_PHOTO = "p.status NOT IN ('missing','archived')"


def review_count(c) -> int:
    return c.execute(
        f"SELECT COUNT(*) FROM photo_tags pt JOIN photos p ON p.id=pt.photo_id WHERE pt.status='review' AND {LIVE_PHOTO}"
    ).fetchone()[0]


def ensure_undo_schema(c) -> None:
    """tag_undo: what a tag was before a family member removed it on the review page, so it can be put back
    exactly as it was (still a suggestion to check, not a confirmed tag)."""
    c.execute("CREATE TABLE IF NOT EXISTS tag_undo (photo_id INTEGER NOT NULL, tag_id INTEGER NOT NULL, source TEXT,"
              " status TEXT, confidence REAL, at TEXT, PRIMARY KEY (photo_id, tag_id))")


def _keep_undo(c, photo_id: int, tag_id: int) -> None:
    r = c.execute("SELECT source, status, confidence FROM photo_tags WHERE photo_id=? AND tag_id=?",
                  (photo_id, tag_id)).fetchone()
    if r and r["status"] != "rejected":
        c.execute("INSERT OR REPLACE INTO tag_undo VALUES (?,?,?,?,?,?)",
                  (photo_id, tag_id, r["source"], r["status"], r["confidence"], now()))


def remove_tag(lib: Library, photo_id: int, tag_id: int) -> dict:
    """Remove one tag from one photo on the review page, remembering it so "Put back" can undo it."""
    c = lib.conn()
    ensure_undo_schema(c)
    _keep_undo(c, photo_id, tag_id)
    c.execute("UPDATE photo_tags SET status='rejected', source='user', updated_at=? WHERE photo_id=? AND tag_id=?",
              (now(), photo_id, tag_id))
    c.commit()
    return {"removed": 1, "remaining": review_count(c)}


def put_back(lib: Library, photo_id: int, tag_id: int) -> dict:
    """Undo a removal made on the review page: the tag is back as it was (a suggestion stays a suggestion)."""
    c = lib.conn()
    ensure_undo_schema(c)
    u = c.execute("SELECT * FROM tag_undo WHERE photo_id=? AND tag_id=?", (photo_id, tag_id)).fetchone()
    if u:
        c.execute("UPDATE photo_tags SET source=?, status=?, confidence=?, updated_at=? WHERE photo_id=? AND tag_id=?",
                  (u["source"], u["status"], u["confidence"], now(), photo_id, tag_id))
        c.execute("DELETE FROM tag_undo WHERE photo_id=? AND tag_id=?", (photo_id, tag_id))
    else:  # removed some other way: putting it back by hand makes it the family's tag
        c.execute("UPDATE photo_tags SET source='user', status='ok', updated_at=? WHERE photo_id=? AND tag_id=?",
                  (now(), photo_id, tag_id))
    c.commit()
    r = c.execute("SELECT status FROM photo_tags WHERE photo_id=? AND tag_id=?", (photo_id, tag_id)).fetchone()
    return {"status": r["status"] if r else None, "remaining": review_count(c)}


def review_items(lib: Library, limit: int = 200) -> list[dict]:
    rows = lib.conn().execute(
        "SELECT pt.photo_id, pt.tag_id, pt.confidence, pt.source, pt.note, t.grp, t.name, p.thumb, p.path, p.taken_at"
        " FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id"
        f" WHERE pt.status='review' AND {LIVE_PHOTO} ORDER BY t.grp, t.name, p.taken_at LIMIT ?",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def review_groups(lib: Library, grp: str | None = None, per_group: int = 60, tag_id: int | None = None) -> dict:
    """Unsure suggestions grouped by tag, biggest groups first, with a few photos each (only that tag's
    group with tag_id: the page asks for it to show the next photos after a card's shown ones are done)."""
    c = lib.conn()
    ensure_undo_schema(c)
    where, args = f"pt.status='review' AND {LIVE_PHOTO}", []
    if grp:
        where += " AND t.grp=?"
        args.append(tagkinds.kind(grp))
    if tag_id is not None:
        where += " AND t.id=?"
        args.append(int(tag_id))
    total = review_count(c)
    by_group = {r[0]: r[1] for r in c.execute(
        "SELECT t.grp, COUNT(*) FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id"
        f" WHERE pt.status='review' AND {LIVE_PHOTO} GROUP BY t.grp"
    )}
    picked = []
    for g in c.execute(
        f"SELECT t.id, t.grp, t.name, COUNT(*) n FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        f" JOIN photos p ON p.id=pt.photo_id WHERE {where} GROUP BY t.id ORDER BY n DESC, t.grp, t.name LIMIT 300", args
    ).fetchall():
        items = c.execute(
            "SELECT pt.photo_id, pt.confidence, pt.note, p.thumb, p.path, p.taken_at, p.date_source, p.kind, p.view_turns"
            f" FROM photo_tags pt JOIN photos p ON p.id=pt.photo_id WHERE pt.tag_id=? AND pt.status='review' AND {LIVE_PHOTO}"
            " ORDER BY p.taken_at LIMIT ?",
            (g["id"], per_group),
        ).fetchall()
        picked.append((g, items))
    # every shown photo's other tags in a few queries, not one per photo; a tag removed on this page stays
    # listed (as removed) so it can be put back, even after switching what's shown
    tags_of: dict[int, list] = {}
    pids = sorted({i["photo_id"] for _, items in picked for i in items})
    for k in range(0, len(pids), 500):
        chunk = pids[k:k + 500]
        for t in c.execute(
            "SELECT pt.photo_id, t.id, t.grp, t.name, pt.source, pt.confidence,"
            " CASE WHEN pt.status='rejected' THEN 'removed' ELSE pt.status END AS status FROM photo_tags pt"
            " JOIN tags t ON t.id = pt.tag_id WHERE pt.photo_id IN (%s) AND (pt.status!='rejected' OR EXISTS"
            " (SELECT 1 FROM tag_undo u WHERE u.photo_id=pt.photo_id AND u.tag_id=pt.tag_id))"
            " ORDER BY pt.photo_id, t.grp, t.name" % ",".join("?" * len(chunk)), chunk
        ):
            tags_of.setdefault(t["photo_id"], []).append(t)
    groups = []
    for g, items in picked:
        out_items = []
        for i in items:
            d = dict(i)
            d["other_tags"] = [
                {"id": t["id"], "grp": t["grp"], "name": t["name"], "status": t["status"], "source": t["source"],
                 "confidence": t["confidence"]}
                for t in tags_of.get(i["photo_id"], ()) if t["id"] != g["id"]
            ]
            out_items.append(d)
        groups.append({"tag_id": g["id"], "grp": g["grp"], "name": g["name"], "count": g["n"], "items": out_items})
    return {"total": total, "by_group": by_group, "groups": groups}


def review_decide(lib: Library, decisions: list[dict]) -> int:
    """decisions: [{photo_id, tag_id, accept: bool}] for one photo, [{tag_id, accept, photo_ids: [...]}] for the
    photos shown on a card, or [{tag_id, accept, all: true}] for every photo still waiting with that tag.
    Only photos whose tag is still waiting to be checked change. Every decision is remembered in tag_undo
    (what the tag was before), so the page can offer Undo for one photo or for a whole batch."""
    c = lib.conn()
    ensure_undo_schema(c)
    n = 0
    for d in decisions:
        status = "ok" if d.get("accept") else "rejected"
        tag_id = int(d["tag_id"])
        if d.get("all"):
            ids = [r[0] for r in c.execute(
                "SELECT pt.photo_id FROM photo_tags pt JOIN photos p ON p.id=pt.photo_id"
                f" WHERE pt.tag_id=? AND pt.status='review' AND {LIVE_PHOTO}", (tag_id,))]
        elif "photo_ids" in d:
            ids = [int(i) for i in d.get("photo_ids") or []]
        else:
            ids = [int(d["photo_id"])]
        for pid in ids:
            # a batch only touches tags that are still waiting: never one the family already decided
            if "photo_id" not in d:
                r = c.execute("SELECT 1 FROM photo_tags pt JOIN photos p ON p.id=pt.photo_id WHERE pt.photo_id=?"
                              f" AND pt.tag_id=? AND pt.status='review' AND {LIVE_PHOTO}", (pid, tag_id)).fetchone()
                if not r:
                    continue
            _keep_undo(c, pid, tag_id)
            cur = c.execute(
                "UPDATE photo_tags SET status=?, source='user', updated_at=? WHERE photo_id=? AND tag_id=?",
                (status, now(), pid, tag_id),
            )
            n += cur.rowcount
    c.commit()
    return n


def put_back_many(lib: Library, tag_id: int, photo_ids: list[int]) -> dict:
    """Undo a batch decision from the review page: each tag goes back to how it was before."""
    for pid in photo_ids:
        put_back(lib, int(pid), int(tag_id))
    return {"remaining": review_count(lib.conn())}


# ------------------------------------------------------------------ rename a suggestion

def ensure_rename_schema(c) -> None:
    """tag_rename_undo: one row per photo a rename moved, with how both tags were before, so the rename can be
    undone exactly (run = one rename from the page)."""
    c.execute("CREATE TABLE IF NOT EXISTS tag_rename_undo (run INTEGER NOT NULL, photo_id INTEGER NOT NULL,"
              " old_tag_id INTEGER NOT NULL, old_source TEXT, old_status TEXT, old_confidence REAL, old_note TEXT,"
              " new_tag_id INTEGER NOT NULL, had_new INTEGER NOT NULL, new_source TEXT, new_status TEXT,"
              " new_confidence REAL, new_note TEXT, new_tag_created INTEGER NOT NULL DEFAULT 0, at TEXT,"
              " PRIMARY KEY (run, photo_id))")


def rename_suggestion(lib: Library, tag_id: int, new_group: str, new_name: str,
                      photo_ids: list[int] | None = None, all: bool = False) -> dict:
    """The family says a suggestion is really something else ("Beach" is "Lake Tahoe"). On the photos it is
    still waiting on (every one with all=True, or only photo_ids), the suggested tag comes off and the typed
    tag goes on, as the family's own tag (a person typed it). Tags on other photos, and anything already
    decided, are left alone. Returns the run number that rename_undo takes."""
    grp = _clean_group(new_group)
    name = (new_name or "").strip().strip("/").strip()
    if not grp:
        raise ValueError("Select a kind of tag.")
    if not name:
        raise ValueError("Type the new name.")
    if not all and not photo_ids:
        raise ValueError("Select some photos first.")
    c = lib.conn()
    old = c.execute("SELECT id, grp, name FROM tags WHERE id=?", (int(tag_id),)).fetchone()
    if not old:
        raise ValueError("That suggestion isn't there any more.")
    # same words in other capitals: reuse the spelling the library already has
    same = c.execute("SELECT name FROM tags WHERE grp=? AND lower(name)=lower(?) ORDER BY id LIMIT 1",
                     (grp, name)).fetchone()
    if same:
        name = same["name"]
    if (grp, name) == (old["grp"], old["name"]):
        raise ValueError("That's the same name. Type a different one.")
    if all:
        ids = [r[0] for r in c.execute(
            "SELECT pt.photo_id FROM photo_tags pt JOIN photos p ON p.id=pt.photo_id"
            f" WHERE pt.tag_id=? AND pt.status='review' AND {LIVE_PHOTO}", (old["id"],))]
    else:
        want = sorted({int(i) for i in photo_ids or []})
        ids = []
        for k in range(0, len(want), 500):
            chunk = want[k:k + 500]
            ids += [r[0] for r in c.execute(
                "SELECT pt.photo_id FROM photo_tags pt JOIN photos p ON p.id=pt.photo_id WHERE pt.tag_id=?"
                f" AND pt.status='review' AND {LIVE_PHOTO} AND pt.photo_id IN (%s)" % ",".join("?" * len(chunk)),
                [old["id"], *chunk])]
    ensure_rename_schema(c)
    existed = c.execute("SELECT id FROM tags WHERE grp=? AND name=?", (grp, name)).fetchone()
    new_id = lib.tag_id(grp, name)
    run = c.execute("SELECT COALESCE(MAX(run), 0) + 1 FROM tag_rename_undo").fetchone()[0]
    at = now()
    for pid in ids:
        o = c.execute("SELECT source, status, confidence, note FROM photo_tags WHERE photo_id=? AND tag_id=?",
                      (pid, old["id"])).fetchone()
        n = c.execute("SELECT source, status, confidence, note FROM photo_tags WHERE photo_id=? AND tag_id=?",
                      (pid, new_id)).fetchone()
        c.execute("INSERT INTO tag_rename_undo VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (run, pid, old["id"], o["source"], o["status"], o["confidence"], o["note"], new_id,
                   1 if n else 0, n["source"] if n else None, n["status"] if n else None,
                   n["confidence"] if n else None, n["note"] if n else None, 0 if existed else 1, at))
        # the old suggestion stays as "not this" so a later tagging run doesn't suggest it again
        c.execute("UPDATE photo_tags SET status='rejected', source='user', updated_at=? WHERE photo_id=? AND tag_id=?",
                  (at, pid, old["id"]))
        lib.set_tag(pid, grp, name, "user", 1.0, "ok",
                    note=f"Renamed from {old['grp']}/{old['name']}")
    c.commit()
    return {"renamed": len(ids), "run": run if ids else None, "tag_id": new_id, "grp": grp, "name": name,
            "remaining": review_count(c)}


def rename_undo(lib: Library, run: int) -> dict:
    """Undo one rename: the suggestion is back to check on those photos, and the typed tag comes off again
    (or goes back to how it was, on photos that already had it)."""
    c = lib.conn()
    ensure_rename_schema(c)
    rows = c.execute("SELECT * FROM tag_rename_undo WHERE run=?", (int(run),)).fetchall()
    created = set()
    for r in rows:
        c.execute("INSERT OR REPLACE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                  " VALUES (?,?,?,?,?,?,?)",
                  (r["photo_id"], r["old_tag_id"], r["old_source"], r["old_confidence"], r["old_status"],
                   r["old_note"], now()))
        if r["had_new"]:
            c.execute("INSERT OR REPLACE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                      " VALUES (?,?,?,?,?,?,?)",
                      (r["photo_id"], r["new_tag_id"], r["new_source"], r["new_confidence"], r["new_status"],
                       r["new_note"], now()))
        else:
            c.execute("DELETE FROM photo_tags WHERE photo_id=? AND tag_id=?", (r["photo_id"], r["new_tag_id"]))
        if r["new_tag_created"]:
            created.add(r["new_tag_id"])
    for tid in created:  # a name made only by this rename goes again once nothing uses it
        c.execute("DELETE FROM tags WHERE id=? AND NOT EXISTS (SELECT 1 FROM photo_tags WHERE tag_id=?)", (tid, tid))
    c.execute("DELETE FROM tag_rename_undo WHERE run=?", (int(run),))
    c.commit()
    return {"restored": len(rows), "remaining": review_count(c)}


def refresh(lib: Library, import_first: bool = True) -> dict:
    """Bring in any finished AI tagging results; write the work list only if there isn't one yet.

    Runs at app start, when a library opens, after a scan, after an import and every few
    minutes while the app is open. The tagging job owns the work list once it exists, so this
    never overwrites it; only the "Generate full tagging list" button does. Never raises.
    AI tags need a product key, so without one finished files wait in their folder until there is one.
    """
    from . import licensing

    out: dict = {}
    if import_first and _import_lock(lib).locked():
        return out  # another thread is bringing them in right now, and does the rest of this too
    try:
        if import_first and licensing.unlocked_for(lib):
            out["imported"] = import_pending(lib)
        if not os.path.isfile(work_list_path(lib)):
            out["worklist"] = write_work_list(lib)
    except Exception as e:  # pragma: no cover - e.g. read-only drive
        out["error"] = f"{type(e).__name__}: {e}"
        lib.undo_unsaved()
        diag.record("Picking up AI tag files", e)
    return out


def refresh_all_connected() -> None:
    """At app start: refresh every connected drive that has a library."""
    from . import drives, onecopy

    for d in drives.list_drives():
        if not d.get("library"):
            continue
        name = onecopy.library_name(d["library"])
        if not onecopy.claim(name):  # open in another copy of the app: that one does it
            continue
        lib = Library(d["root"], d["library"])
        try:
            refresh(lib)
        finally:
            lib.close()
            onecopy.let_go(name)


# ------------------------------------------------------------------ tidy up tags from older runs

def cleanup_legacy(lib: Library, apply: bool = False) -> dict:
    """Fix AI tags (source 'claude', whichever AI made them) imported under older rules. Never touches anything a family member set.

    * note-style Keywords ('low value', 'blurry', 'near-duplicate of ...') are removed
    * Settings written as one tag ('home; school') become separate Setting tags
    * unsure event names (under 80%) come off the photos; the event keeps the name to check on the Events tab
    """
    c = lib.conn()
    rep = {"note_keywords": 0, "settings_split": 0, "event_names": 0, "events": 0, "examples": [], "applied": apply}
    rows = c.execute(
        "SELECT pt.photo_id, pt.tag_id, pt.confidence, pt.status, pt.note, t.grp, t.name, e.name AS event_name"
        " FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id LEFT JOIN events e ON e.id=p.event_id"
        " WHERE pt.source='claude'"
    ).fetchall()
    seen_names: dict[str, set] = {"note": set(), "setting": set(), "event": set()}
    for r in rows:
        if r["grp"] == "Keywords" and is_note_keyword(r["name"]):
            rep["note_keywords"] += 1
            seen_names["note"].add(r["name"])
            if apply:
                c.execute("DELETE FROM photo_tags WHERE photo_id=? AND tag_id=?", (r["photo_id"], r["tag_id"]))
        elif r["grp"] == "Setting" and re.search(r"[;,]", r["name"]):
            rep["settings_split"] += 1
            seen_names["setting"].add(r["name"])
            if apply:
                c.execute("DELETE FROM photo_tags WHERE photo_id=? AND tag_id=?", (r["photo_id"], r["tag_id"]))
                for part in re.split(r"\s*[;,]\s*", r["name"]):
                    if part:
                        lib.set_tag(r["photo_id"], "Setting", part, "claude", min(r["confidence"], 0.7), "review")
        elif r["grp"] == "Events" and r["confidence"] < AUTO_APPLY and r["status"] != "ok" \
                and r["name"].lower() == (r["event_name"] or "").strip().lower():  # an unsure "Birthday" stays to be checked
            rep["event_names"] += 1
            seen_names["event"].add(r["name"])
            if apply:
                c.execute("DELETE FROM photo_tags WHERE photo_id=? AND tag_id=?", (r["photo_id"], r["tag_id"]))
    rep["events"] = len(seen_names["event"])
    for kind, label in (("note", "Keyword removed"), ("setting", "Setting split"), ("event", "Unsure event name moved to its event")):
        for n in sorted(seen_names[kind])[:5]:
            rep["examples"].append(f"{label}: {n}")
    if apply:
        touched = {r["tag_id"] for r in rows if r["name"] in seen_names["note"] | seen_names["setting"] | seen_names["event"]}
        for tid in touched:  # drop tags nothing uses any more
            c.execute("DELETE FROM tags WHERE id=? AND NOT EXISTS (SELECT 1 FROM photo_tags WHERE tag_id=?)", (tid, tid))
        c.commit()
    return rep
