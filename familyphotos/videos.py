"""The Videos tab: every video with its length, tape number, people and transcript, and a search that also
looks inside what was said ("happy birthday" finds the moment on the tape, not just tagged videos).

Video lengths come from the transcription when there is one, otherwise from the MP4/MOV header (read once,
a few small reads, and kept in `video_info`). Nothing here writes outside the library folder."""
from __future__ import annotations

import re
import sqlite3

from . import metadata, search, transcribe
from .catalog import Library

SCHEMA = """
CREATE TABLE IF NOT EXISTS video_info (
    photo_id INTEGER PRIMARY KEY,
    duration_ms INTEGER,               -- NULL: the file's header didn't say
    read_at TEXT
);
"""
LENGTH_READS_PER_CALL = 200  # a first visit reads at most this many headers; the rest come on the next visits
MAX_HITS = 3
TAPE_Q = re.compile(r"\btape\s*#?\s*(\d{1,3})\b", re.I)  # "tape 12" in the search box picks that tape


def ensure_schema(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)
    transcribe.ensure_schema(c)


def _like(phrase: str) -> str:
    return "%" + phrase.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _tape_asked(q: str) -> re.Match | None:
    return TAPE_Q.search(search.QUOTED_RX.sub(" ", q))  # "tape 12" in quotes is words to find, not a tape to pick


def _without_tape(q: str) -> tuple[str, list[tuple[int, int]]]:
    """The search with "tape 12" blanked out, so every other word keeps its place, and where it was."""
    quoted = [m.span() for m in search.QUOTED_RX.finditer(q)]
    at = [m.span() for m in TAPE_Q.finditer(q) if not any(a < m.end() and m.start() < b for a, b in quoted)]
    for a, b in at:
        q = q[:a] + " " * (b - a) + q[b:]
    return q, at


SAID = "p.id IN (SELECT photo_id FROM transcript_segments WHERE text LIKE ? ESCAPE '\\')"


def _where(lib: Library, params: dict) -> tuple[str, list, list[dict], list[str]]:
    """Videos only. A tag the search understood ("birthday" as an event) also matches a video where the
    word was said, so tapes nobody has tagged still turn up. Returns the phrases to show from transcripts."""
    typed = (params.get("q") or [""])[0]
    rest, tape_at = _without_tape(typed)
    chips = [ch for ch in search.parse_query(lib, rest, typed=typed, stay=tape_at) if ch["type"] != "kind"]
    spoken = [ch for ch in chips if ch["type"] == "tag" or (ch["type"] == "birthday" and ch["number"] is None)]
    plain = [ch for ch in chips if ch not in spoken]
    base = {k: v for k, v in params.items() if k in ("status", "leaving")}
    where, args = search.build_where(lib, base, plain)
    where += " AND p.kind = 'video'"
    phrases: list[str] = []
    for ch in chips:
        if ch["type"] == "tag":
            sql, targs = search.build_where(lib, {}, [ch])
            where += f" AND (({sql}) OR {SAID})"
            args += targs + [_like(ch["phrase"])]
            phrases.append(ch["phrase"])
        elif ch["type"] == "birthday" and ch in spoken:  # "Theo's birthday": the date, or Theo and "birthday" said
            sql, bargs = search.build_where(lib, {}, [ch])
            ids = [w["tag_id"] for w in ch["who"]]
            qs = ",".join("?" * len(ids))
            where += (f" AND (({sql}) OR ((p.id IN (SELECT photo_id FROM photo_tags WHERE status!='rejected' AND tag_id IN ({qs}))"
                      f" OR {SAID}) AND {SAID}))")
            args += bargs + ids + [_like(ch["phrase"]), _like("birthday")]
            phrases.append("birthday")
        elif ch["type"] == "text":
            phrases += ch["text"].split()
    for tid in params.get("tag", []):
        where += " AND p.id IN (SELECT photo_id FROM photo_tags WHERE status!='rejected' AND tag_id=?)"
        args.append(int(tid))
    return where, args, chips, phrases


def _fill_lengths(lib: Library, rows: list[dict]) -> None:
    """Read the length of videos that have none yet, from the file header."""
    todo = [r for r in rows if r["duration_ms"] is None and not r["length_read"]][:LENGTH_READS_PER_CALL]
    if not todo:
        return
    c = lib.conn()
    found = []
    for r in todo:
        ms = metadata.mp4_duration_ms(lib.abs_path(r["path"])) if r["ext"].lower() in (
            ".mp4", ".m4v", ".mov", ".3gp", ".3g2") else None
        r["duration_ms"] = ms
        found.append((r["id"], ms))
    c.executemany("INSERT OR REPLACE INTO video_info(photo_id, duration_ms, read_at) VALUES (?,?,datetime('now'))", found)
    c.commit()


