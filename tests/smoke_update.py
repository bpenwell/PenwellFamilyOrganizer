"""Windows CI check of a real in-app update: the built exe downloads 'itself' from a fake release,
swaps the file, restarts on the same port and cleans up. Run: python tests/smoke_update.py "dist/Family Photos.exe"
(Not collected by pytest.)"""
import hashlib
import http.server
import json
import os
import shutil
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


def main(src):
    work = tempfile.mkdtemp()
    exe = os.path.join(work, "Family Photos.exe")
    shutil.copy(src, exe)
    payload = open(src, "rb").read()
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
    files["/dl/Family.Photos.exe"] = payload
    files["/latest"] = json.dumps({"tag_name": "v99.0.0", "body": "smoke", "html_url": base,
                                   "assets": [{"name": "Family.Photos.exe", "size": len(payload),
                                               "browser_download_url": base + "/dl/Family.Photos.exe",
                                               "digest": "sha256:" + hashlib.sha256(payload).hexdigest()}]}).encode()
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    env = dict(os.environ, FAMILYPHOTOS_UPDATE_URL=base + "/latest", FAMILYPHOTOS_NO_BROWSER="1",
               FAMILYPHOTOS_ROOTS=roots, FAMILYPHOTOS_NO_AUTOIMPORT="1", FAMILYPHOTOS_DATA=os.path.join(work, "data"))
    first = subprocess.Popen([exe, "--port", str(PORT)], env=env, cwd=work)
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
    print("restarted: pid", pid1, "->", st2["pid"])
    first.wait(timeout=30)
    wait_for(lambda: not os.path.exists(exe + ".old"), 60, "old exe cleanup")
    assert os.path.exists(exe) and not os.path.exists(exe + ".download")
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(st2["pid"])], check=False)
    print("in-app update OK")


if __name__ == "__main__":
    main(sys.argv[1])
