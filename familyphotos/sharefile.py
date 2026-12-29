"""People › Share people: a locked file with the names and a few face pictures of the people somebody picked, for a relative to
add to their own library without having the drive. The family emails it itself, or has the website email it to people on their own
family plan (`send`): it goes through locked, isn't kept there, and its code never leaves this computer.

* **What is in it** (`collect`): each person's name; up to PICTURES small face pictures of them, unless those are left out; and which
  photos they are in, as fingerprints with the place of the face. No photo, no file name, no date and no face code: whoever opens it
  has their own app measure the pictures, on their computer, and only when they said yes to looking for faces (`faces.agreed`).
  Birthdays, nicknames and who is whose parent go in only when that is ticked (`_details`), a link only between two people who are both
  in the file. Never notes, home, work or how somebody is related to the sender.
* **Only what a person said** goes in: faces named by hand and names put on photos by hand, never a guess of the app.
* **Only family photos** (`_by_hand`): nothing in a folder that has another label (Property, Work ...), like on a copy of the drive, and no
  documents. Whoever is only in those isn't offered (`kept_back`).
* **Names a relative sent** were given by that relative (`_from_others`): they are offered with who they came from, and not ticked.
* **Locked** with a code the app makes (`new_code`), shown once and never saved: scrypt and AES-256-GCM, like hidden photos.
* **The invitation** (`tell`, `waiting`, `answer`): when both are on one family plan, the website tells the other person's app that somebody shared
  people. It gets both emails (from the keys), the name typed, how many people and when; never the code or who is in it.
* **Opening** (`open_file`) trusts nothing in it: every value is checked and it is never opened as a database. It becomes a small library in
  the app data folder (`Shared`, a `merge.Source`), so Names and tags brings it in with the same questions, the same care for what was
  set by hand here, and the same undo.
"""
from __future__ import annotations

import base64
import binascii
import gzip
import io
import json
import os
import re
import secrets
import threading
import time
import uuid
import zlib
from datetime import date

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from PIL import Image

from . import desktopicon, faces, labels, licensing, lineage, merge, ownfolders, people, transcribe, vault
from .catalog import Library, now

ENDING = ".hdpeople"
APP = "hand-down-drive-people"
PICTURES = 8            # per person; more than this recognized nobody better when measured
MAX_FILE = 60_000_000   # bytes, locked
MAX_OPEN = 200_000_000  # and unpacked
MAX_PICTURE = 60_000
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I to mix up
LIVE = "p.status NOT IN ('missing','archived') AND p.kind IN ('photo','video')"
BORN = re.compile(r"\d{4}(-\d\d(-\d\d)?)?")


class CantShare(Exception):
    pass


def new_code() -> str:
    return "-".join("".join(secrets.choice(LETTERS) for _ in range(4)) for _ in range(3))


def _plain_code(code: str) -> bytes:
    return re.sub(r"[^A-Z0-9]", "", str(code or "").upper()).encode("ascii")


# --------------------------------------------------------------------------- making one
def _by_hand(lib: Library, back: dict[str, set[str]] | None = None) -> dict[str, dict]:
    """Everyone somebody named by hand on a family photo: {lower name: {"name", "faces": rows, "photos": ids}}. `back` gets who is
    on photos that stay out for the label of their folder: {lower name: labels}."""
    c = lib.conn()
    out: dict[str, dict] = {}
    places, is_private = ownfolders.Places(lib), labels.private_check(lib)

    def who(r, name: str) -> dict | None:
        if is_private(r["path"]):
            return None
        if not places.goes(r["photo_id"], r["folder"], None, {ownfolders.FAMILY}):
            if back is not None:
                back.setdefault(name.lower(), set()).update(x for f in (places.of_photo(r["photo_id"], r["folder"]), places.label(r["folder"]))
                                                            for x in ownfolders.parts(f) if x != ownfolders.FAMILY)
            return None
        return out.setdefault(name.lower(), {"name": name, "faces": [], "photos": set()})

    for r in c.execute("SELECT f.id, f.photo_id, f.x, f.y, f.w, f.h, f.person, f.embedding, p.path, p.folder FROM faces f JOIN photos p ON p.id=f.photo_id"
                       f" WHERE f.person_source='user' AND f.status='ok' AND {LIVE} ORDER BY p.taken_at, f.id"):
        e = who(r, r["person"])
        if e is not None:
            e["faces"].append(r)
            e["photos"].add(r["photo_id"])
    for r in c.execute("SELECT pt.photo_id, t.name, p.path, p.folder FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id"
                       f" WHERE t.grp='People' AND pt.source='user' AND pt.status='ok' AND {LIVE}"):
        e = who(r, r["name"])
        if e is not None:
            e["photos"].add(r["photo_id"])
    return out


