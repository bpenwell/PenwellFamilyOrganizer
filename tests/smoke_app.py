"""The finished Mac or Linux download, used the way a family does: opened, a drive looked through, a tape's words, the icon, the window.

    python tests/smoke_app.py dist/HandDownDrive-mac-apple.dmg --pictures out
    python tests/smoke_app.py dist/HandDownDrive-linux.AppImage --pictures out

Nothing here is a stand-in: it's the file people download, on a real Mac or Linux computer. `--pictures` keeps what the window looked like.
(Not collected by pytest. The Windows exe has the same steps in .github/workflows/build.yml; updates are in smoke_update.py.)"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MAC = sys.platform == "darwin"
PORT = 8799


def call(path, body=None, port=PORT, timeout=20, raw=False):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else json.dumps(body).encode(),
                                 headers={"X-Family-Photos": "1", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read() if raw else json.loads(r.read())


def wait_for(fn, secs, what):
    end, last = time.time() + secs, None
    while time.time() < end:
        try:
            v = fn()
            if v:
                return v
        except Exception as e:  # noqa: BLE001 - not there yet
            last = e
        time.sleep(0.5)
    raise SystemExit(f"FAILED waiting for {what} ({last})")


def install(download: str, folder: str) -> str:
    """What a person does with the download. Gives the program to start."""
    os.makedirs(folder, exist_ok=True)
    if not MAC:
        app = os.path.join(folder, "HandDownDrive.AppImage")
        shutil.copy(download, app)
        os.chmod(app, 0o755)
        return app
    at = tempfile.mkdtemp()
    subprocess.run(["hdiutil", "attach", download, "-nobrowse", "-readonly", "-mountpoint", at], check=True, stdout=subprocess.DEVNULL)
    try:
        assert os.path.islink(os.path.join(at, "Applications")), "the .dmg has no Applications folder to drag to"
        app = os.path.join(folder, "Hand-Down Drive.app")
        subprocess.run(["ditto", os.path.join(at, "Hand-Down Drive.app"), app], check=True)
    finally:
        subprocess.run(["hdiutil", "detach", at, "-force"], stdout=subprocess.DEVNULL)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    return os.path.join(app, "Contents", "MacOS", "HandDownDrive")


def stop(p):
    p.terminate()
    try:
        p.wait(20)
    except subprocess.TimeoutExpired:
        p.kill()


def works(program: str, work: str) -> None:
    from tests import sample_drive, smoke_documents

    drive = os.path.join(work, "drive")
    os.makedirs(drive)
    sample_drive.build(drive)
    env = dict(os.environ, FAMILYPHOTOS_NO_BROWSER="1", FAMILYPHOTOS_NO_UPDATE_CHECK="1", FAMILYPHOTOS_ROOTS=drive,
               FAMILYPHOTOS_DATA=os.path.join(work, "data"))
    t = time.time()
    p = subprocess.Popen([program, "--port", str(PORT)], env=env)
    try:
        st = wait_for(lambda: call("/api/status"), 90, "the app")
        took = time.time() - t
        print(f"answers after {took:.1f} s: version {st['version']} on {st['os']}")
        assert took < 25, "nobody waits that long for an app to open"
        assert st["os"] == ("mac" if MAC else "linux") and st["ffmpeg"], st
        models = call("/api/faces/support")
        assert models["models_ready"] and models["people_ready"], f"the face models aren't in the app: {models}"
        assert "libheif" in call("/api/notices")["text"], "the open-source notices aren't in the app"
        assert any(v["version"] == st["version"] for v in call("/api/changelog")["versions"]), "What's new isn't in the app"
        assert b"Hand-Down Drive" in call("/", raw=True)
        assert "Brazil" in str(call("/api/map/names?x0=0&y0=0&x1=1048576&y1=1048576&z=2")) and len(call("/map/world.bin", raw=True)) > 1e6, "the map isn't in the app"
        d = call("/api/drives")["drives"][0]
        call("/api/scan", {"volume_id": d["volume_id"], "store": "drive"})
        lib = wait_for(lambda: (lambda s: s["library"] if (s["scan"] or {}).get("state") == "done" else None)(call("/api/status")), 120, "the scan")
        found = call("/api/photos?limit=100")
        items = found.get("items") or found.get("photos")
        print("library:", lib["stats"])
        assert len(items) > 5, found
        kinds = {i["kind"] for i in items}
        assert {"photo", "video"} <= kinds, kinds  # ffmpeg read the video
        shown = 0
        for i in items:
            try:
                shown += len(call(f"/thumb/{i['id']}", raw=True)) > 300 and len(call(f"/media/{i['id']}", raw=True)) > 300
            except urllib.error.HTTPError:  # one of the sample photos is damaged on purpose
                pass
        assert shown >= len(items) - 1, (shown, len(items))
        smoke_documents.look(call, wait_for, drive)
        speech = call("/api/transcribe")
        assert speech["setup"]["supported"] and speech["setup"]["download_mb"] < 500, speech["setup"]
    finally:
        stop(p)
    print("library, faces, video and speech to text OK")


def real_drives(program: str, work: str) -> None:
    """The list of drives as it is on this computer, with a drive plugged in that a Windows computer could have made."""
    if MAC:
        img = os.path.join(work, "usb.dmg")
        subprocess.run(["hdiutil", "create", "-size", "300m", "-fs", "ExFAT", "-volname", "FAMILY", img, "-quiet"], check=True)
        subprocess.run(["hdiutil", "attach", img, "-quiet"], check=True)
        root = "/Volumes/FAMILY"
    else:
        img, root = os.path.join(work, "usb.img"), "/mnt/FAMILY"
        with open(img, "wb") as f:
            f.truncate(300 << 20)
        subprocess.run(["mkfs.vfat", "-F", "32", "-i", "1a2b3c4d", img], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["sudo", "mkdir", "-p", root], check=True)
        subprocess.run(["sudo", "mount", "-o", f"loop,uid={os.getuid()}", img, root], check=True)
        # the system notes a new drive's number a moment later; somebody who plugs one in takes longer than that to open the app
        wait_for(lambda: os.path.exists("/dev/disk/by-uuid/1A2B-3C4D"), 20, "the system to know the new drive")
    env = dict(os.environ, FAMILYPHOTOS_NO_BROWSER="1", FAMILYPHOTOS_NO_UPDATE_CHECK="1", FAMILYPHOTOS_DATA=os.path.join(work, "data-drives"))
    p = subprocess.Popen([program, "--port", str(PORT)], env=env)
    try:
        wait_for(lambda: call("/api/status"), 90, "the app")
        ds = call("/api/drives")["drives"]
        print("drives:", [(d["root"], d["label"], d["type"], d["fs"], d["volume_id"]) for d in ds])
        d = next(d for d in ds if d["root"] == root)
        assert d["label"] == "FAMILY" and not d["read_only"] and len(d["volume_id"]) >= 8, d
        if not MAC:
            assert d["volume_id"] == "1A2B3C4D", "not the number Windows gives this drive"
        assert any(x["label"] == "Home folder" for x in ds)
        shutil.copytree(os.path.join(work, "drive"), root, dirs_exist_ok=True, ignore=shutil.ignore_patterns("_PhotoLibrary"))
        os.makedirs(os.path.join(root, "Été à Orléans"))
        shutil.copy(next(os.path.join(a, f) for a, _d, fs in os.walk(os.path.join(work, "drive")) for f in fs if f.lower().endswith(".jpg")),
                    os.path.join(root, "Été à Orléans", "Noël.jpg"))
        call("/api/scan", {"volume_id": d["volume_id"], "store": "drive"})
        wait_for(lambda: (call("/api/status")["scan"] or {}).get("state") == "done", 120, "the scan of the drive")
        n = call("/api/status")["library"]["stats"]
        call("/api/scan", {})  # a second look finds nothing new, whatever way this computer spells é
        wait_for(lambda: (call("/api/status")["scan"] or {}).get("state") == "done", 120, "the second scan")
        again = call("/api/status")["library"]["stats"]
        assert {k: n[k] for k in n if k in ("photos", "videos")} == {k: again[k] for k in n if k in ("photos", "videos")}, (n, again)
    finally:
        stop(p)
        subprocess.run(["hdiutil", "detach", root, "-force"] if MAC else ["sudo", "umount", root], stdout=subprocess.DEVNULL)
    print("drives OK")


def icon(program: str, work: str) -> None:
    if MAC:
        return
    env = dict(os.environ, FAMILYPHOTOS_NO_BROWSER="1", FAMILYPHOTOS_NO_UPDATE_CHECK="1", FAMILYPHOTOS_DATA=os.path.join(work, "data-icon"),
               HOME=os.path.join(work, "home"), XDG_DATA_HOME=os.path.join(work, "home", ".local", "share"))
    os.makedirs(os.path.join(work, "home", "Downloads"))
    there = os.path.join(work, "home", "Downloads", "HandDownDrive-linux.AppImage")
    shutil.copy2(program, there)
    p = subprocess.Popen([there, "--port", str(PORT)], env=env)
    try:
        wait_for(lambda: call("/api/status"), 90, "the app")
        st = call("/api/desktop-icon", {"do": "add"})
        assert st["on_desktop"] and st["menu"], st
    finally:
        stop(p)
    entry = os.path.join(env["XDG_DATA_HOME"], "applications", "handdowndrive.desktop")
    subprocess.run(["desktop-file-validate", entry], check=True)
    os.remove(there)  # Downloads is tidied
    run = next(x for x in open(entry) if x.startswith("Exec=")).split('"')[1]
    p = subprocess.Popen([run, "--port", str(PORT)], env=env)
    try:
        wait_for(lambda: call("/api/status"), 90, "the app from the list of apps")
    finally:
        stop(p)
    print("list of apps OK")


def in_the_log(picture: str) -> None:
    """A smaller copy as text, to look at the window from the log alone: grep PICTURE, cut -d' ' -f2 | base64 -d > window.jpg"""
    import base64
    import io

    from PIL import Image

    im, buf = Image.open(picture).convert("RGB"), io.BytesIO()
    im.thumbnail((1400, 1400))
    im.save(buf, "JPEG", quality=80)
    text = base64.b64encode(buf.getvalue()).decode()
    for i in range(0, len(text), 4000):
        print("PICTURE", text[i:i + 4000])


def window(program: str, work: str, pictures: str | None) -> None:
    """The window opens and shows the library, a second start hands over to it, and closing it ends the app."""
    data = os.path.join(work, "data")
    env = dict(os.environ, FAMILYPHOTOS_NO_UPDATE_CHECK="1", FAMILYPHOTOS_DATA=data, FAMILYPHOTOS_ROOTS=os.path.join(work, "drive"))
    p = subprocess.Popen([program, "--port", str(PORT)], env=env)
    try:
        wait_for(lambda: call("/api/status"), 90, "the app")
        d = call("/api/drives")["drives"][0]
        assert call("/api/open", {"volume_id": d["volume_id"]})["opened"]
        # the window's own page asks for pictures once it shows the library
        log = os.path.join(data, "family-photos.log")
        time.sleep(12)
        text = open(log, encoding="utf-8").read()
        assert p.poll() is None, "the app quit on its own\n" + text
        assert "no desktop window" not in text and "desktop window failed" not in text and "no window" not in text, text
        assert not call("/api/status")["in_browser"], "it opened in a browser tab, not in a window"
        if pictures:
            os.makedirs(pictures, exist_ok=True)
            out = os.path.join(pictures, f"window-{'mac' if MAC else 'linux'}.png")
            if MAC:
                subprocess.run(["screencapture", "-x", out], check=False)
            else:
                from PIL import ImageGrab

                ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).save(out)
            if os.path.exists(out):
                in_the_log(out)
        q = subprocess.run([program, "--port", str(PORT)], env=env, timeout=60)
        assert q.returncode == 0 and p.poll() is None
        if MAC:
            subprocess.run(["osascript", "-e", 'tell application id "com.handdowndrive.app" to quit'], check=False, timeout=60)
        else:
            subprocess.run(["pkill", "-TERM", "-f", f"user-data-dir={data}/window"], check=True)
        try:
            p.wait(40)
        except subprocess.TimeoutExpired:
            if not MAC:  # build computers don't always let one program close another
                raise SystemExit("FAILED: the window was closed and the app went on")
            print("(the Mac wouldn't pass on the request to quit)")
    finally:
        stop(p)
    print("window OK")


def main(download: str, pictures: str | None) -> None:
    work = os.path.realpath(tempfile.mkdtemp())
    program = install(os.path.abspath(download), os.path.join(work, "Applications"))
    works(program, work)
    window(program, work, pictures)
    icon(program, work)
    real_drives(program, work)
    print("the download works")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[sys.argv.index("--pictures") + 1] if "--pictures" in sys.argv else None)
