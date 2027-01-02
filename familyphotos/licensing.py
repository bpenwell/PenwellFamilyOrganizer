"""Product keys: what this computer may do (docs/licensing.md).

The free Viewer browses, searches, plays, finds faces and names ``FREE_NAMES`` people; organizing (tagging, naming faces, fixing dates, cleaning up,
importing, moving, hiding) needs a product key. A key is the website's Ed25519-signed text

    KS1.<payload>.<signature>    signature over b"kinshelf-licence-v1\\n" + payload

(website/backend/kinshelf_web/licence.py makes them). The app checks it offline with the public key below,
so a key works with no network. The key is kept in this
computer's settings.json and in the open drive's library folder (``DRIVE_FILE``), so it's entered once and known
wherever the drive is plugged in. Copy drive leaves it out: a copy carries the photos, not the key.

Admin override ("auto", the default): while keys aren't required (``KEYS_REQUIRED``, the launch switch)
everything is unlocked, key or no key. A build that requires keys stops unlocking by itself. Turning the override off ("off", in Manage › Product key, settings.json
``licence_override`` or ``KINSHELF_LICENCE_OVERRIDE=off``) shows what a family without a key sees. "on"
unlocks everything for good, and only when running from source (never in the released exe), for development.

Revoked keys: when the website address is set, the app fetches GET <site>/api/licences/revoked at most once
a week in the background and keeps the list in settings.json. No address, no network: nothing depends on it.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request

from . import diag, paths, platforms

PREFIX = "KS1"
DOMAIN = b"kinshelf-licence-v1\n"

# The website's licence public key (64 hex characters), printed by `python website/make_licence_key.py`.
# Empty: this version can't check keys at all.
PUBLIC_KEY_HEX = "270fb26c42e2e92ddf139a2c34cd717d9a28d8b67f594d7f0a8e0449641edd0d"
# The website's address (no trailing slash). Empty: never goes online.
SITE_URL = "https://handdowndrive.com"
# The launch switch. False: keys can be entered and are checked, but nothing is locked without one (the "auto"
# override unlocks everything). True: adding or changing things needs a key.
KEYS_REQUIRED = True
# the key as kept on the photo drive, in its library folder, so every computer the drive is plugged into knows it
DRIVE_FILE = "product-key.json"

REVOKED_EVERY = 7 * 24 * 3600
OVERRIDES = ("auto", "off", "on")

# POSTs the free Viewer may make: opening and scanning a drive, the viewer's own look, jobs, updates,
# unlocking hidden photos to look at them, and this key page. Everything else changes the library and
# needs a key (a new endpoint is locked until it is added here on purpose).
FREE_POSTS = {
    "/api/open", "/api/close", "/api/drive-folder", "/api/documents/open",
    "/api/library/repair",  # a damaged library is put right with or without a key (only while it's damaged)
    "/api/other-copies/close", "/api/focus", "/api/quit", "/api/window/close", "/api/window/stay", "/api/update/install", "/api/desktop-icon",
    "/api/scan", "/api/scan/cancel", "/api/scan/carry-on", "/api/faces/scan", "/api/faces/cancel",
    "/api/faces/answer", "/api/faces/delete",  # nobody needs a key to say no to face data, or to have it deleted
    "/api/people-look",  # only looks which photos have somebody in them, for the filter
    "/api/pets/scan", "/api/pets/cancel", "/api/view-turn",
    "/api/printed/scan", "/api/printed/cancel", "/api/printed/read",  # only reads the photos; saving a date is locked
    "/api/file-dates/scan",  # the same: it only reads
    "/api/vault/unlock", "/api/vault/lock",
    "/api/clone/finish",
    "/api/clone/start",  # copies the drive for family: this library is only read, and copies run the free Viewer
    "/api/licence/key", "/api/licence/drive", "/api/licence/remove", "/api/licence/override", "/api/licence/refresh",
    "/api/licence/ask", "/api/licence/ask/cancel",
    "/api/account/ask", "/api/account/cancel", "/api/account/later", "/api/account/out",  # signing in is free
    "/api/share/make", "/api/share/show", "/api/share/open", "/api/share/tell", "/api/share/send", "/api/share/answer",  # a file for a relative, or a look in one; bringing it in is locked
    "/api/merge/look", "/api/merge/done",  # who is who on another drive; bringing the names in is locked
    "/api/second-copy/check",  # only reads both drives; "fill" adds missing files to the copy, and copies are free
    "/api/second-copy/look",  # only counts which photos are on a second copy
    "/api/delete/look",  # only counts photos with no other copy; deleting is locked
    "/api/same-folders/compare",  # only reads two folders; taking copies out is locked
    "/api/phones/pick",  # only looks what's new in folders on another drive; bringing them over is locked
    "/api/phones/airdrop",  # only looks what an iPhone sent to this Mac; bringing it over is locked
    "/api/phones/wifi/stop",  # like the jobs: something running can always be stopped, key or no key
}
FREE_PREFIXES = ("/api/jobs/",)
# POSTs that only look when asked to (a preview or a count, nothing saved), and change the library otherwise.
# Pages make some of these by themselves (Events looks for mixed-up events), so they never ask for a key.
LOOKS_ONLY = {
    "/api/events/regroup": lambda b: not b.get("apply"),
    "/api/claude/cleanup": lambda b: not b.get("apply"),
    "/api/ai/cleanup": lambda b: not b.get("apply"),
}

# The free Viewer may name this many people, so a family sees it find someone in their own photos before paying.
FREE_NAMES = 3
FREE_NAMES_KEY = "free_names"  # the library's meta: who was named without a key
FREE_NAMES_USED = ("You've given three names. A key lets you name everyone else, add their stories and bring in "
                   "your phone photos.")

_lock = threading.Lock()
_refreshing = False


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def public_key() -> str:
    """The built-in key; from source, KINSHELF_LICENCE_PUBLIC_KEY may stand in (tests, a local test site)."""
    if not frozen():
        env = (os.environ.get("KINSHELF_LICENCE_PUBLIC_KEY") or "").strip()
        if env:
            return env
    return PUBLIC_KEY_HEX


def keys_required() -> bool:
    """Does organizing need a key? From source, a stand-in public key means yes (KINSHELF_KEYS_REQUIRED=0: not yet)."""
    if not public_key():
        return False
    if not frozen():
        env = (os.environ.get("KINSHELF_KEYS_REQUIRED") or "").strip()
        if env in ("0", "1"):
            return env == "1"
        if os.environ.get("KINSHELF_LICENCE_PUBLIC_KEY"):
            return True
    return KEYS_REQUIRED


def site_url() -> str:
    if not frozen():
        env = (os.environ.get("KINSHELF_SITE_URL") or "").strip()
        if env:
            return env.rstrip("/")
    return SITE_URL.rstrip("/")


handed_down = lambda: False  # noqa: E731  set by server.py: is the open library a copy someone was given?


def open_library():
    """The open library, or None. Replaced by server.py."""
    return None


def shop_link(anchor: str = "") -> str | None:
    """The website's page for a key or a drive, with where the visit came from; None while nothing is for sale."""
    site = site_url()
    if not site or (public_key() and not keys_required()):
        return None
    return f"{site}/?ref={'handed' if handed_down() else 'app'}" + (f"#{anchor}" if anchor else "")


