"""How long a photo takes to open on a very big drive while the app is still working through it.

    python tools/bench_viewing.py [--photos 140000] [--views 12] [--keep DIR] [--job bestshot|dupes|none] [--shot OUT.png]

Builds a made-up library (rows, plus real picture files for the newest photos), starts the app's server in its own
process with the real background check running, then opens photos in a browser, one at a time, and times when the
sharp photo and the details are on screen. Needs Playwright. Run it before and after a change.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

REAL = 60  # photos with a picture file of their own; the others borrow a preview


def build(lib_dir: str, n: int) -> None:
    import io

    import numpy as np
    from PIL import Image, ImageFilter

    import bench_catalog
    from familyphotos import dupes, faces

    lib = bench_catalog.build(lib_dir, n)
    c, rnd, drive = lib.conn(), random.Random(2), os.path.dirname(lib_dir)
    gen = np.random.default_rng(2)
    os.makedirs(os.path.join(drive, "Pictures", "New"), exist_ok=True)
    thumbs, tiles = [], []
    for k in range(REAL):  # soft shapes with grain: about the size and weight of a phone photo
        small = Image.fromarray(gen.integers(0, 255, (9, 12, 3), dtype=np.uint8)).resize((4000, 3000), Image.Resampling.BICUBIC)
        grain = Image.fromarray(gen.integers(0, 255, (1500, 2000), dtype=np.uint8)).resize((4000, 3000)).convert("RGB")
        img = Image.blend(small, grain, 0.12)
        img.save(os.path.join(drive, "Pictures", "New", f"IMG_{k:04d}.jpg"), quality=93)
        rel = f"thumbs/zz/{k}.jpg"
        os.makedirs(os.path.dirname(os.path.join(lib_dir, rel)), exist_ok=True)
        t = img.resize((512, 384)).filter(ImageFilter.SHARPEN)
        t.save(os.path.join(lib_dir, rel), quality=82)
        thumbs.append(rel)
        b = io.BytesIO()
        t.resize((160, 160)).save(b, "JPEG")
        tiles.append(b.getvalue())
    # a third of the photos are bursts of four that look alike, as on a drive with many phone copies
    rows, ids = [], list(range(1, n + 1))
    i = 0
    while i < n:
        k = 4 if rnd.random() < 0.11 else 1
        base, look = rnd.getrandbits(64), gen.integers(0, 255, 256, dtype=np.uint8)
        day = f"{rnd.randint(1995, 2023)}-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}T{rnd.randint(0, 23):02d}:{rnd.randint(0, 59):02d}"
        for j in range(k):
            if i >= n:
                break
            h = base ^ (1 << rnd.randrange(64)) if j else base
            lk = np.clip(look.astype(int) + gen.integers(-12, 12, 256), 0, 255).astype(np.uint8).tobytes()
            rows.append((f"{h:016x}{120:02x}{110:02x}{100:02x}", lk, f"{day}:{j:02d}", thumbs[i % REAL], ids[i]))
            i += 1
    c.executemany("UPDATE photos SET dhash=?, look=?, taken_at=?, thumb=?, kind='photo', status='ok', date_source='exif' WHERE id=?", rows)
    c.executemany("UPDATE photos SET path=?, folder='Pictures/New', filename=?, ext='.jpg', taken_at=? WHERE id=?",
                  [(f"Pictures/New/IMG_{k:04d}.jpg", f"IMG_{k:04d}.jpg", f"2025-06-01T12:{59 - k // 60:02d}:{59 - k % 60:02d}", k + 1)
                   for k in range(REAL)])
    c.commit()
    store = faces.crop_store(lib)
    fids = [r[0] for r in c.execute("SELECT id FROM faces")]
    store.put_many([(str(f), tiles[f % REAL]) for f in fids])
    dupes.ensure_schema(c)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    lib.close()


def serve(lib_dir: str, job: str) -> None:
    """The app's server with one background check running over and over (in its own process, like the real app)."""
    os.environ["FAMILYPHOTOS_NO_AUTOIMPORT"] = "1"
    from familyphotos import bestshot, dupes, server
    from familyphotos.catalog import Library

    lib = Library(os.path.dirname(lib_dir), lib_dir).hold()
    server.STATE.lib = lib
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(srv.server_address[1], flush=True)
    sys.stdin.readline()  # the page is open: start the work
    if job == "bestshot":
        c = lib.conn()
        bestshot.ensure_schema(c)
        c.execute("DELETE FROM face_quality")
        c.commit()
        server.STATE.bestshot = bestshot.Rater(lib).start()
    while True:
        if job == "dupes":  # what the Duplicates page and the first minutes of the best-shot check do
            dupes.find_groups(lib)
        else:
            time.sleep(1)


