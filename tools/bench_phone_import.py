"""Time an import from a phone: what LocalSend sends in, over a made-up Wi-Fi, onto a made-up drive.

    python tools/bench_phone_import.py [--files 200] [--wifi 40] [--drive usb-disk] [--lanes 2] [--library 100000]
        [--photos FOLDER] [--limit 50] [--gap 300] [--app immich]

The sender runs in its own process and does what LocalSend does: a fixed number of files on their way at once
(`--lanes`; the phone decides that, the app can't), the next one only after the computer answered the last. The Wi-Fi is
a shared limit in MB/s plus a few ms for every answer. The drive is this computer's own, slowed down with waits (one
thing at a time, as a disk does): the numbers compare two versions of the app, they aren't those of a real phone and disk.
`--photos` sends real pictures from a folder (each made different by a few bytes at its end) and goes on until they are in the
library with their previews, as the app does (the scan starts when the batch is in). `--gap` has the phone think for that many
ms before each file. `--app immich` sends them the way the Immich app does: a form for each file, three at a time. Prints the time until the phone was done, until everything was checked and in place, and how much of the Wi-Fi was used.
"""
from __future__ import annotations

import argparse
import http.client
import io
import json
import os
import random
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# wait before each write-out or read-back (ms), and MB/s
DRIVES = {"none": None, "ssd": (1, 400), "usb-disk": (15, 110), "usb-stick": (30, 25)}


def _files(n: int, videos: int) -> list[tuple[str, int]]:
    rnd = random.Random(1)
    out = [(f"IMG_{i:04d}.HEIC", rnd.randint(1_200_000, 4_500_000)) for i in range(n)]
    for i in range(videos):
        out.insert(rnd.randrange(len(out)), (f"IMG_{9000 + i}.MOV", rnd.randint(40_000_000, 90_000_000)))
    return out


TAIL = 16  # a "free" box at the end of a HEIC, different for each


def _sizes(a, pics: list[bytes]) -> list[tuple[str, int]]:
    if not pics:
        return _files(a.files, a.videos)
    return [(f"IMG_{i:04d}.HEIC", len(pics[i % len(pics)]) + TAIL) for i in range(a.files)]


def _pictures(folder: str, n: int) -> list[bytes]:
    names = sorted(os.listdir(folder))
    out = []
    for name in names[:n]:
        with open(os.path.join(folder, name), "rb") as f:
            out.append(f.read())
    return out


def _immich(a) -> tuple[dict, str]:
    """Sign in as the Immich app does: what every upload carries, and the boundary of its forms."""
    c = http.client.HTTPConnection("127.0.0.1", a.port, timeout=600)
    c.request("POST", "/api/auth/login", json.dumps({"email": "me@home", "password": a.password}),
              {"Content-Type": "application/json", "deviceModel": "iPhone", "deviceType": "iOS"})
    key = json.loads(c.getresponse().read())["accessToken"]
    mark = "dart-http-boundary-bench"
    return {"Cookie": f"immich_access_token={key}", "Content-Type": f"multipart/form-data; boundary={mark}"}, mark