SHOP_EVERY = 3600
_shop: dict = {}  # the last answer and when it came, for this address


def shop(fetch=None) -> dict:
    """Plans and prices for the Unlock everything page: {open, plans}. They live on the website only (tiers.json), so
    they're asked for when that page is opened. No answer (offline): no prices, and the page works without them."""
    site = site_url()
    if not shop_link():
        return {"open": None, "plans": []}
    if _shop.get("site") == site and time.time() - _shop["at"] < SHOP_EVERY:
        return _shop["answer"]
    try:
        if fetch:
            data = fetch(site + "/api/tiers")
        else:
            req = urllib.request.Request(site + "/api/tiers", headers={"User-Agent": "HandDownDrive"})
            with urllib.request.urlopen(req, timeout=6) as r:
                data = json.loads(r.read(1_000_000))
        sign = "$" if data.get("currency") == "usd" else ""
        plans = [{"id": str(t["id"]), "name": str(t["name"]), "blurb": str(t.get("blurb") or ""),
                  "price": f"{sign}{int(t['price_cents']) / 100:.2f}".removesuffix(".00")} for t in data["tiers"]][:4]
        answer = {"open": bool(data.get("sales_open")), "plans": plans}
    except Exception:
        return {"open": None, "plans": []}
    _shop.update(site=site, at=time.time(), answer=answer)
    return answer