def _from_others(lib: Library, everyone: dict[str, dict]) -> dict[str, str]:
    """Whose names these are, for the people nobody here named: {lower name: "Mia"}. `merge_undo` knows what came in from a relative's
    file or drive."""
    c = lib.conn()
    merge.ensure_schema(c)
    came: dict[int, tuple[str, str]] = {}               # face -> (name it came with, who sent it)
    tags: dict[tuple[int, int], str] = {}               # (photo, tag) -> who sent it
    for r in c.execute("SELECT u.photo_id, u.op, u.data, r.name FROM merge_undo u JOIN merge_runs r ON r.run=u.run WHERE u.op IN ('face','new_face','tag') ORDER BY u.id"):
        x = json.loads(r["data"])
        if r["op"] == "tag":
            if x["after"][0] == "user":
                tags[r["photo_id"], x["tag"]] = r["name"]
        elif x["after"][1] == "user":
            came[x["face"]] = (str(x["after"][0]).lower(), r["name"])
    if not came and not tags:
        return {}
    ids = {r["name"].lower(): r["id"] for r in c.execute("SELECT id, name FROM tags WHERE grp='People'")}
    out = {}
    for k, e in everyone.items():
        senders = [came[f["id"]][1] if came.get(f["id"], ("",))[0] == k else None for f in e["faces"]]
        senders += [tags.get((pid, ids.get(k))) for pid in e["photos"] - {f["photo_id"] for f in e["faces"]}]
        if senders and all(senders):
            out[k] = max(set(senders), key=senders.count)
    return out


def _details(lib: Library, everyone: dict[str, dict]) -> tuple[dict[str, dict], list[tuple[str, str, str]]]:
    """Birthdays and nicknames ({lower name: {"born", "aka"}}), and who is whose parent, partner ..., between these people."""
    c = lib.conn()
    people.ensure_schema(c)
    about = {}
    for r in c.execute("SELECT name, birth_date, aliases FROM people"):
        aka = [x.strip() for x in (r["aliases"] or "").split(",") if x.strip()]
        if r["name"].lower() in everyone and (r["birth_date"] or aka):
            about[r["name"].lower()] = {"born": r["birth_date"] or "", "aka": aka}
    links = [(r["a"].lower(), r["b"].lower(), r["kind"]) for r in c.execute("SELECT a, b, kind FROM person_links ORDER BY a, b, kind")
             if r["a"].lower() in everyone and r["b"].lower() in everyone]
    return about, links


def choices(lib: Library) -> dict:
    """Who can be shared, most photos first; how many are only on photos that stay out (`kept_back`) and those photos' labels; and whether
    there are birthdays, nicknames or family links to offer (`details`)."""
    shown = faces.people_faces(lib)
    back: dict[str, set[str]] = {}
    everyone = _by_hand(lib, back)
    theirs = _from_others(lib, everyone)

    def face(k: str, e: dict) -> int | None:
        mine = {r["id"] for r in e["faces"]}
        best = (shown.get(k) or {}).get("face_id")
        return best if best in mine else next(iter(mine), None)
    out = [{"name": e["name"], "photos": len(e["photos"]), "faces": len(e["faces"]), "face_id": face(k, e), "from": theirs.get(k) or ""}
           for k, e in everyone.items()]
    only = {k: v for k, v in back.items() if k not in everyone}
    return {"people": sorted(out, key=lambda e: (-e["photos"], e["name"].lower())), "details": any(_details(lib, everyone)),
            "kept_back": len(only), "kept_labels": sorted({x for v in only.values() for x in v}, key=str.lower)}