def _form(mark: str, name: str) -> tuple[bytes, bytes]:
    """What goes before and after a file."""
    when = "2025-03-04T05:06:07.000Z"
    fields = {"fileCreatedAt": when, "fileModifiedAt": when, "isFavorite": "false"}
    out = "".join(f'--{mark}\r\ncontent-disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in fields.items())
    out += f'--{mark}\r\ncontent-type: application/octet-stream\r\ncontent-disposition: form-data; name="assetData"; filename="{name}"\r\n\r\n'
    return out.encode(), f"\r\n--{mark}--\r\n".encode()


def send(a) -> None:
    """The phone (its own process)."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (640, 480), (90, 120, 60)).save(buf, "JPEG")
    head, noise = buf.getvalue(), os.urandom(8_000_000)
    pics = _pictures(a.photos, a.files) if a.photos else []
    todo = [{"id": f"f{i}", "fileName": n, "size": s, "metadata": {"modified": "2025-03-04T05:06:07Z"}}
            for i, (n, s) in enumerate(_sizes(a, pics))]
    info = {"alias": "Bench", "version": "2.1", "deviceModel": "iPhone", "deviceType": "mobile", "fingerprint": "x"}
    api = "/api/localsend/v2/"
    if a.app == "immich":
        headers, mark = _immich(a)
    c = http.client.HTTPConnection("127.0.0.1", a.port, timeout=600)
    if a.app == "localsend":
        c.request("POST", api + "prepare-upload", json.dumps({"info": info, "files": {f["id"]: f for f in todo}}),
                  {"Content-Type": "application/json"})
        got = json.loads(c.getresponse().read())
    lock, free, waited, bad = threading.Lock(), [time.perf_counter()], [], []

    def air(n: int) -> None:  # the one Wi-Fi all files share
        with lock:
            free[0] = max(free[0], time.perf_counter()) + n / (a.wifi * 1e6)
            until = free[0]
        time.sleep(max(0.0, until - time.perf_counter()))

    def lane() -> None:
        conn = http.client.HTTPConnection("127.0.0.1", a.port, timeout=600)
        while True:
            with lock:
                if not todo:
                    return
                f = todo.pop(0)
            body, left, at = head + f["id"].encode(), f["size"], random.Random(f["id"]).randrange(1_000_000)
            if a.app == "immich":
                before, after = _form(mark, f["fileName"])
                conn.putrequest("POST", "/api/assets")
                for k, v in headers.items():
                    conn.putheader(k, v)
                conn.putheader("Content-Length", str(len(before) + left + len(after)))
                conn.endheaders()
                conn.send(before)
            else:
                conn.putrequest("POST", f"{api}upload?sessionId={got['sessionId']}&fileId={f['id']}&token={got['files'][f['id']]}")
                conn.putheader("Content-Length", str(left))
                conn.endheaders()
            whole = pics[int(f["id"][1:]) % len(pics)] + (TAIL).to_bytes(4, "big") + b"free" + int(f["id"][1:]).to_bytes(8, "big") if pics else b""
            while left:
                if whole:
                    part = whole[len(whole) - left:][:262_144]
                    air(len(part))
                    conn.send(part)
                    left -= len(part)
                    continue
                part = (body + noise[at:at + 262_144 - len(body)])[:left]
                body, at = b"", (at + 262_144) % 7_000_000
                air(len(part))
                conn.send(part)
                left -= len(part)
            if a.app == "immich":
                conn.send(after)
            t = time.perf_counter()
            r = conn.getresponse()
            r.read()
            with lock:
                waited.append(time.perf_counter() - t)
                if r.status not in (200, 201):
                    bad.append(r.status)
            time.sleep(0.004 + a.gap / 1000)

    t0 = time.perf_counter()
    lanes = [threading.Thread(target=lane) for _ in range(a.lanes)]
    [t.start() for t in lanes]
    [t.join() for t in lanes]
    print(json.dumps({"secs": time.perf_counter() - t0, "waited": sum(waited) / len(waited), "bad": bad}))


def slow_drive(kind: str) -> None:
    if not DRIVES[kind]:
        return
    from familyphotos import phones

    wait, speed = DRIVES[kind]
    one, sync, uncached = threading.Lock(), os.fsync, phones._uncached
    synced: set[str] = set()

    def busy(n: int) -> None:
        with one:
            time.sleep(wait / 1000 + n / (speed * 1e6))

    def fsync(fd):
        sync(fd)
        p = os.readlink(f"/proc/self/fd/{fd}")
        busy(0 if p in synced or "/wifi/" not in p else os.fstat(fd).st_size)
        synced.add(p)

    def forget(path):
        uncached(path)
        busy(os.path.getsize(path))  # reading it back

    os.fsync, phones._uncached = fsync, forget


def _scan(rx, folders):
    from familyphotos.scanner import ScanJob

    return ScanJob(rx.lib, folders).start()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=200)
    ap.add_argument("--videos", type=int, default=2)
    ap.add_argument("--wifi", type=float, default=40, help="MB/s")
    ap.add_argument("--drive", choices=list(DRIVES), default="usb-disk")
    ap.add_argument("--lanes", type=int, help="files on their way at once (LocalSend 2, Immich 3)")
    ap.add_argument("--app", choices=("localsend", "immich"), default="localsend")
    ap.add_argument("--password", help=argparse.SUPPRESS)
    ap.add_argument("--library", type=int, default=0, help="photos already in the library")
    ap.add_argument("--checks", type=int, help="check exactly this many at once, instead of finding out")
    ap.add_argument("--gap", type=float, default=0, help="ms the phone takes before each file")
    ap.add_argument("--photos", help="a folder of HEIC pictures to send, and see them into the library")
    ap.add_argument("--limit", type=int, default=100, help="processor limit, percent")
    ap.add_argument("--profile", action="store_true", help="say where the time goes")
    ap.add_argument("--port", type=int, help=argparse.SUPPRESS)
    a = ap.parse_args()
    a.lanes = a.lanes or (3 if a.app == "immich" else 2)
    if a.port:
        return send(a)
    os.environ["FAMILYPHOTOS_LAN_IP"] = "127.0.0.1"
    data = os.environ["FAMILYPHOTOS_DATA"] = tempfile.mkdtemp(prefix="bench-data-")
    from familyphotos import importclock, jobs, phones
    from familyphotos.finishing import Lanes
    from tools import bench_catalog

    root = tempfile.mkdtemp(prefix="bench-phone-")
    try:
        lib = bench_catalog.build(os.path.join(root, "_PhotoLibrary"), a.library or 60)
        lib.conn().execute("UPDATE photos SET ext='.jpg' WHERE ext='jpg'")
        lib.conn().commit()
        slow_drive(a.drive)
        jobs._limit = a.limit  # (this run only: nothing is saved)
        rx = phones.WifiReceiver(lib, "From phones").start()
        scanned = []
        if a.photos:
            a.videos = 0
            rx.on_stop = lambda folders: None
            rx.on_quiet = lambda folders, n: not scanned and scanned.append(_scan(rx, folders)) is None
        rx.localsend.let_in("127.0.0.1")
        if a.app == "immich":
            rx.use_immich()
        if a.checks:
            rx.finishing.lanes = Lanes(a.checks, a.checks, a.checks)
        spent: dict[str, float] = {}
        if a.profile:
            for owner, name in ((phones, "check_saved"), (phones.Placer, "place"), (phones.Placer, "_cable_copy"), (phones.Placer, "_seen"),
                                (phones.Placer, "_date"), (phones, "_settle"), (phones, "_remember"), (rx, "_sync_job"), (rx.localsend, "_report"), (rx, "receive")):
                def timed(*x, _f=getattr(owner, name), _n=name, **k):
                    t = time.perf_counter()
                    try:
                        return _f(*x, **k)
                    finally:
                        spent[_n] = spent.get(_n, 0) + time.perf_counter() - t
                setattr(owner, name, timed)
        cpu = time.process_time()
        t0 = time.perf_counter()
        p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--port", str((rx.immich or rx.localsend).port), "--app", a.app,
                              "--password", rx.immich.password if rx.immich else "", "--files", str(a.files), "--videos",
                              str(a.videos), "--wifi", str(a.wifi), "--lanes", str(a.lanes), "--gap", str(a.gap)] + (["--photos", a.photos] if a.photos else []), stdout=subprocess.PIPE, text=True)
        out = json.loads(p.communicate()[0])
        n = a.files + a.videos
        while rx.added + rx.dupes + len(rx.errors) < n and time.perf_counter() - t0 < 900:
            time.sleep(0.01)
        whole = time.perf_counter() - t0
        size = sum(s for _, s in _sizes(a, _pictures(a.photos, a.files) if a.photos else []))
        best = size / (a.wifi * 1e6)
        print(f"{a.drive}, Wi-Fi {a.wifi:g} MB/s, {a.lanes} at a time, {a.library:,} in the library: {n} files, {size / 1e6:.0f} MB")
        print(f"  phone done after {out['secs']:.1f} s ({size / 1e6 / out['secs']:.1f} MB/s, {100 * best / out['secs']:.0f}% of the Wi-Fi);"
              f" waited {out['waited'] * 1000:.0f} ms for each answer; saved {rx.added}, errors {len(rx.errors)} {out['bad'][:3]}")
        print(f"  computer {time.process_time() - cpu:.1f} s of processor, {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MB at most")
        print(f"  everything checked and in place after {whole:.1f} s; {rx.finishing.lanes.n} checked at once at the end")
        if a.photos:
            while not scanned or scanned[0]._thread.is_alive():
                time.sleep(0.05)
            print(f"  in the library with their previews after {time.perf_counter() - t0:.1f} s: {scanned[0].message}")
        if rx.immich:
            rx.immich._report(next(iter(rx.immich.runs)), "finished")
        for line in importclock.report_lines()[:1]:
            print("  " + line)
        if spent:
            print("  ms a file:", {k: round(v / n * 1000, 1) for k, v in sorted(spent.items(), key=lambda x: -x[1])})
        rx.stop("closed")
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(data, ignore_errors=True)


if __name__ == "__main__":
    main()