def override() -> tuple[str, str]:
    """(mode, where it came from). "on" counts only from source."""
    env = (os.environ.get("KINSHELF_LICENCE_OVERRIDE") or "").strip().lower()
    if env in OVERRIDES and (env != "on" or not frozen()):
        return env, "env"
    s = paths.settings().get("licence_override")
    if s in ("auto", "off"):
        return s, "setting"
    return "auto", "default"


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# what mail programs and word processors put into or around a key: invisible characters, "> " in front of a
# quoted line, and dashes made longer
_NOT_KEY = str.maketrans({**dict.fromkeys("\u200b\u200c\u200d\u2060\ufeff\u00ad\u200e\u200f>*", None),
                          "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2212": "-", "\u2014": "--"})
# a signature is 64 bytes, so 86 characters: whatever was copied after it isn't part of the key
_KEY = re.compile(PREFIX + r"\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{86}")


def clean_key(text: str) -> str:
    """The key in what was pasted: line breaks, quote marks and the rest of the email around it don't matter."""
    text = "".join((text or "").translate(_NOT_KEY).split())
    m = _KEY.search(text)
    if m:
        return m.group(0)
    return text[text.find(PREFIX + "."):] if PREFIX + "." in text else text


def read_key(key: str, public_hex: str | None = None) -> dict | None:
    """The claims of a genuine key, or None. Spaces and line breaks (from an email) are ignored (`clean_key`)."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    public_hex = public_key() if public_hex is None else public_hex
    if not public_hex:
        return None
    try:
        prefix, payload, sig = clean_key(key).split(".")
        if prefix != PREFIX:
            return None
        payload, sig = _unb64(payload), _unb64(sig)
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_hex)).verify(sig, DOMAIN + payload)
        claims = json.loads(payload)
    except (ValueError, TypeError, InvalidSignature):
        return None
    return claims if isinstance(claims, dict) and claims.get("v") == 1 else None


REVOKED = ("This key no longer works: it was refunded, or whoever sent it took it back. "
           "Your photos and every name, story and date you've added are still here.")


def _revoked_list() -> tuple[set, float]:
    """(ids that were taken back, when the website was last asked). A settings file someone changed by hand never
    breaks this, and a time that isn't in the past counts as never asked."""
    saved = paths.settings().get("licence_revoked")
    saved = saved if isinstance(saved, dict) else {}
    ids, checked = saved.get("ids"), saved.get("checked")
    if isinstance(checked, bool) or not isinstance(checked, (int, float)) or not 0 < checked <= time.time() + 60:
        checked = 0
    return {str(i) for i in ids} if isinstance(ids, list) else set(), checked


def _revoked() -> set:
    return _revoked_list()[0]


def _drive_library(lib=None):
    """The open library (or ``lib``) when it lives on a drive (one kept on this computer has no drive to carry the key)."""
    lib = lib or open_library()
    return None if lib is None or lib.info.get("stored_on") == "computer" else lib


def drive_key(lib=None) -> str:
    """The key kept on the open drive (or ``lib``'s). Read once each time the drive is opened: every change asks for it."""
    lib = _drive_library(lib)
    if lib is None:
        return ""
    key = getattr(lib, "product_key", None)
    if key is None:
        try:
            with open(os.path.join(lib.lib_dir, DRIVE_FILE), encoding="utf-8") as f:
                data = json.load(f)
            key = clean_key(str(data.get("key") or "")) if isinstance(data, dict) else ""
        except (OSError, ValueError):
            key = ""
        lib.product_key = key
    return key


def _write_drive_key(key: str) -> bool:
    """Keep the key on the open drive ("" takes it off). False: there's no drive open, or it can't be written to."""
    lib = _drive_library()
    if lib is None:
        return False
    path = os.path.join(lib.lib_dir, DRIVE_FILE)
    try:
        if key:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"key": key}, f)
                f.flush()
                platforms.to_drive(f.fileno())
            os.replace(tmp, path)
        elif os.path.exists(path):
            os.remove(path)
    except OSError as e:
        diag.record("Keeping the product key on the drive", e)
        return False
    lib.product_key = key
    return True


