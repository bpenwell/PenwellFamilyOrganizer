"""Signing in: the app opens with an email address (the family asked for this: everybody, not only new people). It's free and has no password.

The page (web/account.js) asks for the address, the website emails a link (website/backend/kinshelf_web/accounts.py), and once somebody
pressed "Yes, sign me in" on the page it opens, the app goes on by itself. The key that belongs to the address comes along.
``account`` in settings.json keeps who it is: {email, at}. It's asked once on each computer, never for each drive.

Nobody is kept from their own photos by our website or their Wi-Fi: a key that works counts as signed in, also one on the drive,
and while the website can't be reached, can't send emails or says it isn't open for this, or no email was opened in 10 minutes, the page
offers to go on and asks again next time.
Only the page waits for it. No request is refused, so a phone that is sending photos or a task under way never stops for it.
"""
from __future__ import annotations

import json
import os
import time
import urllib.request

from . import __version__, diag, licensing, paths, platforms

NO_SITE = "We can't reach our website. Check your internet connection, then try again."
NO_EMAIL_AFTER = 600  # seconds: then it may never come
_later = False  # "go on without it", until the app is closed
_trouble = False  # the website is there, but the last email couldn't go out


def required() -> bool:
    """In the finished app always; from source only when asked to (KINSHELF_SIGN_IN=1), so tests and development open straight away."""
    return bool(licensing.site_url()) and (licensing.frozen() or os.environ.get("KINSHELF_SIGN_IN") == "1")


def _saved() -> dict:
    a = paths.settings().get("account")
    return a if isinstance(a, dict) and isinstance(a.get("email"), str) and a["email"] else {}


def _change(**values) -> None:
    """Put these in settings.json; None takes one out."""
    with licensing._lock:
        s = paths.settings()
        for k, v in values.items():
            if v is None:
                s.pop(k, None)
            else:
                s[k] = v
        paths.save_settings(s)


def _asking() -> dict | None:
    """The link somebody still has to open. On disk, so closing the app to look for the email loses nothing."""
    a = paths.settings().get("account_ask")
    ok = isinstance(a, dict) and isinstance(a.get("ask"), str) and isinstance(a.get("until"), (int, float)) and a["until"] > time.time()
    return a if ok else None


def status() -> dict:
    """{need: does the page have to ask, email: who is signed in ("" for nobody), waiting: the address we emailed}"""
    email = _saved().get("email", "")
    need = not email and not _later and required() and not licensing._works(licensing.current_key())
    site = licensing.site_url()
    return {"need": need, "email": email, "waiting": (_asking() or {}).get("email", ""), "on": required(),
            "privacy_url": f"{site}/privacy" if site else None}


def can_ask(fetch=None) -> bool:
    """Is the website there, and may we ask people to sign in right now?"""
    try:
        if fetch:
            return fetch().get("open") is True
        req = urllib.request.Request(licensing.site_url() + "/api/signin", headers={"User-Agent": "HandDownDrive"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read(10_000)).get("open") is True
    except Exception:  # noqa: BLE001 - offline, blocked or broken: all the same to somebody who wants their photos
        return False


def reach(fetch=None) -> dict:
    """{open, late}: open False, or late, and the page offers to go on without signing in."""
    a = _asking()
    return {"open": not _trouble and can_ask(fetch), "late": bool(a) and time.time() - a.get("at", time.time()) > NO_EMAIL_AFTER}


def ask(email: str, tips: bool, post=None) -> dict:
    global _trouble
    email = email.strip()
    if not email:
        raise ValueError("Type your email first.")
    try:
        r = (post or licensing._site_post)("/api/signin/ask", {"email": email, "tips": tips, "system": platforms.system(), "version": __version__})
        _change(account_ask={"email": email, "ask": str(r["ask"]), "at": int((_asking() or {}).get("at") or time.time()), "until": time.time() + int(r["wait"])})
        _trouble = False
    except ValueError as e:
        _trouble = str(e) == licensing._NO_SITE
        raise ValueError(NO_SITE if str(e) == licensing._NO_SITE else str(e))
    except (KeyError, TypeError):
        raise ValueError(NO_SITE)
    return {"state": "waiting", "email": email}


def ask_status(post=None) -> dict:
    """Was the link used? Then this computer is signed in, and has the key of that address if there is one."""
    a = _asking()
    if not a:
        return {"state": "none"}
    try:
        r = (post or licensing._site_post)("/api/signin/check", {"ask": a["ask"]})
    except ValueError:
        return {"state": "waiting", "email": a["email"]}  # offline for a moment: the page asks again
    now = _asking()
    if not now or now["ask"] != a["ask"]:  # cancelled, or asked again, while the website was answering
        return {"state": "waiting", "email": now["email"]} if now else {"state": "none"}
    if r.get("state") == "yes":
        email = str(r.get("email") or a["email"])
        _change(account={"email": email, "at": int(time.time())}, account_ask=None)
        return {"state": "yes", "email": email, "key": _take_key(str(r.get("key") or ""))}
    if r.get("state") in ("no", "over"):
        _change(account_ask=None)
        return {"state": r["state"], "email": a["email"]}
    return {"state": "waiting", "email": a["email"]}


def _take_key(key: str) -> str:
    """"saved", "full" (it's on as many computers as it covers: the page offers to move it here), or "" without one."""
    if not key or licensing._works(licensing.current_key()):
        return ""
    try:
        licensing.save_key(key)
        return "saved"
    except ValueError as e:
        claims = licensing.read_key(key)
        if not claims or not licensing._full(claims):
            diag.record("Saving the key that came with signing in", e)
            return ""
        _change(licence_key=licensing.clean_key(key))  # then the key pages know it and offer to move it
        return "full"


def cancel() -> dict:
    _change(account_ask=None)
    return status()


def later() -> dict:
    """Go on without signing in. Only when it can't be done right now: the page offers it then, and this looks again."""
    global _later
    now = reach()
    if now["open"] and not now["late"]:
        raise ValueError("The website is there again. Type your email to sign in.")
    _later = True
    return status()


def sign_out() -> dict:
    global _later
    _later = False
    _change(account=None, account_ask=None)
    return status()
