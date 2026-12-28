"""Import from phone with the free Immich app (immich.app), beside LocalSend: it sends whole albums, however many photos are
in them, where LocalSend's picker stops at 999. It is an app for people who run a photo server at home; here this computer
is that server. Nothing of Immich itself runs or is installed on the computer, there is no account and nothing goes online:
this file answers the handful of questions the phone app asks (written from its public API description, no code of theirs).

The first choice on the import page: on while an import is on, and off again when it ends. Written against the phone app
4.0.1. An update of that app can ask for something new and stop working here; LocalSend stays beside it for that.

* **Signing in**: every phone has a sign-in of its own (phonelogins.py). The import page shows an address and a password; the password says which
  phone it is, works for one phone, and is made anew after `WRONG_MOST` wrong ones. The phone gets a long random key for it, of which this
  computer keeps only a fingerprint, so a phone stays signed in. Without it only the address check and the version are answered.
* **What is already here** (`sync/stream`): the app compares SHA-1 fingerprints and sends only what isn't on our list. The
  list (`Seen`) is in the app data folder of this computer, never on the drive, and holds no names or folders. It has what phones sent, each
  after it was read back from the drive, and every other photo on the drive that a phone may have (knownsums.py). We never say that one was deleted: on Android the app can be set to delete it from the phone too.
* **Sending** (`assets`): one file each, three at a time (fixed in the app: no setting, and nothing here can change it), answered when it is saved and checked like every other file from
  a phone (`WifiReceiver._save`). A Live Photo comes as two: the clip first (held in the staging folder), then the photo, and
  they are put side by side.
* The app doesn't say how many are coming, so the page counts up. No photo can be looked at or changed from the phone.
* **Standing still** (immichlive.py): the app sends the photos it had ready when it began and then stops without a word, however many there are left,
  until it is opened again. The line it keeps open tells us that it is on the screen all the same (`why`, "idle").

Plain http on the home network, as the phone page and LocalSend: someone on the same Wi-Fi with the right tools could read along.
"""
from __future__ import annotations

import base64
import errno
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from urllib.parse import unquote, urlparse

from . import homename, immichlive, importclock, knownsums, livephotos, metadata, paths, phonelogins, platforms
from .catalog import add_column

HTTP_PORT = 53319
VERSION = (4, 0, 1)       # the Immich we answer like: the app asks for nothing newer than this knows
MAX_JSON = 1_000_000
MAX_FIELD = 200_000


def _utc(value=None) -> str:
    """The way Immich writes a moment: in UTC, with milliseconds and a Z."""
    d = value or datetime.now(timezone.utc)
    return d.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _moment(text) -> str | None:
    try:
        d = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
        return _utc(d if d.tzinfo else d.replace(tzinfo=timezone.utc))
    except (ValueError, OverflowError, OSError):
        return None


def _device(model: str, kind: str) -> str:
    """The same names as for LocalSend and the phone page, so a phone keeps one folder and one memory."""
    model, kind = model.lower(), kind.lower()
    if kind == "ios":
        return "iPad" if model.startswith("ipad") else "iPhone"
    return "Android phone" if kind == "android" else "Phone"


def library_id(lib) -> str:
    return hashlib.sha256(f"{lib.info.get('id')}|{lib.info.get('volume_id')}".encode()).hexdigest()[:16]


class Seen:
    """What phones sent with Immich before, and which phones are signed in: `immich.sqlite` in the app data folder."""

    OPENING = threading.Lock()  # knownsums.Listing opens it at the same moment, and SQLite doesn't wait while the way it is kept (WAL) is changed

    def __init__(self):
        with self.OPENING:
            self._open()

    def _open(self) -> None:
        self.lock = threading.Lock()
        self.db = sqlite3.connect(os.path.join(paths.app_data_dir(), "immich.sqlite"), check_same_thread=False, timeout=20)
        # noted for every photo while the phone waits: a line lost with the power only means that this photo is sent and recognised again
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
            self.db.execute("CREATE TABLE IF NOT EXISTS phones (key TEXT PRIMARY KEY, device TEXT, acks TEXT, at TEXT)")
            self.db.execute("CREATE TABLE IF NOT EXISTS sums (n INTEGER PRIMARY KEY AUTOINCREMENT, lib TEXT NOT NULL,"
                            " sha1 TEXT NOT NULL, id TEXT NOT NULL, kind TEXT, taken TEXT, at TEXT, UNIQUE(lib, sha1))")
            if "drive" not in {r[1] for r in self.db.execute("PRAGMA table_info(sums)")}:  # 0: a phone sent it; else the last look at the drive that found it
                add_column(self.db, "sums", "drive INTEGER NOT NULL DEFAULT 0")
            self.db.executemany("INSERT OR IGNORE INTO meta VALUES (?, ?)", [("user", str(uuid.uuid4())), ("computer", str(uuid.uuid4()))])
        self.user, self.computer = (self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()[0] for k in ("user", "computer"))
        self.logins = phonelogins.Logins(self.db, self.lock, self.user)

    def close(self) -> None:
        with self.OPENING, self.lock:
            self.db.close()

    @staticmethod
    def _print(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def sign_in(self, device: str, login: str) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock, self.db:
            self.db.execute("INSERT INTO phones VALUES (?,?,'{}',?)", (self._print(token), device, _utc()))
        self.logins.join(self._print(token), login)
        return token

    def phone(self, token: str) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT key, device, acks FROM phones WHERE key=?", (self._print(token),)).fetchone() if token else None
        if not r:
            return None
        who = self.logins.of(r[0])
        if who is None:  # signed in before every phone had its own
            self.logins.adopt(r[0], r[1])
            who = self.logins.of(r[0])
        return {"key": r[0], "acks": json.loads(r[2]), **who} if who else None

    def sign_out(self, key: str) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM phones WHERE key=?", (key,))
            self.db.execute("DELETE FROM signed WHERE key=?", (key,))

    def save_acks(self, key: str, change) -> None:
        with self.lock, self.db:
            r = self.db.execute("SELECT acks FROM phones WHERE key=?", (key,)).fetchone()
            if r:
                self.db.execute("UPDATE phones SET acks=? WHERE key=?", (json.dumps(change(json.loads(r[0]))), key))

    @staticmethod
    def _id(lib: str, sha1: str) -> str:
        """The same on every computer: a phone that hears of a photo twice must not take it for two."""
        return str(uuid.uuid5(uuid.NAMESPACE_OID, f"{lib}|{sha1}"))

    def next_mark(self, lib: str) -> int:
        with self.lock:
            return self.db.execute("SELECT COALESCE(MAX(drive),0)+1 FROM sums WHERE lib=?", (lib,)).fetchone()[0]

    def on_drive(self, lib: str, rows: list[tuple], mark: int | None = None) -> None:
        """(fingerprint, kind, date) of photos that are on the drive, whoever brought them (knownsums.py)."""
        mark, at = mark or max(1, self.next_mark(lib) - 1), _utc()
        with self.lock, self.db:
            self.db.executemany("INSERT INTO sums(lib, sha1, id, kind, taken, at, drive) VALUES (?,?,?,?,?,?,?)"
                                " ON CONFLICT(lib, sha1) DO UPDATE SET drive=excluded.drive WHERE drive>0",
                                [(lib, s, self._id(lib, s), kind, _moment(taken), at, mark) for s, kind, taken in rows])

    def forget_others(self, lib: str, mark: int) -> None:
        """What an earlier look found and this one didn't: deleted or hidden since. No phone hears that it is here any more."""
        with self.lock, self.db:
            self.db.execute("DELETE FROM sums WHERE lib=? AND drive>0 AND drive<?", (lib, mark))

    def untold(self, lib: str, login: str) -> bool:
        """Are there photos on the drive this phone doesn't know of yet, though it asked before?"""
        with self.lock:
            r = self.db.execute("SELECT p.acks FROM phones p JOIN signed s ON s.key=p.key WHERE s.login=? ORDER BY s.n DESC LIMIT 1", (login,)).fetchone()
            said = str(json.loads(r[0]).get("SyncCompleteV1") or "").split("|") if r else []
            if len(said) != 3 or said[1] != lib:
                return False
            n = int(str(json.loads(r[0]).get("AssetV2") or "||0").split("|")[2])
            return self.db.execute("SELECT 1 FROM sums WHERE n>? AND +lib=? AND drive>0 LIMIT 1", (n, lib)).fetchone() is not None

    def add(self, lib: str, sha1: str, kind: str, taken: str | None) -> str:
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO sums(lib, sha1, id, kind, taken, at) VALUES (?,?,?,?,?,?)",
                            (lib, sha1, self._id(lib, sha1), kind, taken, _utc()))
            return self.db.execute("SELECT id FROM sums WHERE lib=? AND sha1=?", (lib, sha1)).fetchone()[0]

    def find(self, lib: str, sha1: str) -> str | None:
        with self.lock:
            r = self.db.execute("SELECT id FROM sums WHERE lib=? AND sha1=?", (lib, sha1)).fetchone()
        return r[0] if r else None

    def after(self, lib: str, n: int, most: int = 1000) -> list[tuple]:
        with self.lock:
            return self.db.execute("SELECT n, sha1, id, kind, taken, at FROM sums WHERE lib=? AND n>? ORDER BY n LIMIT ?", (lib, n, most)).fetchall()


