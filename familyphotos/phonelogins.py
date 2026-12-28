"""Every phone that sends with the Immich app (immich.py) has a sign-in of its own, so several phones on one Wi-Fi stay apart: each has its own
name ("Mom's phone"), folder, progress and list of what it was told is here. The sign-in decides which phone it is; what a phone calls itself
("iPhone") can't, because two of them say the same.

* `Logins` keeps them in `immich.sqlite` (app data folder of this computer, never on the drive): a name, when the phone was last here, how many it
  sent. No passwords: those are only in memory (`immich.Immich.codes`), shown on the import page until the phone has used them once.
* A phone that signed in before phones had their own sign-in gets one the first time it is heard again (`adopt`), without signing in again.
* `Links` finds out why a phone went quiet. A phone that left the Wi-Fi (mobile data, out of the house) can't tell us, but it doesn't answer on the
  network any more either, while one with Immich closed still does. Only said of a phone that did answer while it was here.
"""
from __future__ import annotations

import re
import secrets
import socket
import sqlite3
import threading
import time
import unicodedata
import uuid

LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # none that look alike
KNOCK = 62078  # open on an iPhone; any other phone answers "nothing here", which says as much


def new_password() -> str:
    return "".join(secrets.choice(LETTERS) for _ in range(8))


def label(said: str) -> str:
    """What somebody typed under "Whose phone is this?" as the name of the phone: "Mom" is "Mom's phone"."""
    s = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f/\\]", " ", str(said or ""))).strip()[:40].strip()
    if not s or re.search(r"phone|\bi?pad\b|tablet|pixel|galaxy|['’]s?\b", s, re.I):
        return s
    return f"{s}'s phone"


def email(name: str) -> str:
    """The app wants an address to sign in with. Any will do (the password says which phone it is), so it is one that is easy to type."""
    s = unicodedata.normalize("NFKD", re.sub(r"['’]s\b.*|\bphone\b", "", name, flags=re.I)).encode("ascii", "ignore").decode().lower()
    return f"{re.sub(r'[^a-z0-9]+', '', s)[:20] or 'me'}@home"


