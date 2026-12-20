"""Passwords (PBKDF2), readable temporary passwords and signed login tokens."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import time

ITERATIONS = 150_000
TOKEN_DAYS = 30
EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
# no 0/o, 1/l/i: temporary passwords are typed from an email
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def normalize_email(email):
    email = (email or "").strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise ValueError("That doesn't look like an email address")
    return email


def hash_password(password, iterations=ITERATIONS):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def check_password(password, stored):
    if not stored or not password:
        return False
    try:
        _, iters, salt, dk = stored.split("$")
        got = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), dk)


def temp_password():
    return "-".join("".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(3))


def check_new_password(pw):
    if not isinstance(pw, str) or len(pw) < 10:
        raise ValueError("Use at least 10 characters")
    if len(pw) > 200:
        raise ValueError("That password is too long")


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(key, email, pw_version, now=None):
    body = _b64(json.dumps({"e": email, "v": pw_version,
                            "x": int((now or time.time()) + TOKEN_DAYS * 86400)}).encode())
    sig = _b64(hmac.new(key.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(key, token, now=None):
    """Return (email, pw_version) or None. The caller checks pw_version against the account,
    so changing a password signs out every other device."""
    try:
        body, sig = token.split(".")
        want = _b64(hmac.new(key.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, want):
            return None
        data = json.loads(_unb64(body))
        if data["x"] < (now or time.time()):
            return None
        return data["e"], data["v"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