def views(port: int, n: int, shot: str | None, settle: float, go) -> list[dict]:
    from playwright.sync_api import sync_playwright

    out = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
        pg.goto(f"http://127.0.0.1:{port}/#/photos?mode=gallery")
        pg.wait_for_selector(".cell")
        go()
        time.sleep(settle)
        for i in range(n):
            pg.evaluate("""(i) => { window.T = { at: performance.now() };
              const end = T.at + 60000;
              const look = () => {
                const im = document.querySelector('.viewer .stage img'), d = document.querySelector('.viewer .info dl');
                if (!T.preview && im && im.complete && im.naturalWidth) T.preview = performance.now() - T.at;
                if (!T.full && im && im.naturalWidth > 1000) T.full = performance.now() - T.at;
                if (!T.details && d) T.details = performance.now() - T.at;
                if (!(T.full && T.details) && performance.now() < end) requestAnimationFrame(look); else T.over = true;
              };
              openViewer(i); requestAnimationFrame(look); }""", i * 4)
            if shot:  # the last photo that wasn't sharp after a second, or else the last photo
                time.sleep(1.0)
                if i == n - 1 or not pg.evaluate("T.full"):
                    pg.screenshot(path=shot, type="jpeg", quality=80)
                    shot = shot if pg.evaluate("T.full") else None
            pg.wait_for_function("T.over", timeout=70000)
            out.append(pg.evaluate("T"))
            pg.evaluate("closeViewer()")
            time.sleep(0.5)
        b.close()
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--photos", type=int, default=140_000)
    ap.add_argument("--views", type=int, default=12)
    ap.add_argument("--keep", help="build into / reuse this folder")
    ap.add_argument("--job", default="bestshot", choices=["bestshot", "dupes", "none"])
    ap.add_argument("--settle", type=float, default=3.0, help="seconds the check has been going before the first photo opens")
    ap.add_argument("--shot", help="save a picture of a photo that is still blurry a second after it was opened (or of the last one)")
    ap.add_argument("--serve", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.serve:
        return serve(a.serve, a.job)
    tmp = a.keep or tempfile.mkdtemp(prefix="fp-view-")
    lib_dir = os.path.join(tmp, "_PhotoLibrary")
    env = {**os.environ, "FAMILYPHOTOS_DATA": os.path.join(tmp, "appdata"), "KINSHELF_LICENCE_OVERRIDE": "on"}
    os.environ.update(env)
    if not os.path.exists(os.path.join(lib_dir, "catalog.sqlite")):
        build(lib_dir, a.photos)
    srv = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--serve", lib_dir, "--job", a.job],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
    try:
        port = int(srv.stdout.readline())

        def go():
            srv.stdin.write("\n")
            srv.stdin.flush()

        got = views(port, a.views, a.shot, a.settle, go)
        for k, label in (("preview", "a picture"), ("full", "the sharp photo"), ("details", "the details")):
            v = [x.get(k) or 60000 for x in got]
            print(f"{label:16s} median {statistics.median(v):7.0f} ms   slowest {max(v):7.0f} ms")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/jobs", timeout=60) as r:
            print("background:", [(j["label"], j["done"], j["total"]) for j in json.loads(r.read())["jobs"]])
    finally:
        srv.terminate()
        if not a.keep:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