class Logins:
    """In the same file and under the same lock as `immich.Seen`."""

    def __init__(self, db: sqlite3.Connection, lock, user: str):
        self.db, self.lock, self.user = db, lock, user  # (`user`: who every phone was before each had its own sign-in)
        with lock, db:
            db.execute("CREATE TABLE IF NOT EXISTS logins (id TEXT PRIMARY KEY, name TEXT NOT NULL, named INTEGER, user TEXT NOT NULL,"
                       " sent INTEGER DEFAULT 0, seen REAL, at REAL)")
            if "address" not in {r[1] for r in db.execute("PRAGMA table_info(logins)")}:  # where the phone sends to: this computer may move
                db.execute("ALTER TABLE logins ADD COLUMN address TEXT")
            db.execute("CREATE TABLE IF NOT EXISTS signed (n INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE NOT NULL, login TEXT NOT NULL)")

    def _free(self, name: str, but: str = "") -> str:
        """Two phones never share a name, or their photos would be counted as one phone's (call with the lock held)."""
        taken = {r[0].casefold() for r in self.db.execute("SELECT name FROM logins WHERE id!=?", (but,))}
        out, n = name, 2
        while out.casefold() in taken:
            out, n = f"{name} {n}", n + 1
        return out

    def add(self, name: str, named: bool, user: str = "") -> str:
        lid = uuid.uuid4().hex
        with self.lock, self.db:
            self.db.execute("INSERT INTO logins(id, name, named, user, at) VALUES (?,?,?,?,?)",
                            (lid, self._free(name), int(named), user or str(uuid.uuid4()), time.time()))
        return lid

    def adopt(self, key: str, device: str) -> str:
        lid = self.add(device, False, self.user)
        self.join(key, lid)
        return lid

    def join(self, key: str, login: str) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO signed(key, login) VALUES (?,?)", (key, login))

    def of(self, key: str) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT l.id, l.name, l.user, l.named, l.address FROM signed s JOIN logins l ON l.id=s.login WHERE s.key=?", (key,)).fetchone()
        return {"login": r[0], "device": r[1], "user": r[2], "named": bool(r[3]), "address": r[4] or ""} if r else None

    def only(self, key: str, login: str) -> bool:
        """The newest sign-in is the phone now: whatever used this one before has to sign in again. False when `key` isn't the newest."""
        with self.lock, self.db:
            keys = [r[0] for r in self.db.execute("SELECT key FROM signed WHERE login=? ORDER BY n DESC", (login,))]
            if not keys or keys[0] != key:
                return False
            for k in keys[1:]:
                self._out(k)
            return True

    def _out(self, key: str) -> None:
        self.db.execute("DELETE FROM signed WHERE key=?", (key,))
        self.db.execute("DELETE FROM phones WHERE key=?", (key,))

    def rename(self, login: str, name: str) -> str | None:
        """The name it had, or None when there is no such phone."""
        with self.lock, self.db:
            r = self.db.execute("SELECT name FROM logins WHERE id=?", (login,)).fetchone()
            if r:
                self.db.execute("UPDATE logins SET name=?, named=1 WHERE id=?", (self._free(name, login), login))
        return r[0] if r else None

    def remove(self, login: str) -> None:
        with self.lock, self.db:
            for (k,) in self.db.execute("SELECT key FROM signed WHERE login=?", (login,)).fetchall():
                self._out(k)
            self.db.execute("DELETE FROM logins WHERE id=?", (login,))

    def saw(self, login: str, sent: int = 0) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE logins SET seen=?, sent=sent+? WHERE id=?", (time.time(), sent, login))

    def found(self, login: str, address: str) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE logins SET address=? WHERE id=?", (address, login))

    def all(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT id, name, named, sent, seen, EXISTS(SELECT 1 FROM signed s WHERE s.login=l.id), address FROM logins l ORDER BY at").fetchall()
        return [{"id": r[0], "name": r[1], "named": bool(r[2]), "sent": r[3], "seen": r[4], "signed": bool(r[5]), "address": r[6] or ""} for r in rows]


def answers(ip: str, wait: float = 4.0) -> bool:
    """Is there a device at this address of the home network? (Windows takes two seconds to hear a "nothing here".)"""
    try:
        socket.create_connection((ip, KNOCK), wait).close()
        return True
    except ConnectionRefusedError:
        return True
    except OSError:
        return False


class Links:
    EVERY = 3.0
    QUIET = 12.0     # it asked something this long ago: is it still on the Wi-Fi?
    MISSED = 3       # a sleeping phone can miss a knock or two
    FORGET = 10 * 60

    def __init__(self, closed: threading.Event):
        self.closed = closed
        self.phones: dict[str, dict] = {}  # sign-in -> where it was heard

    def heard(self, login: str, ip: str) -> float:
        """Returns how long it was silent before (a long time for a phone that wasn't here yet)."""
        t, p = time.time(), self.phones.get(login)
        if p is None or p["ip"] != ip:
            self.phones[login] = {"ip": ip, "at": t, "can": None, "missed": 0}
            return 1e9
        before, p["at"], p["missed"] = t - p["at"], t, 0
        return before

    def ago(self, login: str) -> float:
        p = self.phones.get(login)
        return time.time() - p["at"] if p else 1e9

    def away(self, login: str) -> bool:
        p = self.phones.get(login)
        return bool(p and p["can"] and p["missed"] >= self.MISSED and self.ago(login) < self.FORGET)

    def run(self) -> None:
        while not self.closed.wait(self.EVERY):
            for p in list(self.phones.values()):
                quiet = time.time() - p["at"]
                if quiet > self.FORGET or (p["can"] is not None and (quiet < self.QUIET or not p["can"])):
                    continue
                at, ok = p["at"], answers(p["ip"])
                if p["can"] is None:
                    p["can"] = ok
                elif p["at"] == at:  # nothing came from it meanwhile
                    p["missed"] = 0 if ok else p["missed"] + 1
