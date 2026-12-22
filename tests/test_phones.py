"""Import from phone: what's new, copying into the phone's folder, Live Photo pairs, never overwriting, the
ledger, the Wi-Fi upload server and the QR code. The USB (Windows Shell) part is tested through its parsers
with canned PowerShell output; the PowerShell itself only runs on Windows."""
import http.client
import json
import os
import shutil
import socket
import threading
import time
import urllib.parse
from datetime import datetime

import pytest

from familyphotos import drives, phones, qr
from familyphotos.catalog import Library

from .sample_drive import _img
from .test_app import call, env, scan  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")


def _mov(path, n=40_000, seed=1):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\x00\x00\x00\x18ftypqt  " + bytes((i * seed) % 251 for i in range(n)))


def _card(root):
    """A memory card / phone with a DCIM folder: two Live Photo pairs, an edit file, and two copies of photos
    that are on the library drive already (one under its own name, one renamed)."""
    d = os.path.join(root, "DCIM", "100APPLE")
    _img(os.path.join(d, "IMG_0001.JPG"), (10, 120, 200), exif_date="2024:07:04 10:00:00", make="Apple", model="iPhone 15")
    _mov(os.path.join(d, "IMG_0001.MOV"), seed=3)
    with open(os.path.join(d, "IMG_0001.AAE"), "w") as f:
        f.write("<?xml version='1.0'?><plist><dict><key>adjustmentFormatIdentifier</key></dict></plist>" * 5)
    _img(os.path.join(d, "IMG_0002.JPG"), (200, 30, 90), exif_date="2024:08:10 18:30:00", make="Apple", model="iPhone 15")
    _mov(os.path.join(d, "IMG_0003.MOV"), seed=7)  # a video on its own
    from datetime import datetime

    for n, when in (("IMG_0001", "2024-07-04 10:00:00"), ("IMG_0002", "2024-08-10 18:30:00"), ("IMG_0003", "2024-08-11 09:00:00")):
        t = datetime.fromisoformat(when).timestamp()  # cameras and phones date their files when the picture was taken
        for ext in (".JPG", ".MOV", ".AAE"):
            if os.path.exists(os.path.join(d, n + ext)):
                os.utime(os.path.join(d, n + ext), (t, t))
    return d


@pytest.fixture()
def setup(env, tmp_path, monkeypatch):  # noqa: F811
    card = str(tmp_path / "card")
    d = _card(card)
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", env + os.pathsep + card)
    lib_drive = next(x for x in drives.list_drives() if x["root"] == os.path.abspath(env))
    lib = Library.create(env, os.path.join(env, drives.LIB_DIR), "Test", lib_drive["volume_id"], "drive")
    scan(lib)
    shutil.copy2(os.path.join(env, "Pictures", "2005 Lake Trip", "DSC0001.jpg"), os.path.join(d, "DSC0001.jpg"))
    shutil.copy2(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"), os.path.join(d, "IMG_0099.JPG"))  # renamed
    return lib, card


def _source(lib):
    srcs = phones.folder_sources(lib)
    assert len(srcs) == 1, srcs  # the library's own drive is never offered
    return srcs[0]


def _import(lib, src, dest="From phones", label="Card"):
    items = src.list_items()
    phones.classify(lib, src.device_key, items, src.fingerprint)
    new = [i for i in items if i.status == "new"]
    imp = phones.Importer(lib, src, new, dest, label).start()
    imp.thread.join(60)
    assert not imp.thread.is_alive()
    return imp


def _files(root, sub):
    out = set()
    base = os.path.join(root, sub)
    for d, _, files in os.walk(base):
        for f in files:
            out.add(os.path.relpath(os.path.join(d, f), base).replace(os.sep, "/"))
    return out


def test_whats_new_counts_copies_already_in_the_library(setup):
    lib, card = setup
    src = _source(lib)
    items = src.list_items()
    s = phones.classify(lib, src.device_key, items, src.fingerprint)
    by = {i.name: i.status for i in items}
    assert by["DSC0001.jpg"] == "library"       # same name and size
    assert by["IMG_0099.JPG"] == "library"      # renamed, found by its fingerprint
    assert by["IMG_0001.JPG"] == by["IMG_0001.MOV"] == by["IMG_0001.AAE"] == "new"
    assert s["new"] == 4 and s["already"] == 2 and s["photos"] == 2 and s["videos"] == 2
    assert s["new_files"] == 5  # the edit file comes along
    assert {m["month"] for m in s["months"]} >= {"2024-07", "2024-08"}


def test_import_copies_into_month_folders_keeps_pairs_and_remembers(setup):
    lib, card = setup
    src = _source(lib)
    before = _files(card, "DCIM")
    imp = _import(lib, src)
    st = imp.status()
    assert st["state"] == "done", st
    assert st["added"] == 4 and not st["errors"], st
    got = _files(lib.drive_root, "From phones")
    assert {"Card/2024-07/IMG_0001.JPG", "Card/2024-07/IMG_0001.MOV", "Card/2024-07/IMG_0001.AAE",
            "Card/2024-08/IMG_0002.JPG"} <= got
    assert not any(".kinshelf" in p or p.endswith(".part") for p in got)
    assert not os.path.exists(os.path.join(lib.drive_root, "From phones", phones.STAGING))
    assert _files(card, "DCIM") == before  # nothing deleted or changed on the phone
    with open(os.path.join(card, "DCIM", "100APPLE", "IMG_0001.MOV"), "rb") as a, \
            open(os.path.join(lib.drive_root, "From phones", "Card", "2024-07", "IMG_0001.MOV"), "rb") as b:
        assert a.read() == b.read()
    # plugged in again: the ledger knows all of it at once
    items = src.list_items()
    s = phones.classify(lib, src.device_key, items, src.fingerprint)
    assert s["new"] == 0 and s["already"] == 6


def test_import_never_overwrites_and_pairs_share_the_new_name(setup):
    lib, card = setup
    taken = os.path.join(lib.drive_root, "From phones", "Card", "2024-07", "IMG_0001.JPG")
    os.makedirs(os.path.dirname(taken))
    with open(taken, "wb") as f:
        f.write(b"someone else's file")
    imp = _import(lib, _source(lib))
    assert imp.status()["state"] == "done"
    with open(taken, "rb") as f:
        assert f.read() == b"someone else's file"
    got = _files(lib.drive_root, "From phones")
    assert {"Card/2024-07/IMG_0001 (2).JPG", "Card/2024-07/IMG_0001 (2).MOV", "Card/2024-07/IMG_0001 (2).AAE"} <= got


def test_same_photo_twice_in_one_import_is_added_once(setup):
    lib, card = setup
    d = os.path.join(card, "DCIM", "100APPLE")
    shutil.copy2(os.path.join(d, "IMG_0002.JPG"), os.path.join(d, "IMG_0002 copy.JPG"))
    imp = _import(lib, _source(lib))
    st = imp.status()
    assert st["added"] == 4 and st["dupes"] == 1, st
    assert "Card/2024-08/IMG_0002 copy.JPG" not in _files(lib.drive_root, "From phones")


def test_stop_and_errors_leave_no_partial_files(setup):
    lib, card = setup
    src = _source(lib)
    items = src.list_items()
    phones.classify(lib, src.device_key, items, src.fingerprint)
    new = [i for i in items if i.status == "new"]
    gone = phones.Item("x|1", "IMG_0404.JPG", 50_000, None, "100APPLE", os.path.join(card, "DCIM", "missing.jpg"))
    imp = phones.Importer(lib, src, [gone] + new, "From phones", "Card").start()
    imp.thread.join(60)
    st = imp.status()
    assert st["added"] == 4 and len(st["errors"]) == 1 and "isn't on the phone" in st["errors"][0]["error"]
    assert not os.path.exists(os.path.join(lib.drive_root, "From phones", phones.STAGING))
    # stopped before it began: nothing copied, nothing left behind
    lib2 = lib
    imp = phones.Importer(lib2, src, new, "From phones", "Card 2")
    imp.stop.set()
    imp.start()
    imp.thread.join(30)
    assert imp.status()["state"] == "stopped"
    assert not os.path.exists(os.path.join(lib.drive_root, "From phones", "Card 2"))
    assert not os.path.exists(os.path.join(lib.drive_root, "From phones", phones.STAGING))


def test_destination_must_be_a_plain_folder_on_the_drive(setup):
    lib, _ = setup
    assert phones.clean_dest(lib, "") == "From phones"
    assert phones.clean_dest(lib, "Family/From phones") == "Family/From phones"
    for bad in ("_PhotoLibrary", "_PhotoLibrary/x", "../outside", "C:/Users", "System Volume Information"):
        with pytest.raises(phones.CantImport):
            phones.clean_dest(lib, bad)


def test_not_enough_room_is_said_before_starting(setup, monkeypatch):
    lib, _ = setup
    src = _source(lib)
    items = src.list_items()
    monkeypatch.setattr(phones.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000, "total": 10, "used": 0})())
    with pytest.raises(phones.CantImport, match="enough room"):
        phones.Importer(lib, src, items, "From phones", "Card").start()