class _Gone(OSError):
    """The phone broke off: it still has the file, and sends it again."""


class _Form:
    """Reads a multipart form as it comes in: small fields are kept, the file goes to `sink` piece by piece. Its size isn't said
    anywhere, only that of the whole form, so the end is where the boundary is."""

    PIECE = 1024 * 1024

    def __init__(self, body, boundary: bytes, going, silent: float):
        self.body, self.going, self.silent = body, going, silent
        self.end = b"\r\n--" + boundary
        self.fields, self.name = {}, None  # as far as it was read
        self.buf = bytearray(b"\r\n")  # so that the first boundary looks like the others

    def _more(self) -> None:
        since = time.time()
        while not self.body.wait(0.2):  # look up now and then: Stop, or a phone that went away without a word
            if not self.going() or time.time() - since > self.silent:
                raise _Gone
        try:
            piece = self.body.read1(self.PIECE)
        except OSError:
            raise _Gone from None
        if not piece:
            raise _Gone
        self.buf += piece

    def _until(self, mark: bytes, sink=None, most: int = MAX_FIELD) -> bytes:
        while True:
            at = self.buf.find(mark)
            if at >= 0:
                head = bytes(self.buf[:at])
                del self.buf[:at + len(mark)]
                if sink:
                    sink(head)
                    return b""
                return head
            if sink:
                sure = len(self.buf) - len(mark) + 1  # the rest may be the start of the boundary
                if sure > 0:
                    sink(bytes(self.buf[:sure]))
                    del self.buf[:sure]
            elif len(self.buf) > most:
                raise ValueError("a field is too long")
            self._more()

    def read(self, sink) -> tuple[dict, str | None]:
        """(the fields, the file's name; None without a file)"""
        fields, name = self.fields, None
        self._until(self.end)
        while True:
            while len(self.buf) < 2:
                self._more()
            if self.buf[:2] == b"--":
                return fields, name
            head = self._until(b"\r\n\r\n").decode("utf-8", "replace")
            said = re.search(r"^content-disposition:(.*)$", head, re.I | re.M)
            said = said.group(1) if said else ""
            key = re.search(r'[;\s]name="?([^";\r\n]*)"?', said)
            key = key.group(1) if key else ""
            if key == "assetData" and name is None:
                file = re.search(r'filename="((?:[^"\\]|\\.)*)"', said) or re.search(r"filename=([^;\r\n]*)", said)
                star = re.search(r"filename\*=utf-8''([^;\s]+)", said, re.I)
                name = unquote(star.group(1)) if star else re.sub(r"\\(.)", r"\1", file.group(1)).replace("%22", '"') if file else ""
                self.name = name
                self._until(self.end, sink)
            elif "filename" in said:
                self._until(self.end, lambda piece: None)  # an edit file beside the photo: the app never sends one
            else:
                fields[key] = self._until(self.end).decode("utf-8", "replace")
                if len(fields) > 50:
                    raise ValueError("too many fields")


