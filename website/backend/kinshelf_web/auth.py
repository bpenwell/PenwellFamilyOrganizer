"""Emails and the signed links that open someone's keys page. There are no passwords: a link is
emailed to the address that bought or was invited, and that link is the sign-in."""
import base64
import hashlib
import hmac
import json
import re
import time

LINK_DAYS = 7
SESSION_DAYS = 30
EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


def normalize_email(email):
    email = email.strip().lower() if isinstance(email, str) else ""
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise ValueError("That doesn't look like a full email address. It should look like name@example.com.")
    return email


# Mistyped addresses that can only be a slip: the key would go nowhere, after the person has paid.
_SLIPS = {**dict.fromkeys(("gmial.com", "gmai.com", "gmal.com", "gamil.com", "gnail.com", "gmaill.com", "gmail.co", "gmail.cm",
                           "gmail.om"), "gmail.com"),
          **dict.fromkeys(("yaho.com", "yahooo.com", "yahoo.co", "yahoo.cm", "yhaoo.com"), "yahoo.com"),
          **dict.fromkeys(("hotmial.com", "hotmal.com", "hotmai.com", "hotmail.co", "hotmail.cm"), "hotmail.com"),
          **dict.fromkeys(("outlok.com", "outloook.com", "outlook.co", "outlook.cm"), "outlook.com"),
          **dict.fromkeys(("iclod.com", "icoud.com", "icloud.co", "icloud.cm"), "icloud.com")}


def slip(email):
    """The domain they most likely meant, or "" when nothing looks mistyped."""
    domain = email.partition("@")[2]
    fixed = domain[:-4] + ".com" if domain.endswith((".con", ".cmo", ".ocm")) else domain
    fixed = _SLIPS.get(fixed, fixed)
    return fixed if fixed != domain else ""


def careful_email(email, why="Your key and order emails go to this address."):
    """normalize_email for an address we're about to rely on: an obvious slip is asked about first."""
    email = normalize_email(email)
    if slip(email):
        raise ValueError(f"Did you mean {email.partition('@')[0]}@{slip(email)}? {why}")
    return email


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(key, email, version, kind="session", now=None, seconds=None):
    """kind 'link' (emailed, 7 days) or 'session' (kept by the page, 30 days). `version` is the
    account's link version: "Sign out everywhere" bumps it, which ends every older link and session.
    `seconds` sets another lifetime (the owner's numbers page)."""
    seconds = seconds or (LINK_DAYS if kind == "link" else SESSION_DAYS) * 86400
    body = _b64(json.dumps({"e": email, "v": version, "k": kind,
                            "x": int((now or time.time()) + seconds)}).encode())
    sig = _b64(hmac.new(key.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(key, token, kind="session", now=None):
    """(email, version) of a valid token of that kind, or None."""
    try:
        body, sig = token.split(".")
        want = _b64(hmac.new(key.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, want):
            return None
        data = json.loads(_unb64(body))
        if data["x"] < (now or time.time()) or data.get("k", "session") != kind:
            return None
        return data["e"], data["v"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