def _best(rows: list) -> list:
    """The faces whose pictures say most about somebody: start with the most typical one, then each time the one least like those
    picked already (another age, another angle). The tenth that is least like the rest is left out: a slip hides there."""
    np = faces.np
    rows = [r for r in rows if r["embedding"] is not None]
    if np is None or len(rows) <= 1:
        return rows[:PICTURES]
    X = faces._matrix(rows)
    middle = X.mean(axis=0)
    near = X @ (middle / max(float(np.linalg.norm(middle)), 1e-6))
    ok = np.flatnonzero(near >= np.quantile(near, 0.1))
    picked = [int(ok[np.argmax(near[ok])])]
    while len(picked) < min(PICTURES, len(ok)):
        like = (X[ok] @ X[picked].T).max(axis=1)
        like[np.isin(ok, picked)] = 9
        picked.append(int(ok[np.argmin(like)]))
    return [rows[i] for i in picked]


def _clean(jpeg: bytes) -> bytes | None:
    """The same picture made again from its pixels alone. A comment somebody typed into the photo stays with a JPEG when it's cut and saved."""
    try:
        with Image.open(io.BytesIO(jpeg), formats=["JPEG"]) as im:
            if max(im.size) > 400:
                return None
            im = im.convert("RGB")
            bare, out = Image.new("RGB", im.size), io.BytesIO()
            bare.paste(im)
            bare.save(out, "JPEG", quality=90)
            return out.getvalue()
    except (ValueError, OSError, Image.DecompressionBombError):
        return None


def collect(lib: Library, names: list[str], pictures: bool, sender: str, details: bool = False) -> dict:
    everyone = _by_hand(lib)
    want = [everyone[k] for k in dict.fromkeys(str(n).lower() for n in names) if k in everyone]
    if not want:
        raise CantShare("Select at least one person.")
    who, photos = [], {}
    for i, e in enumerate(want):
        pics = [p for p in (_clean(p) for p in (faces.read_crop(lib, r["id"]) for r in _best(e["faces"])) if p) if p] if pictures else []
        who.append({"name": e["name"], "pictures": [base64.b64encode(p).decode("ascii") for p in pics]})
        for r in e["faces"]:
            photos.setdefault(r["photo_id"], []).append([i, *(round(r[k], 5) for k in "xywh")])
        for pid in e["photos"] - {r["photo_id"] for r in e["faces"]}:
            photos.setdefault(pid, []).append([i])
    rows = []
    marks = {r["id"]: r for r in lib.conn().execute("SELECT id, quick_hash, content_key FROM photos")}
    for pid, inside in photos.items():
        m = marks.get(pid)
        if m is not None and (m["quick_hash"] or m["content_key"]):
            rows.append([m["quick_hash"], m["content_key"], inside])
    rows.sort(key=lambda r: (r[0] or "", r[1] or ""))  # not in the order they were taken
    out = {"v": 1, "id": (lib.info or {}).get("id") or "", "from": sender, "people": who, "photos": rows}
    if details:  # an older app that opens the file passes over these
        at = {e["name"].lower(): i for i, e in enumerate(want)}
        about, links = _details(lib, at)
        for k, i in at.items():
            who[i].update(about.get(k) or {})
        out["links"] = [[at[a], at[b], kind] for a, b, kind in links]
    return out


def seal(data: dict, code: str) -> bytes:
    salt, nonce = os.urandom(16), os.urandom(12)
    head = {"app": APP, "v": 1, "salt": vault._b64(salt), "nonce": vault._b64(nonce)}
    first = json.dumps(head).encode("ascii")
    key = vault._kdf(_plain_code(code), salt, vault.SCRYPT)
    return first + b"\n" + AESGCM(key).encrypt(nonce, gzip.compress(json.dumps(data).encode("utf-8")), first)


