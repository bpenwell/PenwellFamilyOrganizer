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
* ``details`` / ``save_details`` keep what the family knows about a person (how they're related, where
  they know them from, where they live, work or school, a description) and their links to other people
  (parent, sibling, partner, friend...). ``graph`` turns the links, plus who is photographed together, into
  the People map.

Nothing here touches a photo file; it all happens in the catalog.
"""
from __future__ import annotations

import re

from . import circles
from .catalog import Library, add_column, now

DETAIL_FIELDS = ("relation", "known_from", "location", "work_school", "description")
# a link reads "<a> is <b>'s <kind>"; symmetric kinds don't care about the order
LINK_KINDS = {
    "parent": ("parent", "child"), "child": ("child", "parent"),
    "grandparent": ("grandparent", "grandchild"), "grandchild": ("grandchild", "grandparent"),
    "aunt/uncle": ("aunt/uncle", "niece/nephew"), "niece/nephew": ("niece/nephew", "aunt/uncle"),
    "sibling": ("sibling", "sibling"), "partner": ("partner", "partner"), "cousin": ("cousin", "cousin"),
    "friend": ("friend", "friend"), "in-law": ("in-law", "in-law"), "coworker": ("coworker", "coworker"),
    "classmate": ("classmate", "classmate"), "other": ("other", "other"),
}


def ensure_schema(c) -> None:
    """People details (v2.3): extra columns on people, and person_links between two people."""
    cols = {r[1] for r in c.execute("PRAGMA table_info(people)")}
    if not cols:
        return
    changed = False
    for col in DETAIL_FIELDS:
        if col not in cols:
            add_column(c, "people", f"{col} TEXT")
            changed = True
    c.execute("CREATE TABLE IF NOT EXISTS person_links (a TEXT NOT NULL, b TEXT NOT NULL, kind TEXT NOT NULL,"
              " note TEXT, PRIMARY KEY (a, b, kind))")
    if changed:
        c.commit()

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
        raise ValueError("Select two people.")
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
    extra = {f: ((keep[f] if keep and f in keep.keys() else None) or (gone[f] if gone and f in gone.keys() else None))
             for f in DETAIL_FIELDS}
    c.execute("DELETE FROM people WHERE name=? COLLATE NOCASE OR name=? COLLATE NOCASE", (old_name, final))
    if birth or aliases or notes or keep or gone or any(extra.values()):
        c.execute("INSERT INTO people(name, birth_date, aliases, notes, " + ", ".join(DETAIL_FIELDS) + ")"
                  " VALUES (?,?,?,?" + ",?" * len(DETAIL_FIELDS) + ")",
                  (final, birth, ",".join(aliases) or None, notes, *extra.values()))
    _rename_links(c, old_name, final)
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
        c.execute("DELETE FROM person_refs WHERE person=? COLLATE NOCASE", (stored,))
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
        c.execute("DELETE FROM person_refs WHERE person=? COLLATE NOCASE", (stored,))
    c.execute("DELETE FROM people WHERE name=? COLLATE NOCASE", (stored,))
    c.execute("DELETE FROM person_links WHERE a=? COLLATE NOCASE OR b=? COLLATE NOCASE", (stored, stored))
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
        " AND NOT EXISTS (SELECT 1 FROM photos lp WHERE lp.id=pt.photo_id AND lp.status IN ('missing','archived'))"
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


# --------------------------------------------------------------------------- details and relationships
def _rename_links(c, old: str, new: str) -> None:
    rows = c.execute("SELECT a, b, kind, note FROM person_links WHERE a=? COLLATE NOCASE OR b=? COLLATE NOCASE",
                     (old, old)).fetchall()
    for r in rows:
        a = new if _key(r["a"]) == _key(old) else r["a"]
        b = new if _key(r["b"]) == _key(old) else r["b"]
        c.execute("DELETE FROM person_links WHERE a=? AND b=? AND kind=?", (r["a"], r["b"], r["kind"]))
        if _key(a) != _key(b):
            c.execute("INSERT OR IGNORE INTO person_links(a, b, kind, note) VALUES (?,?,?,?)", (a, b, r["kind"], r["note"]))


def links_of(lib: Library, name: str) -> list[dict]:
    """Everyone linked to this person, as seen from them: {"other", "kind"} where the other is their <kind>."""
    out = []
    for r in lib.conn().execute(
        "SELECT a, b, kind, note FROM person_links WHERE a=? COLLATE NOCASE OR b=? COLLATE NOCASE ORDER BY kind, a, b",
        (name, name),
    ):
        mine, theirs = LINK_KINDS.get(r["kind"], (r["kind"], r["kind"]))
        if _key(r["a"]) == _key(name):  # a is b's <kind>: b is my <their kind>
            out.append({"other": r["b"], "kind": theirs, "note": r["note"]})
        else:
            out.append({"other": r["a"], "kind": mine, "note": r["note"]})
    return out


def details(lib: Library, name: str) -> dict:
    stored = find(lib, name) or name
    r = lib.conn().execute("SELECT * FROM people WHERE name=? COLLATE NOCASE", (stored,)).fetchone()
    out = {"name": stored, "birth_date": None, "aliases": None}
    out.update({f: None for f in DETAIL_FIELDS})
    if r:
        for k in ("birth_date", "aliases", *DETAIL_FIELDS):
            out[k] = r[k] if k in r.keys() else None
    out["links"] = links_of(lib, stored)
    out["kinds"] = list(LINK_KINDS)
    return out


def save_details(lib: Library, name: str, fields: dict, links: list[dict] | None = None) -> dict:
    """Save what the family knows about someone. ``links`` (if given) replaces their links: each is
    {"other": name, "kind": "<the other is my ...>"}; a new name becomes a person."""
    c = lib.conn()
    stored = find(lib, name)
    if not stored:
        raise ValueError(f'There is nobody called "{name}".')
    c.execute("INSERT OR IGNORE INTO people(name) VALUES (?)", (stored,))
    vals = {f: ((fields.get(f) or "").strip() or None) for f in DETAIL_FIELDS if f in fields}
    if vals:
        c.execute("UPDATE people SET " + ", ".join(f"{f}=?" for f in vals) + " WHERE name=? COLLATE NOCASE",
                  (*vals.values(), stored))
    if links is not None:
        c.execute("DELETE FROM person_links WHERE a=? COLLATE NOCASE OR b=? COLLATE NOCASE", (stored, stored))
        for ln in links:
            other = re.sub(r"\s+", " ", (ln.get("other") or "").strip())
            kind = (ln.get("kind") or "").strip()
            if not other or _key(other) == _key(stored):
                continue
            if kind not in LINK_KINDS:
                raise ValueError(f'"{kind}" is not a kind of relationship Hand-Down Drive knows.')
            if several_people(other):
                raise ValueError(f'"{other}" looks like several people. Add one link per person.')
            o = find(lib, other)
            if not o:
                lib.tag_id("People", other)
                c.execute("INSERT OR IGNORE INTO people(name) VALUES (?)", (other,))
                o = other
            # "<other> is my <kind>" is stored as a=<other>, b=<me>
            c.execute("INSERT OR IGNORE INTO person_links(a, b, kind, note) VALUES (?,?,?,?)",
                      (o, stored, kind, (ln.get("note") or "").strip() or None))
    c.commit()
    return details(lib, stored)


def graph(lib: Library, together_min: int = 1, max_together: int = 20000) -> dict:
    """The People map: everybody with a name, the links the family set, who is photographed together (pairs in at
    least ``together_min`` photos, strongest first), the ``groups`` they're shown in and how close those are to each other, ``bonds`` (circles.py)."""
    c = lib.conn()
    counts = {r[0]: r[1] for r in c.execute(
        "SELECT t.name, COUNT(pt.photo_id) FROM tags t LEFT JOIN photo_tags pt ON pt.tag_id=t.id AND pt.status!='rejected'"
        " AND NOT EXISTS (SELECT 1 FROM photos lp WHERE lp.id=pt.photo_id AND lp.status IN ('missing','archived'))"
        " WHERE t.grp='People' GROUP BY t.id")}
    info = {r["name"]: dict(r) for r in c.execute("SELECT * FROM people")}
    links = [dict(r) for r in c.execute("SELECT a, b, kind FROM person_links")]
    together = [
        {"a": r[0], "b": r[1], "photos": r[2]} for r in c.execute(
            "SELECT ta.name, tb.name, COUNT(*) n FROM photo_tags x JOIN photo_tags y ON y.photo_id=x.photo_id AND y.tag_id>x.tag_id"
            " JOIN tags ta ON ta.id=x.tag_id JOIN tags tb ON tb.id=y.tag_id"
            " JOIN photos p ON p.id=x.photo_id"
            " WHERE ta.grp='People' AND tb.grp='People' AND x.status!='rejected' AND y.status!='rejected'"
            " AND p.status NOT IN ('missing','archived')"
            " GROUP BY x.tag_id, y.tag_id HAVING n>=? ORDER BY n DESC LIMIT ?", (together_min, max_together))
    ]
    names: dict[str, None] = {}
    for n in counts:
        names[n] = None
    for n in info:
        names[n] = None
    face = {}
    try:
        from . import faces

        face = {k: v.get("face_id") for k, v in faces.people_faces(lib).items()}
    except Exception:
        pass
    nodes = []
    for n in names:
        i = next((v for k, v in info.items() if _key(k) == _key(n)), {})
        nodes.append({"name": n, "photos": counts.get(n, 0), "face_id": face.get(n.lower()),
                      "relation": i.get("relation"), "location": i.get("location"),
                      "work_school": i.get("work_school"), "known_from": i.get("known_from"),
                      "birth_date": i.get("birth_date")})
    groups = circles.groups(nodes, links, together)
    return {"nodes": nodes, "links": links, "together": together, "groups": groups, "bonds": circles.bonds(groups, nodes, links, together)}
