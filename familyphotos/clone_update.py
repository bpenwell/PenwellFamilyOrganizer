"""Manage › Copy drive, for a copy made earlier: what's new since goes onto it.

The copy may have been living with someone for a year. They may have named people, written stories, archived or
deleted photos, or sorted the folders their way. So this only ever adds files, and what they did stays:

* a photo is new when it came into this library after the copy was made (or last updated) and the copy doesn't
  have it: not in another folder, not archived there, not deleted for good there (`lineage.origins`). Older photos
  that aren't on the copy were left out or taken off on purpose, so they stay off (and are counted). So do photos for
  a folder that was left out, or marked work or private, on the copy.
* a folder that joined the library here since joins it there too, for the new photos only (`labels.open_for_sorting`).
* photos in a private folder here are never read for this, nor is anything said about them there.
* files on the copy are never changed, moved, replaced or removed. A file in the way is left and reported.
* the new files are copied and checked as in `clone.Cloner`, then the copy's own catalog reads them with an ordinary
  scan of just those files (`ScanJob(only=…)`), so their previews and events are made as for any new photo.
* names, tags, dates and stories are brought over in one transaction (`carry`). For each one there are three
  versions: here, on the copy, and when the copy was made. What changed here since goes over, unless it was
  changed on the copy since too: then the copy's stays.

The time of the last update is kept in the copy's library.json (`updated_at`), and only moves on once nothing is
missing, so a stopped or incomplete update can simply be started again.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
from collections import Counter

from . import clone, copycheck, datefix, diag, drives, jobs, labels, lineage, ownfolders, paths, transcribe
from .catalog import Library, now
from .people import DETAIL_FIELDS
from .scanner import ScanJob

LIVE = "status NOT IN ('missing','archived')"


def since(info: dict) -> str | None:
    """When this copy last had everything: a copy knows when it was made, and when it was last updated."""
    return info.get("updated_at") or info.get("cloned_at")


def _after(at: str | None, when: str) -> bool:
    """Was this set after `when`? (Some older rows have a space where others have a T.)"""
    return bool(at) and at.replace(" ", "T") > when


class News:
    """What this library has that a copy doesn't."""

    def __init__(self):
        self.add: list[sqlite3.Row] = []    # to copy
        self.there: list[str] = []          # new, but on the copy already: an update that didn't finish put them there
        self.older = 0                      # older than the copy and not on it: left out or taken off on purpose
        self.labels: dict[int, str] = {}    # photo -> its label (ownfolders.py)
        self.there_already: Counter = Counter()  # label -> how many of its photos the copy has: those stay on it
        self.offer: list[str] = []          # the labels there are, when there's more than Family
        self.going: list[str] = []          # ...and the ones this copy has: what the page starts with
        self.kept_back: list[str] = []      # what was left off this copy (clone.KEEPABLE)

    def summary(self) -> dict:
        return {**self._sum(self.add), "older": self.older, "going": self.going, "kept_back": self.kept_back,
                "labels": [{"name": x, "there": self.there_already[x], **self._sum([r for r in self.add if x in ownfolders.parts(self.labels[r["id"]])])} for x in self.offer],
                "groups": [{"labels": ownfolders.parts(k), **self._sum([r for r in self.add if self.labels[r["id"]] == k])} for k in {self.labels[r["id"]] for r in self.add}]}

    @staticmethod
    def _sum(rows: list) -> dict:
        n = Counter(r["kind"] for r in rows)
        return {"files": n["photo"] + n["video"], "documents": n["document"], "bytes": sum(r["size"] or 0 for r in rows),
                "big": sum((r["size"] or 0) > clone.FAT_MAX for r in rows)}


def _left_out_there(t: sqlite3.Connection):
    """left_out(rel): is this in a folder they left out of the library on the copy, or marked work or private there?"""
    meta = dict(t.execute("SELECT key, value FROM meta WHERE key IN ('scan_folders', ?)", (labels.KEY,)).fetchall())
    try:
        own = json.loads(meta.get("scan_folders") or "{}")
        no = {str(x).lower() for x in own.get("skip") or []}
        no |= {str(k).lower() for k in json.loads(meta.get(labels.KEY) or "{}")}
        yes = {str(x).strip("/").lower() for x in own.get("take") or []}
    except (ValueError, TypeError, AttributeError):
        return lambda rel: False
    return lambda rel: next((p in no for p in labels._ups(rel.rpartition("/")[0]) if p in no or p in yes), False)


