"""People: one name per person, and tools to tidy up names that went wrong.

* ``several_people(name)`` spots a name that is really several people ("Sam and Alex", "Sam, Alex",
  "Sam & Alex", "Sam / Alex"). Adding one splits it into separate people; naming a face refuses it.
* ``merge(lib, old, into)`` folds one person into another: photo tags, faces (and "not this person" notes),
  birth date and nicknames all come together, and the old name becomes a nickname so searches still work.
  A rename to a name that differs only in capitals just fixes the capitals.
* ``split(lib, name, parts)`` turns a combined name into separate people on the same photos. Faces that
  had the combined name go back to "unnamed", because nobody knows which face was whom.
* ``delete(lib, name)`` removes a person from every photo. Faces go back to "unnamed"; the photos stay.
* ``suggestions(lib)`` lists likely problems to fix: the same name in different capitals or spacing, a
  first name that matches exactly one full name ("sam" and "Sam Sample"), and combined names.

Nothing here touches a photo file; it all happens in the catalog.
"""
from __future__ import annotations

import re

from .catalog import Library, now

# separators that join two people: commas, semicolons, "&", "+", "/", and the word "and"
_SPLIT = re.compile(r"\s*(?:,|;|&|\+|/|\band\b)\s*", re.I)


def several_people(name: str) -> list[str]:
    """The separate people in a combined name, or [] if it's one person."""
    name = (name or "").strip()
    if not name:
        return []
    parts = [p.strip(" .") for p in _SPLIT.split(name)]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return []
    out: list[str] = []
    for p in parts:
        if p.lower() not in {x.lower() for x in out}:
            out.append(p)
    return out if len(out) >= 2 else []


def _key(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip()).lower()


def find(lib: Library, name: str) -> str | None:
    """The stored spelling of a person (People tag or people row), ignoring capitals and extra spaces."""
    k = _key(name)
    c = lib.conn()
    for r in c.execute("SELECT name FROM tags WHERE grp='People'"):
        if _key(r[0]) == k:
            return r[0]
    for r in c.execute("SELECT name FROM people"):
        if _key(r[0]) == k:
            return r[0]
    return None


def _faces_table(c) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='faces'").fetchone())


def _sync_face_tags(lib: Library) -> None:
    if _faces_table(lib.conn()):
        from . import faces

        faces.sync_tags(lib)


_STRENGTH = {"user": 4, "face": 3, "file": 2, "claude": 1}


def _better(a, b) -> bool:
    """Is photo tag row a better record than b? A tag that's on beats a removed one; then who set it."""
    on_a, on_b = a["status"] != "rejected", b["status"] != "rejected"
    if on_a != on_b:
        return on_a
    return (_STRENGTH.get(a["source"], 0), a["confidence"] or 0) > (_STRENGTH.get(b["source"], 0), b["confidence"] or 0)


def merge(lib: Library, old: str, into: str) -> dict:
    """Fold person `old` into person `into` (or just fix capitals when they're the same person)."""
    c = lib.conn()
    old_name = find(lib, old) or old.strip()
    into = re.sub(r"\s+", " ", into.strip())
    if not old_name or not into:
        raise ValueError("Pick two people.")
    if several_people(into):
        raise ValueError(f'"{into}" looks like several people. Use one name per person.')
    target = find(lib, into)
    same = _key(old_name) == _key(into)
    final = into if same or not target else target  # an existing person keeps their spelling
    old_id = lib.tag_id("People", old_name, create=False)
    photos = 0
    if same:
        if old_id:
            c.execute("UPDATE tags SET name=? WHERE id=?", (final, old_id))
    else:
        new_id = lib.tag_id("People", final)
        if old_id:
            for r in c.execute("SELECT * FROM photo_tags WHERE tag_id=?", (old_id,)).fetchall():
                have = c.execute("SELECT * FROM photo_tags WHERE photo_id=? AND tag_id=?",
                                 (r["photo_id"], new_id)).fetchone()
                if have is None or _better(r, have):
                    c.execute(
                        "INSERT OR REPLACE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (r["photo_id"], new_id, r["source"], r["confidence"], r["status"], r["note"], now()),
                    )
                photos += 1
            c.execute("DELETE FROM photo_tags WHERE tag_id=?", (old_id,))
            c.execute("DELETE FROM tags WHERE id=?", (old_id,))
    if _faces_table(c):
        from . import faces

        faces.rename_person(lib, old_name, final)
        if target and not same:
            faces.rename_person(lib, target, final)
    # details: keep what the person merged into has, fill gaps from the other; the old name becomes a nickname
    rows = c.execute("SELECT * FROM people WHERE name=? COLLATE NOCASE OR name=? COLLATE NOCASE",
                     (old_name, final)).fetchall()
    keep = next((r for r in rows if _key(r["name"]) == _key(final)), None)
    gone = next((r for r in rows if _key(r["name"]) == _key(old_name)), None) if not same else None
    birth = (keep["birth_date"] if keep else None) or (gone["birth_date"] if gone else None)
    notes = "\n".join(x for x in [(keep["notes"] if keep else None), (gone["notes"] if gone else None)] if x) or None
    aliases: list[str] = []
    for src in [keep["aliases"] if keep else "", gone["aliases"] if gone else "", "" if same else old_name]:
        for a in (src or "").split(","):
            a = a.strip()
            if a and _key(a) != _key(final) and _key(a) not in {_key(x) for x in aliases}:
                aliases.append(a)
    c.execute("DELETE FROM people WHERE name=? COLLATE NOCASE OR name=? COLLATE NOCASE", (old_name, final))
    if birth or aliases or notes or keep or gone:
        c.execute("INSERT INTO people(name, birth_date, aliases, notes) VALUES (?,?,?,?)",
                  (final, birth, ",".join(aliases) or None, notes))
    c.commit()
    _sync_face_tags(lib)
    return {"name": final, "merged": not same, "photos": photos}


