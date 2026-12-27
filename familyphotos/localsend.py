"""Import from phone with the free LocalSend app (localsend.org): the one way in for every phone. It's in the
App Store (iOS 13 and newer) and on Google Play (Android 7 and newer), and it sends the original files.

Why an app and not the phone's browser: a browser copies every picked photo into its own temporary folder, may never
give that space back, and an iPhone's may hand over smaller copies instead of the originals. No web page can change
that. LocalSend cleans up after itself, and an app can be removed. (A Live Photo arrives as its still photo only.)

This is the receiving half of the LocalSend protocol v2 (github.com/localsend/protocol), nothing else of it:
* `announce`: every few seconds a small message to the home network says "Hand-Down Drive - <library> is here" with the address
  and port, so it shows under Nearby devices. The phone answers with `register`.
* `prepare-upload`: the list of picked files. The first time a phone asks, someone at the computer has to say yes
  (`answer`), unless that phone opened the phone page before (`let_in`: it scanned the code); LocalSend waits
  meanwhile. The answer names only the files that aren't in the library yet.
* `upload`: one file each, handed to `WifiReceiver.receive` like the phone page's uploads. LocalSend has a couple of
  files on their way and sends the next after each answer, so the answer comes as soon as a file has arrived; it is
  checked and put in its folder beside the next ones (finishing.py). It only counts as saved here after that, and
  the last ones aren't answered before everything is checked: LocalSend's "Finished" still means it is all on the drive.
* `cancel`: the phone gave up.

It lives and dies with a `WifiReceiver`: same staging folder, Placer, ledger, progress card, bottom bar and finish.
Plain http on the home network, as the phone page. A phone is remembered by its address, for this import only.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from . import importclock, paths, platforms

GROUP, PORT = "224.0.0.167", 53317  # where LocalSend listens for announcements
HTTP_PORT = 53318                    # ours, so LocalSend can be open on this computer too (the announcement names it)
API = "/api/localsend/v2/"
ALIAS = "Hand-Down Drive"
MAX_LIST = 8_000_000     # bytes of a file list (a few thousand photos)
MAX_FILES = 5000


def name_for(lib) -> str:
    """What the phone lists this computer as: with the library's name, because two drives can be open on two computers."""
    own = " ".join(str((lib.info or {}).get("name") or "").split())[:40].strip()
    return f"{ALIAS} - {own}" if own else ALIAS


def fingerprint() -> str:
    """How LocalSend knows a device again: one for this computer, kept in settings.json. A new one at every start would look like another
    device to a phone that has LocalSend open."""
    s = paths.settings()
    kept = s.get("localsend_id")
    if not (isinstance(kept, str) and len(kept) == 64):
        kept = s["localsend_id"] = secrets.token_hex(32)
        try:
            paths.save_settings(s)
        except OSError:
            pass  # good for this import
    return kept