def _hits(c, ids: list[int], phrases: list[str], exact: list[str]) -> dict[int, dict]:
    """The first few lines of each video's transcript that say any of the words, and how many there are."""
    if not ids or not (phrases or exact):
        return {}
    out: dict[int, dict] = {}
    said = " OR ".join(["text LIKE ? ESCAPE '\\'"] * len(phrases) + ["has_phrase(text, ?)"] * len(exact))
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        rows = c.execute(
            f"SELECT photo_id, start_ms, text FROM transcript_segments WHERE photo_id IN ({','.join('?' * len(part))})"
            f" AND ({said}) ORDER BY photo_id, start_ms", part + [_like(p) for p in phrases] + exact).fetchall()
        for r in rows:
            h = out.setdefault(r["photo_id"], {"n": 0, "lines": []})
            h["n"] += 1
            if len(h["lines"]) < MAX_HITS:
                h["lines"].append({"start_ms": r["start_ms"], "text": r["text"]})
    return out


def find_videos(lib: Library, params: dict) -> dict:
    c = lib.conn()
    ensure_schema(c)
    where, args, chips, phrases = _where(lib, params)
    rows = [dict(r) for r in c.execute(
        f"SELECT p.id, p.path, p.filename, p.ext, p.kind, p.taken_at, p.date_source, p.width, p.height, p.thumb,"
        f" p.status, COALESCE(tp.duration_ms, vi.duration_ms) duration_ms, vi.read_at IS NOT NULL length_read,"
        f" tp.state transcript, (SELECT COUNT(*) FROM transcript_segments s WHERE s.photo_id=p.id) said_lines"
        f" FROM photos p LEFT JOIN transcript_progress tp ON tp.photo_id=p.id"
        f" LEFT JOIN video_info vi ON vi.photo_id=p.id WHERE {where}", args)]
    for r in rows:
        r["tape"] = transcribe.tape_number(r["filename"])
    # the list of years has every year the other filters leave, so the ones that are ticked are taken out after it is counted
    picked = None
    if params.get("year"):
        sql, yargs = search.years_picked(lib, params["year"][0])
        picked = {r[0] for r in c.execute(f"SELECT p.id FROM photos p WHERE p.kind='video' AND {sql}", yargs)}
    any_year = rows
    rows = [r for r in rows if picked is None or r["id"] in picked]
    # sidebar counts, before the tape filter so every tape stays listed
    tapes: dict[int, int] = {}
    for r in rows:
        if r["tape"] is not None:
            tapes[r["tape"]] = tapes.get(r["tape"], 0) + 1
    typed = (params.get("q") or [""])[0]
    m = _tape_asked(typed)
    if params.get("tape") or m:
        want = int(params["tape"][0]) if params.get("tape") else int(m.group(1))
        rows = [r for r in rows if r["tape"] == want]
        any_year = [r for r in any_year if r["tape"] == want]
    years: dict[str, int] = {}
    for r in any_year:
        y = (r["taken_at"] or "")[:4]
        if y:
            years[y] = years.get(y, 0) + 1
    ids = [r["id"] for r in rows]
    people: dict[int, dict] = {}
    tags_of: dict[int, list[str]] = {}
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        for t in c.execute(
                f"SELECT pt.photo_id, t.id, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                f" WHERE t.grp='People' AND pt.status!='rejected' AND pt.photo_id IN ({','.join('?' * len(part))})", part):
            tags_of.setdefault(t["photo_id"], []).append(t["name"])
            people.setdefault(t["id"], {"id": t["id"], "name": t["name"], "n": 0})["n"] += 1

    order = (params.get("order") or ["desc"])[0]
    if order == "tape":
        rows.sort(key=lambda r: (r["tape"] is None, r["tape"] or 0, r["taken_at"] or "", r["path"]))
    else:  # by date, undated last either way
        dated = sorted((r for r in rows if r["taken_at"]), key=lambda r: (r["taken_at"], r["path"]), reverse=order != "asc")
        rows = dated + sorted((r for r in rows if not r["taken_at"]), key=lambda r: r["path"])
    exact = [ch["text"] for ch in chips if ch["type"] == "exact"]
    hits = _hits(c, ids, phrases, exact)
    if phrases or exact:  # videos where the words were said come first
        rows.sort(key=lambda r: -bool(hits.get(r["id"])))
    limit = max(1, min(int((params.get("limit") or ["200"])[0]), 1000))  # -1 would mean no limit to SQLite
    offset = max(0, int((params.get("offset") or ["0"])[0]))
    page = rows[offset:offset + limit]
    _fill_lengths(lib, page)
    for r in page:
        r["people"] = sorted(tags_of.get(r["id"], []))
        r["hits"] = hits.get(r["id"])
        del r["length_read"]
    known = [r["duration_ms"] for r in rows if r["duration_ms"]]
    if m:
        chips.append({"type": "tape", "tape": int(m.group(1)), "label": f"Tape {m.group(1)}",
                      "without": " ".join(_without_tape(typed)[0].split())})
    return {
        "total": len(rows), "offset": offset, "items": page, "chips": chips, "phrases": phrases,
        "total_ms": sum(known), "said": sum(1 for r in rows if r["said_lines"]),
        "facets": {
            "years": [{"y": y, "n": n} for y, n in sorted(years.items(), reverse=True)],
            "undated": sum(1 for r in any_year if not r["taken_at"]),
            "tapes": [{"tape": t, "n": n} for t, n in sorted(tapes.items())],
            "people": sorted(people.values(), key=lambda p: (-p["n"], p["name"])),
        },
    }