class Immich:
    QUIET = 30          # nothing sent for this long: it is done for now (the app doesn't say so)
    HERE = 90           # a phone that asked something this long ago is still called connected
    WRONG_MOST = 10
    BATCH = 500         # so many saved: they go into the library while the rest comes in
    SLOW = 20.0         # the app hangs up after a minute without a sign of life; a long video takes longer to read back
    BEAT = 10.0
    SILENT = 120
    # A photo that is only in iCloud: the app waits five minutes for it, gives up and takes the next, so a few photos come every five
    # minutes (seen on a real import: three at 12:06, 12:11, 12:16 ...)
    ICLOUD = (285, 320)
    ICLOUD_FEW = 6
    HOME_EVERY = 1.0    # the phone knows one address: how often to try for its port while something else still has it
    CHECK_EVERY = 15.0  # does this computer still answer at that address? Nothing else would show it: the phone only says "timeout"
    CHECK_WAIT = 5.0
    LIST_WAIT = 10.0
    TELL_EVERY = 5.0
    DEAF_AFTER = 3      # missed so often in a row, with a new start in between: the page says so

    def __init__(self, rx, port: int = HTTP_PORT):
        from . import phones

        self.rx = rx
        self.seen = Seen()
        self.lib_id = library_id(rx.lib)
        self.name_host = homename.name_for(self.lib_id)  # the same on every computer that has this drive
        self.naming: homename.HomeName | None = None
        self.greeted: dict[str, tuple] = {}  # phones the drive knows by now (`phonelogins.carry`)
        phonelogins.bring(rx.lib, self.seen)
        self.codes: dict[str, dict] = {}   # password -> the phone it is for ("" for one that is new here), until that phone has used it
        self.name = ""                     # what the next new phone will be called, if somebody said
        self.password = self._code("")
        self.reached = 0.0                 # a phone opened the page with its sign-in: it is on this Wi-Fi
        self.pace: dict[str, dict] = {}    # phone -> how its photos come in (`ICLOUD`)
        self.told: set[str] = set()        # names this library knows already
        self.wrong = 0
        self.lock = threading.Lock()
        self.runs: dict[str, dict] = {}    # phone -> what it has sent since it last paused
        self.bad: dict[tuple, dict] = {}   # a file that didn't copy -> the run that counts it, until it comes again
        self.clips: dict[str, dict] = {}   # Live Photo clips waiting for their photo
        self.met = 0.0                     # a signed-in phone last asked something
        self.closed = threading.Event()
        self.links = phonelogins.Links(self.closed)
        self.live = immichlive.Live(self.closed)
        handler = type("ImmichHandler", (_Handler,), {"im": self})
        self._new_server = lambda p: phones._PhoneServer((rx.ip, p), handler)
        self.servers: list = []
        self.idle: set = set()             # connections of phones that wait between two questions
        self.home, self.port = port, 0     # the port phones were told, and the one the page shows
        self.missed = 0
        if not (self._listen(port) or self._listen(0)):  # taken: `_guard` goes on trying for it
            self.seen.close()
            raise OSError("no port for Immich")

    def _code(self, login: str) -> str:
        p = phonelogins.new_password()
        self.codes[p] = {"login": login, "used": False}
        return p

    # -- life
    def start(self) -> "Immich":
        threading.Thread(target=self._watch, daemon=True).start()
        threading.Thread(target=self._guard, daemon=True).start()
        threading.Thread(target=self.links.run, daemon=True).start()
        if not self.rx.ip.startswith("127."):
            try:
                self.naming = homename.HomeName(self.name_host, self.rx.ip).start()
            except OSError:  # the address by number works all the same
                pass
        return self

    def stop(self) -> None:
        with self.lock:
            self.closed.set()
            servers, self.servers = self.servers, []
            idle = list(self.idle)
        if self.naming:
            self.naming.stop()
        for s in servers:
            s.shutdown()
            s.server_close()
        for c in idle:  # a phone keeps its connection for the next question: it would go on asking here instead of the next import
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        # Cancel while a phone was sending: it can't say how many it still has, so the page has to hear it wasn't all of it
        over = "stopped" if self.rx.stopped_reason == "cancelled" else "finished"
        for device in list(self.runs):
            self._report(device, over)
        self.seen.close()

    def _listen(self, port: int) -> bool:
        with self.lock:
            if self.closed.is_set():
                return False
            try:
                s = self._new_server(port)
            except OSError:
                return False
            s.asked = port
            self.servers.append(s)
            self.port = s.server_address[1]
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
        return True

    def ports(self) -> set[int]:
        return {s.server_address[1] for s in list(self.servers)}

    def deaf(self) -> bool:
        return self.missed >= self.DEAF_AFTER

    def _answers(self) -> bool:
        """Asks this computer what a phone asks first, at the address phones use."""
        c = http.client.HTTPConnection(self.rx.ip, self.port, timeout=self.CHECK_WAIT)
        try:
            c.request("GET", "/api/server/ping")
            return c.getresponse().status == 200
        except (OSError, http.client.HTTPException):
            return False
        finally:
            c.close()

    def _reopen(self) -> None:
        """Stops listening at the port that doesn't answer and listens there anew. Files on their way go on."""
        with self.lock:
            old = [s for s in self.servers if s.server_address[1] == self.port]
            self.servers = [s for s in self.servers if s not in old]
        asked = old[0].asked if old else self.home
        for s in old:
            t = threading.Thread(target=s.shutdown, daemon=True)
            t.start()
            t.join(3)
            s.server_close()
        if not self._listen(asked) and asked != self.home:  # (`_guard` goes on trying for the one phones know)
            self._listen(0)

    def _guard(self) -> None:
        """Keeps this computer where phones look for it. An import that began while the last one was still closing got another port, and
        phones that were signed in ran into timeouts from then on while everything looked fine here."""
        from . import diag

        checked = time.monotonic()
        while not self.closed.wait(self.HOME_EVERY):
            try:
                if self.home and all(s.asked != self.home for s in list(self.servers)):
                    self._listen(self.home)  # the other one stays open for a phone that signed in there meanwhile
                if time.monotonic() - checked < self.CHECK_EVERY:
                    continue
                if self.rx.net_state() != "ok" or self._answers():
                    self.missed = 0
                elif not self.closed.is_set():
                    self.missed += 1
                    if self.missed == 2:
                        diag.record("Import with Immich", message="this computer didn't answer at its own address: listening anew")
                    if self.missed >= 2:
                        self._reopen()
                checked = time.monotonic()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                checked = time.monotonic()
                diag.record("Import with Immich", e)

    def _watch(self) -> None:
        from . import diag

        told = time.monotonic()
        while not self.closed.wait(1.0):
            for device, r in list(self.runs.items()):
                try:
                    self._look(device, r)
                except Exception as e:  # noqa: BLE001 - one bad look must not end them all
                    if not self.closed.is_set():
                        diag.record("Import with Immich", e)
            if time.monotonic() - told > self.TELL_EVERY:
                told = time.monotonic()
                try:
                    self._tell_apps()
                except Exception as e:  # noqa: BLE001
                    if not self.closed.is_set():
                        diag.record("Import with Immich", e)

    def _tell_apps(self) -> None:
        """The drive has photos a phone hasn't heard of, and Immich is open on it: it asks for the list again, and leaves them out from then on."""
        for login in {x.login for x in list(self.live.lines)}:
            if self.seen.untold(self.lib_id, login):
                self.live.nudge(login)

    def _look(self, device: str, r: dict) -> None:
        if r["busy"]:
            if self._moving(device):  # else it goes quiet, and the page says to open Immich again
                self._report(device, "sending")
        elif time.time() - r["at"] > (self.ICLOUD[1] + 10 if self.why(device) == "icloud" else self.QUIET):
            r["cut"] = r["cut"] or self.why(device) == "away"  # it left in between two photos: there may be more
            self._report(device, "finished")
            with self.lock:
                over = not r["busy"] and self.runs.pop(device, None) is not None
            if over:
                login = (self.pace.get(device) or {}).get("login", "")
                immichlive.note(login, f"stopped sending after {r['done']} photos, {r['failed']} didn't copy" + (", in the middle of one" if r["cut"] else ""))
                self.live.nudge(login)  # so that "Remainder" on the phone is right

    def _moving(self, device: str) -> bool:
        """Is a file of this phone being checked, or did one get something in the last seconds?"""
        rx, t = self.rx, time.time()
        with rx.lock:
            return any(a["saving"] or t - a["at"] < 3 for a in rx.active.values() if a["device"] == device)

    def _between(self, page: str, cut: bool) -> str:
        """Nothing on its way this moment, but its import isn't over: `sending` until the page above says to open Immich again
        (`stale`, `cut`). Asked photo by photo, the line in the list would jump all the time."""
        rx = self.rx
        with rx.lock:
            p = rx.phones.get(page)
            return "paused" if cut or p and rx._silent(p, time.time()) > rx.PHONE_STALE else "sending"

    def why(self, device: str) -> str:
        """Why this phone sends nothing now, if that can be told: `away` (not on this Wi-Fi any more), `icloud`, or
        `idle`: Immich is on its screen, and has stopped by itself."""
        pace = self.pace.get(device) or {}
        login, at = pace.get("login", ""), pace.get("at", 0.0)
        if self.links.away(login):
            return "away"
        if pace.get("slow"):
            return "icloud"
        still = at and time.time() - at > self.QUIET and not self._moving(device)
        return "idle" if still and self.live.open(login) > self.QUIET else ""

    def status(self) -> dict:
        with self.lock:
            runs = {d: (r["page"], r["cut"]) for d, r in self.runs.items()}
            again = {c["login"]: p for p, c in self.codes.items() if c["login"] and not c["used"]}
            password, name = self.password, self.name
        out = []
        mine = {f"{host}:{p}" for p in self.ports() | {self.home} for host in (self.rx.ip, self.name_host)}
        untold = False
        for p in self.seen.logins.all():
            ago = self.links.ago(p["id"])
            at = p.pop("address")
            run = runs.get(p["name"])
            state = ("out" if not p["signed"] else "moved" if at and at not in mine else "sending" if run and self._moving(p["name"]) else
                     "away" if self.links.away(p["id"]) else self._between(*run) if run else "here" if ago < self.HERE else "quiet")
            seen = p.pop("seen")
            untold = untold or (ago < 600 and not self.live.any(p["id"]) and self.seen.untold(self.lib_id, p["id"]))  # (an open Immich hears of it by itself)
            out.append({**p, "state": state, "why": self.why(p["name"]), "ago": None if seen is None else round(min(ago, max(0.0, time.time() - seen))),
                        **({"email": phonelogins.email(p["name"]), "password": again[p["id"]]} if p["id"] in again else {})})
        job = self.rx.listing
        st = job.ctl.status() if job else {}
        known = {"state": st.get("state", ""), "percent": round(100 * st["done"] / st["total"]) if st.get("total") else 0, "eta": st.get("eta_seconds"), "untold": untold}
        return {"url": f"http://{self.rx.ip}:{self.port}", "home_url": f"http://{self.name_host}:{self.port}" if self.naming else "", "known": known, "email": phonelogins.email(name), "password": password, "name": name,
                "met": time.time() - self.met < 30, "reached": time.time() - self.reached < 600, "deaf": self.deaf(), "phones": out}

    # -- signing in
    def sign_in(self, password: str, device: str) -> tuple[str, dict] | None:
        """The key for this phone and who it is; None when that isn't a password."""
        with self.lock:
            said = re.sub(r"[\s-]", "", password).lower()
            code = None
            for p, c in self.codes.items():
                code = c if hmac.compare_digest(said.encode(), p.encode()) else code
            if code is None:
                self.wrong += 1
                if self.wrong >= self.WRONG_MOST:  # someone is guessing
                    waiting = {c["login"] for c in self.codes.values() if c["login"] and not c["used"]}
                    self.codes, self.wrong = {}, 0
                    self.password = self._code("")
                    for login in waiting:
                        self._code(login)
                return None
            self.wrong = 0
            if not code["login"]:  # a new phone, and the next one gets another password
                code["login"] = self.seen.logins.add(self.name or device, bool(self.name))
                self.name, self.password = "", self._code("")
            code["used"] = True
            token = self.seen.sign_in(device, code["login"])
        immichlive.note(code["login"], "signed in")
        return token, self.seen.phone(token)

    def heard(self, phone: dict, ip: str, address: str = "") -> None:
        """A signed-in phone asked something: it has its key, so its password is done with."""
        self.met = time.time()
        with self.lock:
            mine = [p for p, c in self.codes.items() if c["used"] and c["login"] == phone["login"]]
        if mine and self.seen.logins.only(phone["key"], phone["login"]):
            with self.lock:
                for p in mine:
                    self.codes.pop(p, None)
        if address and address != phone["address"]:
            self.seen.logins.found(phone["login"], address)
        if self.links.heard(phone["login"], ip) > 60:
            self.seen.logins.saw(phone["login"])
        self.pace.setdefault(phone["device"], {"at": 0.0, "n": 0, "slow": False})["login"] = phone["login"]
        self.rx.hello(phone["device"])
        if self.greeted.get(phone["key"]) != (phone["device"], phone["named"]):
            first = phone["key"] not in self.greeted
            self.greeted[phone["key"]] = (phone["device"], phone["named"])
            if first:
                phonelogins.carry(self.rx.lib, self.seen, phone)
            else:  # only its name: a phone in the middle of sending doesn't wait for a busy catalog
                threading.Thread(target=self._carry, args=(phone,), daemon=True).start()
            if first and self.rx.list_known:
                self.rx.listing = self.rx.list_known(True) or self.rx.listing

    def present(self, login: str, ip: str) -> None:
        """Immich is on this phone's screen, whether it sends anything or not: the import stays on for it."""
        self.met = self.rx.last_phone = time.time()
        self.links.heard(login, ip)

    def _carry(self, phone: dict) -> None:
        phonelogins.carry(self.rx.lib, self.seen, phone)
        self.rx.lib.close()  # (this thread's own connection to the catalog)

    def rename(self, login: str, name: str) -> None:
        """`login` "" is the phone that hasn't signed in yet. Any other may be in the middle of sending: what it sent stays its own, under the new name."""
        name = phonelogins.label(name)
        if not login:
            with self.lock:
                self.name = name
        elif name:
            with self.lock:  # (no file begins or ends in between)
                old, new = self.seen.logins.rename(login, name) or ("", "")
                if old == new:
                    return
                for by_name in (self.runs, self.pace):
                    if old in by_name:
                        by_name[new] = by_name.pop(old)
                if new in self.runs:
                    self.runs[new]["device"] = new
                self.bad = {(new if who[0] == old else who[0], *who[1:]): r for who, r in self.bad.items()}
            self.rx.renamed(old, new)
            immichlive.note(login, "has another name now")

    def again(self, login: str) -> None:
        """This phone signs in once more: another address, Immich installed anew, or a new phone for the same person."""
        with self.lock:
            if any(p["id"] == login for p in self.seen.logins.all()) and not any(c["login"] == login and not c["used"] for c in self.codes.values()):
                self._code(login)

    def remove(self, login: str) -> None:
        with self.lock:
            self.codes = {p: c for p, c in self.codes.items() if c["login"] != login}
        self.links.phones.pop(login, None)
        phonelogins.drop(self.rx.lib, self.seen.logins.remove(login))

    def me(self, phone: dict) -> dict:
        return {"id": phone["user"], "email": phonelogins.email(phone["device"]), "name": phone["device"]}

    # -- what is here already
    def stream(self, phone: dict, types: list):
        """The lines of `sync/stream`: who you are, then every photo that isn't on the phone's list yet."""
        if self.rx.listing:
            self.rx.listing.folded.wait(self.LIST_WAIT)  # what is known already goes along the first time it asks
        acks = phone["acks"]
        if phonelogins.came_from_another(self.rx.lib, self.seen, phone["key"]):  # what it was told since isn't in this computer's notes
            self.seen.save_acks(phone["key"], lambda old: {"Moved": "Moved|elsewhere|0"})
            acks = {"Moved": "Moved|elsewhere|0"}
        if any(str(a).split("|")[1:2] != [self.lib_id] for a in acks.values()):
            yield {"type": "SyncResetV1", "data": {}, "ack": f"SyncResetV1|{self.lib_id}|0"}  # another drive is open now: start over
            return
        me = self.me(phone)
        user = {**me, "deletedAt": None, "hasProfileImage": False, "avatarColor": "primary", "profileChangedAt": "2026-01-01T00:00:00.000Z"}
        mine = {**user, "isAdmin": True, "oauthId": None, "pinCode": None, "quotaSizeInBytes": None, "quotaUsageInBytes": 0, "storageLabel": None}
        # (`isAdmin`: only then does the app show how full the drive is, instead of "0 bytes" of a person without a limit. There is nothing else it could do
        # with it here. The 2 has phones that heard it differently before hear it again)
        for ask, kind, n, data in (("AuthUsersV1", "AuthUserV1", 2, {**mine, "oauthId": ""}), ("AuthUsersV2", "AuthUserV2", 2, mine), ("UsersV1", "UserV1", 1, user)):
            if ask in types and acks.get(kind) != f"{kind}|{self.lib_id}|{n}":
                yield {"type": kind, "data": data, "ack": f"{kind}|{self.lib_id}|{n}"}
        if "AssetsV2" in types:
            n = int(str(acks.get("AssetV2", "||0")).split("|")[2])
            while rows := self.seen.after(self.lib_id, n):
                for n, sha1, aid, kind, taken, at in rows:
                    yield {"type": "AssetV2", "ack": f"AssetV2|{self.lib_id}|{n}", "data": {
                        "id": aid, "ownerId": me["id"], "checksum": sha1, "originalFileName": "photo", "type": "VIDEO" if kind == "video" else "IMAGE",
                        "fileCreatedAt": taken, "fileModifiedAt": taken, "localDateTime": taken, "createdAt": at, "deletedAt": None,
                        "duration": None, "width": None, "height": None, "isEdited": False, "isFavorite": False, "libraryId": None,
                        "livePhotoVideoId": None, "stackId": None, "thumbhash": None, "visibility": "timeline"}}
        yield {"type": "SyncCompleteV1", "data": {}, "ack": f"SyncCompleteV1|{self.lib_id}|0"}

    def acked(self, phone: dict, acks: list) -> None:
        said = {}
        for a in acks[:1000]:
            if re.fullmatch(r"[A-Za-z0-9]{1,40}\|[0-9a-f]{16}\|\d{1,18}", str(a)):
                said[a.split("|")[0]] = a
        self.seen.save_acks(phone["key"], lambda old: {} if "SyncResetV1" in said else {**old, **said})

    def unacked(self, phone: dict, types) -> None:
        self.seen.save_acks(phone["key"], lambda old: {k: v for k, v in old.items() if types and k not in types})

    # -- a file
    def _report(self, device: str, phase: str) -> None:
        with self.lock:
            r = self.runs.get(device)
        if r is not None:
            if phase != "sending" and r["clock"].bytes:
                importclock.keep(r["clock"].result(r["done"]))
                self.rx.timed = r["clock"].id
            self._tell(r, device, phase)

    def _tell(self, r: dict, device: str, phase: str) -> None:
        with self.lock:
            said = {"session": r["page"], "phase": phase, "open": phase == "sending", "total": r["begun"], "sent": r["done"],
                    "failed": r["failed"], "batch_total": r["begun"], "batch_done": r["done"] + r["failed"], "cut": r["cut"]}
        self.rx.phone_state(said, device)

    def _begin(self, phone: dict) -> dict:
        with self.lock:
            now = self.seen.logins.of(phone["key"])
            device = now["device"] if now else phone["device"]  # (it may have got another name just now)
            r = self.runs.setdefault(device, {"device": device, "page": f"immich-{secrets.token_hex(6)}", "begun": 0, "done": 0, "failed": 0, "busy": 0, "batch": 0, "at": 0.0, "cut": False,
                                              "clock": importclock.Clock(10 ** 9, own=True)})  # (the app doesn't say how many more there are)
            pace = self.pace.setdefault(device, {"at": 0.0, "n": 0, "slow": False, "login": ""})
            if self.ICLOUD[0] < time.time() - pace["at"] < self.ICLOUD[1]:
                pace.update(slow=pace["n"] <= self.ICLOUD_FEW, n=0, at=time.time())
            r["busy"] += 1
            r["cut"] = False
            r["at"] = time.time()
            return r

    def take(self, body, boundary: bytes, size: int | None, phone: dict):
        """Read one file into the staging folder. Returns the work that is left (checking it, putting it in its folder) as a
        function that returns the answer or raises `_Reply`; `size` is that of the whole form, if the phone said."""
        from . import phones

        rx = self.rx
        if rx.closing or rx.stop_event.is_set():
            raise phones._Reply(503, {"error": "The import on the computer is closed."})
        if size and size > phones.MAX_UPLOAD:
            raise phones._Reply(413, {"error": "This file is too big to send."})
        try:
            free = shutil.disk_usage(rx.lib.drive_root).free
        except OSError:
            free = None
        if free is None or not os.path.isdir(rx.lib.lib_dir):
            raise rx._cant_save(OSError("the photo drive is gone"), "", "")
        if free < (size or 0) + phones.SPARE_BYTES:
            raise rx._cant_save(OSError(errno.ENOSPC, "no room"), "", "")
        token = uuid.uuid4().hex
        part = os.path.join(rx.staging, f"up-{token}.part")
        run = self._begin(phone)  # (`run["device"]`: the name can change while a file is on its way, `rename`)
        with rx.lock:
            entry = {"key": token, "name": "a photo", "size": size or 0, "done": 0, "device": run["device"], "at": time.time(), "over": False, "saving": False}
            rx.active[token] = entry
        clock = run["clock"]
        importclock.begin(clock, "open")
        sha1, digest = hashlib.sha1(), phones.new_digest()
        form = _Form(body, boundary, lambda: not rx.stop_event.is_set(), self.SILENT)
        ended = False

        def end(failed: bool = False, counts: bool = True, whole: bool = False) -> None:
            nonlocal ended
            if ended:
                return
            ended = True
            importclock.end()
            phones._rm(part)
            old = None
            with self.lock:
                run["busy"] -= 1
                run["at"] = time.time()
                if counts or whole:  # the app sends what didn't copy again: only how that went counts
                    run["cut"] = False
                    who = run["device"], form.name, form.fields.get("fileCreatedAt")
                    old = self.bad.pop(who, None)
                    if old:
                        old["failed"] -= 1
                        old["begun"] -= 1
                    if failed:
                        self.bad[who] = run
                    pace = self.pace[run["device"]]
                    pace["at"], pace["n"] = time.time(), pace["n"] + 1
                    pace["slow"] = pace["slow"] and pace["n"] <= self.ICLOUD_FEW
                if counts:
                    run["begun"] += 1
                    run["failed" if failed else "done"] += 1
                    run["batch"] += 1
                    if run["batch"] >= self.BATCH:
                        run["batch"], rx.batch_waits = 0, True  # (`rx._watch` adds them while the next ones come in)
            self._report(run["device"], "sending")
            if old and old is not run:
                self._tell(old, run["device"], "finished")
            rx._let_go(token)

        try:
            os.makedirs(rx.staging, exist_ok=True)
            with open(part, "wb") as out:
                def sink(piece: bytes) -> None:
                    importclock.step("write")
                    out.write(piece)
                    importclock.step("take")
                    importclock.got(len(piece))
                    sha1.update(piece)
                    digest.update(piece)
                    rx.last_phone = rx.last_upload = entry["at"] = time.time()
                    entry["done"] += len(piece)
                    importclock.step("wait")

                fields, name = form.read(sink)
            got = entry["done"]
            name = phones.clean_name(name or "")
            if not phones.wanted(name) or metadata.kind_for(name) not in ("photo", "video"):
                raise phones._Reply(415, {"error": "Only photos and videos can be sent."})
            if not got:
                raise phones._Reply(400, {"error": "The phone sent an empty file."})
        except phones._Reply:
            end(failed=True)
            raise
        except _Gone:
            run["cut"] = True  # it has at least this one left: the page says to open Immich again
            end(counts=False)
            raise
        except OSError as e:  # the drive
            end(failed=True)
            raise rx._cant_save(e, form.name or "a photo", token) from None
        except BaseException:
            end(counts=False)
            raise
        created = phones.first_date(fields.get("fileCreatedAt"), fields.get("fileModifiedAt"))
        entry.update(name=name, size=got, key=rx._key(name, got, created), saving=True)
        sums = digest.digest(), base64.b64encode(sha1.digest()).decode()
        clip = fields.get("visibility") == "hidden" and metadata.kind_for(name) == "video"

        def finish() -> tuple[int, dict]:
            importclock.begin(clock, "writeout")  # (in a thread of its own)
            failed, counts = True, not clip
            try:
                try:  # a long video on a slow drive takes a while: by now the phone gets a sign of life meanwhile (`_Handler._upload`)
                    with open(part, "r+b") as out:
                        platforms.to_drive(out.fileno())
                except OSError as e:
                    raise rx._cant_save(e, name, token) from None
                importclock.step("readback")
                if clip:
                    held = self._hold(part, entry, sums[0])
                    failed = False
                    return 201, {"id": held, "status": "created"}
                r = rx._save(token, entry, part, sums[0], created)
                waiting = self.clips.pop(fields.get("livePhotoVideoId") or "", None)
                failed, device = False, run["device"]
                if r["outcome"] == "added" and phone["named"] and device not in self.told:
                    self.told.add(device)
                    phones.set_phone_name(rx.lib, f"wifi:{device}", device)  # (`filing.tag_phones`)
                if r.get("removed"):  # don't say it's here: the app offers to clear the phone of what is
                    raise phones._Reply(400, {"error": "Left out: this photo was deleted from the drive or hidden there before."})
                if waiting:
                    self._beside(waiting, r, created, device)
                self.seen.logins.saw(phone["login"], int(r["outcome"] == "added"))
                if r["outcome"] != "added" and r.get("path"):
                    knownsums.sent(rx.lib, r["path"], sha1.digest())
                aid = self.seen.add(self.lib_id, sums[1], metadata.kind_for(name), _moment(created))
                return (201 if r["outcome"] == "added" else 200), {"id": aid, "status": "created" if r["outcome"] == "added" else "duplicate"}
            finally:
                end(failed, counts or failed, whole=True)  # (a clip isn't a photo of its own, but one that didn't copy is told)

        importclock.end()
        return finish

    def _hold(self, part: str, entry: dict, digest: bytes) -> str:
        """The moving part of a Live Photo came first: keep it until its photo is here."""
        from . import phones

        cid = str(uuid.uuid4())
        held = os.path.join(self.rx.staging, f"clip-{cid}")
        try:
            phones.check_saved(part, entry["name"], entry["size"], digest, lambda: not self.rx.stop_event.is_set())
            os.replace(part, held)
        except Exception as e:  # noqa: BLE001 - said in plain words, details kept
            raise self.rx._cant_save(e, entry["name"], entry["key"]) from None
        with self.lock:
            self.clips[cid] = {"path": held, "name": entry["name"], "size": entry["size"], "key": entry["key"]}
            old = list(self.clips)[:-50]  # photos that never came: the phone sends both again
            gone = [self.clips.pop(k) for k in old]
        for g in gone:
            phones._rm(g["path"])
        return cid

    def _beside(self, clip: dict, photo: dict, created, device: str) -> None:
        """Put the clip next to its photo. A photo that was here already gets it only if a phone brought it (LocalSend sends
        Live Photos without their clip): nothing is added to the family's own folders."""
        from . import phones

        lib, path = self.rx.lib, photo.get("path")
        try:
            if not path or livephotos.clip_of(lib, path) or (photo["outcome"] != "added" and not self._from_phone(path)):
                return
            it = phones.Item(clip["key"], clip["name"], clip["size"], phones._iso(created), folder=f"immich-{uuid.uuid4().hex}")
            it.beside = path
            r = self.rx.placer_for(device).place(clip["path"], it, expect_size=clip["size"])
            if r["outcome"] == "added":
                phones._remember(lib, f"wifi:{device}", it, r["path"], "added")
                with self.rx.lock:
                    self.rx.unscanned += 1
        except Exception as e:  # noqa: BLE001 - the photo itself is saved, but the phone must not think the clip is too
            raise self.rx._cant_save(e, clip["name"], clip["key"]) from None
        finally:
            phones._rm(clip["path"])

    def _from_phone(self, path: str) -> bool:
        c = self.rx.lib.conn()
        return bool(c.execute("SELECT 1 FROM phone_imports WHERE path=? AND outcome='added' AND device NOT LIKE 'drive:%'", (path,)).fetchone()
                    or c.execute("SELECT 1 FROM photos p JOIN origins o ON o.photo_id=p.id JOIN phone_imports i ON i.path=o.orig_path"
                                 " WHERE p.path=? AND i.outcome='added' AND i.device NOT LIKE 'drive:%'", (path,)).fetchone())

    def room(self) -> dict:
        u = shutil.disk_usage(self.rx.lib.drive_root)
        gb = lambda n: f"{n / 1024 ** 3:.1f} GiB"  # noqa: E731
        return {"diskSize": gb(u.total), "diskSizeRaw": u.total, "diskUse": gb(u.used), "diskUseRaw": u.used, "diskAvailable": gb(u.free),
                "diskAvailableRaw": u.free, "diskUsagePercentage": round(u.used / max(1, u.total) * 100, 2)}