class LocalSend:
    ANNOUNCE_EVERY = 3.0
    ASK_FOR = 5 * 60     # seconds a phone waits for someone to press Let it in
    QUIET = 120          # a transfer that got nothing for this long was given up without a word

    def __init__(self, rx, port: int = HTTP_PORT):
        from . import phones

        self.rx = rx
        self.name, self.fingerprint = name_for(rx.lib), fingerprint()
        self.lock = threading.Lock()
        self.saved = threading.Condition(self.lock)  # a file that arrived was checked
        self.seen = 0.0                         # a phone with LocalSend open last answered the announcement
        self.apps: set[str] = set()             # addresses whose LocalSend answered: it is installed on that phone
        self.allowed: set[str] = set()          # addresses someone said yes to, for this import
        self.ask: dict | None = None            # the phone waiting for a yes: id, who, device, ip, total, new, answer
        self.session: dict | None = None        # the transfer under way
        self.counted: dict[str, tuple[dict, str | None]] = {}  # the newest batch a file is in, and its id there, by key (`_relisted`)
        handler = type("LocalSendHandler", (_Handler,), {"ls": self})
        self.server = None
        for p in (port, 0):
            try:
                self.server = phones._PhoneServer((rx.ip, p), handler)
                break
            except OSError:
                continue
        if self.server is None:
            raise OSError("no port for LocalSend")
        self.port = self.server.server_address[1]

    # -- life
    def start(self) -> "LocalSend":
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
        threading.Thread(target=self._announce, daemon=True).start()
        return self

    def stop(self) -> None:
        with self.lock:
            if self.ask and self.ask["answer"] is None:
                self.ask["answer"] = False
        self.server.shutdown()
        self.server.server_close()

    def info(self) -> dict:
        return {"alias": self.name, "version": "2.1", "deviceModel": platforms.name(), "deviceType": "desktop",
                "fingerprint": self.fingerprint, "port": self.port, "protocol": "http", "download": False}

    def _announce(self) -> None:
        msg = json.dumps({**self.info(), "announce": True}).encode()
        while not self.rx.stop_event.is_set():
            if not self.rx.closing and not (self.rx.resting() and self.session is None):
                try:
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.rx.ip))
                        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
                        s.sendto(msg, (GROUP, PORT))
                except OSError:
                    pass  # no network at the moment: the page says so
            self._expire()
            self.rx.stop_event.wait(self.ANNOUNCE_EVERY)

    def _expire(self) -> None:
        with self.lock:
            s = self.session
            if not s or s["busy"] or time.time() - s["at"] < self.QUIET:
                return
            self.session, s["over"] = None, True
            over = all(f["done"] or f["failed"] for f in s["files"].values())
        self._report(s, "finished" if over else "stopped")

    def status(self) -> dict:
        with self.lock:
            a = self.ask
            return {"port": self.port, "name": self.name, "nearby": time.time() - self.seen < 15,
                    "ask": {**{k: a[k] for k in ("id", "who", "device", "total", "new", "removed")}, "other": a.get("other", 0)} if a and a["answer"] is None else None}

    def answer(self, ask_id: str, yes: bool) -> bool:
        with self.lock:
            if not self.ask or self.ask["id"] != ask_id or self.ask["answer"] is not None:
                return False
            self.ask["answer"] = bool(yes)
            return True

    def met(self, ip: str) -> None:
        with self.lock:
            self.seen = time.time()
            self.apps.add(ip)

    def has_app(self, ip: str) -> bool:
        """Has LocalSend been open on this phone during this import? A web page can't see which apps a phone has, so
        the phone page asks here."""
        with self.lock:
            return ip in self.apps

    def let_in(self, ip: str) -> None:
        with self.lock:
            self.allowed.add(ip)

    # -- a transfer
    def prepare(self, data: dict, ip: str, gone) -> tuple[int, dict | None]:
        """The picked files. `gone()` tells whether the phone stopped waiting."""
        from .phones import clean_name

        info, files = data.get("info"), data.get("files")
        if not isinstance(info, dict) or not isinstance(files, dict) or not files or len(files) > MAX_FILES:
            return 400, {"message": "Invalid body"}
        listed = []
        for fid, f in files.items():
            if not isinstance(f, dict):
                return 400, {"message": "Invalid body"}
            meta = f.get("metadata") if isinstance(f.get("metadata"), dict) else {}
            try:
                size = int(f.get("size") or 0)
            except (TypeError, ValueError):
                return 400, {"message": "Invalid body"}
            listed.append({"id": str(fid), "name": clean_name(str(f.get("fileName") or "")), "size": size, "modified": meta.get("modified")})
            listed[-1]["key"] = self.rx._key(listed[-1]["name"], size, meta.get("modified"))
        self.rx.finishing.wait(30)  # picked again right after: what arrived before counts as here
        with self.lock:
            if self.rx.closing or self.rx.stop_event.is_set():
                return 403, {"message": "Import from phone is closed on the computer"}
            # the same phone starts its next batch: the one before is over, also when some of it didn't make it
            before = self.session
            if before and before["ip"] == ip and not before["busy"]:
                self.session = None
            else:
                before = None
            if self.session or (self.ask and self.ask["answer"] is None):
                return 409, {"message": "Another phone is sending"}
            ask = self.ask = {"id": secrets.token_urlsafe(8), "who": str(info.get("alias") or "A phone")[:60],
                              "device": _device(info), "ip": ip, "total": len(listed), "new": None, "removed": 0, "answer": None}
        if before:
            self._report(before, "finished" if all(f["done"] or f["failed"] for f in before["files"].values()) else "stopped")
        self.met(ip)
        self.rx.hello(ask["device"])
        try:
            seen = self.rx.check(listed, ask["device"])
        except Exception:
            with self.lock:
                self.ask = None
            raise
        want = [f for f, s in zip(listed, seen) if s["ok"] and not s["have"]]
        with self.lock:
            ask["other"] = sum(not x["ok"] for x in seen)  # not a photo or video: it stays on the phone, and nobody says it's here
            ask["new"], ask["removed"] = len(want), sum(1 for x in seen if x["ok"] and x["have"] and x["removed"])
            if ip in self.allowed and ask["answer"] is None:
                ask["answer"] = True
        self.rx._sync_job()  # the bottom bar says someone is waiting, on every page
        end = time.time() + self.ASK_FOR
        while ask["answer"] is None and time.time() < end and not gone():
            self.rx.last_phone = time.time()
            time.sleep(0.2)
        with self.lock:
            self.ask = None
            if not ask["answer"]:
                return 403, {"message": "Not let in on the computer"}
            self.allowed.add(ip)
            t = time.time()
            s = {"id": secrets.token_urlsafe(16), "ip": ip, "device": ask["device"], "at": t, "busy": 0, "behind": 0, "telling": 0, "over": False,
                 "clock": importclock.Clock(len(want)), "page": f"localsend-{secrets.token_hex(6)}",
                 "files": {f["id"]: {**f, "token": secrets.token_urlsafe(16), "begun": False, "arrived": False, "done": False, "failed": False}
                           for f in want},
                 # what wasn't asked for, by key, and why not: skipped, removed, have, or the batch of this import that saved it
                 "rest": {f["key"]: "skipped" if not x["ok"] else "removed" if x["removed"] else "have"
                          for f, x in zip(listed, seen) if not x["ok"] or x["have"]},
                 "phase": "sending"}
            earlier = self._relisted(s)
            if want:
                self.session = s
        for b in earlier:
            self._tell(b, b["phase"])
        self._report(s, "sending" if want else "finished")
        if not want:
            return 204, None
        return 200, {"sessionId": s["id"], "files": {f["id"]: f["token"] for f in s["files"].values()}}

    def _relisted(self, s: dict) -> list[dict]:
        """The phone sends a group again, because some of it didn't copy or just to be sure. Each photo counts once: a saved
        one in the batch that saved it (`rest` then names that batch, for the page to take it off), and any other in the
        newest batch it is in. Returns the earlier batches that changed (call with the lock held)."""
        changed: dict[str, dict] = {}
        for key, fid in [(f["key"], f["id"]) for f in s["files"].values()] + [(k, None) for k in s["rest"]]:
            old, was = self.counted.get(key, (s, None))
            self.counted[key] = s, fid
            if old is s:
                continue
            saver = None
            if was is None:
                why = old["rest"].pop(key, "")
                saver = why if why.startswith("localsend-") else None
            elif old["files"][was]["done"]:
                saver = old["page"]
            else:
                del old["files"][was]
            if saver != old["page"]:
                changed[old["page"]] = old
            if saver and s["rest"].get(key) == "have":
                s["rest"][key] = saver
        for old in changed.values():
            if old["phase"] == "stopped" and all(f["done"] for f in old["files"].values()):
                old["phase"] = "finished"  # the rest of it is in this batch now
        return list(changed.values())

    def _report(self, s: dict, phase: str) -> None:
        with self.lock:
            if phase == "sending" and s["over"]:
                phase = "stopped"  # cancelled while the last ones were still being checked
            s["phase"] = phase
            done = sum(f["done"] for f in s["files"].values())
        if phase != "sending" and s["files"] and s["clock"].bytes:
            importclock.keep(s["clock"].result(done))
            self.rx.timed = s["clock"].id
        self._tell(s, phase)

    def _tell(self, s: dict, phase: str) -> None:
        """What the phone page would say about itself: the same card, bottom bar and finish screen follow from it."""
        with self.lock:
            fs = s["files"].values()  # (asked several times for every file: nothing here may be slow)
            going = {a["key"]: a["done"] for a in list(self.rx.active.values())}
            size = sum(f["size"] for f in fs)
            sent = sum(f["size"] if f["done"] else going.get(f["key"], 0) for f in fs)
            done, failed, files = sum(f["done"] for f in fs), sum(f["failed"] for f in fs), len(fs)
            rest = Counter(s["rest"].values())
        self.rx.phone_state({"session": s["page"], "phase": phase, "total": files + rest.total(), "have": rest.total() - rest["skipped"], "removed": rest["removed"],
                             "skipped": rest["skipped"], "sent": done, "failed": failed if phase != "stopped" else 0,
                             "unsent": files - done if phase == "stopped" else 0,
                             "bytes_total": size, "bytes_sent": sent, "batch_total": files, "batch_done": done + failed,
                             "batch_bytes": size, "batch_bytes_sent": sent}, s["device"], {k: n for k, n in rest.items() if k.startswith("localsend-")})

    def find(self, sid: str, ip: str) -> dict | None:
        with self.lock:
            s = self.session
            return s if s and s["ip"] == ip and hmac.compare_digest(s["id"].encode(), sid.encode()) else None

    def upload(self, s: dict, fid: str, token: str, body) -> tuple[int, dict | None]:
        f = s["files"].get(fid)
        if f is None or not hmac.compare_digest(f["token"].encode(), token.encode()):
            return 403, {"message": "Invalid token"}
        with self.lock:
            if f["done"] or f["arrived"]:
                return 200, None
            s["busy"] += 1
            f["begun"], f["failed"] = True, False
            unbegun = sum(not x["begun"] for x in s["files"].values())
        importclock.begin(s["clock"], "open")
        s["clock"].unbegun = unbegun  # after: until now the phone still had this one to send
        from . import phones

        over = threading.Event()

        def tell():  # the phone doesn't say how far it is: count what arrives
            while not over.wait(1.0):
                self._report(s, "sending")

        answer: list[tuple[int, dict | None]] = []

        def ended(e: Exception | None) -> None:
            """It is on the drive and checked, or it isn't going to be."""
            if e is None:
                got = 200, None
            elif isinstance(e, phones._Reply):
                got = e.status, {"message": e.body.get("error", "")}
            else:
                got = 500, {"message": "The computer couldn't save it"}
            with self.lock:
                answer.append(got)
                f["done"], f["failed"] = e is None, e is not None
                s["behind"] -= f["arrived"]
                s["telling"] += 1
                f["arrived"] = False
                s["busy"] -= 1
                s["at"] = time.time()
                last = all(x["done"] or x["failed"] for x in s["files"].values()) and not s["busy"]
                good = all(x["done"] for x in s["files"].values())
                if good and last and self.session is s:
                    self.session = None
            # with failed ones the transfer stays open for a while: LocalSend can try those again
            try:
                self._report(s, "finished" if good and last else "done" if last else "sending")
            finally:
                with self.lock:
                    s["telling"] -= 1
                    self.saved.notify_all()

        def arrived() -> None:
            with self.lock:
                f["arrived"] = True
                s["behind"] += 1
            self._report(s, "sending")

        threading.Thread(target=tell, daemon=True).start()
        try:
            self.rx.receive(body, f["size"], f["name"], f["size"], 0, f["modified"], s["device"], later=ended, arrived=arrived)
        except Exception as e:
            ended(e)
            if not isinstance(e, phones._Reply):
                importclock.end()
                raise
        finally:
            over.set()
            importclock.step("tail")
        with self.lock:
            # is there more to come? Then on with it. If not, the phone hears "Finished" only once all of it is checked and the page says so too
            while (not answer or s["behind"] or s["telling"]) and not s["over"] and all(x["begun"] for x in s["files"].values()):
                self.saved.wait(1.0)
            importclock.end()
            return answer[0] if answer else (200, None)

    def cancel(self, s: dict) -> None:
        with self.lock:
            if self.session is s:
                self.session = None
            s["over"] = True
        self._report(s, "stopped")