def test_placer_checks_the_size_and_keeps_a_converted_jpg_name(setup, tmp_path):
    lib, _ = setup
    p = phones.Placer(lib, "From phones", "iPhone")
    staged = os.path.join(lib.drive_root, "staged-IMG_7.JPG")
    _img(staged, (1, 2, 3), exif_date="2023:01:02 03:04:05")
    with pytest.raises(phones.CantImport, match="didn't copy completely"):
        p.place(staged, phones.Item("k", "IMG_7.JPG", 5), expect_size=5)
    # iPhone "Automatic" transfer: listed as HEIC, a JPG arrived
    r = p.place(staged, phones.Item("k", "IMG_7.HEIC", 999, "2023-01-02T03:04:05"))
    assert r == {"outcome": "added", "path": "From phones/iPhone/2023-01/IMG_7.JPG"}


# ------------------------------------------------------------------ USB phones (Windows Shell), from canned output
DEVICES_OUT = [
    '{"t":"device","name":"Apple iPhone","type":"Portable Media Player","path":"::{20D04FE0}\\\\\\\\?\\\\usb#vid_05ac&pid_12a8",'
    '"storages":{"name":"Internal Storage","dcim":true,"items":1}}',
    '{"t":"device","name":"Apple iPhone","type":"Portable Media Player","path":"::{20D04FE0}\\\\\\\\?\\\\usb#vid_05ac","storages":[]}',
    '{"t":"device","name":"Pixel 8","type":"Mobile Phone","path":"\\\\\\\\?\\\\usb#vid_18d1",'
    '"storages":[{"name":"Internal shared storage","dcim":false,"items":0}]}',
    '{"t":"device","name":"Galaxy S24","type":"Mobile Phone","path":"\\\\\\\\?\\\\usb#vid_04e8",'
    '"storages":[{"name":"Phone","dcim":true,"items":12},{"name":"Card","dcim":true,"items":3}]}',
    '{"t":"device","name":"Media server","type":"Network","path":"::{F02C1A0D}","storages":[]}',
    'some PowerShell warning text',
    '{"t":"end"}',
]


def test_parse_devices_explains_each_state():
    devs = phones.parse_devices(DEVICES_OUT)
    assert [d["name"] for d in devs] == ["Apple iPhone", "Apple iPhone", "Pixel 8", "Galaxy S24"]
    ready, locked, android, two = devs
    assert ready["state"] == "ready" and ready["storages"] == ["Internal Storage"] and ready["apple"]
    assert locked["state"] == "trust" and "Trust" in locked["message"] and locked["title"] == "Waiting for Trust"
    assert android["state"] == "locked" and "File transfer" in android["message"]
    assert two["storages"] == ["Phone", "Card"]
    srcs = [phones.UsbSource(two, s) for s in two["storages"]]
    assert [s.name for s in srcs] == ["Galaxy S24 (Phone)", "Galaxy S24 (Card)"]
    assert len({s.id for s in srcs}) == 2


def test_parse_items_and_copy_lines():
    out = [
        '\ufeff{"t":"item","folder":"100APPLE","name":"IMG_0001.HEIC","size":2345678,"date":"2024-07-04T10:00:00"}',
        '{"t":"item","folder":"100APPLE","name":"IMG_0001.MOV","size":3456789,"date":"2024-07-04T10:00:01"}',
        '{"t":"item","folder":"100APPLE","name":"IMG_0001.AAE","size":800,"date":null}',
        '{"t":"item","folder":"","name":".thumbnails","size":1,"date":null}',
        '{"t":"item","folder":"202407__","name":"notes.txt","size":10,"date":null}',
        '{"t":"end"}',
    ]
    items, err = phones.parse_items(out)
    assert err is None
    assert [(i.name, i.size, i.folder) for i in items] == [("IMG_0001.HEIC", 2345678, "100APPLE"),
                                                          ("IMG_0001.MOV", 3456789, "100APPLE"),
                                                          ("IMG_0001.AAE", 800, "100APPLE")]
    assert items[0].date == "2024-07-04T10:00:00" and items[0].key == "100APPLE/IMG_0001.HEIC|2345678"
    assert len({i.group for i in items}) == 1
    assert phones.parse_items(out[:2])[1] == "cut"  # PowerShell stopped early
    assert phones.parse_items(['{"t":"error","code":"locked"}'])[1] == "locked"
    assert phones.parse_copy_line("OK\t3\tIMG_0001.JPG\t123456\r\n") == ("OK", 3, "IMG_0001.JPG", 123456)
    assert phones.parse_copy_line("FAIL\t4\ttimeout") == ("FAIL", 4, "timeout", None)
    assert phones.parse_copy_line("WARNING: something") is None
    assert phones.stem_of("IMG_O1234.AAE") == phones.stem_of("IMG_1234.HEIC") == "img_1234"


def test_powershell_script_quotes_the_job_path():
    s = phones._ps_script(phones.PS_LIST, r"C:\Users\O'Brien\AppData\Local\Temp\job.json")
    assert s.startswith(r"$jobFile = 'C:\Users\O''Brien\AppData\Local\Temp\job.json'")
    cmd = phones._ps_cmd(s)
    assert cmd[0] == "powershell.exe" and "-EncodedCommand" in cmd
    import base64

    assert base64.b64decode(cmd[-1]).decode("utf-16-le") == s


