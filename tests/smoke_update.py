"""CI check of a real in-app update on Windows, Mac and Linux: the built app downloads 'itself' from a fake release,
swaps the file, restarts on the same port and cleans up. Run: python tests/smoke_update.py "dist/HandDownDrive.exe"

With a second exe, the first one is the installed copy and the second is the update it is offered:
python tests/smoke_update.py "old/Family Photos.exe" "dist/HandDownDrive.exe" checks that the last release from
before the rename finds, installs and restarts into the renamed exe, keeping its own file name and data folder.
Either way the installed copy is named 'Family Photos.exe', like every install from before the rename.
On a Mac and on Linux the file is the .dmg or the .AppImage: python tests/smoke_update.py dist/HandDownDrive-linux.AppImage
(Not collected by pytest.)"""
import hashlib
import http.server
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

PORT = 8798


def call(path, body=None, timeout=5):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}",
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"X-Family-Photos": "1", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def wait_for(fn, secs, what):
    end = time.time() + secs
    while time.time() < end:
        try:
            v = fn()
            if v:
                return v
        except Exception:
            pass
        time.sleep(1)
    raise SystemExit(f"FAILED waiting for {what}")


def alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        # one that ended stays in the list until its parent has looked
        return "Z" not in subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in out


def main(src, new=None, window=False):
    """window=True runs the copy with its desktop window, as the family uses it, and checks that the old copy
    really exits after the update (a copy left running keeps the catalog busy: "database is locked")."""
    work = tempfile.mkdtemp()
    if os.name == "nt":
        exe = start = os.path.join(work, "Family Photos.exe")
        shutil.copy(src, exe)
    else:
        from smoke_app import install

        work = os.path.realpath(work)  # a Mac's temp folder is behind a link
        start = install(src, os.path.join(work, "Applications"))
        exe = start.partition("/Contents/")[0]
    payload = open(new or src, "rb").read()
    roots = os.path.join(work, "roots")
    os.makedirs(roots)

    files = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = files.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    name = "HandDownDrive.exe" if os.name == "nt" else os.path.basename(new or src)
    files["/dl/" + name] = payload
    files["/latest"] = json.dumps({"tag_name": "v99.0.0", "body": "smoke", "html_url": base,
                                   "assets": [{"name": name, "size": len(payload),
                                               "browser_download_url": base + "/dl/" + name,
                                               "digest": "sha256:" + hashlib.sha256(payload).hexdigest()}]}).encode()
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    env = dict(os.environ, FAMILYPHOTOS_UPDATE_URL=base + "/latest", FAMILYPHOTOS_NO_BROWSER="1",
               FAMILYPHOTOS_ROOTS=roots, FAMILYPHOTOS_NO_AUTOIMPORT="1", FAMILYPHOTOS_DATA=os.path.join(work, "data"))
    if window:
        env.pop("FAMILYPHOTOS_NO_BROWSER")
        env.pop("FAMILYPHOTOS_NO_WINDOW", None)
    was = os.stat(exe).st_ino
    first = subprocess.Popen([start, "--port", str(PORT)], env=env, cwd=work)
    st = wait_for(lambda: call("/api/status"), 60, "first start")
    pid1 = st["pid"]
    print("ffmpeg:", st.get("ffmpeg"))
    assert st.get("ffmpeg"), "ffmpeg was not bundled into the exe"
    cl = call("/api/changelog")
    assert any(v["version"] == st["version"] for v in cl["versions"]), "CHANGELOG.md was not bundled into the exe"
    up = wait_for(lambda: call("/api/update?check=1"), 30, "update check")
    print("check:", {k: up[k] for k in ("current", "latest", "available", "can_install", "blocker")})
    assert up["available"] and up["can_install"], up
    call("/api/update/install", {})
    st2 = wait_for(lambda: (lambda s: s if s["pid"] != pid1 else None)(call("/api/status")), 120, "restart")
    print("restarted: pid", pid1, "->", st2["pid"], "version", st["version"], "->", st2["version"])
    if os.name != "nt":
        assert os.stat(exe).st_ino != was, "the app on this computer is still the old one"
    elif new:
        assert open(exe, "rb").read() == payload, "the installed file isn't the new exe"
        assert os.path.isdir(os.path.join(work, "data")), "the new version lost the settings folder"
    try:
        first.wait(timeout=30)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"FAILED: the old copy (pid {first.pid}) is still running 30 s after the update")
    end = time.time() + 30
    while alive(pid1) and time.time() < end:
        time.sleep(1)
    if alive(pid1):
        raise SystemExit(f"FAILED: the old copy's app process (pid {pid1}) is still running after the update")
    wait_for(lambda: not os.path.exists(exe + ".old"), 60, "old exe cleanup")
    assert os.path.exists(exe) and not os.path.exists(exe + ".download")
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(st2["pid"])], check=False)
    else:
        os.kill(st2["pid"], signal.SIGTERM)
    print("in-app update OK")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--window"]
    main(args[0], args[1] if len(args) > 1 else None, window="--window" in sys.argv)