def _device(info: dict) -> str:
    """The same names as for the phone page (`device_from_agent`), so a phone keeps one folder and one memory.
    LocalSend says "iPhone" or "iPad" on those, and the maker ("Samsung", "Google") or nothing on Android."""
    model = str(info.get("deviceModel") or "").lower()
    for name in ("iPhone", "iPad"):
        if name.lower() in model:
            return name
    if "ipod" in model:
        return "iPhone"
    return "Android phone" if str(info.get("deviceType") or "").lower() == "mobile" else "Phone"


class _Chunked:
    """Reads a body sent in chunks (LocalSend streams files without saying their length up front)."""

    def __init__(self, rfile):
        self.rfile, self.left, self.over = rfile, 0, False
        self.dry = False  # the last read emptied rfile's own buffer (`_Body.wait`)

    def _next(self) -> None:
        if self.left or self.over:
            return
        line = self.rfile.readline(100).strip() or self.rfile.readline(100).strip()  # (the line end after a chunk)
        try:
            self.left = int(line.split(b";")[0], 16)
        except ValueError:
            raise OSError("the phone went away") from None
        if self.left < 0:
            raise OSError("bad chunk")
        if not self.left:
            self.over = True
            while self.rfile.readline(1000).strip():
                pass

    def peek(self, n: int) -> bytes:
        return self.rfile.peek(n)

    def read1(self, n: int) -> bytes:
        self._next()
        most = min(n, self.left)
        buf = self.rfile.read1(most) if most else b""
        self.dry = len(buf) < most  # not at the end of a chunk: the next one may be in the buffer already
        self.left -= len(buf)
        return buf

    def read(self, n: int) -> bytes:
        out = b""
        while len(out) < n:
            buf = self.read1(n - len(out))
            if not buf:
                break
            out += buf
        return out