def test_usb_fetch_reads_copy_results(setup, monkeypatch, tmp_path):
    """The copy batch runs PowerShell through jobs.run; here a stand-in writes the files and prints what the
    real script prints."""
    lib, _ = setup
    dev = {"name": "Apple iPhone", "apple": True, "storages": ["Internal Storage"], "state": "ready"}
    src = phones.UsbSource(dev, "Internal Storage")
    items = [phones.Item("100APPLE/IMG_1.HEIC|10", "IMG_1.HEIC", 10, "2024-01-01T00:00:00", "100APPLE"),
             phones.Item("100APPLE/IMG_2.HEIC|10", "IMG_2.HEIC", 10, None, "100APPLE")]

    def fake_run(cmd, job, on_line=None, **kw):
        import base64

        script = base64.b64decode(cmd[-1]).decode("utf-16-le")
        path = script.split("'", 2)[1].replace("''", "'")
        todo = json.load(open(path, encoding="utf-8"))["items"]
        os.makedirs(todo[0]["out"])
        with open(os.path.join(todo[0]["out"], "IMG_1.JPG"), "wb") as f:  # "Automatic": a JPG arrives
            f.write(b"x" * 12)
        on_line(f"OK\t{todo[0]['i']}\tIMG_1.JPG\t12")
        on_line(f"FAIL\t{todo[1]['i']}\ttimeout")
        return 0

    monkeypatch.setattr(phones.jobs, "run", fake_run)
    staging = str(tmp_path / "stage")
    os.makedirs(staging)
    got = list(src.fetch(items, staging, phones.jobs.Job("t", "t")))
    assert got[0][0] is items[0] and got[0][1].endswith("IMG_1.JPG") and got[0][2] is None
    assert got[1][1] is None and "stopped sending" in got[1][2]


# ------------------------------------------------------------------ QR code
def test_qr_code_reads_back():
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    detectors = [cv2.QRCodeDetector()] + ([cv2.QRCodeDetectorAruco()] if hasattr(cv2, "QRCodeDetectorAruco") else [])
    texts = ["hi", "http://192.168.1.23:8766/" + "Ab-_9" * 6 + "/", "http://10.0.0.5:8767/" + "x" * 100 + "/",
             "Kinshelf ✓ " * 12]
    for t in texts:
        for ecl in "LMQH":
            ok = False
            for scale in (6, 8, 10):
                im = np.array(qr.image(t, scale=scale, ecl=ecl))
                if any(d.detectAndDecode(im)[0] == t for d in detectors):
                    ok = True
                    break
            assert ok, (t, ecl)
    svg = qr.svg(texts[1])
    assert svg.startswith("<svg") and 'viewBox="0 0 41 41"' in svg  # version 4 at M, plus the quiet zone
    with pytest.raises(qr.TooLong):
        qr.encode("x" * 5000)


# ------------------------------------------------------------------ Wi-Fi
@pytest.fixture()
def wifi(setup, monkeypatch):
    lib, _ = setup
    monkeypatch.setenv("FAMILYPHOTOS_LAN_IP", "127.0.0.1")
    rx = phones.WifiReceiver(lib, "From phones", port=0).start()
    yield lib, rx
    rx.stop("closed")


IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 Version/18.1 Mobile/15E148 Safari/604.1"


def _req(rx, method, path, body=None, headers=None):
    c = http.client.HTTPConnection(rx.ip, rx.port, timeout=10)
    h = {"Host": f"{rx.ip}:{rx.port}", "User-Agent": IPHONE}
    h.update(headers or {})
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data


def test_wifi_needs_the_token_and_answers_only_its_own_pages(wifi):
    lib, rx = wifi
    t = rx.token
    assert rx.url == f"http://127.0.0.1:{rx.port}/{t}/"
    st, page = _req(rx, "GET", f"/{t}/")
    assert st == 200 and b"Choose photos and videos" in page and b"Options" in page
    for path in ("/", "/index.html", f"/{t}x/", f"/{t[:-1]}/", f"/{t}/../catalog.sqlite", f"/{t}/%2e%2e/x",
                 f"/{t}/..%2fcatalog.sqlite", f"/{t}/check/../upload", f"/{t}/app.js", "/api/status", "/favicon.ico"):
        assert _req(rx, "GET", path)[0] == 404, path
    assert _req(rx, "GET", f"/{t}/", headers={"Host": "evil.example"})[0] == 404  # DNS rebinding
    assert _req(rx, "HEAD", f"/{t}/")[0] == 404
    assert _req(rx, "PUT", f"/{t}/upload", body=b"x")[0] == 404
    st, _ = _req(rx, "GET", f"/{t}")
    assert st == 301


def _photo_bytes(tmp_path, name="IMG_5000.JPG", color=(5, 200, 100), date="2025:05:06 07:08:09"):
    p = str(tmp_path / name)
    _img(p, color, exif_date=date)
    return open(p, "rb").read()


def test_wifi_upload_check_resume_and_skip_copies(wifi, tmp_path):
    lib, rx = wifi
    t = rx.token
    data = _photo_bytes(tmp_path)
    q = f"name=IMG_5000.JPG&size={len(data)}&modified=1746515289000"
    # which files are new
    st, raw = _req(rx, "POST", f"/{t}/check", json.dumps([{"name": "IMG_5000.JPG", "size": len(data), "modified": 1746515289000},
                                                          {"name": "DSC0001.jpg", "size": os.path.getsize(os.path.join(lib.drive_root, "Pictures", "2005 Lake Trip", "DSC0001.jpg"))},
                                                          {"name": "setup.exe", "size": 10}]),
                   {"Content-Type": "application/json"})
    files = json.loads(raw)["files"]
    assert [f["have"] for f in files] == [False, True, False] and files[2]["ok"] is False
    # the connection drops half way
    half = len(data) // 2
    s = socket.create_connection((rx.ip, rx.port))
    s.sendall((f"POST /{t}/upload?{q}&offset=0 HTTP/1.1\r\nHost: {rx.ip}:{rx.port}\r\nUser-Agent: {IPHONE}\r\n"
               f"Content-Length: {len(data)}\r\n\r\n").encode() + data[:half])
    time.sleep(0.3)
    s.close()
    for _ in range(50):
        if not rx.active:
            break
        time.sleep(0.1)
    st, raw = _req(rx, "POST", f"/{t}/check", json.dumps([{"name": "IMG_5000.JPG", "size": len(data), "modified": 1746515289000}]))
    assert json.loads(raw)["files"][0]["offset"] == half
    # a wrong offset is answered with the right one
    st, raw = _req(rx, "POST", f"/{t}/upload?{q}&offset=0", data)
    assert st == 409 and json.loads(raw)["offset"] == half
    st, raw = _req(rx, "POST", f"/{t}/upload?{q}&offset={half}", data[half:])
    assert st == 200, raw
    r = json.loads(raw)
    assert r == {"outcome": "added", "path": "From phones/iPhone/2025-05/IMG_5000.JPG"}
    with open(os.path.join(lib.drive_root, "From phones", "iPhone", "2025-05", "IMG_5000.JPG"), "rb") as f:
        assert f.read() == data
    # the same picture again under another name: not added twice
    st, raw = _req(rx, "POST", f"/{t}/upload?name=IMG_5000%20copy.JPG&size={len(data)}&offset=0", data)
    assert st == 200 and json.loads(raw)["outcome"] == "dupe"
    # only photos and videos, sizes that add up, no hidden folders
    assert _req(rx, "POST", f"/{t}/upload?name=setup.exe&size=4&offset=0", b"MZ\x00\x00")[0] == 415
    assert _req(rx, "POST", f"/{t}/upload?name=a.jpg&size=99&offset=0", b"abc")[0] == 400
    st, raw = _req(rx, "POST", f"/{t}/upload?name=..%2F..%2Fevil.jpg&size=3000&offset=0", b"\xff" * 3000)
    assert st == 200 and json.loads(raw)["path"].startswith("From phones/iPhone/")
    assert not os.path.exists(os.path.join(lib.drive_root, "evil.jpg"))
    st = rx.status()
    assert st["added"] == 2 and st["dupes"] == 1 and st["phone_seen"] and st["devices"] == ["iPhone"]
    assert st["folders"] == ["From phones/iPhone/2025-05", "From phones/iPhone/Date unknown"] or \
        "From phones/iPhone/2025-05" in st["folders"]