def whats_new(lib: Library, target_root: str, going: set[str] | None = None) -> News:
    """Compares the two catalogs. Only reads, on both drives. going: only photos with these labels; None lists every label's."""
    dest = os.path.join(target_root, drives.LIB_DIR)
    info = paths.read_json(os.path.join(dest, drives.MARKER), {}) or {}
    when = since(info)
    out = News()
    c = lib.conn()
    places, stayed = ownfolders.Places(lib), ownfolders.stayed_from(lib, info.get("id"))
    out.offer = ownfolders.used(lib)
    out.going = [x for x in out.offer if x in (info.get("labels") or [ownfolders.FAMILY])]
    out.kept_back = clone.kept_back(info.get("kept_back"))
    is_private = labels.private_check(lib)
    rows = c.execute(f"SELECT id, path, folder, kind, size, quick_hash, content_key, added_at FROM photos WHERE {LIVE} ORDER BY path").fetchall()
    if not when or (rows and not any(r["added_at"] and r["added_at"] <= when for r in rows)):
        # this library was scanned again from the start: every photo looks new, also ones they took off their copy
        raise clone.CantClone("The app can't tell what's new since this copy was made, because this library was "
                              "started again after it. Make a new copy on an empty drive instead.")
    db = os.path.join(dest, "catalog.sqlite")
    if not os.path.isfile(db):
        raise clone.CantClone(UNREADABLE)
    try:
        t = sqlite3.connect(db, timeout=30)
        try:
            t.execute("PRAGMA query_only = ON")
            have, at = set(), {}
            left_out = _left_out_there(t)
            for path, qh, ck, status in t.execute("SELECT path, quick_hash, content_key, status FROM photos"):
                have.update(x for x in (qh, ck) if x)
                if status not in ("missing", "archived"):
                    at[path] = (qh, ck)
            if t.execute("SELECT 1 FROM sqlite_master WHERE name='origins'").fetchone():
                for qh, ck in t.execute("SELECT quick_hash, content_key FROM origins"):
                    have.update(x for x in (qh, ck) if x)
        finally:
            t.close()
    except sqlite3.DatabaseError as e:
        diag.record("Reading the library on a copy", e)
        raise clone.CantClone(UNREADABLE) from e
    for r in rows:
        if is_private(r["path"]):
            continue
        label = out.labels[r["id"]] = places.of_photo(r["id"], r["folder"])
        keys = {x for x in (r["quick_hash"], r["content_key"]) if x}
        if keys & have:
            for x in ownfolders.parts(label):
                out.there_already[x] += 1
        if not places.goes(r["id"], r["folder"], None, going):
            continue
        # one that stayed here for its label is new to the copy, however old it is, once its label goes
        new = _after(r["added_at"], when) or r["id"] in stayed
        if keys & have:
            if new and keys & {x for x in at.get(r["path"], ()) if x}:
                out.there.append(r["path"])
        elif r["path"] in at:
            pass  # cropped, turned or dated here since: the copy keeps the photo it has
        elif new and not left_out(r["path"]):
            out.add.append(r)
        else:
            out.older += 1
    return out


UNREADABLE = "The library on that drive can't be read. Open that drive in the app first, then come back here."


class _Step:
    """The scan reports to the update's own job, so there is one progress bar, one Pause and one Stop."""

    def __init__(self, job: jobs.Job):
        self._job = job

    def __getattr__(self, name):
        return getattr(self._job, name)

    def finish(self, *a, **kw) -> None:
        pass


