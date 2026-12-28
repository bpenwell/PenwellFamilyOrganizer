"""The live line the Immich phone app keeps open to its server while it is on the phone's screen (immich.py). Without an answer there the app tried
again and again, and nobody here could tell an Immich that is open but has stopped sending from one that was closed.

* **What it tells us**: the app opens this line when it opens or signs in, and closes it when it leaves the screen. So a line that is open means that Immich
  is on the screen (`open`). Together with no photos coming in, that is Immich's own standstill: it sends only the photos it had ready when it began, then
  stops without a word until somebody opens it again. The import page can say exactly that (`Immich.why`, "idle").
* **What we can tell the app** (`nudge`): that something changed here. It then asks for the list of photos that are on the drive again, so what the drive
  has isn't sent, also in the middle of sending. Nothing we could say makes it start sending again: only opening it does.
* Written from the public descriptions of WebSocket (RFC 6455) and of the Socket.IO protocol (version 5, over Engine.IO version 4): only the text messages
  the app uses, one thread for each phone, which is there anyway. The phone is known by the key it signed in with, like for everything else.

`note` keeps the last things that happened with phones, for Report problem and the app's own log: when, which phone (a number, never its name) and how many photos.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import socket
import struct
import threading
import time
import uuid
from collections import deque

EVERY = 25.0      # how often the phone is asked whether it is still there ...
WAIT = 20.0       # ... and how long it may take to say so. It is told both numbers
MOST = 1_000_000  # nothing the app says is anywhere near this long
CHANGED = '42["on_asset_update",{}]'

_notes: deque[str] = deque(maxlen=60)


def note(login: str, what: str) -> None:
    line = f"phone {login[:4] or '?'}: {what}"
    _notes.append(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}")
    logging.getLogger("familyphotos").info("Immich, %s", line)


def report_lines() -> list[str]:
    return list(_notes)


def frame(data: bytes, kind: int = 1) -> bytes:
    n = len(data)
    size = struct.pack("!B", n) if n < 126 else struct.pack("!BH", 126, n) if n < 65536 else struct.pack("!BQ", 127, n)
    return bytes([0x80 | kind]) + size + data


class _Over(Exception):
    """The line is closed, or what came over it isn't what it should be."""


class _Frames:
    """Takes apart what a phone sends, however it was cut up on the way."""

    def __init__(self):
        self.buf, self.parts = bytearray(), bytearray()

    def read(self, more: bytes) -> list[tuple[int, bytes]]:
        """The whole messages in it: (1 text, 8 closing, 9 are you there, 10 yes, what it says)."""
        self.buf += more
        out = []
        while (f := self._one()) is not None:
            last, kind, data = f
            if kind >= 8:
                out.append((kind, data))
                continue
            self.parts += data
            if len(self.parts) > MOST:
                raise _Over
            if last:
                out.append((1, bytes(self.parts)))
                self.parts.clear()
        return out

    def _one(self) -> tuple[bool, int, bytes] | None:
        b = self.buf
        if len(b) < 2:
            return None
        n, at = b[1] & 127, 2
        if n > 125:
            wide = 2 if n == 126 else 8
            if len(b) < 2 + wide:
                return None
            n, at = int.from_bytes(b[2:2 + wide], "big"), 2 + wide
        if not b[1] & 128 or n > MOST:  # a phone always masks what it says
            raise _Over
        if len(b) < at + 4 + n:
            return None
        key = bytes(b[at:at + 4])
        data = bytes(c ^ key[i & 3] for i, c in enumerate(b[at + 4:at + 4 + n]))
        first = b[0]
        del b[:at + 4 + n]
        return bool(first & 128), first & 15, data


class Line:
    """One phone's open line, from its handshake until it ends (`run`, in the thread of its connection)."""

    def __init__(self, conn: socket.socket, login: str, heard):
        self.conn, self.login, self.heard = conn, login, heard
        self.since = time.time()
        self.ready = False   # the app said hello: it listens to what we say
        self.news = threading.Event()

    def _say(self, text: str) -> None:
        self.conn.sendall(frame(text.encode()))

    def run(self, closed: threading.Event) -> None:
        self.conn.settimeout(0.5)
        frames, asked, last = _Frames(), 0.0, time.monotonic()
        try:
            self._say("0" + json.dumps({"sid": uuid.uuid4().hex, "upgrades": [], "pingInterval": int(EVERY * 1000), "pingTimeout": int(WAIT * 1000), "maxPayload": MOST}))
            while not closed.is_set():
                t = time.monotonic()
                if asked and t - asked > WAIT:
                    return  # the phone went to sleep, or left the Wi-Fi
                if not asked and t - last > EVERY:
                    self._say("2")
                    asked = t
                if self.ready and self.news.is_set():
                    self.news.clear()
                    self._say(CHANGED)
                try:
                    got = self.conn.recv(65536)
                except TimeoutError:
                    continue
                if not got:
                    return
                for kind, data in frames.read(got):
                    asked, last = 0.0, time.monotonic()
                    self.heard()
                    if kind == 8:
                        self.conn.sendall(frame(data[:2], 8))
                        return
                    if kind == 9:
                        self.conn.sendall(frame(data[:125], 10))
                    elif kind == 1 and data[:2] == b"40":
                        self.ready = True
                        self._say("40" + json.dumps({"sid": uuid.uuid4().hex}))
                    elif kind == 1 and (data[:2] == b"41" or data[:1] == b"1"):
                        return
        except (OSError, _Over):
            return


class Live:
    """The open lines of all phones, by their sign-in."""

    AGAIN = 20.0  # the list is asked for anew this often at most: with many photos it takes the phone a while

    def __init__(self, closed: threading.Event):
        self.closed = closed
        self.lock = threading.Lock()
        self.lines: list[Line] = []
        self.told: dict[str, float] = {}

    def serve(self, handler, login: str, heard) -> None:
        """Answers the handshake and stays until the line ends."""
        key = handler.headers.get("Sec-WebSocket-Key") or ""
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        handler.close_connection = True
        handler.send_response(101)
        for k, v in (("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Accept", accept)):
            handler.send_header(k, v)
        handler.end_headers()
        line = Line(handler.connection, login, heard)
        with self.lock:
            first = not any(x.login == login for x in self.lines)
            self.lines.append(line)
        if first:
            note(login, "Immich is open")
        try:
            line.run(self.closed)
        finally:
            with self.lock:
                self.lines.remove(line)
                over = not any(x.login == login for x in self.lines)
            if over:
                note(login, "Immich was closed, or the phone left")

    def open(self, login: str) -> float:
        """For how many seconds Immich has been on this phone's screen; 0 when it isn't."""
        with self.lock:
            return max((time.time() - x.since for x in self.lines if x.login == login and x.ready), default=0.0)

    def any(self, login: str | None = None) -> bool:
        """Is Immich on the screen of this phone, or of any? (`open` is 0 in the first moment too: a clock can stand still for 16 ms on Windows.)"""
        with self.lock:
            return any(x.ready for x in self.lines if login is None or x.login == login)

    def nudge(self, login: str) -> bool:
        """Has the app ask again which photos are on the drive. False when it isn't open, or was told a moment ago."""
        with self.lock:
            mine = [x for x in self.lines if x.login == login and x.ready]
            if not mine or time.time() - self.told.get(login, 0.0) < self.AGAIN:
                return False
            self.told[login] = time.time()
        for x in mine:
            x.news.set()
        return True