FEATURES = {k: False for k in ("configFile", "duplicateDetection", "email", "facialRecognition", "importFaces", "map", "oauth", "oauthAutoLaunch",
                               "ocr", "realtimeTranscoding", "reverseGeocoding", "search", "sidecar", "smartSearch", "trash")} | {"passwordLogin": True}
CONFIG = {"externalDomain": "", "isInitialized": True, "isOnboarded": True, "loginPageMessage": "", "maintenanceMode": False, "mapDarkStyleUrl": "",
          "mapLightStyleUrl": "", "minFaces": 3, "oauthButtonText": "", "publicUsers": False, "trashDays": 30, "userDeleteDelay": 7}
PREFERENCES = {"albums": {"defaultAssetOrder": "desc"}, "appriseNotifications": {"enabled": False, "albumInvite": False, "albumUpdate": False,
                                                                                     "tag": "", "urls": [], "useServerConfig": False},
               "cast": {"gCastEnabled": False}, "download": {"archiveSize": 4294967296, "includeEmbeddedVideos": False},
               "emailNotifications": {"enabled": False, "albumInvite": False, "albumUpdate": False}, "folders": {"enabled": False, "sidebarWeb": False},
               "memories": {"enabled": False, "duration": 5, "sidebarWeb": False}, "people": {"enabled": False, "sidebarWeb": False, "updateStrategy": "self"},
               "purchase": {"showSupportBadge": False, "hideBuyButtonUntil": "2099-01-01T00:00:00.000Z"}, "ratings": {"enabled": False},
               "recentlyAdded": {"sidebarWeb": False}, "sharedLinks": {"enabled": False, "sidebarWeb": False}, "tags": {"enabled": False, "sidebarWeb": False}}