class Updater(clone.Cloner):
    def __init__(self, lib: Library, target: dict, going: list[str] | None = None, keep: list[str] | None = None):
        super().__init__(lib, target, going=going, keep=keep)
        was = clone.kept_back(self._info().get("kept_back"))  # what was left off when it was made
        if keep is None:
            self.keep = self.result["kept_back"] = was
        self.first = [k for k in was if k not in self.keep]  # goes along from now on, however old it is
        self.ctl.label = f"Updating the copy on {target.get('label') or target.get('letter') or 'the other drive'}"
        self.result.update({"update": True, "names": 0, "older": 0})

    def _summary(self, state: str) -> str:
        r = self.result
        where = r["label"] or r["target"]
        if state == "done" and (not r["missing"] or r.get("without")):
            return f"The copy on {where} is up to date."
        if state == "failed":
            return "The update didn't finish."
        return super()._summary(state)

    def _clone(self) -> None:
        job, lib = self.ctl, self.lib
        self.started = now()  # what changes here from now on waits for the next update
        job.progress(0, 0, "Looking for what's new…")
        when = since(self._info())
        news = whats_new(lib, self.root, self._going())
        self.result["older"] = news.older
        plan = clone.make_plan(lib, check=job.check, only={r["path"] for r in news.add} | set(news.there), going=self._going())
        for rel, msg in plan.errors:
            self._miss("errors", rel, msg)
        self.result["gone"] = len(plan.gone)
        need = sum(size for src, rel, size, g in plan.items if not self._already(src, rel, size))
        free = shutil.disk_usage(self.root).free
        if need and need + clone.HEADROOM > free:
            raise clone.CantClone(f"The drive needs {clone._gb(need + clone.HEADROOM)} free and has {clone._gb(free)}. "
                                  "Make some room on it, then try again.")
        self.items = plan.items
        job.progress(0, sum(i[2] for i in plan.items), "Copying new photos and videos…")
        self.good = good = self._check_copy(self._copy_all(plan.items))
        job.check()
        copy = Library(self.root, self.dest_lib)
        try:
            fresh = self._read_in(copy, sorted(plan.known & good))
            ownfolders.join(lib, copy, {rel.rpartition("/")[0] for rel in plan.known & good}, self._going())
            job.check()
            job.progress(job.done, detail="Bringing names, tags and stories up to date…")
            self.result["names"] = carry(lib, copy, when, fresh, job.check, self._going(), self.keep, self.first,
                                         self._info().get("cloned_at"))
        finally:
            from .thumbcache import drive_store

            drive_store(copy).close_thread()  # so the drive can be ejected
            copy.close()
        if not self.result["missing"]:
            self._wrap_up()
        self.result["finished"] = not self.result["missing"]

    def _info(self) -> dict:
        return paths.read_json(os.path.join(self.dest_lib, drives.MARKER), {}) or {}

    def _wrap_up(self) -> None:
        try:
            copycheck.add_to_copy(self.lib, self.target, self.good)
        except sqlite3.Error as e:  # the copy itself is fine: the app only goes on asking
            diag.record("Noting the updated copy", e)
        info = {**self._info(), "updated_at": self.started}
        info.pop("kept_back", None)
        if self.keep:
            info["kept_back"] = self.keep
        if self.going is not None:  # with a label the copy had already, also when nothing of it is new
            info["labels"] = self.going
            pl = ownfolders.Places(self.lib)
            ownfolders.stayed(self.lib, info.get("id"), [r["id"] for r in self.lib.conn().execute(f"SELECT id, folder FROM photos WHERE {LIVE}")
                                                         if not pl.goes(r["id"], r["folder"], None, self.going)])
        paths.write_json(os.path.join(self.dest_lib, drives.MARKER), info)

    def finish_without(self) -> dict:
        """The missing files can't be had: the family takes the copy as it is, and they aren't looked for again."""
        if self.running() or self.ctl.state != "done" or not self.result["missing"] or self.result.get("without"):
            raise clone.CantClone("There's no copy waiting for missing files.")
        if self._info().get("cloned_from") != self.lib.info.get("id"):
            raise clone.CantClone("The drive with the copy isn't connected any more. Plug it back in and try again.")
        self._wrap_up()
        self.result["finished"] = self.result["without"] = True
        self.ctl.detail = self._summary("done")
        return self.status()

    def _wrote_log(self):
        return io.StringIO()  # a finished copy keeps no list: nothing on it is taken off again

    def _read_in(self, copy: Library, rels: list[str]) -> set[int]:
        """The copy's catalog reads the new files. Returns their ids there."""
        if not rels:
            return set()
        self.result["phase"] = "add"
        self.ctl.unit = "files"
        self.ctl.progress(0, len(rels), "Adding them to the copy…")
        is_outside = labels.outside(copy)
        new_folders = {rel.rpartition("/")[0] for rel in rels if is_outside(rel)}
        if new_folders:  # ones that joined the library here since: only the photos that came just now join it there
            labels.open_for_sorting(copy, new_folders)
            c = copy.conn()
            c.executemany("DELETE FROM kept_out WHERE path=?", [(i[1].replace(os.sep, "/"),) for i in self.items])
            c.commit()
        scan = ScanJob(copy, only=rels, include_documents=True)
        scan._cancel, scan.ctl = self.stop, _Step(self.ctl)
        scan._run()
        self.ctl.check()
        if scan.state != "done":
            raise clone.CantClone(scan.message)
        c = copy.conn()
        ids = (c.execute("SELECT id FROM photos WHERE path=?", (rel,)).fetchone() for rel in rels)
        return {r[0] for r in ids if r}