def test_wifi_streams_big_files_and_stops(wifi, tmp_path):
    lib, rx = wifi
    t = rx.token
    big = os.urandom(12 * 1024 * 1024)
    st, raw = _req(rx, "POST", f"/{t}/upload?name=IMG_9000.MOV&size={len(big)}&offset=0", big)
    assert st == 200, raw
    assert os.path.getsize(lib.abs_path(json.loads(raw)["path"])) == len(big)
    got = []
    rx.on_stop = got.append
    rx.stop("finished")
    assert got and got[0] and got[0][0].startswith("From phones/iPhone/")
    assert not os.path.exists(os.path.join(lib.drive_root, "From phones", phones.STAGING))
    with pytest.raises(OSError):
        _req(rx, "GET", f"/{t}/")
    assert rx.status()["on"] is False


def test_wifi_turns_itself_off_when_the_page_is_gone(wifi, monkeypatch):
    lib, rx = wifi
    rx.last_pc = time.time() - rx.PAGE_GONE - 1
    for _ in range(40):
        if not rx.on:
            break
        time.sleep(0.1)
    assert not rx.on and rx.stopped_reason == "closed"


# ------------------------------------------------------------------ through the app's API
@pytest.fixture()
def base(setup, monkeypatch):
    from familyphotos import server as srv_mod

    lib, card = setup
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("FAMILYPHOTOS_NO_AUTOIMPORT", "1")
    monkeypatch.setenv("FAMILYPHOTOS_LAN_IP", "127.0.0.1")
    srv_mod.STATE.__init__()
    vid = next(x for x in drives.list_drives() if x["root"] == os.path.abspath(lib.drive_root))["volume_id"]
    srv_mod.open_library(vid)
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", lib
    if srv_mod.STATE.wifi:
        srv_mod.STATE.wifi.stop("closed")
    srv.shutdown()
    srv.server_close()
    for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks, srv_mod.STATE.sharp):
        if job:
            job.stop.set()


def _get(base, path):
    st, raw, _ = call(base, path)
    assert st == 200, raw
    return json.loads(raw)


def test_api_lists_previews_imports_and_scans(base):
    url, lib = base
    info = _get(url, "/api/phones")
    assert info["cant"] is None and info["options"]["dest"] == "From phones"
    (src,) = info["sources"]
    assert src["kind"] == "folder"
    for _ in range(100):
        p = _get(url, f"/api/phones/preview?source={src['id']}")
        if p["state"] in ("ready", "error"):
            break
        time.sleep(0.05)
    assert p["state"] == "ready", p
    assert p["new"] == 4 and p["already"] == 2 and p["thumbs"]
    key = next(s["key"] for s in p["sample"] if s["kind"] == "photo")
    st, raw, hdr = call(url, f"/api/phones/thumb?source={src['id']}&key={key}")
    assert st == 200 and raw[:2] == b"\xff\xd8"
    st, raw, _ = call(url, "/api/phones/import", {"source": src["id"], "dest": "_PhotoLibrary", "name": "Kids' card"})
    assert st == 409
    st, raw, _ = call(url, "/api/phones/import", {"source": src["id"], "dest": "From phones", "name": "Kids' card"})
    assert st == 200, raw
    for _ in range(300):
        j = _get(url, "/api/phones/job")
        if j["phase"] in ("done", "stopped", "failed"):
            break
        time.sleep(0.1)
    assert j["phase"] == "done" and j["added"] == 4, j
    assert j["folder"] == "From phones/Kids' card"
    assert j["scan"] and j["scan"]["state"] == "done"
    paths = {r[0] for r in lib.conn().execute("SELECT path FROM photos WHERE path LIKE 'From phones/%'")}
    assert "From phones/Kids' card/2024-07/IMG_0001.JPG" in paths  # its Live Photo clip is part of the photo
    assert os.path.exists(os.path.join(lib.drive_root, "From phones", "Kids' card", "2024-07", "IMG_0001.MOV"))
    # the name is remembered, and the phone shows nothing new now
    time.sleep(0.2)
    info = _get(url, "/api/phones")
    assert info["sources"][0]["label"] == "Kids' card"
    for _ in range(100):
        p = _get(url, f"/api/phones/preview?source={src['id']}")
        if p["state"] in ("ready", "error"):
            break
        time.sleep(0.05)
    assert p["new"] == 0
    # Organize folders can take just these photos
    st, raw, _ = call(url, "/api/reorganize/preview", {"options": {"layout": "year_month", "dest": "Photos", "scope": "folder",
                                                                   "folder": "From phones"}})
    assert st == 200, raw
    moves = json.loads(raw)["moves"]
    assert moves and all(m["from"].startswith("From phones/") for m in moves)


def test_api_wifi_start_qr_and_finish(base):
    url, lib = base
    st, raw, _ = call(url, "/api/phones/wifi/start", {"dest": "From phones"})
    assert st == 200, raw
    w = json.loads(raw)
    assert w["on"] and w["url"].startswith("http://127.0.0.1:")
    st, svg, hdr = call(url, "/api/phones/qr.svg")
    assert st == 200 and svg.startswith(b"<svg") and hdr["Content-Type"].startswith("image/svg")
    # the main server stays on 127.0.0.1 and the phone server doesn't answer the app's API
    from familyphotos import server as srv_mod

    rx = srv_mod.STATE.wifi
    assert _req(rx, "GET", "/api/phones")[0] == 404
    st, raw, _ = call(url, "/api/phones/wifi/stop", {"finish": True})
    assert st == 200 and json.loads(raw)["on"] is False
    assert _get(url, "/api/phones")["wifi"]["stopped_reason"] == "finished"