class _Handler(BaseHTTPRequestHandler):
    im: Immich
    protocol_version = "HTTP/1.1"
    server_version = "Hand-Down Drive"
    sys_version = ""
    timeout = 120
    # An answer goes out as two small pieces, and the system held the second back until the phone had confirmed the first, which
    # it does with a delay: some 40 ms for every photo in which one of the app's three connections stood still
    disable_nagle_algorithm = True

    def setup(self):
        super().setup()
        self.im.idle.add(self.connection)

    def finish(self):
        self.im.idle.discard(self.connection)
        self.im.rx.lib.close()  # (this thread's own connection to the catalog)
        super().finish()

    def log_message(self, fmt, *args):
        if os.environ.get("FAMILYPHOTOS_DEBUG"):
            super().log_message(fmt, *args)

    def _json(self, status: int, data, cookies: dict | None = None) -> None:
        raw = b"" if data is None else json.dumps(data).encode()
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (cookies or {}).items():
            self.send_header("Set-Cookie", f"{k}={v}; Path=/; Max-Age={400 * 86400}; HttpOnly; SameSite=Lax")
        self.end_headers()
        self.wfile.write(raw)

    def _no(self, status: int, why: str) -> None:
        self._json(status, {"message": why, "statusCode": status})

    def _address(self, host: str = "") -> str:
        return f"{host or self.im.rx.ip}:{self.server.server_address[1]}"

    def _token(self) -> str:
        """The app keeps the key as a cookie; Immich's other tools send it in a header."""
        h = self.headers
        m = re.search(r"(?:^|;\s*)immich_access_token=([^;\s]+)", h.get("Cookie") or "")
        auth = h.get("Authorization") or ""
        return m.group(1) if m else auth[7:].strip() if auth.lower().startswith("bearer ") else h.get("x-immich-user-token") or h.get("x-api-key") or ""

    def _chunked(self) -> bool:
        return "chunked" in (self.headers.get("Transfer-Encoding") or "").lower()

    def _length(self) -> int:
        try:
            return max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            return 0

    def _data(self) -> dict:
        from .localsend import _Chunked

        n = self._length()
        if n > MAX_JSON:
            raise ValueError("too long")
        raw = _Chunked(self.rfile).read(MAX_JSON) if self._chunked() else self.rfile.read(n)
        got = json.loads(raw) if raw.strip() else {}
        if not isinstance(got, dict):
            raise ValueError("not an object")
        return got

    def do_GET(self):
        self._go("GET")

    def do_POST(self):
        self._go("POST")

    def do_PUT(self):
        self._go("PUT")

    def do_DELETE(self):
        self._go("DELETE")

    def _go(self, method: str) -> None:
        self.im.idle.discard(self.connection)
        try:
            self._reply(method)
        finally:
            self.im.idle.add(self.connection)
            if self.im.closed.is_set():
                self.close_connection = True

    def _reply(self, method: str) -> None:
        from . import diag, phones

        try:
            if (self.headers.get("Host") or "").strip().lower() not in (self._address(), self._address(self.im.name_host)):
                self.close_connection = True  # a web page that got here by a trick name
                return self._no(404, "Not found")
            path = urlparse(self.path).path.rstrip("/")
            if method == "GET" and path == "/.well-known/immich":
                return self._json(200, {"api": {"endpoint": "/api"}})
            if not path.startswith("/api/"):
                self.close_connection = True
                return self._no(404, "Not found")
            self._answer(method, path[4:])
        except phones._Reply as e:
            self.close_connection = True  # the rest of the file may not have been read
            try:
                self._no(e.status, e.body.get("error", ""))
            except OSError:
                pass
        except OSError:  # (timeouts and broken connections too)
            self.close_connection = True
        except ValueError:
            self.close_connection = True
            try:
                self._no(400, "Bad request")
            except OSError:
                pass
        except Exception as e:  # noqa: BLE001
            self.close_connection = True
            if self.im.closed.is_set():
                return
            diag.record("Import with Immich", e)
            try:
                self._no(500, "Something went wrong on the computer")
            except OSError:
                pass

    def _answer(self, method: str, route: str) -> None:
        im, ask = self.im, f"{method} {route}"
        if ask == "GET /server/ping":
            return self._json(200, {"res": "pong"})
        if ask == "GET /server/version":
            return self._json(200, {"major": VERSION[0], "minor": VERSION[1], "patch": VERSION[2], "prerelease": None, "featureLevel": 0})
        if ask == "GET /server/features":
            return self._json(200, FEATURES)
        if ask == "GET /server/config":
            return self._json(200, CONFIG)
        if ask == "GET /server/media-types":
            return self._json(200, {"image": sorted(metadata.PHOTO_EXTS), "video": sorted(metadata.VIDEO_EXTS), "sidecar": []})
        if ask == "POST /auth/login":
            device = _device(self.headers.get("deviceModel") or "", self.headers.get("deviceType") or "")
            signed = im.sign_in(str(self._data().get("password") or ""), device)
            if signed is None:
                time.sleep(0.5)
                return self._no(401, "That isn't the password the computer shows")
            token, phone = signed
            im.met = time.time()
            im.rx.hello(phone["device"])
            me = im.me(phone)
            return self._json(201, {"accessToken": token, "userId": me["id"], "userEmail": me["email"], "name": me["name"], "profileImagePath": "",
                                    "isAdmin": True, "isOnboarded": True, "shouldChangePassword": False},
                              {"immich_access_token": token, "immich_auth_type": "password", "immich_is_authenticated": "true"})
        phone = im.seen.phone(self._token())
        if phone is None:
            self.close_connection = True
            return self._no(401, "Sign in again with the password the computer shows")
        im.heard(phone, self.client_address[0], self.headers["Host"].strip().lower())
        if ask == "POST /assets":
            return self._upload(phone)
        if ask == "GET /socket.io" and "websocket" in (self.headers.get("Upgrade") or "").lower():
            return im.live.serve(self, phone["login"], lambda: im.present(phone["login"], self.client_address[0]))
        data = self._data() if method != "GET" else {}
        if ask == "POST /auth/logout":
            im.seen.sign_out(phone["key"])
            phonelogins.drop(im.rx.lib, [phone["key"]])
            return self._json(200, {"successful": True, "redirectUri": ""})
        if ask == "POST /auth/validateToken":
            return self._json(200, {"authStatus": True})
        if ask == "GET /users/me":
            t = "2026-01-01T00:00:00.000Z"
            return self._json(200, {**im.me(phone), "avatarColor": "primary", "clusterGroupId": phone["user"], "createdAt": t, "updatedAt": t, "deletedAt": None,
                                    "isAdmin": True, "license": None, "oauthId": "", "profileChangedAt": t, "profileImagePath": "", "quotaSizeInBytes": None,
                                    "quotaUsageInBytes": 0, "shouldChangePassword": False, "status": "active", "storageLabel": None})
        if ask == "GET /users/me/preferences":
            return self._json(200, PREFERENCES)
        if ask == "GET /server/storage":
            return self._json(200, im.room())
        if ask == "GET /sync/ack":
            return self._json(200, [{"type": k, "ack": v} for k, v in phone["acks"].items()])
        if ask == "POST /sync/ack":
            acks = data.get("acks")
            im.acked(phone, acks if isinstance(acks, list) else [])
            return self._json(204, None)
        if ask == "DELETE /sync/ack":
            types = data.get("types")
            im.unacked(phone, types if isinstance(types, list) else None)
            return self._json(204, None)
        if ask == "POST /sync/stream":
            if data.get("reset"):
                im.unacked(phone, None)
                phone["acks"] = {}
            types = data.get("types")
            return self._lines(im.stream(phone, types if isinstance(types, list) else []))
        if ask == "POST /assets/bulk-upload-check":  # Immich's own command line tool asks this
            out = []
            for a in [a for a in data.get("assets") or [] if isinstance(a, dict)][:5000]:
                s = str(a.get("checksum") or "")
                there = im.seen.find(im.lib_id, base64.b64encode(bytes.fromhex(s)).decode() if re.fullmatch(r"[0-9a-fA-F]{40}", s) else s)
                out.append({"id": str(a.get("id")), "action": "reject", "reason": "duplicate", "assetId": there, "isTrashed": False} if there
                           else {"id": str(a.get("id")), "action": "accept"})
            return self._json(200, {"results": out})
        self._no(404, "Not found")  # looking at photos, albums, sharing: Hand-Down Drive on the computer is for that

    def _chunk(self, raw: bytes) -> None:
        self.wfile.write(b"%x\r\n%s\r\n" % (len(raw), raw))
        self.wfile.flush()

    def _start(self, status: int, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

    def _lines(self, items) -> None:
        self._start(200, "application/jsonlines+json")
        buf = b""
        for it in items:
            buf += json.dumps(it).encode() + b"\n"
            if len(buf) > 100_000:
                self._chunk(buf)
                buf = b""
        self._chunk(buf)
        self._chunk(b"")

    def _upload(self, phone: dict) -> None:
        from . import phones
        from .localsend import _Chunked

        m = re.search(r'boundary="?([^";\s]{1,200})"?', self.headers.get("Content-Type") or "")
        n = self._length()
        if not m or not (n or self._chunked()):
            raise ValueError("not a form")
        src = _Chunked(self.rfile) if self._chunked() else self.rfile
        body = phones._Body(src, n if not self._chunked() else phones.MAX_UPLOAD, self.connection)
        finish = self.im.take(body, m.group(1).encode(), n or None, phone)
        if self._chunked() or body.left > 1000:
            self.close_connection = True  # whatever comes after the form
        else:
            while body.left and body.read(body.left):
                pass
        out: list = []

        def work():
            try:
                out.append(finish())
            except phones._Reply as e:
                out.append((e.status, {"message": e.body.get("error", ""), "statusCode": e.status}))
            except Exception as e:  # noqa: BLE001
                from . import diag

                diag.record("Import with Immich", e)
                out.append((500, {"message": "The computer couldn't save it", "statusCode": 500}))

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(self.im.SLOW)
        if not t.is_alive():
            return self._json(*out[0])
        # a long video on a slow drive: spaces in front of the answer keep the app from hanging up
        self._start(201, "application/json; charset=utf-8")
        while t.is_alive():
            self._chunk(b" ")
            t.join(self.im.BEAT)
        if out[0][0] not in (200, 201):
            self.close_connection = True  # it already heard "saved": breaking off is how it hears that it wasn't
            return
        self._chunk(json.dumps(out[0][1]).encode())
        self._chunk(b"")