def _computer_key() -> str:
    """The key saved on this computer. Anything but text there (a file changed by hand) is no key."""
    key = paths.settings().get("licence_key")
    return key if isinstance(key, str) else ""


def _works(key: str) -> bool:
    claims = read_key(key) if key else None
    return bool(claims) and claims.get("id") not in _revoked() and not _full(claims)


# ---- a key is for so many computers (`pcs`); drives and photos aren't counted. The website keeps the list ----
COUNT_EVERY = 7 * 24 * 3600
COUNT_RETRY = 600  # offline, or a full key someone may be making room on right now
_counting: dict = {}  # key id -> when the website was last asked, in this run


def computer_id() -> str:
    """A made-up number for this computer, the only thing the website learns about it."""
    with _lock:
        s = paths.settings()
        cid = s.get("computer_id")
        if not isinstance(cid, str) or not re.fullmatch(r"[0-9a-f]{32}", cid):
            cid = s["computer_id"] = secrets.token_hex(16)
            paths.save_settings(s)
        return cid


def _counted(claims: dict) -> dict:
    saved = paths.settings().get("licence_counted")
    row = saved.get(str(claims.get("id"))) if isinstance(saved, dict) else None
    return row if isinstance(row, dict) else {}


def _full(claims: dict) -> bool:
    """The website said this key is already on all its computers, and this isn't one of them."""
    return _counted(claims).get("full") is True


def _full_words(claims: dict) -> str:
    n = claims.get("pcs") or 2
    return f"Your key is already used on {n} computer{'' if n == 1 else 's'}. "


def count_computer(key: str, post=None) -> bool | None:
    """Tell the website this computer uses the key. None: no answer (offline), and nothing changes."""
    claims = read_key(key)
    if not claims or not site_url():
        return None
    lid = str(claims.get("id"))
    _counting[lid] = time.time()
    try:
        ok = (post or _site_post)("/api/licences/use", {"key": clean_key(key), "computer": computer_id()}).get("ok")
    except ValueError:
        return None
    if not isinstance(ok, bool):
        return None
    with _lock:
        s = paths.settings()
        saved = s.get("licence_counted")
        s["licence_counted"] = {**(saved if isinstance(saved, dict) else {}), lid: {"full": not ok, "checked": int(time.time())}}
        paths.save_settings(s)
    return ok


def _count_when_due(key: str) -> None:
    """In the background, once a week; sooner while the key is full, so making room for this computer is noticed."""
    claims = read_key(key) if key and site_url() else None
    if not claims:
        return
    row, now = _counted(claims), time.time()
    at = row.get("checked")
    at = at if isinstance(at, (int, float)) and at <= now + 60 else 0
    if now - at < (COUNT_RETRY if row.get("full") else COUNT_EVERY) or now - _counting.get(str(claims.get("id")), 0) < COUNT_RETRY:
        return
    _counting[str(claims.get("id"))] = now
    threading.Thread(target=count_computer, args=(key,), name="licence-count", daemon=True).start()


def unlocked_for(lib) -> bool:
    """May work that needs a key run on this library by itself? For what the app starts without anyone pressing a
    button (picking up AI tag files, carrying on with speech to text): `allowed` only sees requests from the page."""
    mode, _ = override()
    if mode == "on" or (mode == "auto" and not keys_required()):
        return True
    return _works(_computer_key()) or _works(drive_key(lib))


def recount_full() -> None:
    """A page that says the key is full asks again now and then."""
    key = current_key()
    claims = read_key(key) if key else None
    if claims and _full(claims):
        _count_when_due(key)


def current_key() -> str:
    """This computer's key, or the one on the open drive when this computer has none that works."""
    here = _computer_key()
    if _works(here):
        return here
    there = drive_key()
    return there if _works(there) else here or there


def shown_key() -> dict:
    """The key itself, for "Show my key" and "Copy my key": never part of `status`, so no page has it unless asked."""
    return {"key": current_key()}


