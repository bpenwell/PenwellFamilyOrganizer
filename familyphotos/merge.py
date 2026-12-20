"""Copy the family's work (tags, stories, people, places, fixed dates) from one library into another.

Use case: tags and stories are built up on one drive, then need to land on a master drive that has
the same photos plus many more, in different folders. Files are matched by content fingerprint
(size + first/last 64 KB), not by path, so folder layout doesn't matter.

Nothing is deleted from the target, and anything a family member set on the target wins.
"""
from __future__ import annotations

from collections import Counter

from . import claude_tags, paths
from .catalog import Library, now


def merge_library(src: Library, dst: Library, dry_run: bool = False) -> dict:
    s, d = src.conn(), dst.conn()
    report = {"matched": 0, "unmatched": 0, "tags": 0, "dates": 0, "stories": 0, "people": 0, "places": 0,
              "event_names": 0, "dry_run": dry_run}

    # fingerprint -> target photo ids (a full SHA1 when both sides have one, else the quick fingerprint)
    by_hash: dict[str, list[int]] = {}
    by_sha: dict[str, list[int]] = {}
    by_ck: dict[str, list[int]] = {}
    for r in d.execute("SELECT id, content_key FROM photos WHERE status NOT IN ('missing','archived') AND content_key IS NOT NULL AND content_key!=''"):
        by_ck.setdefault(r["content_key"], []).append(r["id"])
    for r in d.execute("SELECT id, quick_hash, sha1 FROM photos WHERE status NOT IN ('missing','archived')"):
        if r["quick_hash"]:
            by_hash.setdefault(r["quick_hash"], []).append(r["id"])
        if r["sha1"]:
            by_sha.setdefault(r["sha1"], []).append(r["id"])
    dst_path = {r["id"]: (r["path"], r["event_id"]) for r in d.execute("SELECT id, path, event_id FROM photos")}

    src_to_dst: dict[int, list[int]] = {}
    src_path_to_dst: dict[str, list[int]] = {}
    for r in s.execute("SELECT id, path, quick_hash, sha1, content_key FROM photos WHERE status NOT IN ('missing','archived')"):
        targets = ((by_sha.get(r["sha1"]) if r["sha1"] else None) or by_hash.get(r["quick_hash"] or "")
                   or (by_ck.get(r["content_key"]) if r["content_key"] else None) or [])  # same picture, re-dated file
        if targets:
            src_to_dst[r["id"]] = targets
            src_path_to_dst[r["path"]] = targets
            report["matched"] += 1
        else:
            report["unmatched"] += 1

    # tags (file tags come from the files themselves, so the target already has them)
    for r in s.execute(
        "SELECT pt.photo_id, t.grp, t.name, pt.source, pt.confidence, pt.status, pt.note"
        " FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.source IN ('user','claude','face')"
    ):
        for pid in src_to_dst.get(r["photo_id"], []):
            report["tags"] += 1
            if dry_run:
                continue
            existing = d.execute(
                "SELECT pt.source FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                " WHERE pt.photo_id=? AND t.grp=? AND t.name=? COLLATE NOCASE",
                (pid, r["grp"], r["name"]),
            ).fetchone()
            if existing and existing["source"] == "user" and r["source"] != "user":
                continue
            dst.set_tag(pid, r["grp"], r["name"], r["source"], r["confidence"], r["status"], r["note"])

    # dates fixed by the family or estimated by Claude, only where the target's date is a guess
    for r in s.execute("SELECT id, taken_at, date_source FROM photos WHERE date_source IN ('user','claude')"):
        for pid in src_to_dst.get(r["id"], []):
            row = d.execute("SELECT date_source FROM photos WHERE id=?", (pid,)).fetchone()
            if row["date_source"] in ("folder", "suspect", "file") or (
                r["date_source"] == "user" and row["date_source"] != "user"
            ):
                report["dates"] += 1
                if not dry_run:
                    d.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=?", (r["taken_at"], r["date_source"], pid))

    # where each photo came from (original name, folder, fingerprint), so links to the originals survive
    from . import lineage

    lineage.ensure_schema(s)
    lineage.ensure_schema(d)
    report["origins"] = 0
    for r in s.execute("SELECT * FROM origins"):
        for pid in src_to_dst.get(r["photo_id"], []):
            if d.execute("SELECT 1 FROM origins WHERE photo_id=?", (pid,)).fetchone():
                continue
            report["origins"] += 1
            if not dry_run:
                vals = dict(r)
                vals["photo_id"] = pid
                d.execute(f"INSERT INTO origins ({', '.join(vals)}) VALUES ({', '.join('?' * len(vals))})", list(vals.values()))
                for h in s.execute("SELECT reason, from_path, to_path, content_key_before, content_key_after, at"
                                   " FROM file_changes WHERE photo_id=? ORDER BY id", (r["photo_id"],)):
                    d.execute("INSERT INTO file_changes (photo_id, reason, from_path, to_path, content_key_before,"
                              " content_key_after, at) VALUES (?,?,?,?,?,?,?)", (pid, *tuple(h)))

    # people: birth dates and nicknames
    for r in s.execute("SELECT * FROM people"):
        cur = d.execute("SELECT * FROM people WHERE name=? COLLATE NOCASE", (r["name"],)).fetchone()
        aliases = ",".join(sorted({a.strip() for a in ((r["aliases"] or "") + "," + ((cur and cur["aliases"]) or "")).split(",") if a.strip()}))
        birth = (cur and cur["birth_date"]) or r["birth_date"]
        if not cur or birth != cur["birth_date"] or aliases != (cur["aliases"] or ""):
            report["people"] += 1
            if not dry_run:
                dst.tag_id("People", r["name"])
                d.execute(
                    "INSERT INTO people(name, birth_date, aliases) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE"
                    " SET birth_date=excluded.birth_date, aliases=excluded.aliases",
                    (r["name"], birth, aliases or None),
                )

    # events: names/places the family confirmed carry over to the target event most of their photos landed in
    for ev in s.execute("SELECT * FROM events WHERE status IN ('confirmed','tagged') AND (name IS NOT NULL OR place IS NOT NULL)"):
        target_events = Counter(
            dst_path[t][1]
            for (pid,) in s.execute("SELECT id FROM photos WHERE event_id=?", (ev["id"],))
            for t in src_to_dst.get(pid, [])
            if dst_path.get(t, (None, None))[1]
        )
        if not target_events:
            continue
        teid = target_events.most_common(1)[0][0]
        tev = d.execute("SELECT status FROM events WHERE id=?", (teid,)).fetchone()
        if tev and tev["status"] != "confirmed":
            report["event_names"] += 1
            if not dry_run:
                d.execute("UPDATE events SET name=COALESCE(?, name), place=COALESCE(?, place), status=?, source=? WHERE id=?",
                          (ev["name"], ev["place"], ev["status"], ev["source"], teid))
        ev_map_key = str(ev["id"])
        for st in s.execute("SELECT * FROM stories WHERE target='event' AND target_key=?", (ev_map_key,)):
            report["stories"] += _copy_story(d, st, "event", str(teid), dry_run)

    # stories on photos, people and places
    for st in s.execute("SELECT * FROM stories WHERE target != 'event'"):
        if st["target"] == "photo":
            for pid in src_path_to_dst.get(st["target_key"], []):
                report["stories"] += _copy_story(d, st, "photo", dst_path[pid][0], dry_run)
        else:
            report["stories"] += _copy_story(d, st, st["target"], st["target_key"], dry_run)

    # known places: merge by name, re-point confirmed photos at the target's paths
    src_places = claude_tags.load_known_places(src)["places"]
    if src_places:
        data = claude_tags.load_known_places(dst)
        for sp in src_places:
            tp = next((p for p in data["places"] if p["name"].lower() == sp["name"].lower()), None)
            new_paths = [dst_path[t][0] for p in sp.get("confirmed_photos", []) for t in src_path_to_dst.get(p, [])]
            if tp is None:
                tp = dict(sp, confirmed_photos=[])
                data["places"].append(tp)
                report["places"] += 1
            for p in new_paths:
                if p not in tp.setdefault("confirmed_photos", []):
                    tp["confirmed_photos"].append(p)
            if sp.get("visual_cues") and sp["visual_cues"] not in (tp.get("visual_cues") or ""):
                tp["visual_cues"] = "; ".join(x for x in (tp.get("visual_cues"), sp["visual_cues"]) if x)
            if sp.get("years"):
                ys = sorted(set(tp.get("years") or []) | set(sp["years"]))
                tp["years"] = [ys[0], ys[-1]]
        if not dry_run:
            paths.write_json(claude_tags.known_places_path(dst), data)

    if not dry_run:
        d.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            (f"merged_from:{src.info.get('id')}", now()),
        )
        d.commit()
        if report["stories"]:
            dst.export_stories()
    return report


def _copy_story(d, st, target: str, key: str, dry_run: bool) -> int:
    dup = d.execute(
        "SELECT 1 FROM stories WHERE target=? AND target_key=? COLLATE NOCASE AND body=?", (target, key, st["body"])
    ).fetchone()
    if dup:
        return 0
    if not dry_run:
        d.execute(
            "INSERT INTO stories(target, target_key, title, body, author, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (target, key, st["title"], st["body"], st["author"], st["created_at"], now()),
        )
    return 1