# ------------------------------------------------------------------ names, tags, dates and stories
def carry(src: Library, dst: Library, when: str, fresh: set[int], check=lambda: None, going: set[str] | None = None,
          keep: list[str] | tuple = (), first: list[str] | tuple = (), made: str | None = None) -> int:
    """Bring what the family did here since `when` over to the copy; `fresh` are the photos just added to it (they
    get everything). `keep` stays here, `first` goes for the first time (clone.KEEPABLE). `made`: the day of the copy,
    when that was before `when`. Returns how many names, tags, dates and stories changed there. All of it or nothing."""
    s, d = src.conn(), dst.conn()
    for c in (s, d):
        datefix.ensure_schema(c)
        lineage.ensure_schema(c)
    try:
        it = _Carry(src, dst, when, fresh, check, going, keep, first, made)
        n = it.run()
        d.commit()
    except BaseException:
        d.rollback()
        raise
    _previews(src, dst, fresh)
    for pid in it.spoken:
        transcribe.write_srt(dst, pid)
    dst.export_stories()
    return n


class _Carry:
    def __init__(self, src, dst, when, fresh, check, going=None, keep=(), first=(), made=None):
        self.keep, self.first, self.made = keep, first, made or when
        self.going = going  # labels: nothing is said there about photos that have another one here
        self.src, self.dst, self.when, self.fresh, self.check = src, dst, when, fresh, check
        self.s, self.d = src.conn(), dst.conn()
        self.changed = 0
        self.spoken: list[int] = []  # videos on the copy that got their speech to text now
        # what an update wrote on the copy and when that was set here: anything else set since the copy was made is theirs
        self.d.execute("CREATE TABLE IF NOT EXISTS update_wrote (kind TEXT NOT NULL, photo_id INTEGER NOT NULL, item INTEGER NOT NULL, at TEXT,"
                       " PRIMARY KEY (kind, photo_id, item))")
        self.wrote = {(r["kind"], r["photo_id"], r["item"]): r["at"] for r in self.d.execute("SELECT * FROM update_wrote")}
        self.pairs = self._pair()  # photo id on the copy -> photo id here

    def _pair(self) -> dict[int, int]:
        """The same photo on both drives: the same picture at the same place first, then wherever it was moved."""
        by_path, by_key = {}, {}
        is_private, places = labels.private_check(self.src), ownfolders.Places(self.src)
        for r in self.s.execute(f"SELECT id, path, folder, quick_hash, content_key FROM photos WHERE {LIVE} ORDER BY id"):
            if is_private(r["path"]) or not places.goes(r["id"], r["folder"], None, self.going):
                continue
            keys = [x for x in (r["quick_hash"], r["content_key"]) if x]
            by_path[r["path"]] = (r["id"], keys)
            for k in keys:
                by_key.setdefault(k, r["id"])
        out = {}
        for r in self.d.execute("SELECT id, path, quick_hash, content_key FROM photos WHERE status!='missing'").fetchall():
            keys = [x for x in (r["quick_hash"], r["content_key"]) if x]
            here = by_path.get(r["path"])
            if here and set(keys) & set(here[1]):
                out[r["id"]] = here[0]
            else:
                sid = next((by_key[k] for k in keys if k in by_key), None)
                if sid is not None:
                    out[r["id"]] = sid
        return out

    def theirs(self, at: str | None) -> bool:
        return _after(at, self.when)

    def set_there(self, kind: str, pid: int, item: int, at: str | None) -> bool:
        """Did they set this themselves on the copy, also before an earlier update? Then it stays, however often the copy is updated."""
        return _after(at, self.made) and self.wrote.get((kind, pid, item)) != at

    def note(self, kind: str, pid: int, item: int, at: str | None) -> None:
        self.wrote[kind, pid, item] = at
        self.d.execute("INSERT OR REPLACE INTO update_wrote(kind, photo_id, item, at) VALUES (?,?,?,?)", (kind, pid, item, at))

    def run(self) -> int:
        events = self._events()  # looked at before the tags change: whose name is on each event?
        self.old_people = {r[0].lower() for r in self.d.execute("SELECT name FROM people")}
        self._tags()
        self._faces()
        self._people()
        self._dates()
        self._photos()
        for eid, ev in events:
            self.changed += self.d.execute(
                "UPDATE events SET name=?, place=?, status=?, source=? WHERE id=? AND (name IS NOT ? OR place IS NOT ?"
                " OR status!=?)", (ev["name"], ev["place"], ev["status"], ev["source"], eid,
                                   ev["name"], ev["place"], ev["status"])).rowcount
        self._stories()
        return self.changed

    # ---- tags
    _ROWS = ("SELECT pt.tag_id, t.grp, t.name, pt.source, pt.confidence, pt.status, pt.note, pt.updated_at"
             " FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=?")

    def _tags(self) -> None:
        for n, (pid, sid) in enumerate(self.pairs.items()):
            if n % 200 == 0:
                self.check()
            here = {(r["grp"], r["name"].lower()): r for r in self.s.execute(self._ROWS, (sid,))}
            there = {(r["grp"], r["name"].lower()): r for r in self.d.execute(self._ROWS, (pid,))}
            if "pets" in self.keep:  # what they named there themselves stays as it is, too
                here, there = ({k: r for k, r in x.items() if k[0] != "Pets"} for x in (here, there))
            for k, r in here.items():
                old = there.get(k)
                if old is None:
                    # not on the copy: new here, or they took it off there
                    if r["status"] == "rejected" or not (pid in self.fresh or self.theirs(r["updated_at"]) or k[0] == "Pets" and "pets" in self.first):
                        continue
                elif old["source"] == "user" and self.set_there("tag", pid, old["tag_id"], old["updated_at"]):
                    continue
                elif (old["status"], old["source"]) == (r["status"], r["source"]):
                    continue
                elif old["status"] == "rejected":  # taken off there, perhaps by a version that didn't note when
                    continue
                elif old["source"] == "user" and r["source"] != "user":
                    continue
                self.dst.set_tag(pid, r["grp"], r["name"], r["source"], r["confidence"], r["status"], r["note"])
                tid = self.dst.tag_id(r["grp"], r["name"])
                self.d.execute("UPDATE photo_tags SET updated_at=? WHERE photo_id=? AND tag_id=?", (r["updated_at"], pid, tid))
                self.note("tag", pid, tid, r["updated_at"])
                self.changed += 1
            for k, old in there.items():  # renamed or put together with another here: the old name goes
                if k not in here and pid not in self.fresh and old["source"] != "file" and old["status"] != "rejected" \
                        and old["updated_at"] and not (self.set_there("tag", pid, old["tag_id"], old["updated_at"]) if old["source"] == "user" else self.theirs(old["updated_at"])):
                    self.d.execute("DELETE FROM photo_tags WHERE photo_id=? AND tag_id=?", (pid, old["tag_id"]))
                    self.changed += 1
        known = {(r["grp"], r["name"].lower()) for r in self.s.execute("SELECT grp, name FROM tags")}
        for t in self.d.execute("SELECT id, grp, name FROM tags t WHERE NOT EXISTS"
                                " (SELECT 1 FROM photo_tags WHERE tag_id=t.id)").fetchall():
            if (t["grp"], t["name"].lower()) in known:
                continue
            if t["grp"] == "People":
                if self.d.execute("SELECT 1 FROM stories WHERE target='person' AND target_key=? COLLATE NOCASE",
                                  (t["name"],)).fetchone():
                    continue
                self.d.execute("DELETE FROM people WHERE name=? COLLATE NOCASE", (t["name"],))
            self.d.execute("DELETE FROM tags WHERE id=?", (t["id"],))

    def _faces(self) -> None:
        """Faces found before the copy was made have the same number on both: their names follow, too."""
        self.names_there = {r[0].lower() for r in self.d.execute("SELECT name FROM tags WHERE grp='People'")}
        here = {r["id"]: r for r in self.s.execute(
            "SELECT id, photo_id, x, y, person, person_source, match, status, unknown, familiar FROM faces")}
        for f in self.d.execute("SELECT id, photo_id, x, y, person, person_source, status, unknown, familiar, updated_at"
                                " FROM faces").fetchall():
            r = here.get(f["id"])
            if not r or self.pairs.get(f["photo_id"]) != r["photo_id"] or (f["x"], f["y"]) != (r["x"], r["y"]) \
                    or self.theirs(f["updated_at"]) or f["person_source"] == "user" and _after(f["updated_at"], self.made):  # (one from here keeps its old time)
                continue
            if r["person"] and r["person"].lower() not in self.names_there:
                continue  # somebody who is only in what stays here
            if (f["person"], f["person_source"], f["status"], f["unknown"], f["familiar"]) != (
                    r["person"], r["person_source"], r["status"], r["unknown"], r["familiar"]):
                self.d.execute("UPDATE faces SET person=?, person_source=?, match=?, status=?, unknown=?, familiar=?,"
                               " cluster_id=CASE WHEN ? IS NULL THEN cluster_id END WHERE id=?",
                               (r["person"], r["person_source"], r["match"], r["status"], r["unknown"], r["familiar"], r["person"], f["id"]))

    def _people(self) -> None:
        """Birth dates, nicknames and details, only where the copy has none."""
        fields = ("birth_date", "aliases", *DETAIL_FIELDS)
        there = {r["name"].lower(): r for r in self.d.execute("SELECT * FROM people")}
        for r in self.s.execute("SELECT * FROM people"):
            p = there.get(r["name"].lower())
            fill = [f for f in fields if p and r[f] and not p[f]]
            if fill:
                self.d.execute(f"UPDATE people SET {', '.join(f + '=?' for f in fill)} WHERE name=?",
                               [r[f] for f in fill] + [p["name"]])
                self.changed += 1
        for r in self.s.execute("SELECT a, b, kind, note FROM person_links"):
            a, b = r["a"].lower(), r["b"].lower()
            if a in there and b in there and not {a, b} <= self.old_people:  # someone new to the copy
                self.d.execute("INSERT OR IGNORE INTO person_links(a, b, kind, note) VALUES (?,?,?,?)", tuple(r))

    def _dates(self) -> None:
        guess = ("folder", "suspect", "file", None)
        fixes = {r["photo_id"]: r for r in self.s.execute("SELECT * FROM date_fixes")}
        dated = {r["id"]: r for r in self.s.execute(
            "SELECT id, taken_at, date_source FROM photos WHERE date_source IN ('user','claude')")}
        fixed_there = dict(self.d.execute("SELECT photo_id, fixed_at FROM date_fixes").fetchall())
        for pid, sid in self.pairs.items():
            r = dated.get(sid)
            if not r:
                continue
            p = self.d.execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone()
            if (p["taken_at"], p["date_source"]) == (r["taken_at"], r["date_source"]):
                continue
            fix = fixes.get(sid)
            if pid not in self.fresh:
                if r["date_source"] == "claude":
                    if p["date_source"] not in guess:
                        continue
                elif not fix or not self.theirs(fix["fixed_at"]):
                    continue
                elif p["date_source"] == "user" and (pid not in fixed_there or self.set_there("date", pid, 0, fixed_there[pid])):
                    continue
            self.d.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=?", (r["taken_at"], r["date_source"], pid))
            if fix and r["date_source"] == "user":  # so it can be undone, or written into the file, there too
                self.d.execute("INSERT OR REPLACE INTO date_fixes(photo_id, taken_at, fixed_at, prev_taken_at, prev_source)"
                               " VALUES (?,?,?,?,?)", (pid, fix["taken_at"], fix["fixed_at"], p["taken_at"], p["date_source"]))
                self.note("date", pid, 0, fix["fixed_at"])
            self.changed += 1

    def _photos(self) -> None:
        """What else the new photos have here: the heart, where they came from, and what's said in the videos."""
        places = ownfolders.Places(self.src)
        is_private = labels.private_check(self.src)
        # speech to text that was made here since, for the videos the copy has already
        speech = () if "speech" in self.keep else ("transcript_progress", "transcript_segments")
        spoken = {r[0] for r in self.s.execute("SELECT photo_id FROM transcript_progress WHERE state='done'")} if speech else set()
        for pid, sid in self.pairs.items():
            if sid not in spoken or pid in self.fresh or self.d.execute("SELECT 1 FROM transcript_progress WHERE photo_id=? UNION SELECT 1 FROM transcript_segments"
                                                                        " WHERE photo_id=?", (pid, pid)).fetchone():
                continue
            for table in speech:
                for row in self.s.execute(f"SELECT * FROM {table} WHERE photo_id=?", (sid,)):
                    vals = {**dict(row), "photo_id": pid}
                    self.d.execute(f"INSERT INTO {table} ({', '.join(vals)}) VALUES ({', '.join('?' * len(vals))})", list(vals.values()))
            self.spoken.append(pid)
            self.changed += 1
        for pid in self.fresh:
            sid = self.pairs.get(pid)
            if sid is None:
                continue
            r = self.s.execute("SELECT priority, blur_ok FROM photos WHERE id=?", (sid,)).fetchone()
            self.d.execute("UPDATE photos SET priority=CASE WHEN priority=0 THEN ? ELSE priority END,"
                           " blur_ok=MAX(blur_ok, ?) WHERE id=?", (r["priority"], r["blur_ok"], pid))
            for table in ("origins", *speech):
                if self.d.execute(f"SELECT 1 FROM {table} WHERE photo_id=?", (pid,)).fetchone():
                    continue
                for row in self.s.execute(f"SELECT * FROM {table} WHERE photo_id=?", (sid,)):
                    vals = {**dict(row), "photo_id": pid}
                    if table == "origins" and (is_private(row["orig_path"] or "") or self.going is not None and not ownfolders.goes(places.label(row["orig_folder"] or ""), self.going)):
                        at = self.d.execute("SELECT path, filename, folder FROM photos WHERE id=?", (pid,)).fetchone()
                        vals.update(orig_path=at["path"], orig_filename=at["filename"], orig_folder=at["folder"])  # it was in a folder that stays here
                    self.d.execute(f"INSERT INTO {table} ({', '.join(vals)}) VALUES ({', '.join('?' * len(vals))})",
                                   list(vals.values()))

    # ---- events and stories
    def _events(self) -> list:
        """(event on the copy, the event here) for every event whose name should follow the one here."""
        ev_here = dict(self.s.execute("SELECT id, event_id FROM photos").fetchall())
        votes: dict[int, Counter] = {}
        photos: dict[int, list[int]] = {}
        for pid, eid in self.d.execute("SELECT id, event_id FROM photos WHERE event_id IS NOT NULL").fetchall():
            photos.setdefault(eid, []).append(pid)
            e = ev_here.get(self.pairs.get(pid))
            if e:
                votes.setdefault(eid, Counter())[e] += 1
        self.new_events = {e for e, pids in photos.items() if set(pids) <= self.fresh}
        named = {r["id"]: r for r in self.s.execute(
            "SELECT id, name, place, status, source FROM events WHERE status IN ('confirmed','tagged')"
            " AND (name IS NOT NULL OR place IS NOT NULL)")}
        self.event_there: dict[int, int] = {}  # event here -> the event on the copy with most of its photos
        best: dict[int, int] = {}
        out = []
        for eid, v in votes.items():
            e, n = v.most_common(1)[0]
            if n > best.get(e, 0):
                best[e], self.event_there[e] = n, eid
            if e not in named:
                continue
            old = self.d.execute("SELECT name, place, status FROM events WHERE id=?", (eid,)).fetchone()
            if old["status"] == "confirmed" and (named[e]["status"] != "confirmed" or self._named_there(eid, old)):
                continue
            out.append((eid, named[e]))
        return out

    def _named_there(self, eid: int, ev) -> bool:
        """Did they confirm or change this event on the copy? Doing that tags every photo in it."""
        rows = self.d.execute(
            "SELECT pt.photo_id, pt.tag_id, pt.updated_at FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id"
            " WHERE p.event_id=? AND pt.source='user' AND ((t.grp='Events' AND t.name=? COLLATE NOCASE)"
            " OR (t.grp='Places' AND t.name=? COLLATE NOCASE))", (eid, ev["name"], ev["place"])).fetchall()
        return not rows or any(self.set_there("tag", *r) for r in rows)

    def _stories(self) -> None:
        path_there: dict[str, tuple[int, str]] = {}
        here = dict(self.s.execute("SELECT id, path FROM photos").fetchall())
        there = dict(self.d.execute("SELECT id, path FROM photos").fetchall())
        for pid, sid in self.pairs.items():
            if here[sid] not in path_there or there[pid] == here[sid]:
                path_there[here[sid]] = (pid, there[pid])
        people = {r[0].lower() for r in self.d.execute("SELECT name FROM people")}
        places = [r[0].lower() for r in self.d.execute("SELECT name FROM tags WHERE grp='Places'")]
        for r in self.s.execute("SELECT * FROM stories ORDER BY id"):
            key, new = r["target_key"], False
            if r["target"] == "photo":
                if key not in path_there:
                    continue
                pid, key = path_there[key]
                new = pid in self.fresh
            elif r["target"] == "event":
                eid = self.event_there.get(int(key)) if str(key).isdigit() else None
                if eid is None:
                    continue
                key, new = str(eid), eid in self.new_events
            elif r["target"] == "person":
                new = key.lower() in people - self.old_people
                if key.lower() not in people:  # somebody who is only in what stays here
                    continue
            elif not any(key.lower() in x for x in places):
                continue
            if not new and not self.theirs(r["updated_at"] or r["created_at"]):
                continue
            old = self.d.execute("SELECT id, body, title, updated_at FROM stories WHERE target=? AND target_key=? COLLATE NOCASE"
                                 " AND (created_at=? OR body=?)", (r["target"], key, r["created_at"], r["body"])).fetchone()
            if old is None:
                if not self.theirs(r["created_at"]) and not new:
                    continue  # it was on the copy, and they took it off
                sid = self.d.execute("INSERT INTO stories(target, target_key, title, body, author, created_at, updated_at)"
                                     " VALUES (?,?,?,?,?,?,?)", (r["target"], key, r["title"], r["body"], r["author"],
                                                                 r["created_at"], r["updated_at"])).lastrowid
                self.note("story", 0, sid, r["updated_at"])
            elif (old["body"], old["title"]) == (r["body"], r["title"]) or self.set_there("story", 0, old["id"], old["updated_at"]):
                continue
            else:
                self.d.execute("UPDATE stories SET title=?, body=?, author=?, updated_at=? WHERE id=?",
                               (r["title"], r["body"], r["author"], r["updated_at"], old["id"]))
                self.note("story", 0, old["id"], r["updated_at"])
            self.changed += 1