def split(lib: Library, name: str, parts: list[str] | None = None) -> dict:
    """Turn a combined name ("Sam and Alex") into separate people on the same photos."""
    c = lib.conn()
    stored = find(lib, name) or name.strip()
    parts = [p.strip() for p in (parts or several_people(stored)) if p and p.strip()]
    if len(parts) < 2:
        raise ValueError(f'"{stored}" looks like one person.')
    names = [find(lib, p) or p for p in parts]
    old_id = lib.tag_id("People", stored, create=False)
    photos = 0
    if old_id:
        ids = [lib.tag_id("People", n) for n in names]
        for r in c.execute("SELECT * FROM photo_tags WHERE tag_id=?", (old_id,)).fetchall():
            for tid in ids:
                c.execute(
                    "INSERT OR IGNORE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (r["photo_id"], tid, "user" if r["source"] == "face" else r["source"], r["confidence"],
                     r["status"], r["note"], now()),
                )
            photos += 1
        c.execute("DELETE FROM photo_tags WHERE tag_id=?", (old_id,))
        c.execute("DELETE FROM tags WHERE id=?", (old_id,))
    if _faces_table(c):  # which face was whom isn't known: they go back to be named
        c.execute("UPDATE faces SET person=NULL, person_source=NULL, match=NULL, updated_at=? WHERE person=? COLLATE NOCASE",
                  (now(), stored))
    c.execute("DELETE FROM people WHERE name=? COLLATE NOCASE", (stored,))
    c.commit()
    _sync_face_tags(lib)
    return {"names": names, "photos": photos}


def delete(lib: Library, name: str) -> dict:
    """Take a person off every photo. The photos stay; their faces go back to "unnamed"."""
    c = lib.conn()
    stored = find(lib, name)
    if not stored:
        raise ValueError(f'There is nobody called "{name}".')
    tid = lib.tag_id("People", stored, create=False)
    photos = 0
    if tid:
        photos = c.execute("SELECT COUNT(*) FROM photo_tags WHERE tag_id=? AND status!='rejected'", (tid,)).fetchone()[0]
        c.execute("DELETE FROM photo_tags WHERE tag_id=?", (tid,))
        c.execute("DELETE FROM tags WHERE id=?", (tid,))
    if _faces_table(c):
        c.execute("UPDATE faces SET person=NULL, person_source=NULL, match=NULL, updated_at=? WHERE person=? COLLATE NOCASE",
                  (now(), stored))
    c.execute("DELETE FROM people WHERE name=? COLLATE NOCASE", (stored,))
    c.commit()
    _sync_face_tags(lib)
    return {"name": stored, "photos": photos}


def _dismissed(lib: Library) -> set[str]:
    return {x for x in (lib.meta_get("people_not_same", "") or "").split("\n") if x}


def not_the_same(lib: Library, a: str, b: str) -> None:
    """The family says these two are different people: stop suggesting a merge."""
    d = _dismissed(lib)
    d.add("|".join(sorted([_key(a), _key(b)])))
    lib.meta_set("people_not_same", "\n".join(sorted(d)))


def suggestions(lib: Library) -> list[dict]:
    """Names that probably need tidying, with what to do about each."""
    c = lib.conn()
    counts = {r[0]: r[1] for r in c.execute(
        "SELECT t.name, COUNT(pt.photo_id) FROM tags t LEFT JOIN photo_tags pt ON pt.tag_id=t.id AND pt.status!='rejected'"
        " WHERE t.grp='People' GROUP BY t.id")}
    for r in c.execute("SELECT name FROM people"):
        counts.setdefault(r[0], 0)
    names = sorted(counts, key=lambda n: (-counts[n], n.lower()))
    dismissed = _dismissed(lib)
    out: list[dict] = []
    seen_pairs: set[str] = set()

    def pair(a, b, why):
        k = "|".join(sorted([_key(a), _key(b)]))
        if k in dismissed or k in seen_pairs:
            return
        seen_pairs.add(k)
        # merge the one with fewer photos into the one with more (the longer, fuller name on a tie)
        keep, drop = sorted([a, b], key=lambda n: (-counts[n], -len(n), n))
        out.append({"kind": "merge", "why": why, "from": drop, "into": keep,
                    "from_photos": counts[drop], "into_photos": counts[keep]})

    combined = set()
    for n in names:
        parts = several_people(n)
        if parts:
            combined.add(n)
            out.append({"kind": "split", "why": "several people in one name", "name": n, "parts": parts,
                        "photos": counts[n]})
    singles = [n for n in names if n not in combined]
    by_key: dict[str, list[str]] = {}
    for n in singles:
        by_key.setdefault(re.sub(r"[\s.\-']", "", n.lower()), []).append(n)
    for group in by_key.values():
        for other in group[1:]:
            pair(group[0], other, "the same name written differently")
    # a first name that matches exactly one full name: "sam" and "Sam Sample"
    for n in singles:
        if " " in n.strip():
            continue
        full = [m for m in singles if " " in m.strip() and m.split()[0].lower() == n.lower()]
        if len(full) == 1:
            pair(n, full[0], "a first name and a full name")
    return out