def status() -> dict:
    """What this computer may do, for the page and for every POST."""
    mode, source = override()
    ready = bool(public_key())
    required = keys_required()
    key = current_key()
    claims = read_key(key) if key and ready else None
    info = None
    if claims:
        info = {k: claims.get(k) for k in ("id", "tier", "email", "role", "by", "issued", "pcs")}
        info["revoked"] = claims.get("id") in _revoked()
    problem = None
    if key and not ready:
        problem = "Saved. It will be checked once this version of Hand-Down Drive can read keys."
    elif key and not claims:
        problem = "This key doesn't work. Copy the whole key again from your keys page, from KS1 to the end."
    elif info and info["revoked"]:
        problem = REVOKED
    elif info and _full(claims):
        problem = _full_words(claims) + "You can move it here from one of them."
        info["full"] = True

    if mode == "on":
        level, why = "admin", "Everything is unlocked (admin override, from source)."
    elif info and not problem:
        level, why = "licensed", f"Hand-Down Drive {str(info['tier']).title()} key for {info['email']}."
    elif mode == "auto" and not required:
        level, why = "admin", "Everything is unlocked: this version works without a product key."
    else:
        level, why = "viewer", "Without a key you can look, search, play videos, name three family members or friends and copy the drive."
    lib = _drive_library()
    on_drive = bool(key) and drive_key() == key
    # what to ask when the app opens: for a key, or whether to keep this computer's key on the drive too.
    # Never on a copy someone was given: the key isn't theirs to put there, and looking is free.
    ask = None
    if lib is not None and ready and mode != "on" and not handed_down():
        ask = "key" if level != "licensed" else None if on_drive else "drive"
    site = site_url()
    return {
        "level": level, "unlocked": level != "viewer", "why": why,
        "override": mode, "override_source": source, "override_changeable": source != "env",
        "keys_on_sale": required, "key": info, "has_key": bool(key), "key_problem": problem,
        "buy_url": shop_link("pricing"), "how_url": shop_link("how"),
        "keys_page": f"{site}/account.html" if site else None,
        "revoked_checked": _revoked_list()[1] or None, "drive_open": lib is not None, "key_on_drive": on_drive,
        "key_on_computer": _works(_computer_key()), "ask": ask,
    }


def _free_listed(lib) -> list[str]:
    """Every name given without a key so far, also ones since corrected or taken off again."""
    try:
        return [str(n) for n in json.loads(lib.meta_get(FREE_NAMES_KEY, "[]") or "[]")]
    except (ValueError, TypeError):
        return []


def _free_list(lib, name: str) -> None:
    """Remember a name given without a key. None is ever dropped here: if the change is then turned down, the old
    name still counts, and a name nobody has any more doesn't (`_free_people`)."""
    names = _free_listed(lib)
    if name.lower() not in {n.lower() for n in names}:
        lib.meta_set(FREE_NAMES_KEY, json.dumps(names + [name]))


def _free_people(c, lib, leaving=()) -> list[str]:
    """People named without a key who still have a face the family named. A name that was corrected, or taken
    off again, gives its place back; ``leaving``: faces about to be named as someone else."""
    gone = set(leaving)
    return [n for n in _free_listed(lib) if any(r[0] not in gone for r in c.execute(
        "SELECT id FROM faces WHERE person=? COLLATE NOCASE AND person_source='user' AND status='ok'", (n,)))]


def free_names() -> dict | None:
    """How many people can still be named without a key; None when nothing is locked."""
    lib = open_library()
    if lib is None or status()["unlocked"]:
        return None
    return {"limit": FREE_NAMES, "left": max(0, FREE_NAMES - len(_free_people(lib.conn(), lib)))}


def _free_naming(path: str, body: dict) -> bool:
    """Naming faces in the free Viewer: up to FREE_NAMES people, and saying yes or no to the faces found for them."""
    lib = open_library()
    if lib is None:
        return False
    try:
        ids = [int(i) for i in body.get("face_ids") or []]
    except (TypeError, ValueError):
        return False
    if path == "/api/faces/match":  # checks the other faces after one of these changes, and only then
        from . import faces

        return faces.match_due(lib)
    c = lib.conn()
    if path == "/api/faces/name":
        name = str(body.get("name") or "").strip()
        if not ids or not name:
            return True  # changes nothing: the page is told what's missing
        named = _free_people(c, lib, ids)
        if name.lower() in {n.lower() for n in named}:
            return True
        if len(named) >= FREE_NAMES:
            return False
        _free_list(lib, name)
        return True
    mine = {n.lower() for n in _free_people(c, lib)}
    who = {str(r[0] or "").lower() for i in ids for r in c.execute("SELECT person FROM faces WHERE id=?", (i,))}
    if path != "/api/faces/confirm":  # a face nobody has named can always be taken out of a group or set aside
        return who <= mine | {""}
    return bool(who) and who <= mine


