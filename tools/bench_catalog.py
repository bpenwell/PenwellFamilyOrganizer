"""Time the API calls the UI makes all the time, against a big synthetic catalog.

    python tools/bench_catalog.py [--photos 100000] [--keep DIR]

Builds a fake library (no image files: rows only, made-up names) in a temp folder, starts the
real HTTP server on it and times each URL. Each request gets a fresh database connection, as in the
app. Run before and after a change to see what it did.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import statistics
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from familyphotos.catalog import Library  # noqa: E402

GROUPS = {"People": 60, "Places": 300, "Events": 150, "Occasions": 30, "Activities": 80, "Things": 250,
          "Setting": 40, "Keywords": 200}


def build(lib_dir: str, n: int, seed: int = 1) -> Library:
    rnd = random.Random(seed)
    os.makedirs(lib_dir, exist_ok=True)
    lib = Library.create(os.path.dirname(lib_dir), lib_dir, "Bench", "BENCH", "drive")
    c = lib.conn()
    from familyphotos import blur, datefix, dupes

    blur.ensure_schema(c)
    dupes.ensure_schema(c)
    datefix.ensure_schema(c)
    words = ["lake", "beach", "farm", "city", "camp", "trip", "party", "school", "house", "park", "river", "snow"]
    tags = []
    for g, k in GROUPS.items():
        for i in range(k):
            name = f"{g[:3]}{i:03d} {rnd.choice(words)}"
            if g == "Places":
                name = f"Country{i % 5}/Region{i % 40}/Town{i:03d}"
            cur = c.execute("INSERT INTO tags(grp, name) VALUES (?,?)", (g, name))
            tags.append((cur.lastrowid, g))
    for tid, g in tags:
        if g == "People":
            name = c.execute("SELECT name FROM tags WHERE id=?", (tid,)).fetchone()[0]
            c.execute("INSERT INTO people(name, birth_date, aliases) VALUES (?,?,?)",
                      (name, f"{rnd.randint(1930, 2015)}-0{rnd.randint(1, 9)}-1{rnd.randint(0, 9)}", None))
    n_events = n // 30
    folders = [f"Pictures/{1950 + i % 75} {rnd.choice(words)} {i}" for i in range(n // 50)]
    ev_rows = []
    for e in range(1, n_events + 1):
        y = rnd.randint(1950, 2025)
        ev_rows.append((e, rnd.choice(folders), None, None, f"{y}-06-01T00:00:00", f"{y}-06-03T00:00:00", 30,
                        "auto", rnd.choice(["untagged", "untagged", "tagged", "review", "confirmed"])))
    c.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?)", ev_rows)
    rows = []
    srcs = ["exif"] * 8 + ["xmp", "video", "filename", "folder", "file", "suspect", "user"]
    for i in range(1, n + 1):
        kind = "photo" if rnd.random() < 0.9 else ("video" if rnd.random() < 0.8 else "document")
        folder = rnd.choice(folders)
        y = rnd.randint(1950, 2025)
        taken = None if rnd.random() < 0.03 else f"{y}-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}T12:00:00"
        qh = f"q{rnd.randint(0, int(n * 0.95))}"
        status = "ok" if rnd.random() < 0.98 else rnd.choice(["missing", "damaged"])
        rows.append((i, f"{folder}/IMG_{i:06d}.jpg", folder, f"IMG_{i:06d}.jpg", "jpg", kind, rnd.randint(10**5, 10**7),
                     0.0, qh, None, 4000, 3000, taken, rnd.choice(srcs), "Cam", f"Model{rnd.randint(0, 40)}",
                     rnd.uniform(-80, 80) if rnd.random() < 0.3 else None, rnd.uniform(-170, 170), 1,
                     f"thumbs/{i % 256:02x}/{i}.jpg", rnd.randint(1, n_events), status, None, "2024-01-01",
                     f"{rnd.getrandbits(64):016x}", f"k{rnd.randint(0, int(n * 0.97))}",
                     rnd.uniform(0, 400) if kind == "photo" else None, 0))
    c.executemany(
        "INSERT INTO photos(id, path, folder, filename, ext, kind, size, mtime, quick_hash, sha1, width, height,"
        " taken_at, date_source, camera_make, camera_model, lat, lon, orientation, thumb, event_id, status, error,"
        " added_at, dhash, content_key, sharpness, blur_ok) VALUES (%s)" % ",".join("?" * 28), rows)
    pt = []
    for i in range(1, n + 1):
        for tid, _g in rnd.sample(tags, rnd.randint(0, 7)):
            r = rnd.random()
            st = "ok" if r < 0.85 else ("review" if r < 0.97 else "rejected")
            pt.append((i, tid, rnd.choice(["file", "claude", "claude", "user", "face"]), round(rnd.random(), 2), st))
    c.executemany("INSERT OR IGNORE INTO photo_tags(photo_id, tag_id, source, confidence, status) VALUES (?,?,?,?,?)", pt)
    people = [c.execute("SELECT name FROM tags WHERE id=?", (t,)).fetchone()[0] for t, g in tags if g == "People"]
    faces = []
    for f in range(n // 2):
        pid = rnd.randint(1, n)
        named = rnd.random() < 0.6
        faces.append((pid, rnd.random(), rnd.random(), 0.1, 0.1, rnd.random(), None, rnd.randint(1, 3000),
                      rnd.choice(people) if named else None,
                      rnd.choice(["user", "auto", "suggested"]) if named else None))
    c.executemany("INSERT INTO faces(photo_id, x, y, w, h, score, embedding, cluster_id, person, person_source)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?)", faces)
    c.executemany("INSERT INTO stories(target, target_key, title, body) VALUES (?,?,?,?)",
                  [("photo", rows[rnd.randrange(n)][1], "t", "a story about the lake") for _ in range(200)])
    c.executemany("INSERT OR IGNORE INTO date_fixes(photo_id, taken_at, fixed_at) VALUES (?,?,?)",
                  [(rnd.randint(1, n), "2001-01-01T00:00:00", None) for _ in range(300)])
    c.commit()
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    lib.close()
    return lib


URLS = [
    "/api/status",
    "/api/photos?limit=300",
    "/api/photos?limit=300&year=1999",
    "/api/photos?limit=300&q=lake",
    "/api/photos?limit=300&q=Peo003+beach+1990s",
    "/api/photos?limit=300&untagged=1",
    "/api/photos?limit=300&uncertain=1&kind=photo",
    "/api/photos?limit=300&dupes=1",
    "/api/facets",
    "/api/facets?q=lake",
    "/api/facets?year=2001",
    "/api/review",
    "/api/events",
    "/api/people",
    "/api/manage",
    "/api/blurry?limit=200",
]


def run(lib_dir: str, reps: int, urls=URLS) -> dict:
    os.environ["FAMILYPHOTOS_NO_AUTOIMPORT"] = "1"
    from familyphotos import server

    server.STATE.lib = Library(os.path.dirname(lib_dir), lib_dir).hold()  # as open_library does
    srv = server.make_server(0)
    import threading

    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    out = {}
    for u in urls:
        times = []
        for k in range(reps):
            if k == 0:  # first call: cold (as after any edit to the catalog)
                server._cache.clear()
                getattr(server, "_summary_last", {}).clear()
            t = time.perf_counter()
            with urllib.request.urlopen(base + u, timeout=600) as r:
                json.loads(r.read())
            times.append((time.perf_counter() - t) * 1000)
        out[u] = (times[0], statistics.median(times[1:]) if reps > 1 else times[0])
        print(f"{u:48s} first {times[0]:8.1f} ms   repeat {out[u][1]:8.1f} ms", flush=True)
    srv.shutdown()
    server.STATE.lib.release()
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--photos", type=int, default=100_000)
    ap.add_argument("--reps", type=int, default=4)
    ap.add_argument("--keep", help="build into / reuse this folder")
    a = ap.parse_args()
    tmp = a.keep or tempfile.mkdtemp(prefix="fp-bench-")
    lib_dir = os.path.join(tmp, "_PhotoLibrary")
    if not os.path.exists(os.path.join(lib_dir, "catalog.sqlite")):
        t = time.perf_counter()
        build(lib_dir, a.photos)
        print(f"built {a.photos} rows in {time.perf_counter() - t:.1f}s at {tmp}")
    try:
        run(lib_dir, a.reps)
    finally:
        if not a.keep:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
