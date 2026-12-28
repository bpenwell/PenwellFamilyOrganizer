"""A name for this library on the home network, so a phone finds it on whichever computer has the drive: `http://handdown-k7m.local:53319`.

The Immich app keeps one address. A number (192.168.1.20) belongs to one computer on one network; the name belongs to the drive. This answers the
question "who is handdown-k7m.local?" the way printers do (mDNS, RFC 6762): only that one name, only on the home network, nothing online.
iPhones, Macs and Windows know such names; an Android phone may not, so the number is always shown too, and the page on the phone tries the name first
(phones.login_page)."""
from __future__ import annotations

import select
import socket
import struct
import sys
import threading

GROUP, PORT = "224.0.0.251", 5353
A, ANY, NSEC, IN, FLUSH = 1, 255, 47, 1, 0x8000
TTL = 120
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"


def name_for(library_id: str) -> str:
    n, out = int(library_id, 16), ""
    for _ in range(4):
        n, i = divmod(n, len(LETTERS))
        out += LETTERS[i]
    return f"handdown-{out}.local"


def _labels(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"


def questions(data: bytes) -> list[tuple[str, int, bool]]:
    """(name, type, whether the answer may go to the asker alone). Nothing for an answer or for something broken."""
    try:
        _, flags, count = struct.unpack("!HHH", data[:6])
        if flags & 0x8000 or count > 50:
            return []
        at, out = 12, []
        for _ in range(count):
            parts, i, jumped, hops = [], at, False, 0
            while True:
                n = data[i]
                if n >= 0xC0:
                    if not jumped:
                        at = i + 2
                    jumped, hops = True, hops + 1
                    if hops > 10:
                        return []
                    i = (n & 0x3F) << 8 | data[i + 1]
                    continue
                i += 1
                if not n:
                    break
                parts.append(data[i:i + n].decode("utf-8", "replace"))
                i += n
            if not jumped:
                at = i
            kind, klass = struct.unpack("!HH", data[at:at + 4])
            at += 4
            out.append((".".join(parts).lower(), kind, bool(klass & 0x8000)))
        return out
    except (IndexError, struct.error):
        return []


def answer(name: str, ip: str, ttl: int = TTL, to: bytes = b"", kind: int = A) -> bytes:
    """`to`: the question, when an ordinary (not mDNS) resolver asked it: it wants its number and question back."""
    flush = 0 if to else FLUSH
    host = _labels(name)
    rec = host + struct.pack("!HHIH", A, IN | flush, ttl, 4) + socket.inet_aton(ip)
    # "it has no other kind of address": or a phone waits seconds for an IPv6 one
    only = host + struct.pack("!HHIH", NSEC, IN | flush, ttl, len(host) + 3) + host + bytes([0, 1, 0x40])
    if to:
        return to[:2] + struct.pack("!HHHHH", 0x8400, 1, 1, 0, 1) + host + struct.pack("!HH", kind, IN) + rec + only
    return struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 1) + rec + only


class HomeName:
    AGAIN = 60.0  # said anew now and then: a phone that was asleep, a network that was away for a moment

    def __init__(self, name: str, ip: str, port: int = PORT):
        self.name, self.ip, self.port = name, ip, port
        self.stop_event = threading.Event()
        self.sock = self._open()  # OSError: another program has the port for itself, and the number is all there is
        self.thread = threading.Thread(target=self._run, name="home-name", daemon=True)

    def _open(self) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # (the system answers for its own name at the same port)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            s.bind(("" if sys.platform == "win32" else GROUP, self.port))
            me = socket.inet_aton(self.ip)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(GROUP) + me)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, me)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        except OSError:
            s.close()
            raise
        return s

    def start(self) -> "HomeName":
        self.thread.start()
        return self

    def _say(self, ttl: int = TTL) -> None:
        try:
            self.sock.sendto(answer(self.name, self.ip, ttl), (GROUP, self.port))
        except OSError:
            pass  # no network at the moment

    def reply(self, data: bytes, who: tuple) -> tuple[bytes, tuple] | None:
        for name, kind, alone in questions(data):
            if name == self.name:
                if who[1] != self.port:
                    return answer(self.name, self.ip, 10, data, kind), who
                return answer(self.name, self.ip), who if alone else (GROUP, self.port)
        return None

    def _run(self) -> None:
        waits = [0.0, 1.0]  # said twice at the start: phones forget the computer that had the name before
        try:
            while not self.stop_event.is_set():
                self._say()
                left = waits.pop() if waits else self.AGAIN
                while left > 0 and not self.stop_event.is_set():
                    ready = select.select([self.sock], [], [], 0.5)[0]
                    if not ready:
                        left -= 0.5
                        continue
                    try:
                        data, who = self.sock.recvfrom(9000)
                    except OSError:  # Windows tells here that an earlier answer didn't arrive
                        left -= 0.1
                        continue
                    out = self.reply(data, who)
                    if out:
                        try:
                            self.sock.sendto(*out)
                        except OSError:
                            pass
            self._say(0)  # goodbye: the next computer with this drive has the name
        except (OSError, ValueError):
            pass
        finally:
            self.sock.close()

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join(2)