def downloads() -> str:
    return os.environ.get("FAMILYPHOTOS_DOWNLOADS") or desktopicon.known_folder(desktopicon.DOWNLOADS) or os.path.expanduser("~/Downloads")


def make(lib: Library, names: list[str], pictures: bool, sender: str, details: bool = False) -> dict:
    """Write the file into Downloads, under a name nothing there has."""
    sender = _name(sender) or _name((lib.info or {}).get("name")) or "Your family"
    data = collect(lib, names, pictures, sender, details)
    code = new_code()
    sealed = seal(data, code)
    if len(sealed) > MAX_FILE:
        raise CantShare("That's too much for one file. Select fewer people.")
    folder = downloads()
    os.makedirs(folder, exist_ok=True)
    n = 1
    while True:
        name = f"Shared people{'' if n == 1 else f' {n}'}{ENDING}"
        try:
            with open(os.path.join(folder, name), "xb") as f:
                f.write(sealed)
            break
        except FileExistsError:
            n += 1
    return {"file": name, "size": len(sealed), "code": code, "people": len(data["people"]), "from": sender,
            "pictures": sum(len(p["pictures"]) for p in data["people"])}


def _in_downloads(name: str) -> str:
    """The path of a shared file in Downloads. Only a plain file name with our ending: the page can't point anywhere else."""
    name = str(name or "")
    p = os.path.join(downloads(), name)
    if os.path.basename(name) != name or not name.lower().endswith(ENDING) or not os.path.isfile(p):
        raise CantShare("That file isn't in your Downloads folder any more.")
    return p


def show(name: str) -> None:
    from .documents import show_file

    show_file(_in_downloads(name))


