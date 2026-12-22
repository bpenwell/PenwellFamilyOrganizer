"""Product keys: what this computer may do (docs/licensing.md).

The free Viewer browses, searches and plays; organizing (tagging, naming faces, fixing dates, cleaning up,
importing, moving, hiding) needs a product key. A key is the website's Ed25519-signed text

    KS1.<payload>.<signature>    signature over b"kinshelf-licence-v1\\n" + payload

(website/backend/kinshelf_web/licence.py makes them). The app checks it offline with the public key below,
so a key keeps working with no network and even if the website goes away. The key is kept in this
computer's settings.json, never on the drive: copying the drive for family hands down the photos, not the key.

Admin override ("auto", the default): while this app has no public key built in (the website isn't selling
keys yet) everything is unlocked, so the app works today exactly as before. A build that carries a public
key stops unlocking by itself. Turning the override off ("off", in Manage › Product key, settings.json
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
import sys
import threading
import time
import urllib.request

from . import paths

PREFIX = "KS1"
DOMAIN = b"kinshelf-licence-v1\n"

# The website's licence public key (64 hex characters), printed by `python website/make_licence_key.py`.
# Empty until keys go on sale; while it is empty the "auto" admin override unlocks everything.
PUBLIC_KEY_HEX = ""
# The website's address, e.g. "https://kinshelf.app" (no trailing slash). Empty: never goes online.
SITE_URL = ""

REVOKED_EVERY = 7 * 24 * 3600
OVERRIDES = ("auto", "off", "on")

# POSTs the free Viewer may make: opening and scanning a drive, the viewer's own look, jobs, updates,
# unlocking hidden photos to look at them, and this key page. Everything else changes the library and
# needs a key (a new endpoint is locked until it is added here on purpose).
FREE_POSTS = {
    "/api/open", "/api/close", "/api/drive-folder",
    "/api/library/repair",  # a damaged library is put right with or without a key (only while it's damaged)
    "/api/other-copies/close", "/api/focus", "/api/update/install",
    "/api/scan", "/api/scan/cancel", "/api/faces/cancel", "/api/view-turn",
    "/api/vault/unlock", "/api/vault/lock",
    "/api/clone/start",  # copies the drive for family: this library is only read, and copies run the free Viewer
    "/api/licence/key", "/api/licence/remove", "/api/licence/override", "/api/licence/refresh",
    "/api/phones/wifi/stop",  # like the jobs: something running can always be stopped, key or no key
}
FREE_PREFIXES = ("/api/jobs/",)
# POSTs that only look when asked to (a preview or a count, nothing saved), and change the library otherwise.
# Pages make some of these by themselves (Events looks for mixed-up events), so they never ask for a key.
LOOKS_ONLY = {
    "/api/events/regroup": lambda b: not b.get("apply"),
    "/api/claude/cleanup": lambda b: not b.get("apply"),
    "/api/ai/cleanup": lambda b: not b.get("apply"),
    "/api/merge": lambda b: bool(b.get("dry_run", True)),
}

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


def site_url() -> str:
    if not frozen():
        env = (os.environ.get("KINSHELF_SITE_URL") or "").strip()
        if env:
            return env.rstrip("/")
    return SITE_URL.rstrip("/")


handed_down = lambda: False  # noqa: E731  set by server.py: is the open library a copy someone was given?


def shop_link(anchor: str = "") -> str | None:
    """The website's page for a key or a drive, with where the visit came from; None while there is no website."""
    site = site_url()
    if not site:
        return None
    return f"{site}/?ref={'handed' if handed_down() else 'app'}" + (f"#{anchor}" if anchor else "")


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


REVOKED = ("This key no longer works: it was refunded, or the person who sent it took it back. "
           "Your photos and everything you've organized are still here.")


def _revoked() -> set:
    return set((paths.settings().get("licence_revoked") or {}).get("ids") or [])


def status() -> dict:
    """What this computer may do, for the page and for every POST."""
    s = paths.settings()
    mode, source = override()
    ready = bool(public_key())
    key = s.get("licence_key") or ""
    claims = read_key(key) if key and ready else None
    info = None
    if claims:
        info = {k: claims.get(k) for k in ("id", "tier", "email", "role", "by", "issued", "pcs")}
        info["revoked"] = claims.get("id") in _revoked()
    problem = None
    if key and not ready:
        problem = "Saved. It will be checked once this version of Hand-Down Drive can read keys."
    elif key and not claims:
        problem = "This key doesn't work. Copy it again from your email, all of it, from KS1 to the end."
    elif info and info["revoked"]:
        problem = REVOKED

    if mode == "on":
        level, why = "admin", "Everything is unlocked (admin override, from source)."
    elif info and not info["revoked"]:
        level, why = "licensed", f"Hand-Down Drive {str(info['tier']).title()} key for {info['email']}."
    elif mode == "auto" and not ready:
        level, why = "admin", "Everything is unlocked: product keys aren't on sale yet."
    else:
        level, why = "viewer", "Viewer: browse, search and play for free. Organizing needs a product key."
    site = site_url()
    checked = (s.get("licence_revoked") or {}).get("checked")
    return {
        "level": level, "unlocked": level != "viewer", "why": why,
        "override": mode, "override_source": source, "override_changeable": source != "env",
        "keys_on_sale": ready, "key": info, "has_key": bool(key), "key_problem": problem,
        "buy_url": shop_link("pricing"), "how_url": shop_link("how"),
        "keys_page": f"{site}/account.html" if site else None,
        "revoked_checked": checked,
    }


def allowed(path: str, body: dict | None = None) -> bool:
    if path in FREE_POSTS or path.startswith(FREE_PREFIXES):
        return True
    looks = LOOKS_ONLY.get(path)
    if looks and isinstance(body, dict) and looks(body):
        return True
    return status()["unlocked"]


NEEDED = "Organizing needs a product key. Looking, searching and playing stay free."


# ---- changes from the page ----
def save_key(key: str) -> dict:
    key = clean_key(key)
    if not key:
        raise ValueError("Paste your key first. It's in the email you got when you bought it.")
    if not key.startswith(PREFIX + "."):
        raise ValueError("That doesn't look like a product key. A key starts with KS1: copy all of it from your email.")
    if not _KEY.fullmatch(key):
        raise ValueError("Part of the key is missing. Copy all of it from your email, from KS1 to the end.")
    if public_key() and not read_key(key):
        raise ValueError("This key doesn't work. Copy it again from your email, all of it, from KS1 to the end.")
    claims = read_key(key)
    if claims and claims.get("id") in _revoked():  # never let a dead key take the place of a working one
        raise ValueError(REVOKED)
    with _lock:
        s = paths.settings()
        s["licence_key"] = key
        paths.save_settings(s)
    refresh_revoked(background=True)
    return status()


def remove_key() -> dict:
    with _lock:
        s = paths.settings()
        s.pop("licence_key", None)
        paths.save_settings(s)
    return status()


def set_override(mode: str) -> dict:
    if mode not in ("auto", "off"):
        raise ValueError("Pick on or off.")
    with _lock:
        s = paths.settings()
        s["licence_override"] = mode
        paths.save_settings(s)
    return status()


def refresh_revoked(background: bool = False, force: bool = False, fetch=None) -> bool:
    """Fetch the website's list of taken-back key ids (at most once a week). False when nothing was asked."""
    global _refreshing
    site = site_url()
    if not site or not (paths.settings().get("licence_key") or force):
        return False
    checked = (paths.settings().get("licence_revoked") or {}).get("checked") or 0
    if not force and time.time() - checked < REVOKED_EVERY:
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