# ------------------------------------------------------------------ review fixes
def test_same_name_and_size_from_another_camera_is_still_new(setup):
    """IMG_0001.JPG repeats across phones: a name and size match is confirmed by the fingerprint."""
    lib, card = setup
    src_file = os.path.join(lib.drive_root, "Pictures", "2005 Lake Trip", "DSC0001.jpg")
    other = os.path.join(card, "DCIM", "100APPLE", "DSC0001.jpg")
    data = bytearray(open(src_file, "rb").read())
    data[len(data) // 3 if len(data) < 131072 else 40000] ^= 0xFF  # same size, a different picture
    with open(other, "wb") as f:
        f.write(bytes(data))
    src = _source(lib)
    items = src.list_items()
    phones.classify(lib, src.device_key, items, src.fingerprint)
    assert {i.name: i.status for i in items}["DSC0001.jpg"] == "new"


def test_photos_deleted_for_good_are_not_brought_back(setup):
    from familyphotos import lineage

    lib, card = setup
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path LIKE '%Maine/IMG_1001.jpg'").fetchone()[0]
    lineage.record(lib, pid, "delete", "")
    c.execute("DELETE FROM photos WHERE id=?", (pid,))
    c.commit()
    src = _source(lib)
    items = src.list_items()
    phones.classify(lib, src.device_key, items, src.fingerprint)
    assert {i.name: i.status for i in items}["IMG_0099.JPG"] == "library"  # its copy on the card


def test_locked_hidden_photos_are_mentioned(setup, monkeypatch):
    lib, _ = setup
    monkeypatch.setattr("familyphotos.vault.entry_count", lambda lib: 3)
    monkeypatch.setattr("familyphotos.vault.SESSION.get", lambda lib: None)
    src = _source(lib)
    assert phones.classify(lib, src.device_key, src.list_items(), src.fingerprint)["vault_locked"] is True


def test_devices_need_a_usb_path_and_tell_two_iphones_apart():
    base = '{"t":"device","name":"Apple iPhone","type":"Portable Media Player","path":"::{20D04FE0}\\\\\\\\?\\\\usb#vid_05ac&pid_12a8#%s#{6ac27878}","storages":[{"name":"Internal Storage","dcim":true,"items":1}]}'
    other = '{"t":"device","name":"Network folder","type":"","path":"::{F02C1A0D}\\\\x","storages":[{"name":"Share","dcim":false,"items":4}]}'
    devs = phones.parse_devices([base % "00008030001a2b3c", base % "00008110000c4d5e", other, base % "7&2a1b&0&0000"])
    assert len(devs) == 3  # a non-USB shell folder with subfolders isn't a phone
    a, b, port = (phones.UsbSource(d, "Internal Storage") for d in devs)
    assert a.device_key != b.device_key and a.id != b.id and a.apple
    assert port.device_key == "usb:Apple iPhone|Internal Storage"  # a port number isn't the phone's own
    assert a.path.endswith("{6ac27878}")


def test_copy_lines_ignore_a_leading_byte_order_mark():
    assert phones.parse_copy_line("\ufeffOK\t0\tIMG_1.HEIC\t10") == ("OK", 0, "IMG_1.HEIC", 10)


def test_home_network_address_comes_first(monkeypatch):
    monkeypatch.delenv("FAMILYPHOTOS_LAN_IP", raising=False)
    monkeypatch.setattr(phones.socket, "gethostbyname_ex",
                        lambda h: (h, [], ["172.20.1.5", "10.8.0.2", "169.254.3.3", "192.168.56.1", "192.168.1.20"]))
    ips = phones.lan_ips()
    assert ips[0] == "192.168.1.20" and ips.index("10.8.0.2") < ips.index("172.20.1.5")
    assert "169.254.3.3" not in ips and ips.index("192.168.56.1") > ips.index("10.8.0.2")


def test_finish_waits_for_a_file_on_its_way(wifi, tmp_path):
    lib, rx = wifi
    data = os.urandom(3 * 1024 * 1024)
    c = http.client.HTTPConnection(rx.ip, rx.port, timeout=20)
    c.putrequest("POST", f"/{rx.token}/upload?name=IMG_9100.MOV&size={len(data)}&offset=0", skip_host=True)
    c.putheader("Host", f"{rx.ip}:{rx.port}")
    c.putheader("User-Agent", IPHONE)
    c.putheader("Content-Length", str(len(data)))
    c.endheaders()
    c.send(data[:1024 * 1024])
    for _ in range(100):
        if rx.active:
            break
        time.sleep(0.05)
    assert rx.active
    t = threading.Thread(target=rx.stop, args=("finished",))
    t.start()
    time.sleep(0.5)
    assert rx.closing and rx.on and t.is_alive()  # waiting for it
    st, raw = _req(rx, "POST", f"/{rx.token}/upload?name=IMG_9101.JPG&size=10&offset=0", b"x" * 10)
    assert st == 503  # nothing new once Finish is pressed
    c.send(data[1024 * 1024:])
    r = c.getresponse()
    assert r.status == 200, r.read()
    path = json.loads(r.read())["path"]
    t.join(10)
    assert not rx.on and os.path.getsize(lib.abs_path(path)) == len(data)


def test_live_photo_clip_goes_with_its_photo_on_another_phone(setup):
    """The scan keeps a Live Photo's clip out of the catalog, so another phone with the same pair mustn't offer
    the clip as new on its own."""
    lib, card = setup
    src = _source(lib)
    _import(lib, src)
    scan(lib)
    items = src.list_items()
    phones.classify(lib, "another phone", items, src.fingerprint)
    by = {i.name: i.status for i in items}
    assert by["IMG_0001.JPG"] != "new" and by["IMG_0001.MOV"] != "new" and by["IMG_0001.AAE"] != "new", by


def test_reconnect_restarts_the_phone_like_a_replug(monkeypatch):
    wpd = "::{20D04FE0}\\\\?\\usb#vid_05ac&pid_12a8&mi_00#00008030001a2b3c#{6ac27878-a6fa-4155-ba85-f98f491d4f33}"
    assert phones.instance_id({"path": wpd}) == "USB\\VID_05AC&PID_12A8\\00008030001A2B3C"
    assert phones.instance_id({"path": "\\\\?\\usb#vid_05ac&pid_12a8&mi_00#6&2a1b&0&0000#{x}"}) == \
        "USB\\VID_05AC&PID_12A8&MI_00\\6&2A1B&0&0000"
    assert phones.instance_id({"path": "", "pnp_id": "USB\\VID_05AC&PID_12A8\\0001"}) == "USB\\VID_05AC&PID_12A8\\0001"
    assert phones.instance_id({"path": "::{F02C1A0D}"}) == ""
    dev = {"name": "Apple iPhone", "apple": True, "state": "locked", "path": wpd, "serial": "00008030001a2b3c"}
    assert phones.UsbSource(dev, "").public()["reconnect"] is True

    monkeypatch.setattr(phones, "usb_supported", lambda: True)
    scripts, answer = [], ["EXIT 0"]
    monkeypatch.setattr(phones, "_ps_lines", lambda s, timeout=0: (scripts.append(s), answer)[1])
    assert "Reconnected" in phones.reconnect(dev)
    assert "pnputil.exe" in scripts[0] and "/restart-device" in scripts[0] and "-Verb RunAs" in scripts[0]
    assert '"USB\\VID_05AC&PID_12A8\\00008030001A2B3C"' in scripts[0]
    for out, words in (("NO The operation was canceled by the user.", "permission"),
                       ("EXIT 1", "2004"), ("EXIT 3010", "restart the computer"), ("", "didn't answer")):
        answer[:] = [out] if out else []
        with pytest.raises(phones.CantImport, match=words):
            phones.reconnect(dev)
    with pytest.raises(phones.CantImport, match="plug it back in"):
        phones.reconnect({"name": "x", "path": "::{F02C1A0D}"})


# ------------------------------------------------------------------ two-way progress, parallel uploads
def test_wifi_phone_and_computer_tell_each_other_where_they_are(wifi):
    lib, rx = wifi
    t = rx.token
    st, raw = _req(rx, "POST", f"/{t}/state", json.dumps({"session": "abc", "phase": "preparing"}))
    assert st == 200, raw
    pc = json.loads(raw)
    assert pc["on"] and pc["added"] == 0 and pc["library_added"] == 0 and pc["adding"] is False
    p = rx.status()["phones"][0]
    assert p["phase"] == "preparing" and p["device"] == "iPhone" and p["session"] == "abc"
    _req(rx, "POST", f"/{t}/state", json.dumps({"session": "abc", "phase": "sending", "total": 800, "have": 20,
                                                 "bytes_total": 4_000_000_000, "bytes_sent": 0, "sent": 0}))
    rx.phones["abc"]["_t"] -= 4  # four seconds later, 40 MB sent
    _req(rx, "POST", f"/{t}/state", json.dumps({"session": "abc", "bytes_sent": 40_000_000, "sent": 12}))
    p = rx.status()["phones"][0]
    assert p["phase"] == "sending" and p["sent"] == 12 and p["total"] == 800 and p["have"] == 20
    assert 9_000_000 < p["rate"] < 11_000_000 and 350 < p["secs_left"] < 420 and not p["stale"]
    rx.phones["abc"]["at"] -= rx.PHONE_STALE + 1  # the phone went quiet mid-send (screen locked)
    assert rx.status()["phones"][0]["stale"]
    rx.phones["abc"]["at"] = time.time()  # unlocked again
    # junk is turned away or ignored
    assert _req(rx, "POST", f"/{t}/state", b"[1]")[0] == 400
    assert _req(rx, "POST", f"/{t}/state", b"x" * 30_000)[0] == 413
    _req(rx, "POST", f"/{t}/state", json.dumps({"session": "<b>", "phase": "rm -rf", "total": "lots"}))
    assert {q["session"] for q in rx.status()["phones"]} == {"abc", "b"}
    assert next(q for q in rx.status()["phones"] if q["session"] == "b")["phase"] == "cancelled"  # nothing picked, as far as anyone knows


def test_wifi_takes_several_files_at_once_and_adds_them_while_still_open(wifi, tmp_path):
    lib, rx = wifi
    t = rx.token
    quiet = []
    rx.QUIET_ADD = 0.5
    rx.on_quiet = lambda folders, n: quiet.append((folders, n)) or True
    blobs = [_photo_bytes(tmp_path, f"IMG_{6000 + i}.JPG", color=(i * 9 % 255, 40, 200 - i)) for i in range(12)]
    results = [None] * len(blobs)

    def up(i):
        results[i] = _req(rx, "POST", f"/{t}/upload?name=IMG_{6000 + i}.JPG&size={len(blobs[i])}&offset=0", blobs[i])

    ths = [threading.Thread(target=up, args=(i,)) for i in range(len(blobs))]
    for th in ths:
        th.start()
    for th in ths:
        th.join(20)
    assert all(r and r[0] == 200 for r in results), results
    paths = {json.loads(r[1])["path"] for r in results}
    assert len(paths) == 12 and rx.added == 12
    for _ in range(60):
        if quiet:
            break
        time.sleep(0.1)
    assert quiet and quiet[0][1] == 12 and quiet[0][0] == ["From phones/iPhone/2025-05"]
    assert rx.unscanned == 0
    rx.library_done(12)
    assert json.loads(_req(rx, "POST", f"/{t}/state", b"{}")[1])["library_added"] == 12


def test_wifi_tries_the_library_add_again_when_a_scan_is_busy(wifi, tmp_path):
    lib, rx = wifi
    rx.QUIET_ADD = 0.2
    calls = []
    rx.on_quiet = lambda folders, n: (calls.append(n), len(calls) > 1)[1]
    data = _photo_bytes(tmp_path)
    assert _req(rx, "POST", f"/{rx.token}/upload?name=IMG_5000.JPG&size={len(data)}&offset=0", data)[0] == 200
    for _ in range(80):
        if len(calls) >= 2 and not rx.unscanned:
            break
        time.sleep(0.1)
    assert calls[:2] == [1, 1] and rx.unscanned == 0


def test_api_wifi_adds_photos_to_the_library_before_finish(base, tmp_path):
    url, lib = base
    from familyphotos import server as srv_mod

    st, raw, _ = call(url, "/api/phones/wifi/start", {"dest": "From phones"})
    assert st == 200, raw
    rx = srv_mod.STATE.wifi
    rx.QUIET_ADD = 0.3
    data = _photo_bytes(tmp_path, "IMG_8100.JPG")
    assert _req(rx, "POST", f"/{rx.token}/upload?name=IMG_8100.JPG&size={len(data)}&offset=0", data)[0] == 200
    for _ in range(150):
        if rx.in_library:
            break
        time.sleep(0.1)
    assert rx.in_library == 1 and rx.on
    assert lib.conn().execute("SELECT COUNT(*) FROM photos WHERE filename='IMG_8100.JPG'").fetchone()[0] == 1
    w = _get(url, "/api/phones/wifi")
    assert w["in_library"] == 1 and w["on"]


SHORTCUTS = "Shortcuts/2607.0.2 CFNetwork/1568 Darwin/24.0.0"


def test_wifi_whole_years_with_the_shortcut(wifi, tmp_path):
    """The iPhone Shortcut: count by year, the page picks years, the Shortcut sends them (no size, no type)."""
    lib, rx = wifi
    t = rx.token
    get = lambda path: json.loads(_req(rx, "GET", f"/{t}/{path}")[1])  # noqa: E731
    # nothing picked yet: the Shortcut is asked to count every year
    job = get("job")
    assert job["do"] == "count" and job["years"][0]["year"] == datetime.now().year
    assert job["years"][-1] == {"year": 1995, "from": "1995-01-01 00:00:00", "to": "1995-12-31 23:59:59"}
    assert get("count?year=2025&n=2") == {"ok": True}
    st, _ = _req(rx, "POST", f"/{t}/count", json.dumps({"year": "2024", "n": "7"}))
    assert st == 200
    assert _req(rx, "GET", f"/{t}/count?year=1200&n=3")[0] == 400
    y = get("years")
    assert y["counts"] == [{"year": 2025, "count": 2}, {"year": 2024, "count": 7}] and y["plan"] is None
    # the phone page picks 2025 (a year the Shortcut didn't count is ignored)
    st, raw = _req(rx, "POST", f"/{t}/years", json.dumps({"years": [2025, 2001]}))
    assert st == 200 and json.loads(raw)["plan"]["total"] == 2
    assert _req(rx, "POST", f"/{t}/years", json.dumps({"years": [1999]}))[0] == 400
    job = get("job")
    assert job == {"do": "send", "years": [{"year": 2025, "from": "2025-01-01 00:00:00", "to": "2025-12-31 23:59:59"}], "total": 2}
    # first photo: not here yet, sent without its type or size
    data = _photo_bytes(tmp_path, "a.jpg", date="2025:05:06 07:08:09")
    taken = "2025-05-06T07:08:09-07:00"
    q = f"name=IMG_7001&modified={urllib.parse.quote(taken)}"
    assert get(f"has?{q}") == {"have": False, "send": "yes"}
    st, raw = _req(rx, "POST", f"/{t}/upload?{q}", data, {"User-Agent": SHORTCUTS})
    assert st == 200, raw
    assert json.loads(raw) == {"outcome": "added", "path": "From phones/iPhone/2025-05/IMG_7001.jpg"}
    # a second run skips it, also by the photo's own name
    assert get(f"has?{q}") == {"have": True, "send": "no"}
    assert get(f"has?name=IMG_7001.JPG&modified={urllib.parse.quote(taken)}") == {"have": True, "send": "no"}
    assert get(f"has?name=IMG_7001&modified=2025-05-06T07:09:09") == {"have": False, "send": "yes"}
    # a photo already on the drive (same name, same minute) is skipped too
    c = lib.conn()
    fn, taken_at = c.execute("SELECT filename, taken_at FROM photos WHERE taken_at IS NOT NULL LIMIT 1").fetchone()
    assert get(f"has?name={urllib.parse.quote(os.path.splitext(fn)[0])}&modified={taken_at}") == {"have": True, "send": "no"}
    # not a photo, even after a look at its first bytes
    assert _req(rx, "POST", f"/{t}/upload?name=notes", b"hello there")[0] == 415
    p = get("years")["plan"]
    assert p["phase"] == "sending" and p["sent"] == 1 and p["have"] == 3 and p["failed"] == 1 and p["label"] == "2025"
    assert rx.status()["years"]["plan"]["done"] == 5
    assert get("finished") == {"ok": True}
    assert get("years")["plan"]["phase"] == "done"
    # once Finish is pressed the Shortcut skips the rest without sending
    rx.closing = True
    assert get(f"has?name=IMG_8000&modified={urllib.parse.quote(taken)}") == {"have": True, "send": "no", "stopped": True}
    rx.closing = False  # so the fixture really stops it


def test_sniff_ext():
    assert phones.sniff_ext(b"\xff\xd8\xff\xe1") == ".jpg"
    assert phones.sniff_ext(b"\x00\x00\x00\x18ftypheic") == ".heic"
    assert phones.sniff_ext(b"\x00\x00\x00\x14ftypqt  ") == ".mov"
    assert phones.sniff_ext(b"\x00\x00\x00\x18ftypisom") == ".mp4"
    assert phones.sniff_ext(b"hello") == ""


# ------------------------------------------------------------------ why a phone on the cable isn't ready
IPHONE = '{"t":"device","name":"Apple iPhone","type":"Portable Media Player","path":"::{20D04FE0}\\\\\\\\?\\\\usb#vid_05ac&pid_12a8&mi_00#6&2a1b&0&0000#{6ac27878}",%s}'


def test_iphone_states_from_what_windows_answered():
    look = phones.parse_look([
        IPHONE % '"storages":[{"name":"Internal Storage","dcim":false,"items":0}],"tries":3',
        '{"t":"apple_service","status":"Running"}', '{"t":"end"}'])
    (d,) = look["devices"]
    assert d["state"] == "locked" and d["title"] == "Locked" and look["ended"] and look["apple_service"] == "Running"
    # an error from Windows isn't guessed to be "locked"; its own words are kept for the problem report
    (d,) = phones.parse_devices([IPHONE % '"storages":[],"error":"The device is not ready."', '{"t":"end"}'])
    assert d["state"] == "error" and "couldn't open the iPhone" in d["message"] and d["detail"] == "The device is not ready."
    (d,) = phones.parse_devices([IPHONE % '"storages":[{"name":"Internal Storage","dcim":false,"items":-1,"error":"Access is denied."}]'])
    assert d["state"] == "error" and "Access is denied." in d["detail"]
    # a phone that shows photos is ready even if another storage failed
    (d,) = phones.parse_devices([IPHONE % '"storages":[{"name":"Internal Storage","dcim":true,"items":1},{"name":"X","error":"no"}]'])
    assert d["state"] == "ready" and d["storages"] == ["Internal Storage"]
    assert not phones.parse_look([IPHONE % '"storages":[]'])["ended"]  # PowerShell was cut off


def test_missing_iphone_driver_is_told_apart_from_a_locked_iphone():
    pnp = '{"t":"pnp","name":"Apple iPhone","id":"USB\\\\VID_05AC&PID_12A8&MI_00\\\\6&2A1B","cls":"WPD","service":"","code":28}'
    keyboard = '{"t":"pnp","name":"Magic Keyboard","id":"USB\\\\VID_05AC&PID_026C\\\\1","cls":"HIDClass","service":"HidUsb","code":0}'
    look = phones.parse_look([pnp, keyboard, '{"t":"apple_service","status":"missing"}', '{"t":"end"}'])
    (d,) = look["devices"]
    assert d["state"] == "nodriver" and "Apple Devices" in d["message"] and "code 28" in d["detail"]
    # only an Apple keyboard on USB: no phone
    assert phones.parse_devices([keyboard, '{"t":"end"}']) == []
    # the iPhone is under This PC and its driver works: the Shell answer decides
    ok = '{"t":"pnp","name":"Apple iPhone","id":"USB\\\\VID_05AC&PID_12A8&MI_00\\\\6&2A1B","cls":"WPD","service":"WUDFWpdMtp","code":0}'
    (d,) = phones.parse_devices([IPHONE % '"storages":[]', ok, '{"t":"end"}'])
    assert d["state"] == "trust" and d["detail"] == ""


def test_watch_waits_before_blaming_the_driver_and_says_what_to_try_when_stuck(monkeypatch):
    from familyphotos import diag

    w = phones._UsbWatch()
    nodriver = phones.parse_devices(['{"t":"pnp","name":"iPhone","id":"USB\\\\VID_05AC&PID_12A8\\\\X","code":28}'])
    (d,) = w.settle(nodriver, now=100)
    assert d["state"] == "connecting"  # Windows may still be loading the driver
    (d,) = w.settle(nodriver, now=100 + w.SETTLE)
    assert d["state"] == "nodriver" and not d.get("stuck")

    trust = phones.parse_devices([IPHONE % '"storages":[]'])
    (d,) = w.settle(trust, now=200)
    assert not d.get("stuck") and "Unplug" not in d["message"]
    (d,) = w.settle(trust, now=200 + w.STUCK)
    assert d["stuck"] and "Unplug the cable" in d["message"] and d["error_id"]
    eid = d["error_id"]
    assert any(e["id"] == eid and "still 'trust'" in e["message"] for e in diag.errors())
    (d,) = w.settle(trust, now=200 + w.STUCK + 3)
    assert d["error_id"] == eid  # recorded once, not every look
    src = phones.UsbSource(d, "")
    assert src.public()["stuck"] and src.public()["error_id"] == eid and src.public()["title"] == "Waiting for Trust"
    # Trust tapped: ready, and the clock starts afresh if it ever goes back
    ready = phones.parse_devices([IPHONE % '"storages":[{"name":"Internal Storage","dcim":true,"items":1}]'])
    (d,) = w.settle(ready, now=300)
    assert d["state"] == "ready" and not d.get("stuck")
    (d,) = w.settle(trust, now=301)
    assert not d.get("stuck")


def test_watch_report_for_copy_error_details(monkeypatch):
    monkeypatch.setattr(phones, "usb_supported", lambda: True)
    w = phones._UsbWatch()
    assert "no look yet" in w.report()[0]
    lines = [IPHONE % '"storages":[],"tries":3',
             '{"t":"pnp","name":"Apple iPhone","id":"USB\\\\VID_05AC&PID_12A8&MI_00\\\\6&2A1B","cls":"WPD","service":"WUDFWpdMtp","code":0}',
             '{"t":"apple_service","status":"missing"}', 'Get-CimInstance : some warning', '{"t":"end"}']
    monkeypatch.setattr(phones, "_ps_lines", lambda *a, **k: lines)
    w.devices, w.error = w._look()
    text = "\n".join(w.report())
    assert "state trust" in text and "service: missing" in text and "driver WUDFWpdMtp | code 0" in text
    assert "Get-CimInstance : some warning" in text and w.error is None
    monkeypatch.setattr(phones, "_ps_lines", lambda *a, **k: lines[:1])
    assert w._look()[1] and "didn't answer" in w._look()[1]


def test_device_script_does_not_skip_storages_or_errors():
    s = phones.PS_DEVICES
    assert "continue" not in s.split("function Look", 1)[1].split("foreach ($dev", 1)[0]  # every storage is tried
    assert "$r.error = " in s and "$one.error = " in s and "Win32_PnPEntity" in s and "Start-Sleep" in s


def test_an_iphone_windows_only_lists_as_a_usb_device_can_be_reconnected():
    look = phones.parse_look(['{"t":"pnp","name":"Apple Mobile Device USB Composite Device","id":"USB\\\\VID_05AC&PID_12A8\\\\00008030001A2B3C","cls":"USB","service":"usbccgp","code":0}',
                              '{"t":"pnp","name":"Apple iPhone","id":"USB\\\\VID_05AC&PID_12A8&MI_00\\\\7&1","cls":"WPD","service":"","code":28}',
                              '{"t":"end"}'])
    d = look["devices"][0]
    assert d["state"] == "nodriver" and d["pnp_id"] == "USB\\VID_05AC&PID_12A8\\00008030001A2B3C"
    assert phones.UsbSource(d, "").public()["reconnect"] is True


# ------------------------------------------------------------------ in the background, with the page closed
def _say(rx, **kw):
    assert _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s1", **kw}))[0] == 200


def test_wifi_goes_on_in_the_background_until_the_phone_is_done(wifi):
    lib, rx = wifi
    t = time.time() + rx.PAGE_GONE + 1
    assert rx._background_over(t)  # nobody ever connected
    _say(rx, phase="preparing")
    assert not rx._background_over(t)
    _say(rx, phase="sending", total=10, sent=2)
    assert not rx._background_over(t + 20 * 60)  # locked halfway: IDLE_STOP decides
    _say(rx, phase="done")
    assert not rx._background_over(t) and rx._background_over(t + rx.BACKGROUND_IDLE)  # it may send more
    _say(rx, phase="finished")
    rx.unscanned, rx.on_quiet = 1, lambda folders, n: False
    assert not rx._background_over(t)  # what came in goes into the library first
    rx.unscanned = 0
    assert rx._background_over(t)
    rx.last_pc = time.time() - rx.PAGE_GONE - 1
    for _ in range(50):
        if rx.stopped_reason:
            break
        time.sleep(0.1)
    assert rx.stopped_reason == "closed"


def test_wifi_progress_is_in_the_job_list(wifi):
    from familyphotos import jobs

    lib, rx = wifi

    def job():
        return next((j for j in jobs.all_status() if j["key"] == "phone_wifi"), None)

    assert not job()["note"] and not job()["total"]  # waiting for a phone: nothing in the bar
    _say(rx, phase="preparing")
    assert job()["label"] == "Importing from iPhone" and "getting the photos ready" in job()["note"]
    _say(rx, phase="sending", total=50, have=10, sent=4, bytes_total=4000, bytes_sent=1000)
    j = job()
    assert (j["done"], j["total"], j["unit"], j["note"]) == (1000, 4000, "bytes", "5 of 40")
    # the page was closed and opened again: the half-done one doesn't count twice
    rx.phones["s1"]["at"] -= rx.PHONE_STALE + 5
    rx._sync_job()
    assert "unlock" in job()["note"]
    _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s2", "phase": "sending", "total": 30, "sent": 0,
                                                       "bytes_total": 3000, "bytes_sent": 0}))
    assert job()["total"] == 3000 and job()["note"] == "1 of 30"
    _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s2", "phase": "done"}))
    assert not job()["note"] and not job()["total"]


