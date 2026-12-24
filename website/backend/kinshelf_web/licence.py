"""Licence keys: small signed texts the desktop app can check offline.

    KS1.<payload>.<signature>        both parts base64url without padding

payload is compact JSON, for example
    {"by":"","email":"ann@example.com","id":"k7m2q9xd4b","issued":"2026-12-20","pcs":2,
     "role":"owner","tier":"family","v":1}
signature is Ed25519 over b"kinshelf-licence-v1\\n" + payload, made with the private key that only
the website holds (SSM parameter <prefix>/licence-signing-key). The app keeps the public key and
needs no network, no account and no password to check a key: the site can go away and keys still work.

A key the family took back is listed at GET /api/licences/revoked; an app that is online can check
that list now and then, but nothing depends on it.
"""
import base64
import json
import secrets

from . import ed25519

PREFIX = "KS1"
DOMAIN = b"kinshelf-licence-v1\n"
_ID_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def new_id():
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(10))


def new_private_key():
    """A new random private key, as hex (what goes into the SSM parameter)."""
    return secrets.token_bytes(32).hex()


def public_key_hex(private_hex):
    return ed25519.public_key(bytes.fromhex(private_hex)).hex()


def make_key(private_hex, claims):
    payload = json.dumps({"v": 1, **claims}, separators=(",", ":"), sort_keys=True).encode()
    sig = ed25519.sign(bytes.fromhex(private_hex), DOMAIN + payload)
    return f"{PREFIX}.{_b64(payload)}.{_b64(sig)}"


def read_key(public_hex, key):
    """The claims of a genuine key, or None. Spaces and line breaks (from email) are ignored."""
    try:
        key = "".join((key or "").split())
        prefix, payload, sig = key.split(".")
        if prefix != PREFIX:
            return None
        payload, sig = _unb64(payload), _unb64(sig)
        if not ed25519.verify(bytes.fromhex(public_hex), DOMAIN + payload, sig):
            return None
        claims = json.loads(payload)
        return claims if isinstance(claims, dict) and claims.get("v") == 1 else None
    except (ValueError, TypeError):
        return None


def key_email(key):
    """The address a key was made for, read without checking the signature (for the words of an email); "" if unreadable."""
    try:
        return str(json.loads(_unb64(key.split(".")[1]))["email"])
    except (ValueError, KeyError, IndexError, TypeError):
        return ""