_FREE_NAMING = ("/api/faces/name", "/api/faces/confirm", "/api/faces/not", "/api/faces/ignore", "/api/faces/unknown",
                "/api/faces/stranger",
                "/api/faces/match")


def _free_rename(body: dict) -> bool:
    """Correcting the name of someone named without a key, on the People list. Only the name: birth dates,
    nicknames and joining two people need a key."""
    from . import people

    lib = open_library()
    if lib is None or body.get("add") or body.get("merge"):
        return False
    tidy = lambda k: re.sub(r"\s+", " ", str(body.get(k) or "").strip())  # noqa: E731
    name, new = tidy("name"), tidy("rename_to")
    c = lib.conn()
    if not new or name.lower() not in {n.lower() for n in _free_people(c, lib)}:
        return False
    had = c.execute("SELECT birth_date, aliases FROM people WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    if any(k in body and tidy(k) != ((had[k] if had else "") or "") for k in ("birth_date", "aliases")):
        return False
    taken = people.find(lib, new)
    if taken and taken.lower() != name.lower():
        return False
    _free_list(lib, new)
    return True


def needed(path: str) -> str:
    """What to say when a change needs a key."""
    left = free_names() if path == "/api/faces/name" else None
    if left and left["limit"] and not left["left"]:
        return FREE_NAMES_USED
    return NEEDED


def allowed(path: str, body: dict | None = None) -> bool:
    if path in FREE_POSTS or path.startswith(FREE_PREFIXES):
        return True
    looks = LOOKS_ONLY.get(path)
    if looks and isinstance(body, dict) and looks(body):
        return True
    st = status()
    if st["unlocked"]:
        if st["level"] == "licensed":  # changing something is what counts: a drive only looked at takes no place
            _count_when_due(current_key())
        return True
    if not isinstance(body, dict):
        return False
    return _free_rename(body) if path == "/api/people" else path in _FREE_NAMING and _free_naming(path, body)


NEEDED = "You need a product key to add or change things."


# ---- changes from the page ----
def save_key(key: str) -> dict:
    key = clean_key(key)
    if not key:
        raise ValueError("Paste your key first. Your keys page on our website has it.")
    if not key.startswith(PREFIX + "."):
        raise ValueError("That doesn't look like a product key. Copy the whole key from your keys page. It starts with KS1.")
    if not _KEY.fullmatch(key):
        raise ValueError("Part of the key is missing. Copy all of it from your keys page, from KS1 to the end.")
    if public_key() and not read_key(key):
        raise ValueError("This key doesn't work. Copy the whole key again from your keys page, from KS1 to the end.")
    claims = read_key(key)
    if claims and claims.get("id") in _revoked():  # never let a dead key take the place of a working one
        raise ValueError(REVOKED)
    if claims and count_computer(key) is False:
        raise ValueError(_full_words(claims) + "To move it here, type your email instead of the key.")
    with _lock:
        s = paths.settings()
        s["licence_key"] = key
        paths.save_settings(s)
    _write_drive_key(key)  # a drive that can't be written to: the page says the key is only on this computer
    refresh_revoked(background=True, force=True)  # a refunded key typed in on another computer is found out now
    return status()


# ---- unlocking with the buyer's email: the website asks the buyer, and a yes brings the key here ----
_asking: dict | None = None  # {email, mine, ask, until}: in memory only, so closing the app forgets it
_NO_SITE = "The website can't be reached right now. Check your internet connection, or paste the key instead."


def _site_post(path: str, body: dict, timeout: float = 15) -> dict:
    req = urllib.request.Request(site_url() + path, data=json.dumps(body).encode(),
                                 headers={"User-Agent": "HandDownDrive", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read(100_000))
    except urllib.error.HTTPError as e:
        try:  # the website's own words ("Did you mean ...?")
            says = str(json.loads(e.read(10_000))["error"]) if e.code in (400, 429) else ""
        except (ValueError, KeyError, TypeError, OSError):
            says = ""
        raise ValueError(says or _NO_SITE)
    except (OSError, ValueError):
        raise ValueError(_NO_SITE)
    if not isinstance(data, dict):
        raise ValueError(_NO_SITE)
    return data


def ask_buyer(email: str, mine: str = "", post=None) -> dict:
    """Ask whoever bought Hand-Down Drive to unlock this drive. ``mine``: the relative's own email, whose key it becomes."""
    global _asking
    email, mine = email.strip(), mine.strip()
    if not email:
        raise ValueError("Type the email your key was bought with or sent to.")
    if not site_url() or not public_key():
        raise ValueError(_NO_SITE)
    r = (post or _site_post)("/api/unlock/ask", {"email": email, "computer": computer_id(),
                                                  **({"mine": mine} if mine else {})})
    try:
        _asking = {"email": email, "mine": mine, "ask": str(r["ask"]), "until": time.time() + int(r["wait"])}
    except (KeyError, TypeError, ValueError):
        raise ValueError(_NO_SITE)
    return {"state": "waiting", "email": email, "mine": mine}


def ask_status(post=None) -> dict:
    """Has the buyer answered? A yes saves the key, checked like a pasted one, and unlocks."""
    global _asking
    a = _asking
    if a is None:
        return {"state": "none"}
    out = {"state": "waiting", "email": a["email"], "mine": a["mine"]}
    if time.time() > a["until"]:
        _asking = None
        return {**out, "state": "over"}
    try:
        r = (post or _site_post)("/api/unlock/check", {"email": a["email"], "ask": a["ask"]})
    except ValueError:
        return out  # offline for a moment: the page asks again
    if r.get("state") == "no":
        _asking = None
        return {**out, "state": "no"}
    if r.get("state") != "yes" or _asking is not a:  # (cancelled, or asked again, while the website was answering)
        return out
    _asking = None
    return {**out, "state": "yes", "licence": save_key(str(r.get("key") or ""))}


def ask_cancel() -> dict:
    global _asking
    _asking = None
    return {"state": "none"}


def keep_on_drive() -> dict:
    """Put the key this computer has on the open drive too."""
    key = current_key()
    if not _works(key):
        raise ValueError("Enter a key that works first.")
    if _drive_library() is None:
        raise ValueError("Open your photo drive first.")
    if not _write_drive_key(key):
        raise ValueError("The key couldn't be saved on the drive. Check that it's plugged in and isn't locked or full.")
    return status()


def remove_key() -> dict:
    """Forget the key on the open drive and on this computer."""
    if drive_key() and not _write_drive_key(""):
        raise ValueError("The key couldn't be taken off the drive. Check that it's plugged in and isn't locked, then try again.")
    with _lock:
        s = paths.settings()
        s.pop("licence_key", None)
        paths.save_settings(s)
    return status()


def set_override(mode: str) -> dict:
    if mode not in ("auto", "off"):
        raise ValueError("Select on or off.")
    with _lock:
        s = paths.settings()
        s["licence_override"] = mode
        paths.save_settings(s)
    return status()


def refresh_revoked(background: bool = False, force: bool = False, fetch=None) -> bool:
    """Fetch the website's list of taken-back key ids (at most once a week). False when nothing was asked."""
    global _refreshing
    site = site_url()
    if not site or not (current_key() or force):
        return False
    if not force and time.time() - _revoked_list()[1] < REVOKED_EVERY:
        return False

    def run():
        global _refreshing
        try:
            if fetch:
                data = fetch(site + "/api/licences/revoked")
            else:
                req = urllib.request.Request(site + "/api/licences/revoked", headers={"User-Agent": "HandDownDrive"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = json.loads(r.read(1_000_000))
            ids = [str(i) for i in (data.get("revoked") or [])][:100_000]
            with _lock:
                s = paths.settings()
                s["licence_revoked"] = {"ids": ids, "checked": int(time.time())}
                paths.save_settings(s)
        except Exception:
            pass  # offline or the site is down: the key keeps working
        finally:
            _refreshing = False

    with _lock:
        if _refreshing:
            return False
        _refreshing = True
    if background:
        threading.Thread(target=run, name="licence-revoked", daemon=True).start()
    else:
        run()
    return True