def found(limit: int = 5) -> list[dict]:
    """Shared files in Downloads, the newest first."""
    out = []
    try:
        with os.scandir(downloads()) as it:
            for e in it:
                if e.name.lower().endswith(ENDING) and e.is_file():
                    out.append({"file": e.name, "at": e.stat().st_mtime})
    except OSError:
        return []
    out.sort(key=lambda e: -e["at"])
    return [{**e, "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(e["at"]))} for e in out[:limit]]


# --------------------------------------------------------------------------- "Mia shared 12 people with you"
ASK_EVERY = 3600  # seconds; opening the home page more often doesn't ask the website again
_told: dict = {}  # {"key", "at", "rows"}, in memory only
_asking = threading.Lock()


def _key() -> str:
    key = licensing.current_key()
    return licensing.clean_key(key) if key and licensing.site_url() and licensing.read_key(key) else ""


def tell(to: str, people_n: int, sender: str, post=None) -> dict:
    """Let the other person's app say that this was shared. `told` False: no key here, or they aren't on the same family plan."""
    key = _key()
    if not key:
        return {"told": False, "why": "Without a key, only your email tells them."}
    try:
        (post or licensing._site_post)("/api/shares", {"key": key, "to": str(to or "").strip(), "people": int(people_n), "from": _name(sender) or "Your family"})
    except (ValueError, TypeError) as e:
        why = str(e)
        return {"told": False, "why": "The website can't be reached right now, so only your email tells them." if why == licensing._NO_SITE else why}
    return {"told": True, "why": ""}


def _line(x) -> str:
    return re.sub(r"[\x00-\x1f\x7f\s]+", " ", x).strip()[:300] if isinstance(x, str) else ""


def relatives(post=None) -> dict:
    """Who the website can email the file to: {"emails", "max_file"}. Nobody without a key, without a family plan or offline."""
    key, none = _key(), {"emails": [], "max_file": 0}
    if not key:
        return none
    try:
        got = (post or licensing._site_post)("/api/shares/relatives", {"key": key})
    except ValueError:
        return none
    emails, most = got.get("emails"), got.get("max_file")
    if not isinstance(emails, list) or type(most) is not int:
        return none
    return {"emails": [e for e in map(_line, emails[:50]) if e], "max_file": most}


def send(name: str, to: list, people_n: int, sender: str, post=None) -> dict:
    """Have the website email the locked file to people on this family plan: {"sent": emails, "failed": [{"email", "why"}]}. The code isn't sent along."""
    key = _key()
    if not key:
        raise CantShare("This needs a working product key.")
    sealed = read_file(name)
    body = {"key": key, "to": [str(e) for e in to], "people": people_n, "from": _name(sender) or "Your family", "file": base64.b64encode(sealed).decode("ascii")}
    try:
        got = (post or _post_slowly)("/api/shares/send", body)
    except ValueError as e:
        raise CantShare("We can't tell whether the email went out. Ask them before you send it again." if str(e) == licensing._NO_SITE else str(e)) from e
    sent, failed = (x if isinstance(x, list) else [] for x in (got.get("sent"), got.get("failed")))
    return {"sent": [_line(e) for e in sent], "failed": [{"email": _line(f.get("email")), "why": _line(f.get("why"))} for f in failed if isinstance(f, dict)]}


def _post_slowly(path: str, body: dict) -> dict:
    return licensing._site_post(path, body, timeout=180)  # a few MB over a slow connection


def waiting(post=None) -> list[dict]:
    """What relatives shared and nobody here answered yet. Offline: what was known before."""
    key = _key()
    if not key:
        return []
    with _asking:
        if _told.get("key") != key or time.time() - _told["at"] > ASK_EVERY:
            rows = _told.get("rows", []) if _told.get("key") == key else []
            try:
                got = (post or licensing._site_post)("/api/shares/waiting", {"key": key}).get("shares")
                rows = [{"id": _name(r.get("id")), "from": _name(r.get("from")), "email": _name(r.get("email")), "people": int(r.get("people") or 0)}
                        for r in (got if isinstance(got, list) else [])[:20] if isinstance(r, dict)]
            except (ValueError, TypeError):
                pass
            _told.clear()
            _told.update(key=key, at=time.time(), rows=rows)
        return list(_told["rows"])


def check_email(email: str) -> None:
    """Before somebody accepts: is it the email this computer's key was sent to? The website isn't asked, so the note stays there until the file has opened."""
    claims = licensing.read_key(_key()) or {}
    if str(email or "").strip().lower() != str(claims.get("email") or "").strip().lower() or not claims.get("email"):
        raise CantShare("That isn't the email your key was sent to. Type that one.")


def answer(share_id: str, yes: bool, email: str = "", post=None) -> None:
    key = _key()
    if not key:
        raise CantShare("This needs a working product key.")
    try:
        (post or licensing._site_post)("/api/shares/answer", {"key": key, "id": str(share_id), "yes": yes, "email": str(email or "")})
    except ValueError as e:
        raise CantShare("The website can't be reached right now. Check your internet connection, then try again." if str(e) == licensing._NO_SITE else str(e)) from e
    with _asking:
        if _told.get("key") == key:
            _told["rows"] = [r for r in _told["rows"] if r["id"] != share_id]


# --------------------------------------------------------------------------- opening one
NOT_ONE = "That isn't a file with shared people, or it didn't arrive whole. Ask for it again."


def _name(x) -> str:
    return re.sub(r"[\x00-\x1f\x7f\s]+", " ", x).strip()[:80] if isinstance(x, str) else ""


def _picture(x) -> bytes | None:
    """A small JPEG, made again from its pixels: nothing else that was in the file comes along."""
    try:
        raw = base64.b64decode(x, validate=True)
    except (ValueError, TypeError, binascii.Error):
        return None
    return _clean(raw) if raw and len(raw) <= MAX_PICTURE else None


def _born(x) -> str:
    if not isinstance(x, str) or not BORN.fullmatch(x):
        return ""
    try:
        date.fromisoformat(x + "-01-01"[len(x) - 4:])
    except ValueError:
        return ""
    return x


def _mark(x) -> str | None:
    return x if isinstance(x, str) and 8 <= len(x) <= 200 and x.isprintable() else None


def read_file(name: str) -> bytes:
    p = _in_downloads(name)
    if os.path.getsize(p) > MAX_FILE:
        raise CantShare(NOT_ONE)
    with open(p, "rb") as f:
        return f.read()


def open_file(sealed: bytes, code: str) -> dict:
    """Unlock it and check everything in it: {"id", "from", "people": [{"name", "pictures"}], "photos": [(quick_hash, content_key, inside)]}."""
    first, _, body = sealed[:MAX_FILE + 1].partition(b"\n")
    try:
        head = json.loads(first) if len(first) < 1000 and len(sealed) <= MAX_FILE else None
        if not isinstance(head, dict) or head.get("app") != APP:
            raise ValueError
        salt, nonce = vault._unb64(head["salt"]), vault._unb64(head["nonce"])
        if len(salt) != 16 or len(nonce) != 12:
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise CantShare(NOT_ONE) from e
    if head.get("v") != 1:
        raise CantShare("This file comes from a newer version of the app. Update Hand-Down Drive, then open it again.")
    try:
        packed = AESGCM(vault._kdf(_plain_code(code), salt, vault.SCRYPT)).decrypt(nonce, body, first)
    except InvalidTag as e:
        raise CantShare("That code doesn't open this file. Check it with the person who sent it.") from e
    try:
        z = zlib.decompressobj(31)
        text = z.decompress(packed, MAX_OPEN)
        if z.unconsumed_tail:
            raise ValueError
        return _checked(json.loads(text))
    except (ValueError, TypeError, KeyError, AttributeError, zlib.error, RecursionError) as e:
        raise CantShare(NOT_ONE) from e


def _checked(d: dict) -> dict:
    who, at, seen = [], {}, {}
    for i, p in enumerate(d["people"][:5000]):
        name = _name(p.get("name"))
        if not name:
            continue
        k = people._key(name)
        if k not in seen:
            seen[k] = len(who)
            who.append({"name": name, "pictures": [], "born": "", "aka": []})
        at[i] = seen[k]
        one = who[seen[k]]
        one["born"] = one["born"] or _born(p.get("born"))
        aka = p.get("aka")
        one["aka"] += [x for x in (_name(x).replace(",", " ") for x in (aka if isinstance(aka, list) else [])[:20]) if x and x not in one["aka"]]
        mine = who[seen[k]]["pictures"]
        mine += [x for x in map(_picture, (p.get("pictures") or [])[:PICTURES]) if x][:PICTURES - len(mine)]
    photos = []
    for q, key, inside in d["photos"][:2_000_000]:
        q, key, good = _mark(q), _mark(key), []
        for x in inside[:500]:
            if type(x[0]) is not int or x[0] not in at:
                continue
            box = tuple(float(v) for v in x[1:5] if type(v) in (int, float))
            if len(box) == 4 and all(-1 <= v <= 2 for v in box) and box[2] > 0 and box[3] > 0:
                good.append((at[x[0]], box))
            elif len(x) == 1:
                good.append((at[x[0]], None))
        if (q or key) and good:
            photos.append((q, key, good))
    if not who:
        raise ValueError("nobody in it")
    links = []
    for x in (d.get("links") if isinstance(d.get("links"), list) else [])[:20000]:
        if isinstance(x, list) and len(x) == 3 and type(x[0]) is int and type(x[1]) is int and x[2] in list(people.LINK_KINDS) \
                and x[0] in at and x[1] in at and at[x[0]] != at[x[1]]:
            links.append((at[x[0]], at[x[1]], x[2]))
    return {"id": _name(d.get("id")), "from": _name(d.get("from")) or "Your family", "people": who, "photos": photos, "links": links}


class Shared(merge.Source):
    """An opened file as a small library in the app data folder, so `merge.Look` and `merge.Merger` can take it for another drive.
    `measure`: make face codes of the pictures (only when the family here said yes to looking for faces)."""

    shared = True

    def __init__(self, data: dict, measure: bool):
        self.dir = os.path.join(merge._work_dir(), uuid.uuid4().hex)
        self.lib = None
        self.label = data["from"]
        self.id = f"file:{data['id']}"
        self.pics = {i: p["pictures"] for i, p in enumerate(data["people"])}
        self.measured = 0
        try:
            self.lib = lib = Library.create(self.dir, self.dir, self.label, "", "computer")
            lib.info["id"] = self.id
            c = lib.conn()
            lineage.ensure_schema(c)
            transcribe.ensure_schema(c)
            faces.ensure_schema(c)
            self.names = [p["name"] for p in data["people"]]
            tags = [lib.tag_id("People", n) for n in self.names]
            people.ensure_schema(c)
            for p in data["people"]:
                c.execute("INSERT OR IGNORE INTO people(name, birth_date, aliases) VALUES (?,?,?)", (p["name"], p["born"] or None, ",".join(p["aka"]) or None))
            c.executemany("INSERT OR IGNORE INTO person_links(a, b, kind) VALUES (?,?,?)", [(self.names[a], self.names[b], kind) for a, b, kind in data["links"]])
            self.face_of: dict[int, int] = {}
            for n, (q, key, inside) in enumerate(data["photos"]):
                pid = c.execute("INSERT INTO photos(path, folder, filename, ext, kind, status, quick_hash, content_key) VALUES (?,'','','','photo','ok',?,?)",
                                (f"shared/{n}", q, key)).lastrowid
                for i, box in inside:
                    if box is None:
                        c.execute("INSERT OR IGNORE INTO photo_tags(photo_id, tag_id, source, confidence, status, updated_at) VALUES (?,?,'user',1,'ok',?)",
                                  (pid, tags[i], now()))
                    else:
                        fid = c.execute("INSERT INTO faces(photo_id, x, y, w, h, score, person, person_source, status, updated_at) VALUES (?,?,?,?,?,1,?,'user','ok',?)",
                                        (pid, *box, self.names[i], now())).lastrowid
                        self.face_of[fid] = i
            if measure and any(self.pics.values()):
                self._measure(c)
            c.commit()
        except BaseException:
            self.close()
            raise

    def _measure(self, c) -> None:
        if not faces.support()["ok"]:
            return
        if not faces.support().get("models_ready"):
            faces.download_models()
        engine = faces.Engine()
        for i, pics in self.pics.items():
            for pic in pics:
                with Image.open(io.BytesIO(pic)) as im:
                    seen = engine.analyze(im.convert("RGB"))
                if not seen:
                    continue
                f = min(seen, key=lambda f: abs(f.box[0] + f.box[2] / 2 - .5) + abs(f.box[1] + f.box[3] / 2 - .5))  # theirs is in the middle
                faces.add_ref(c, self.names[i], f.embedding, pic, "")
                self.measured += 1

    def crop(self, face_id: int) -> bytes | None:
        """A face of somebody in it. (Negative: person number -face_id - 1, who may be on no photo at all.)"""
        i = -face_id - 1 if face_id < 0 else self.face_of.get(face_id)
        return next(iter(self.pics.get(i) or ()), None)

    def extra(self) -> dict[str, int | None]:
        """People who are worth bringing without a photo in common, and the number of their picture."""
        return {n: -i - 1 for i, n in enumerate(self.names) if self.pics.get(i)} if self.measured else {}

    def done(self) -> None:
        if self.lib is not None:
            self.lib.close()


class Look(merge.Look):
    """`merge.Look` for a file: the same questions and the same job afterwards."""

    def __init__(self, lib: Library, data: dict):
        self.data = data
        super().__init__(lib, {"volume_id": "", "root": "", "library": "", "label": data["from"]})

    def _source(self) -> Shared:
        return Shared(self.data, faces.agreed(self.lib) and faces.np is not None)

    def status(self) -> dict:
        pics = sum(len(p["pictures"]) for p in self.data["people"])
        return {**super().status(), "shared": True, "pictures": pics,
                "pictures_wait": bool(pics and not faces.agreed(self.lib) and faces.support()["ok"])}