def test_an_import_never_scans_another_library_or_folders_being_moved(base, monkeypatch):
    from familyphotos import server as srv_mod

    url, lib = base
    assert srv_mod._phone_scan(["From phones"], "/somewhere/else") is False

    class Busy:
        def running(self):
            return True

    monkeypatch.setattr(srv_mod.STATE, "reorganizing", Busy())
    assert srv_mod._phone_scan(["From phones"], srv_mod.STATE.lib.lib_dir) is None


def test_two_wifi_receivers_never_share_a_port(wifi):
    lib, rx = wifi
    other = phones.WifiReceiver(lib, "From phones", port=0).start()
    try:
        assert other.port != rx.port
        _say(other, phase="choosing")  # the new one answers, not the old one
    finally:
        other.stop("closed")


# ------------------------------------------------------------------ the phone and the computer on the same Wi-Fi
def test_network_name_from_what_windows_answered(monkeypatch):
    n = phones.parse_network(['noise', '\ufeff{"name":"Sample Wi-Fi","category":"Public","wifi":true}'])
    assert n == {"name": "Sample Wi-Fi", "wifi": True, "public": True}
    assert phones.parse_network(['{"name":"Cable","category":"Private","wifi":false}'])["public"] is False
    assert phones.parse_network(["Get-NetIPAddress : not found"]) == {}