class _Handler(BaseHTTPRequestHandler):
    ls: LocalSend
    protocol_version = "HTTP/1.1"
    server_version = "Hand-Down Drive"
    sys_version = ""
    timeout = 120
    disable_nagle_algorithm = True  # see `immich._Handler`

    def log_message(self, fmt, *args):
        if os.environ.get("FAMILYPHOTOS_DEBUG"):
            super().log_message(fmt, *args)

    def _json(self, status: int, data) -> None:
        body = b"" if data is None else json.dumps(data).encode()
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")  # said out loud: else the phone sends its next file into a closed one
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self, status: int, data) -> None:
        """No to a file that is still coming. Closing with some of it unread makes Windows break the connection off, and the phone may never
        see the answer: so read on for a moment first (as `phones._PhoneHandler._drain`)."""
        self.close_connection = True
        self._json(status, data)
        self.wfile.flush()
        try:
            left = int(self.headers.get("Content-Length") or 0) or float("inf")
        except ValueError:
            left = float("inf")
        end = time.time() + 2
        self.connection.settimeout(0.5)
        while left > 0 and time.time() < end:
            got = len(self.rfile.read1(int(min(left, 1 << 20))))
            if not got:
                return
            left -= got

    def _gone(self) -> bool:
        """Has the phone hung up while it was waiting for an answer?"""
        self.connection.settimeout(0)
        try:
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            return True
        finally:
            self.connection.settimeout(self.timeout)

    def _body(self, most: int) -> bytes | None:
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            raw = _Chunked(self.rfile).read(most + 1)
        else:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if n < 0 or n > most:
                return None
            raw = self.rfile.read(n)
        return raw if len(raw) <= most else None

    def do_GET(self):
        if urlparse(self.path).path == API + "info":
            return self._json(200, self.ls.info())
        self.close_connection = True
        self._json(404, {"message": "Not found"})

    def do_POST(self):
        from . import diag, phones

        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        ls, ip, route = self.ls, self.client_address[0], u.path[len(API):] if u.path.startswith(API) else ""
        try:
            if route in ("register", "prepare-upload"):
                raw = self._body(20_000 if route == "register" else MAX_LIST)
                try:
                    data = json.loads(raw) if raw else None
                except ValueError:
                    data = None
                if not isinstance(data, dict):
                    self.close_connection = True
                    return self._json(400, {"message": "Invalid body"})
                if route == "register":
                    if data.get("fingerprint") != ls.fingerprint:
                        ls.met(ip)
                    return self._json(200, ls.info())
                return self._json(*ls.prepare(data, ip, self._gone))
            s = ls.find(q.get("sessionId", ""), ip) if route in ("upload", "cancel") else None
            if route == "cancel":
                self._body(20_000)
                if s:
                    ls.cancel(s)
                return self._json(200, None)
            if route == "upload":
                if s is None:
                    return self._refuse(403, {"message": "Invalid session"})
                chunked = "chunked" in (self.headers.get("Transfer-Encoding") or "").lower()
                size = (s["files"].get(q.get("fileId", "")) or {}).get("size", 0)
                if not chunked and int(self.headers.get("Content-Length") or -1) != size:
                    return self._refuse(400, {"message": "That file's size doesn't add up"})
                src = _Chunked(self.rfile) if chunked else self.rfile
                body = phones._Body(src, size, self.connection)
                status, data = ls.upload(s, q.get("fileId", ""), q.get("token", ""), body)
                if status != 200:
                    return self._refuse(status, data)
                if body.left:
                    self.close_connection = True
                elif chunked:
                    src._next()  # the closing chunk, so the connection can carry the next file
                return self._json(status, data)
            self.close_connection = True
            self._json(404, {"message": "Not found"})
        except OSError:  # (timeouts and broken connections too)
            self.close_connection = True
        except Exception as e:  # noqa: BLE001
            self.close_connection = True
            diag.record("Import with LocalSend", e)
            try:
                self._json(500, {"message": "Something went wrong on the computer"})
            except OSError:
                pass