def _previews(src: Library, dst: Library, fresh: set[int]) -> None:
    """A photo turned for viewing is turned on the copy too, and a video gets the preview it has here."""
    from . import crop

    s, d = src.conn(), dst.conn()
    for pid in fresh:
        p = d.execute("SELECT path, kind, thumb, quick_hash FROM photos WHERE id=?", (pid,)).fetchone()
        r = s.execute("SELECT thumb, view_turns FROM photos WHERE path=? AND quick_hash=?", (p["path"], p["quick_hash"])).fetchone()
        if not r:
            continue
        try:
            if p["kind"] == "photo" and r["view_turns"]:
                crop.set_view_turns(dst, pid, r["view_turns"])
            elif p["kind"] == "video" and r["thumb"] and not p["thumb"]:
                key = hashlib.sha1(p["path"].encode("utf-8")).hexdigest()[:16]
                rel = f"thumbs/{key[:2]}/{key}.jpg"
                to = os.path.join(dst.lib_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(to), exist_ok=True)
                shutil.copyfile(os.path.join(src.lib_dir, *r["thumb"].split("/")), to)
                d.execute("UPDATE photos SET thumb=? WHERE id=?", (rel, pid))
                d.commit()
            if p["kind"] == "video" and d.execute("SELECT 1 FROM transcript_segments WHERE photo_id=? LIMIT 1", (pid,)).fetchone():
                transcribe.write_srt(dst, pid)
        except (OSError, crop.CantCrop) as e:
            diag.record("Previews for a copy", e)