@pytest.mark.skipif(os.name != "nt", reason="asks Windows")
def test_windows_says_which_network_this_is(monkeypatch):
    monkeypatch.delenv("FAMILYPHOTOS_LAN_IP", raising=False)
    lines = phones._ps_lines(phones._ps_script(phones.PS_NETWORK, phones.lan_ip()), timeout=60)
    assert "public" in phones.parse_network(lines), lines


def test_wifi_notices_the_computer_changed_networks(wifi, monkeypatch):
    _, rx = wifi
    assert rx.status()["net"] == "ok"
    monkeypatch.setattr(phones, "lan_ips", lambda: ["192.168.7.7"])
    assert rx.status()["net"] == "changed"
    monkeypatch.setattr(phones, "lan_ips", lambda: [])
    assert rx.status()["net"] == "none"


def test_api_wifi_start_makes_a_new_code_on_another_network(base, monkeypatch):
    url, _ = base
    start = lambda: json.loads(call(url, "/api/phones/wifi/start", {"dest": "From phones"})[1])  # noqa: E731
    first = start()
    assert start()["url"] == first["url"]  # nothing changed: the code on the phone stays good
    from familyphotos import server as srv_mod

    srv_mod.STATE.wifi.ip = "192.168.7.7"  # as if it was started on a network this computer has left
    again = start()
    assert again["on"] and again["ip"] == "127.0.0.1" and again["url"] != first["url"]
    monkeypatch.setattr(phones, "lan_ips", lambda: [])
    srv_mod.STATE.wifi.stop("closed")
    st, raw, _ = call(url, "/api/phones/wifi/start", {"dest": "From phones"})
    assert st == 409 and "same Wi-Fi" in json.loads(raw)["error"]
