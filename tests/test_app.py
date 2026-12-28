import hashlib
import json
import os
import threading
import time
import urllib.request

import pytest

from familyphotos import claude_tags, drives, search
from familyphotos.catalog import Library
from familyphotos.scanner import ScanJob

from .sample_drive import build


@pytest.fixture()
def env(tmp_path, monkeypatch):
    root = build(str(tmp_path / "drive"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", root)
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    return root


def scan(lib):
    job = ScanJob(Library(lib.drive_root, lib.lib_dir), include_documents=True).start()
    job._thread.join(120)
    if job._thread.is_alive():
        job.cancel()
        job._thread.join(30)
    assert job.state == "done", job.message
    return job


@pytest.fixture()
def lib(env):
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    return lib


def paths_of(lib, q, **params):
    p = {"q": [q]}
    p.update({k: [v] for k, v in params.items()})
    return sorted(i["path"] for i in search.find_photos(lib, p)["items"])


def test_drive_listing_finds_library(lib):
    d = drives.list_drives()[0]
    assert d["has_library"] and d["library_info"]["name"] == "Test"


def test_scan_contents(lib):
    c = lib.conn()
    paths = {r[0] for r in c.execute("SELECT path FROM photos")}
    assert "Pictures/Maine/IMG_1001.jpg" in paths
    assert not any(p.startswith("System Volume Information") for p in paths)
    assert not any(p.endswith("Thumbs.db") for p in paths)
    assert c.execute("SELECT status FROM photos WHERE path LIKE '%broken.jpg'").fetchone()[0] == "damaged"
    s = lib.stats()
    assert s["gps"] == 1 and s["uncertain"] >= 2
    # thumbnails exist for normal photos
    t = c.execute("SELECT thumb FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()[0]
    assert os.path.isfile(os.path.join(lib.lib_dir, t))
    # lake trip splits into events by time gaps (Jul 4 / Jul 6 / Jul 10)
    n = c.execute("SELECT COUNT(DISTINCT event_id) FROM photos WHERE folder='Pictures/2005 Lake Trip'").fetchone()[0]
    assert n == 3


def test_rescan_is_incremental(lib):
    job = scan(lib)
    assert job.new == 0 and job.updated == 0


def test_xmp_tags_and_search(lib):
    assert paths_of(lib, "Alex in Maine") == ["Pictures/Maine/IMG_1001.jpg"]
    assert paths_of(lib, "Bar Harbor") == ["Pictures/Maine/IMG_1001.jpg"]
    assert paths_of(lib, "2005") == [
        "Pictures/2005 Lake Trip/DSC0001.jpg", "Pictures/2005 Lake Trip/DSC0002.jpg",
        "Pictures/2005 Lake Trip/DSC0003.jpg", "Pictures/2005 Lake Trip/DSC0004.jpg",
        "Pictures/Copies/DSC0001 (copy).jpg",
    ]
    assert "Pictures/Phone Backup/IMG_20090704_153012.jpg" in paths_of(lib, "2000s")
    assert paths_of(lib, "lake trip") and all("Lake Trip" in p for p in paths_of(lib, "lake trip"))


def test_age_search(lib):
    lib.set_person("Alex", "2002-05-01", "")
    chips = search.parse_query(lib, "Alex when he was 10")
    age = [c for c in chips if c["type"] == "age"][0]
    assert age["from_date"] == "2012-05-01"
    assert paths_of(lib, "Alex when he was 10") == ["Pictures/Maine/IMG_1001.jpg"]
    assert paths_of(lib, "Alex at 9") == []


def test_claude_import_and_review(lib):
    c = lib.conn()
    ev = c.execute("SELECT event_id FROM photos WHERE path='Pictures/2005 Lake Trip/DSC0001.jpg'").fetchone()[0]
    batch = {
        "events": [{"event_id": ev, "name": "2005 Lake Tahoe Trip", "name_confidence": 0.9,
                    "place": "USA/California/Lake Tahoe", "place_confidence": 0.6, "occasions": ["vacation"]}],
        "photos": [
            {"path": "Pictures/2005 Lake Trip/DSC0002.jpg", "tags": [
                {"group": "Activities", "name": "swimming", "confidence": 0.95},
                {"group": "Things", "name": "bonfire", "confidence": 0.5}]},
            {"path": "Pictures/Downloads 2016-03-02/scan0001.jpg", "date_estimate": {"year": 1985, "confidence": 0.6}},
            {"path": "does/not/exist.jpg", "tags": [{"group": "Things", "name": "x", "confidence": 1}]},
        ],
    }
    os.makedirs(os.path.join(lib.lib_dir, "claude-tags"), exist_ok=True)
    with open(os.path.join(lib.lib_dir, "claude-tags", "2026-12-19-a.json"), "w") as f:
        json.dump(batch, f)
    r = claude_tags.import_pending(lib)
    assert r["files"] == 1 and r["events"] == 1 and r["dates"] == 1 and r["skipped"] == 1
    assert claude_tags.import_pending(lib)["files"] == 0  # not imported twice
    assert paths_of(lib, "Lake Tahoe Trip") == ["Pictures/2005 Lake Trip/DSC0001.jpg", "Pictures/2005 Lake Trip/DSC0002.jpg"]
    assert paths_of(lib, "swimming") == ["Pictures/2005 Lake Trip/DSC0002.jpg"]
    assert paths_of(lib, "1985") == ["Pictures/Downloads 2016-03-02/scan0001.jpg"]
    items = claude_tags.review_items(lib)
    names = {i["name"] for i in items}
    assert "USA/California/Lake Tahoe" in names and "bonfire" in names and "swimming" not in names
    bonfire = [i for i in items if i["name"] == "bonfire"][0]
    claude_tags.review_decide(lib, [{"photo_id": bonfire["photo_id"], "tag_id": bonfire["tag_id"], "accept": False}])
    assert paths_of(lib, "bonfire") == []
    # a rescan keeps Claude's date estimate
    scan(lib)
    assert paths_of(lib, "1985") == ["Pictures/Downloads 2016-03-02/scan0001.jpg"]


def test_this_is_writes_known_places(lib):
    c = lib.conn()
    ids = [r[0] for r in c.execute("SELECT id FROM photos WHERE folder='Pictures/2005 Lake Trip'")]
    r = claude_tags.this_is(lib, ids, "Grandma's cabin", "USA/California/Lake Tahoe", "dock with a red canoe")
    assert r["tagged"] == 4
    kp = claude_tags.load_known_places(lib)
    assert kp["places"][0]["name"] == "Grandma's cabin" and kp["places"][0]["years"] == [2005, 2005]
    assert len(paths_of(lib, "grandma's cabin")) == 4
    assert len(paths_of(lib, "Lake Tahoe")) == 4


def test_work_list(lib):
    p = claude_tags.write_work_list(lib, 5)
    data = json.load(open(p))
    assert len(data["events"]) == 5 and data["mode"] == "batch"
    assert all("path" in ph for e in data["events"] for ph in e["photos"])
    assert any("thumb" in ph for e in data["events"] for ph in e["photos"])


def test_catalog_kept_on_computer(env, tmp_path):
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], drives.local_library_dir(d["volume_id"]), "Local", d["volume_id"], "computer")
    scan(lib)
    assert not os.path.exists(os.path.join(env, drives.LIB_DIR))
    assert drives.list_drives()[0]["library_on"] == "computer"


# ------------------------------------------------------------------ HTTP API

@pytest.fixture()
def server(env):
    from familyphotos import server as srv_mod

    srv_mod.STATE.__init__()
    srv = srv_mod.make_server(0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def call(base, path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    h = {"Content-Type": "application/json"}
    if body is not None:
        h["X-Family-Photos"] = "1"
    h.update(headers or {})
    req = urllib.request.Request(base + path, data=data, headers=h)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def test_http_flow(server):
    st, body, _ = call(server, "/api/drives")
    d = json.loads(body)["drives"][0]
    assert not d["has_library"]
    st, body, _ = call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    assert st == 200, body
    for _ in range(120):
        s = json.loads(call(server, "/api/scan")[1])
        if s["state"] in ("done", "error"):
            break
        time.sleep(0.25)
    assert s["state"] == "done", s
    st, body, _ = call(server, "/api/photos?q=" + urllib.request.quote("Alex in Maine"))
    res = json.loads(body)
    assert res["total"] == 1
    pid = res["items"][0]["id"]
    assert call(server, f"/thumb/{pid}")[0] == 200
    st, img, _ = call(server, f"/media/{pid}")
    assert st == 200 and img[:2] == b"\xff\xd8"
    # posts without the app header are refused (blocks other websites)
    st, _, _ = call(server, "/api/settings", {"organize": True}, headers={"X-Family-Photos": "0"})
    assert st == 403
    assert call(server, "/api/settings", {"organize": True})[0] == 200
    assert call(server, "/api/tags", {"ids": [pid], "add": [{"group": "Things", "name": "boat"}]})[0] == 200
    assert json.loads(call(server, "/api/photos?q=boat")[1])["total"] == 1
    # video range request
    vids = json.loads(call(server, "/api/photos?kind=video")[1])["items"]
    if vids:
        st, chunk, hdrs = call(server, f"/media/{vids[0]['id']}", headers={"Range": "bytes=0-99"})
        assert st == 206 and len(chunk) == 100
    # wrong Host header is refused (DNS rebinding)
    st, _, _ = call(server, "/api/status", headers={"Host": "evil.example"})
    assert st == 403
    st, html, _ = call(server, "/")
    assert b"app.js" in html
    facets = json.loads(call(server, "/api/facets")[1])
    assert any(y["y"] == "2005" for y in facets["years"])


def test_suspect_camera_dates(tmp_path):
    from PIL import Image
    from familyphotos import metadata

    def mk(name, date, make=None, software=None, original=True):
        im = Image.new("RGB", (50, 50))
        ex = Image.Exif()
        if make:
            ex[271] = make
            ex[272] = make + " S5"
        if software:
            ex[305] = software
        if original:
            ex.get_ifd(0x8769)[36867] = date
        else:
            ex[306] = date
        p = tmp_path / "1970s prints" / name
        p.parent.mkdir(exist_ok=True)
        im.save(p, exif=ex)
        return metadata.read_metadata(str(p), f"1970s prints/{name}")

    reset = mk("a.jpg", "1980:01:01 00:05:00", make="Canon")
    assert reset["date_source"] == "folder"  # folder "1970s" beats a clock-reset date
    scanned = mk("b.jpg", "2021:03:04 10:00:00", software="Adobe Photoshop CS6")
    assert scanned["date_source"] == "folder"
    real = mk("c.jpg", "2007:06:01 12:00:00", make="Canon")
    assert real["date_source"] == "exif"


def test_documents_and_stories(lib):
    c = lib.conn()
    docs = {r[0]: r[1] for r in c.execute("SELECT path, taken_at FROM photos WHERE kind='document'")}
    assert docs["Documents/Letters/1994-08-02 letter from grandma.txt"].startswith("1994-08-02")
    assert "Documents/recipe card.pdf" in docs
    assert paths_of(lib, "", kind="document") == sorted(docs)
    pid, ev = c.execute("SELECT id, event_id FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()
    lib.save_story("photo", "Pictures/Maine/IMG_1001.jpg", "We flew there and stayed for a week.", author="Tester")
    lib.save_story("person", "Alex", "Alex loved the ocean.")
    lake = c.execute("SELECT event_id FROM photos WHERE path='Pictures/2005 Lake Trip/DSC0001.jpg'").fetchone()[0]
    lib.save_story("event", str(lake), "Drove up with the canoe on the roof.")
    stories = lib.stories_for_photo(pid)
    assert [s["target"] for s in stories] == ["photo", "person"]
    assert paths_of(lib, "flew week") == ["Pictures/Maine/IMG_1001.jpg"]
    assert paths_of(lib, "canoe") == ["Pictures/2005 Lake Trip/DSC0001.jpg", "Pictures/2005 Lake Trip/DSC0002.jpg"]
    data = json.load(open(os.path.join(lib.lib_dir, "stories.json")))
    assert len(data["stories"]) == 3
    with pytest.raises(ValueError):
        lib.save_story("photo", "x", "   ")


def test_merge_into_master(lib, tmp_path):
    """Tags and stories made on one drive land on a master drive with the same photos in other folders."""
    import shutil
    from familyphotos import merge

    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path='Pictures/2005 Lake Trip/DSC0002.jpg'").fetchone()[0]
    lib.set_tag(pid, "Activities", "swimming", "user")
    lib.set_tag(pid, "Things", "bonfire", "claude", 0.5, "review")
    lib.set_person("Alex", "2002-05-01", "Al")
    lib.save_story("photo", "Pictures/2005 Lake Trip/DSC0002.jpg", "We swam to the raft.")
    lib.save_story("person", "Alex", "Loved the water.")
    scan_id = c.execute("SELECT id FROM photos WHERE path='Pictures/Downloads 2016-03-02/scan0001.jpg'").fetchone()[0]
    c.execute("UPDATE photos SET taken_at='1985-06-01T12:00:00', date_source='user' WHERE id=?", (scan_id,))
    c.commit()
    claude_tags.this_is(lib, [pid], "Grandma's cabin", "USA/California/Lake Tahoe")

    master_root = tmp_path / "master"
    shutil.copytree(os.path.join(lib.drive_root, "Pictures"), master_root / "Archive" / "Old Pics")
    master = Library.create(str(master_root), str(master_root / "_PhotoLibrary"), "Master", "M", "drive")
    scan(master)
    r = merge.merge_library(lib, master)
    assert r["both"] >= 9 and r["tags"] >= 2 and r["stories"] == 2
    assert paths_of(master, "swimming") == ["Archive/Old Pics/2005 Lake Trip/DSC0002.jpg"]
    assert paths_of(master, "raft") == ["Archive/Old Pics/2005 Lake Trip/DSC0002.jpg"]
    assert paths_of(master, "1985") == ["Archive/Old Pics/Downloads 2016-03-02/scan0001.jpg"]
    assert paths_of(master, "Alex when he was 10") == ["Archive/Old Pics/Maine/IMG_1001.jpg"]
    kp = claude_tags.load_known_places(master)["places"][0]
    assert kp["confirmed_photos"] == ["Archive/Old Pics/2005 Lake Trip/DSC0002.jpg"]
    again = merge.merge_library(lib, master)
    assert again["stories"] == 0  # running it twice doesn't duplicate stories


def test_inventory_sha1_import(lib, tmp_path):
    from familyphotos import inventory

    c = lib.conn()
    size = c.execute("SELECT size FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()[0]
    c.execute("UPDATE photos SET sha1=NULL")
    csv_path = tmp_path / "inventory.csv"
    csv_path.write_text(
        '\ufeff"Path","Root","Size","Sha1"\n'
        f'"F:\\Pictures\\Maine\\IMG_1001.jpg","F:\\","{size}","{"a" * 40}"\n'
        '"F:\\Pictures\\Maine\\gone.jpg","F:\\","10","' + "b" * 40 + '"\n'
        '"F:\\Pictures\\Misc\\old print.png","F:\\","1",""\n',
        encoding="utf-8",
    )
    r = inventory.import_inventory(lib, str(csv_path))
    assert r == {"rows": 3, "with_sha1": 2, "matched": 1, "size_mismatch": 0, "not_in_catalog": 1}
    assert c.execute("SELECT sha1 FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()[0] == "a" * 40


def test_scan_picks_up_inventory(env, tmp_path):
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "T", d["volume_id"], "drive")
    size = os.path.getsize(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"))
    with open(os.path.join(lib.lib_dir, "inventory.csv"), "w", encoding="utf-8") as f:
        f.write(f'"Path","Size","Sha1"\n"F:\\Pictures\\Maine\\IMG_1001.jpg","{size}","{"c" * 40}"\n')
    job = scan(lib)
    assert "earlier file list" in job.message
    with open(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"), "rb") as f:  # what the scan read itself counts for more than an old list
        real = hashlib.sha1(f.read()).hexdigest()
    assert lib.conn().execute("SELECT sha1 FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()[0] == real


def test_moved_files_keep_tags_and_stories(lib):
    import shutil

    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()[0]
    lib.set_tag(pid, "Activities", "kayaking", "user")
    lib.save_story("photo", "Pictures/Maine/IMG_1001.jpg", "Paddled out at sunset.")
    shutil.move(os.path.join(lib.drive_root, "Pictures", "Maine"), os.path.join(lib.drive_root, "Pictures", "2012 Bar Harbor"))
    os.rename(os.path.join(lib.drive_root, "Pictures", "2012 Bar Harbor", "IMG_1001.jpg"),
              os.path.join(lib.drive_root, "Pictures", "2012 Bar Harbor", "sunset.jpg"))
    job = scan(lib)
    assert job.moved == 1 and job.new == 0
    assert paths_of(lib, "kayaking") == ["Pictures/2012 Bar Harbor/sunset.jpg"]
    assert paths_of(lib, "paddled sunset") == ["Pictures/2012 Bar Harbor/sunset.jpg"]
    assert c.execute("SELECT id FROM photos WHERE path='Pictures/2012 Bar Harbor/sunset.jpg'").fetchone()[0] == pid
    assert c.execute("SELECT COUNT(*) FROM photos WHERE status='missing'").fetchone()[0] == 0


def test_worklist_written_automatically(lib):
    wl = os.path.join(lib.lib_dir, "claude-work", "next-events.json")
    assert os.path.isfile(wl)  # written at the end of the scan
    first = json.load(open(wl))
    ev = first["events"][0]["event_id"]
    with open(os.path.join(lib.lib_dir, "claude-tags", "auto.json"), "w") as f:
        json.dump({"events": [{"event_id": ev, "name": "Test Trip", "name_confidence": 0.9}]}, f)
    os.remove(wl)
    claude_tags.refresh_all_connected()  # what app startup does
    nxt = json.load(open(wl))
    assert ev not in [e["event_id"] for e in nxt["events"]]
    assert paths_of(lib, "Test Trip")


def test_full_list_button_and_job_ownership(lib):
    wl = claude_tags.work_list_path(lib)
    full = json.load(open(claude_tags.write_work_list(lib)))
    assert full["mode"] == "full" and full["written_by"] == "app"
    assert full["event_count"] == lib.stats()["events_untagged"]
    # the job rewrites the list itself; app refreshes must not clobber it
    with open(wl, "w") as f:
        json.dump({"written_by": "claude", "events": []}, f)
    claude_tags.refresh(lib)
    assert json.load(open(wl))["written_by"] == "claude"
    # an answer the app hasn't imported yet still counts as done when the list is regenerated
    ev = full["events"][0]["event_id"]
    with open(os.path.join(lib.lib_dir, "claude-tags", "not-imported-yet.json"), "w") as f:
        json.dump({"events": [{"event_id": ev, "name": "X"}]}, f)
    again = json.load(open(claude_tags.write_work_list(lib)))
    assert ev not in [e["event_id"] for e in again["events"]]
    assert again["event_count"] == full["event_count"] - 1
    # partial answers don't mark an event done
    ev2 = again["events"][0]["event_id"]
    with open(os.path.join(lib.lib_dir, "claude-tags", "partial.json"), "w") as f:
        json.dump({"events": [{"event_id": ev2, "name": "Y", "complete": False}]}, f)
    claude_tags.import_pending(lib)
    assert lib.conn().execute("SELECT status FROM events WHERE id=?", (ev2,)).fetchone()[0] == "untagged"


def test_tiles_and_response_cache(server, env, tmp_path):
    from PIL import Image
    import io

    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive"})
    for _ in range(120):
        if json.loads(call(server, "/api/scan")[1])["state"] == "done":
            break
        time.sleep(0.25)
    res = json.loads(call(server, "/api/photos?q=Maine")[1])
    pid = res["items"][0]["id"]
    st, tile, _ = call(server, f"/thumb/{pid}")
    st2, big, _ = call(server, f"/thumb/{pid}?s=l")
    assert st == st2 == 200
    assert max(Image.open(io.BytesIO(tile)).size) == 256 and max(Image.open(io.BytesIO(big)).size) == 512
    assert os.path.isfile(os.path.join(env, "_PhotoLibrary", "tiles.sqlite"))
    lib_id = json.loads(call(server, "/api/status")[1])["library"]["id"]
    assert os.path.isfile(os.path.join(os.environ["FAMILYPHOTOS_DATA"], "thumb-cache", f"{lib_id}.sqlite"))
    # cached answers are dropped as soon as the catalog changes
    before = json.loads(call(server, "/api/facets")[1])
    assert "Things" not in before["tags"]
    call(server, "/api/settings", {"organize": True})
    call(server, "/api/tags", {"ids": [pid], "add": [{"group": "Things", "name": "kite"}]})
    after = json.loads(call(server, "/api/facets")[1])
    assert after["tags"]["Things"][0]["name"] == "kite"


def test_family_tags_survive_regroup_and_imports(lib):
    from familyphotos.scanner import regroup_events

    c = lib.conn()
    # force a mixed event: put a 2009 photo into the 2005 lake event
    lake = c.execute("SELECT event_id FROM photos WHERE path='Pictures/2005 Lake Trip/DSC0001.jpg'").fetchone()[0]
    odd = c.execute("SELECT id FROM photos WHERE path='Pictures/Phone Backup/IMG_20090704_153012.jpg'").fetchone()[0]
    c.execute("UPDATE photos SET event_id=? WHERE id=?", (lake, odd))
    c.commit()
    members = [r[0] for r in c.execute("SELECT id FROM photos WHERE event_id=?", (lake,))]
    for pid in members:
        lib.set_tag(pid, "Events", "2005 Lake Trip", "claude", 0.6, "review")
    lib.set_tag(odd, "Places", "Grandma's house", "user")
    lib.set_tag(odd, "Things", "cake", "claude", 0.9)
    c.commit()
    preview = regroup_events(lib)
    assert preview["events_split"] >= 1 and preview["claude_tags_removed"] >= 1
    assert c.execute("SELECT event_id FROM photos WHERE id=?", (odd,)).fetchone()[0] == lake  # preview changes nothing
    regroup_events(lib, apply=True)
    assert c.execute("SELECT event_id FROM photos WHERE id=?", (odd,)).fetchone()[0] != lake
    tags = {(t["grp"], t["name"]) for t in lib.photo_tags(odd)}
    assert ("Places", "Grandma's house") in tags and ("Things", "cake") in tags
    assert ("Events", "2005 Lake Trip") not in tags
    # a later Claude import can't overwrite or re-suggest over a family tag
    with open(os.path.join(lib.lib_dir, "claude-tags", "z.json"), "w") as f:
        json.dump({"photos": [{"path": "Pictures/Phone Backup/IMG_20090704_153012.jpg",
                               "tags": [{"group": "Places", "name": "Grandma's house", "confidence": 0.3}]}]}, f)
    claude_tags.import_pending(lib)
    t = [t for t in lib.photo_tags(odd) if t["name"] == "Grandma's house"][0]
    assert t["source"] == "user" and t["status"] == "ok"


def test_search_suggests_but_never_replaces(lib):
    """A typo that finds nothing gets a "did you mean"; the search itself is never rewritten."""
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path='Pictures/2005 Lake Trip/DSC0001.jpg'").fetchone()[0]
    lib.set_tag(pid, "People", "Jordan", "user", 1.0, "ok")
    lib.set_tag(pid, "People", "Gordon Reese", "user", 1.0, "ok")
    c.commit()

    # a misspelling finds nothing as typed, and the app offers the correction with its count
    r = search.find_photos(lib, {"q": ["Alxe in Maine"]})
    assert r["total"] == 0 and not any(ch.get("corrected_from") for ch in r["chips"])
    assert r["did_you_mean"]["query"] == "Alex in Maine" and r["did_you_mean"]["total"] == 1
    assert paths_of(lib, "Alex in Maine") == ["Pictures/Maine/IMG_1001.jpg"]

    # a full name that is tagged is used as is
    assert paths_of(lib, "Gordon Reese") == ["Pictures/2005 Lake Trip/DSC0001.jpg"]
    # a name that isn't tagged is never turned into a different person ("Gordon" is one letter off "Jordan")
    r = search.find_photos(lib, {"q": ["Gordon Smith"]})
    assert not any(ch["type"] == "tag" and ch["label"] == "Jordan" for ch in r["chips"])
    assert not r.get("did_you_mean")
    # the first letter must match for a suggestion: "rodney" never becomes "sydney"
    assert search.closest("rodney", ["sydney"]) is None
    assert search.closest("megna", ["megan"]) == "megan"
    # something that has results gets no suggestion at all
    assert not search.find_photos(lib, {"q": ["Alex"]}).get("did_you_mean")


def test_older_videos_get_previews(env, monkeypatch):
    """Videos scanned without ffmpeg get a preview later from the background job."""
    from familyphotos import posters, scanner

    real = scanner.find_ffmpeg()
    if not real:
        pytest.skip("no ffmpeg here")
    monkeypatch.setattr(scanner, "find_ffmpeg", lambda: None)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    c = lib.conn()
    if not c.execute("SELECT COUNT(*) FROM photos WHERE kind='video' AND thumb IS NULL").fetchone()[0]:
        pytest.skip("the sample drive has no video here (no ffmpeg on PATH to make one)")
    monkeypatch.setattr(scanner, "find_ffmpeg", lambda: real)
    job = posters.Posters(lib).start()
    job.thread.join(120)
    assert job.state == "done" and job.done >= 1 and job.failed == 0, job.status()
    row = c.execute("SELECT thumb FROM photos WHERE kind='video'").fetchone()
    assert row[0] and os.path.isfile(os.path.join(lib.lib_dir, row[0]))
    from familyphotos.thumbcache import drive_store
    assert drive_store(lib).get(row[0])
    again = posters.Posters(lib).start()
    again.thread.join(30)
    assert again.total == 0


def test_duplicates_delete_restore_empty(env):
    """Exact copies and resized copies are found; deleting moves the file aside, keeps its tags, and can be undone."""
    import shutil

    from PIL import Image

    from familyphotos import dupes

    src = os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")
    os.makedirs(os.path.join(env, "Copies"), exist_ok=True)
    shutil.copy(src, os.path.join(env, "Copies", "IMG_1001 copy.jpg"))
    with Image.open(src) as im:
        im.resize((im.width // 2, im.height // 2)).save(os.path.join(env, "Copies", "small.jpg"), quality=70)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    c = lib.conn()
    ids = {r["path"]: r["id"] for r in c.execute("SELECT id, path FROM photos")}
    g = dupes.find_groups(lib)
    tiers = {}
    for x in g["groups"]:
        if any(i["path"] in ("Pictures/Maine/IMG_1001.jpg", "Copies/small.jpg") for i in x["items"]):
            tiers[x["kind"]] = x
    # a resized copy 98% alike or more is listed in the middle tab with the same-picture sets (2.8)
    assert tiers["similar"]["similarity"] < dupes.NEARLY_SAME or tiers["similar"]["tier"] == "same"
    assert {i["path"] for i in tiers["exact"]["items"]} == {"Pictures/Maine/IMG_1001.jpg", "Copies/IMG_1001 copy.jpg"}
    assert tiers["exact"]["items"][0]["path"] == "Pictures/Maine/IMG_1001.jpg"  # the copy in Copies/ is the extra
    assert "Copies/small.jpg" in {i["path"] for i in tiers["similar"]["items"]}  # only a look-alike
    assert "Copies/IMG_1001 copy.jpg" not in {i["path"] for i in tiers["similar"]["items"]}  # an extra in one tier only
    assert g["tiers"]["exact"]["extra_files"] >= 1
    keep = ids["Pictures/Maine/IMG_1001.jpg"]
    copy = ids["Copies/IMG_1001 copy.jpg"]
    lib.set_tag(copy, "Things", "lighthouse", "user", 1.0, "ok")
    c.commit()
    r = dupes.delete_files(lib, [copy], keep_id=keep)
    assert r["deleted"] == 1 and not r["errors"] and r["freed"] > 0
    # gone for good: not in its folder and not in a Deleted folder
    assert not os.path.exists(os.path.join(env, "Copies", "IMG_1001 copy.jpg"))
    assert not os.path.exists(os.path.join(lib.lib_dir, "Deleted"))
    assert any(t["name"] == "lighthouse" and t["source"] == "user" for t in lib.photo_tags(keep))
    assert not c.execute("SELECT 1 FROM photos WHERE id=?", (copy,)).fetchone()
    assert dupes.list_deleted(lib) == []
    # a rescan doesn't bring it back
    scan(lib)
    assert not c.execute("SELECT 1 FROM photos WHERE path='Copies/IMG_1001 copy.jpg'").fetchone()


def test_files_deleted_by_older_versions_can_still_be_restored_or_emptied(env):
    """Files an older version moved to _PhotoLibrary/Deleted can still be put back or removed."""
    import json as _json
    import shutil

    from familyphotos import dupes

    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    c = lib.conn()
    dupes.ensure_schema(c)
    row = c.execute("SELECT * FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()
    trash = os.path.join(lib.lib_dir, "Deleted", "Pictures", "Maine", "IMG_1001.jpg")
    os.makedirs(os.path.dirname(trash))
    shutil.move(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"), trash)
    c.execute("INSERT INTO deleted_files (photo_id, orig_path, trash_path, deleted_at, row_json, tags_json) VALUES (?,?,?,?,?,?)",
              (row["id"], row["path"], "Deleted/Pictures/Maine/IMG_1001.jpg", "2026-01-01", _json.dumps({k: row[k] for k in row.keys() if k != "look"}), "[]"))
    c.execute("DELETE FROM photos WHERE id=?", (row["id"],))
    c.commit()
    deleted = dupes.list_deleted(lib)
    assert len(deleted) == 1 and deleted[0]["present"]
    assert dupes.restore(lib, [deleted[0]["id"]])["restored"] == 1
    assert os.path.exists(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"))
    assert dupes.list_deleted(lib) == []


def test_keeper_prefers_resolution_then_folder_then_file_name(env):
    from familyphotos import dupes

    def r(path, w, h, size, src="exif"):
        folder, _, name = path.rpartition("/")
        return {"path": path, "folder": folder, "filename": name, "width": w, "height": h, "size": size,
                "date_source": src, "user_tags": 0}

    big_scan = r("Scans/Grandma at the lake.jpg", 3000, 2000, 900_000, "folder")
    small_heavy = r("Pictures/IMG_0001.jpg", 1500, 1000, 2_000_000)
    assert max([small_heavy, big_scan], key=dupes._keeper_score) is big_scan  # pixels, not bytes
    named = r("Pictures/Old/Christmas morning.jpg", 1500, 1000, 500_000)
    numbered = r("Pictures/2005/IMG_0001.jpg", 1500, 1000, 500_000)
    copy = r("Pictures/Christmas morning copy.jpg", 1500, 1000, 500_000)
    assert max([numbered, copy, named], key=dupes._keeper_score) is named
    told = r("Pictures/Christmas/IMG_0001 copy.jpg", 1500, 1000, 500_000)
    assert max([numbered, copy, named, told], key=dupes._keeper_score) is told  # the folder's name comes before the file's
    assert max([told, big_scan], key=dupes._keeper_score) is big_scan  # but never before the pixels


@pytest.mark.parametrize("better, worse", [
    ("Pictures/Lake trip", "Pictures/New folder"),
    ("Dad/Lake trip", "Dad/New folder"),  # a telling folder around both doesn't make them equal
    ("Lake trip/DCIM", "New folder/DCIM"),
    ("Lake trip", "Lake trip/New folder"),
    ("Lake trip", "2005/07 July"),
    ("2005-07 Lake trip", "100CANON"),
    ("Lake trip", "Old"),
    ("Lake trip", "Duplicates"),
    ("From other drives/Blue drive/Lake trip", "From other drives/Blue drive"),  # the drive's name isn't about the photos
])
def test_the_copy_in_a_folder_with_a_telling_name_is_kept(better, worse):
    from familyphotos import dupes

    assert dupes._folder_score(better) > dupes._folder_score(worse)


def test_a_photo_that_was_moved_and_copied_since_the_last_scan(env, lib):
    """Both new places have the fingerprint of the old one: one of them is the photo that moved, the other is a new copy."""
    import shutil

    scan(lib)
    c = lib.conn()
    src = os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")
    was = c.execute("SELECT id FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()[0]
    os.makedirs(os.path.join(env, "Lake trip"))
    shutil.copy(src, os.path.join(env, "Lake trip", "one.jpg"))
    shutil.move(src, os.path.join(env, "Lake trip", "two.jpg"))
    scan(lib)  # it used to stop here
    ids = {r[0] for r in c.execute("SELECT id FROM photos WHERE folder='Lake trip' AND status='ok'")}
    assert len(ids) == 2 and was in ids


def test_equal_copies_suggest_the_one_in_the_telling_folder(env, lib):
    """The same photo in "Lake trip" and in "New folder": the folder decides, though the file name there is the better one (#155)."""
    import shutil

    from familyphotos import dupes

    for folder in ("New folder", "Lake trip"):
        os.makedirs(os.path.join(env, folder))
    src = os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")
    shutil.copy(src, os.path.join(env, "New folder", "Sunset.jpg"))
    shutil.move(src, os.path.join(env, "Lake trip", "IMG_1001.jpg"))
    scan(lib)
    sets = [g for g in dupes.find_groups(lib)["groups"] if any(i["path"] == "Lake trip/IMG_1001.jpg" for i in g["items"])]
    assert len(sets) == 1 and sets[0]["tier"] == "exact"
    assert [i["path"] for i in sets[0]["items"]][:2] == ["Lake trip/IMG_1001.jpg", "New folder/Sunset.jpg"]
    assert sets[0]["keep"] == sets[0]["items"][0]["id"]


def test_old_catalog_gets_look_hashes(lib):
    from familyphotos import dupes

    c = lib.conn()
    c.execute("UPDATE photos SET dhash=NULL")
    c.commit()
    job = dupes.LookHasher(lib).start()
    job.thread.join(60)
    assert job.state == "done" and job.done >= 3
    assert c.execute("SELECT COUNT(*) FROM photos WHERE kind='photo' AND thumb IS NOT NULL AND dhash IS NULL").fetchone()[0] == 0


def test_cleanup_of_old_claude_tags(lib):
    """Older runs left note-style keywords, joined settings and unsure event names on every photo."""
    c = lib.conn()
    pids = [r[0] for r in c.execute("SELECT id FROM photos WHERE kind='photo' AND status='ok' LIMIT 3")]
    a, b, d = pids
    lib.set_tag(a, "Keywords", "low value", "claude", 0.6, "review")
    lib.set_tag(a, "Keywords", "near-duplicate of IMG_1.jpg", "claude", 0.6, "review")
    lib.set_tag(a, "Keywords", "private document", "claude", 0.9, "ok")
    lib.set_tag(b, "Setting", "home; school", "claude", 0.7, "review")
    c.execute("UPDATE events SET name='2005 family snapshots' WHERE id=(SELECT event_id FROM photos WHERE id=?)", (b,))
    lib.set_tag(b, "Events", "2005 family snapshots", "claude", 0.6, "review")
    lib.set_tag(b, "Events", "birthday", "claude", 0.6, "review")  # not the event's name: still to be checked
    lib.set_tag(d, "Events", "Lake weekend", "claude", 0.9, "ok")
    lib.set_tag(d, "Keywords", "blurry", "user", 1.0, "ok")  # a family member's own tag stays
    c.commit()
    preview = claude_tags.cleanup_legacy(lib)
    assert preview["note_keywords"] == 2 and preview["settings_split"] == 1 and preview["event_names"] == 1
    assert any(t["name"] == "low value" for t in lib.photo_tags(a))  # preview changes nothing
    claude_tags.cleanup_legacy(lib, apply=True)
    names = lambda pid: {(t["grp"], t["name"]) for t in lib.photo_tags(pid)}
    assert ("Keywords", "low value") not in names(a) and ("Keywords", "private document") in names(a)
    assert {("Setting", "home"), ("Setting", "school")} <= names(b) and ("Setting", "home; school") not in names(b)
    assert ("Events", "2005 family snapshots") not in names(b) and ("Events", "birthday") in names(b)
    assert ("Events", "Lake weekend") in names(d) and ("Keywords", "blurry") in names(d)
    assert claude_tags.cleanup_legacy(lib)["note_keywords"] == 0


def _fix_date(lib, pid, when):
    from familyphotos import datefix

    lib.conn().execute("UPDATE photos SET taken_at=?, date_source='user' WHERE id=?", (when, pid))
    datefix.remember(lib, [pid])
    lib.conn().commit()


def test_date_fix_written_to_file_and_duplicates_still_match(env):
    """Writing a fixed date into the EXIF and the file name keeps the photo linked to its copies,
    even after it is also moved to another folder outside the app."""
    import shutil

    import piexif

    from familyphotos import datefix, dupes

    orig = "Pictures/Phone Backup/IMG_20090704_153012.jpg"
    os.makedirs(os.path.join(env, "Elsewhere"), exist_ok=True)
    shutil.copy(os.path.join(env, *orig.split("/")), os.path.join(env, "Elsewhere", "copy of it.jpg"))
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path=?", (orig,)).fetchone()[0]
    copy_id = c.execute("SELECT id FROM photos WHERE path='Elsewhere/copy of it.jpg'").fetchone()[0]
    lib.set_tag(pid, "People", "Alex", "user", 1.0, "ok")
    c.commit()
    _fix_date(lib, pid, "2010-05-01T12:00:00")

    p = datefix.plan(lib)
    assert p["count"] == 1 and p["writes"] == 1 and p["renames"] == 1
    assert p["items"][0]["new_filename"] == "IMG_20100501_120000.jpg"
    assert os.path.exists(os.path.join(env, *orig.split("/")))  # the preview changes nothing

    r = datefix.apply(lib)
    assert r["done"] == 1 and not r["errors"]
    new = "Pictures/Phone Backup/IMG_20100501_120000.jpg"
    new_abs = os.path.join(env, *new.split("/"))
    assert not os.path.exists(os.path.join(env, *orig.split("/"))) and os.path.exists(new_abs)
    exif = piexif.load(new_abs)["Exif"]
    assert exif[piexif.ExifIFD.DateTimeOriginal] == b"2010:05:01 12:00:00"
    assert c.execute("SELECT path FROM photos WHERE id=?", (pid,)).fetchone()[0] == new
    assert datefix.plan(lib)["count"] == 0
    assert os.listdir(os.path.join(lib.lib_dir, "backups"))
    assert datefix.runs(lib)[0]["files"] == 1

    def group_of(photo_id):
        return next((g for g in dupes.find_groups(lib, include_similar=False)["groups"]
                     if any(i["id"] == photo_id for i in g["items"])), None)

    g = group_of(pid)
    assert g and {i["id"] for i in g["items"]} == {pid, copy_id} and g["tier"] == "same"  # same picture, re-dated file

    # someone moves it to another folder in Explorer; the rescan follows it and keeps tags and the date
    os.makedirs(os.path.join(env, "Sorted", "2010"), exist_ok=True)
    shutil.move(new_abs, os.path.join(env, "Sorted", "2010", "IMG_20100501_120000.jpg"))
    scan(lib)
    row = c.execute("SELECT id, path, taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone()
    assert row["path"] == "Sorted/2010/IMG_20100501_120000.jpg"
    assert row["taken_at"].startswith("2010-05-01") and row["date_source"] == "user"
    assert any(t["name"] == "Alex" for t in lib.photo_tags(pid))
    g = group_of(pid)
    assert g and {i["id"] for i in g["items"]} == {pid, copy_id}

    # and the copy can still be deleted in favour of the re-dated one
    assert dupes.delete_files(lib, [copy_id], keep_id=pid)["moved"] == 1
    assert group_of(pid) is None


def test_date_fix_undo(env):
    from familyphotos import datefix

    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    orig = "Pictures/Phone Backup/IMG_20090704_153012.jpg"
    path = os.path.join(env, *orig.split("/"))
    before = open(path, "rb").read()
    pid = lib.conn().execute("SELECT id FROM photos WHERE path=?", (orig,)).fetchone()[0]
    _fix_date(lib, pid, "2011-02-03T04:05:06")
    run = datefix.apply(lib)["run"]
    assert not os.path.exists(path)
    assert datefix.undo(lib, run)["restored"] == 1
    assert open(path, "rb").read() == before
    assert lib.conn().execute("SELECT path FROM photos WHERE id=?", (pid,)).fetchone()[0] == orig
    assert datefix.plan(lib)["count"] == 1  # the catalog still has the fixed date, ready to write again
    assert datefix.runs(lib) == []


def test_name_dates():
    from familyphotos.datefix import new_name

    assert new_name("IMG_20090704_153012.jpg", "2010-05-01T08:09:10") == "IMG_20100501_080910.jpg"
    assert new_name("2009-07-04 party.jpg", "2010-05-01T12:00:00") == "2010-05-01 party.jpg"
    assert new_name("DSC0001.jpg", "2010-05-01T12:00:00") is None
    assert new_name("IMG_1001.jpg", "2010-05-01T12:00:00") is None


def test_changelog_has_this_version_with_a_summary():
    from familyphotos import __version__, changelog

    secs = changelog.bundled()
    cur = next(s for s in secs if s["version"] == __version__)
    assert cur["summary"], "a version opens with a sentence; the points under it can be left out"


def test_originals_are_remembered_through_every_change(env, tmp_path):
    """Date writes, renames, moves found by a scan and deletes all keep the first original's name,
    folder and fingerprint, inside the file too, and a merge carries it to another library."""
    import shutil

    import piexif

    from familyphotos import datefix, dupes, lineage
    from familyphotos.merge import merge_library

    orig = "Pictures/Phone Backup/IMG_20090704_153012.jpg"
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    c = lib.conn()
    pid = c.execute("SELECT id, content_key FROM photos WHERE path=?", (orig,)).fetchone()
    pid, key = pid["id"], pid["content_key"]
    assert key
    _fix_date(lib, pid, "2010-05-01T12:00:00")
    datefix.apply(lib)
    o = lineage.origin(lib, pid)
    assert o["orig_path"] == orig and o["orig_filename"] == "IMG_20090704_153012.jpg" and o["content_key"] == key
    new_abs = os.path.join(env, "Pictures", "Phone Backup", "IMG_20100501_120000.jpg")
    zeroth = piexif.load(new_abs)
    assert zeroth["0th"][piexif.ImageIFD.DocumentName] == orig.encode()
    assert zeroth["Exif"][piexif.ExifIFD.ImageUniqueID] == key.encode()

    # re-filed in Explorer: the scan follows it and logs the move; the original stays the first one
    os.makedirs(os.path.join(env, "Polished"), exist_ok=True)
    shutil.move(new_abs, os.path.join(env, "Polished", "Summer.jpg"))
    scan(lib)
    assert c.execute("SELECT path FROM photos WHERE id=?", (pid,)).fetchone()[0] == "Polished/Summer.jpg"
    assert lineage.origin(lib, pid)["orig_path"] == orig
    reasons = [h["reason"] for h in lineage.history(lib, pid)]
    assert reasons[0].startswith("date-write") and any(r.startswith("moved") for r in reasons)
    assert lineage.find_by_original(lib, content_key=key)[0]["id"] == pid
    assert lineage.find_by_original(lib, filename="IMG_20090704_153012.jpg")[0]["id"] == pid

    # the same photo on another drive is found by what's in it, under another name and in another folder
    other_root = str(tmp_path / "other")
    shutil.copytree(os.path.join(env, "Polished"), os.path.join(other_root, "Elsewhere"))
    other = Library.create(other_root, os.path.join(other_root, drives.LIB_DIR), "Other", "vol2", "drive")
    scan(other)
    r = merge_library(lib, other)
    assert r["both"] == 1
    oid = other.conn().execute("SELECT id FROM photos WHERE path='Elsewhere/Summer.jpg'").fetchone()[0]
    assert lineage.origin(other, oid) is None  # that drive's own first folder is still to be noted there

    # deleting logs where it went
    dupes.delete_files(lib, [pid])
    assert lineage.history(lib, pid)[-1]["reason"] == "delete"


def test_bulk_delete_a_tier_keeps_one_of_each(env):
    """'Delete all exact copies': every set keeps its best copy; tags move over; look-alikes are left alone."""
    import shutil

    from PIL import Image

    from familyphotos import dupes

    src = os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")
    for folder in ("Backup", "Phone dump/2016-08"):
        os.makedirs(os.path.join(env, *folder.split("/")), exist_ok=True)
        shutil.copy(src, os.path.join(env, *folder.split("/"), "IMG_1001.jpg"))
    with Image.open(src) as im:
        im.resize((im.width // 2, im.height // 2)).save(os.path.join(env, "Backup", "small.jpg"), quality=70)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    c = lib.conn()
    pid = lambda p: c.execute("SELECT id FROM photos WHERE path=?", (p,)).fetchone()[0]
    lib.set_tag(pid("Backup/IMG_1001.jpg"), "Things", "lighthouse", "user", 1.0, "ok")
    c.commit()
    before = dupes.find_groups(lib)["tiers"]["exact"]["extra_files"]
    assert before >= 2
    sets = [([i["id"] for i in g["items"] if i["id"] != g["keep"]], g["keep"]) for g in dupes.find_groups(lib)["groups"] if g["tier"] == "exact"]
    job = dupes.Deleter(lib, sets, check=lambda own, s: dupes.still_so(dupes.find_groups(own), "exact", s), tier="exact").start()
    job.thread.join(60)
    r = job.status()
    assert r["deleted"] == before and not r["errors"]
    assert not os.path.exists(os.path.join(env, "Phone dump", "2016-08", "IMG_1001.jpg"))
    assert dupes.find_groups(lib)["tiers"]["exact"]["sets"] == 0
    # the one in Maine is kept, because that folder's name says something, and it gets the family tag of the one in Backup
    assert os.path.exists(src) and not os.path.exists(os.path.join(env, "Backup", "IMG_1001.jpg"))
    assert any(t["name"] == "lighthouse" for t in lib.photo_tags(pid("Pictures/Maine/IMG_1001.jpg")))
    assert os.path.exists(os.path.join(env, "Backup", "small.jpg"))  # look-alikes untouched


def _textured(path, blur_radius=0):
    """A busy made-up picture (stripes and squares); blurred if blur_radius is set."""
    from PIL import Image, ImageDraw, ImageFilter

    im = Image.new("RGB", (1200, 900), (90, 120, 150))
    d = ImageDraw.Draw(im)
    for x in range(0, 1200, 24):
        d.line([(x, 0), (x + 300, 900)], fill=(240, 230, 200), width=3)
    for i in range(40):
        x, y = (i * 137) % 1100, (i * 211) % 800
        d.rectangle([x, y, x + 60, y + 45], fill=((i * 53) % 255, (i * 97) % 255, (i * 31) % 255))
    if blur_radius:
        im = im.filter(ImageFilter.GaussianBlur(blur_radius))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im.save(path, quality=90)


def test_sharpness_score(tmp_path):
    from PIL import Image

    from familyphotos import blur

    sharp, soft = str(tmp_path / "sharp.jpg"), str(tmp_path / "soft.jpg")
    _textured(sharp)
    _textured(soft, blur_radius=6)
    s, b = blur.sharpness_of_file(sharp), blur.sharpness_of_file(soft)
    assert s > blur.BLURRY_BELOW > b, (s, b)
    assert blur.is_blurry(b) and not blur.is_blurry(s)
    flat = str(tmp_path / "flat.jpg")
    Image.new("RGB", (800, 600), (20, 20, 20)).save(flat)
    assert blur.sharpness_of_file(flat) is None  # a black frame isn't "blurry"
    assert not blur.is_blurry(-1) and not blur.is_blurry(None)
    assert blur.sharpness(b"not a picture") is None


@pytest.fixture()
def blur_lib(env):
    _textured(os.path.join(env, "Pictures", "Focus", "sharp.jpg"))
    _textured(os.path.join(env, "Pictures", "Focus", "shaky.jpg"), blur_radius=6)
    _textured(os.path.join(env, "Pictures", "Focus", "soft.jpg"), blur_radius=10)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    return lib


def test_scan_finds_blurry_photos(blur_lib):
    from familyphotos import blur

    lib = blur_lib
    c = lib.conn()
    sc = {r["path"]: r["sharpness"] for r in c.execute("SELECT path, sharpness FROM photos WHERE kind='photo'")}
    assert sc["Pictures/Focus/sharp.jpg"] > blur.BLURRY_BELOW
    assert sc["Pictures/Focus/soft.jpg"] < sc["Pictures/Focus/shaky.jpg"] < blur.BLURRY_BELOW
    blurry = ["Pictures/Focus/shaky.jpg", "Pictures/Focus/soft.jpg"]
    assert paths_of(lib, "", blurry="1", folder="Pictures/Focus") == blurry
    # plain English works too, and mixes with other words
    assert paths_of(lib, "blurry photos", folder="Pictures/Focus") == blurry
    assert paths_of(lib, "out of focus Focus") == blurry
    chips = search.parse_query(lib, "blurry 2005")
    assert {ch["type"] for ch in chips} == {"blurry", "years"}
    # "it's fine" takes one off the list, and a rescan doesn't put it back
    soft = c.execute("SELECT id FROM photos WHERE path='Pictures/Focus/soft.jpg'").fetchone()[0]
    before = blur.count(lib)
    assert blur.set_ok(lib, [soft])["blurry"] == before - 1
    scan(lib)
    assert paths_of(lib, "", blurry="1", folder="Pictures/Focus") == ["Pictures/Focus/shaky.jpg"]
    blur.set_ok(lib, [soft], ok=False)
    assert paths_of(lib, "", blurry="1", folder="Pictures/Focus") == blurry


def test_scan_never_changes_photos_for_blur(blur_lib, env):
    import hashlib

    def digest(p):
        with open(p, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()

    p = os.path.join(env, "Pictures", "Focus", "soft.jpg")
    before = digest(p), os.path.getmtime(p)
    scan(blur_lib)
    assert (digest(p), os.path.getmtime(p)) == before


def test_old_catalog_gets_sharpness(blur_lib):
    from familyphotos import blur

    lib = blur_lib
    c = lib.conn()
    c.execute("UPDATE photos SET sharpness=NULL")
    c.commit()
    job = blur.Scorer(lib).start()
    job.thread.join(60)
    assert job.state == "done" and job.done >= 3
    assert c.execute("SELECT COUNT(*) FROM photos WHERE kind='photo' AND thumb IS NOT NULL AND sharpness IS NULL").fetchone()[0] == 0
    sc = {r["path"]: r["sharpness"] for r in c.execute("SELECT path, sharpness FROM photos WHERE folder='Pictures/Focus'")}
    assert sc["Pictures/Focus/sharp.jpg"] > blur.BLURRY_BELOW > sc["Pictures/Focus/soft.jpg"]


def test_catalog_from_before_blur_gets_columns(env):
    """Opening a catalog made before blurry detection adds the columns instead of failing searches."""
    import sqlite3

    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    lib.close()
    db = sqlite3.connect(lib.db_path)
    db.execute("DROP INDEX IF EXISTS ix_photos_sharp")
    db.execute("ALTER TABLE photos DROP COLUMN blur_ok")
    db.execute("ALTER TABLE photos DROP COLUMN sharpness")
    db.commit()
    db.close()
    old = Library(lib.drive_root, lib.lib_dir)
    assert search.find_photos(old, {"blurry": ["1"]})["total"] == 0


def test_blurry_tab_api(server, env):
    _textured(os.path.join(env, "Pictures", "Focus", "sharp.jpg"))
    _textured(os.path.join(env, "Pictures", "Focus", "soft.jpg"), blur_radius=10)
    _textured(os.path.join(env, "Pictures", "Focus", "shaky.jpg"), blur_radius=6)
    st, body, _ = call(server, "/api/drives")
    vid = json.loads(body)["drives"][0]["volume_id"]
    call(server, "/api/scan", {"volume_id": vid, "store": "drive", "name": "Fam"})
    for _ in range(300):
        s = json.loads(call(server, "/api/scan")[1])
        if s["state"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.1)
    assert s["state"] == "done"
    call(server, "/api/open", {"volume_id": vid})
    def focus(r):
        return [i["filename"] for i in r["items"] if i["path"].startswith("Pictures/Focus/")]

    r = json.loads(call(server, "/api/blurry")[1])
    assert focus(r) == ["soft.jpg", "shaky.jpg"]  # blurriest first
    assert [i["sharpness"] for i in r["items"]] == sorted(i["sharpness"] for i in r["items"])
    total = r["total"]
    assert r["marked_fine"] == 0
    soft = next(i["id"] for i in r["items"] if i["filename"] == "soft.jpg")
    d = json.loads(call(server, f"/api/photo/{soft}")[1])
    assert d["blurry"] is True
    st, body, _ = call(server, "/api/blurry/ok", {"ids": [soft]})
    assert st == 200 and json.loads(body)["blurry"] == total - 1
    assert json.loads(call(server, f"/api/photo/{soft}")[1])["blurry"] is False
    r = json.loads(call(server, "/api/blurry")[1])
    assert focus(r) == ["shaky.jpg"] and r["marked_fine"] == 1
    r = json.loads(call(server, "/api/blurry?fine=1")[1])
    assert [i["id"] for i in r["items"]] == [soft]
    call(server, "/api/blurry/ok", {"ids": [soft], "ok": False})
    assert json.loads(call(server, "/api/blurry")[1])["total"] == total
    assert call(server, "/api/blurry/ok", {"ids": []})[0] == 400
    st = json.loads(call(server, "/api/status")[1])
    assert st["sharpness"]["state"] in ("starting", "working", "done")


def test_crop_by_hand_backup_and_undo(lib):
    from PIL import Image

    from familyphotos import crop, metadata

    rel = "Pictures/2005 Lake Trip/DSC0001.jpg"
    path = lib.abs_path(rel)
    original = open(path, "rb").read()
    c = lib.conn()
    row = c.execute("SELECT * FROM photos WHERE path=?", (rel,)).fetchone()
    with pytest.raises(crop.CantCrop):
        crop.apply(lib, row["id"], [0, 0, 1, 1])  # nothing to cut off
    with pytest.raises(crop.CantCrop):
        crop.apply(lib, row["id"], [0.5, 0.5, 0.501, 0.501])  # a slip of the mouse
    assert open(path, "rb").read() == original
    r = crop.apply(lib, row["id"], [0.1, 0.25, 0.9, 0.75])
    assert (r["width"], r["height"]) == (640, 300)
    with Image.open(path) as im:
        assert im.size == (640, 300)
    assert metadata.read_metadata(path, rel)["taken_at"].startswith("2005-07-04T10:00")  # dates are kept
    assert open(os.path.join(lib.lib_dir, *r["backup"].split("/")), "rb").read() == original
    assert any(n.startswith("undo-crop-") for n in os.listdir(os.path.join(lib.lib_dir, "plans")))
    new = c.execute("SELECT * FROM photos WHERE id=?", (row["id"],)).fetchone()
    assert (new["width"], new["height"]) == (640, 300) and new["thumb"] != row["thumb"]
    assert os.path.isfile(os.path.join(lib.lib_dir, *new["thumb"].split("/")))
    assert not os.path.exists(os.path.join(lib.lib_dir, *row["thumb"].split("/")))
    assert new["content_key"] != row["content_key"] and new["size"] == os.path.getsize(path)
    assert crop.last_crop(lib, row["id"])
    import hashlib

    o = c.execute("SELECT * FROM crops WHERE photo_id=?", (row["id"],)).fetchone()
    assert o["path"] == rel and o["orig_filename"] == "DSC0001.jpg" and o["orig_content_key"] == row["content_key"]
    assert o["orig_sha1"] == hashlib.sha1(original).hexdigest() and o["orig_size"] == len(original)
    # a rescan sees nothing new and keeps the cropped details
    job = scan(lib)
    assert job.new == 0 and job.updated == 0
    # undo puts the exact original back
    crop.undo(lib, row["id"])
    assert open(path, "rb").read() == original
    back = c.execute("SELECT width, height FROM photos WHERE id=?", (row["id"],)).fetchone()
    assert (back["width"], back["height"]) == (800, 600)
    assert crop.last_crop(lib, row["id"]) is None
    from familyphotos import lineage

    assert lineage.origin(lib, row["id"])["orig_filename"] == "DSC0001.jpg"
    assert [h["reason"] for h in lineage.history(lib, row["id"])][-2:] == ["crop", "restore"]
    with pytest.raises(crop.CantCrop):
        crop.undo(lib, row["id"])


def test_crop_refused_when_catalog_is_on_computer(lib):
    from familyphotos import crop

    lib.info["stored_on"] = "computer"
    pid = lib.conn().execute("SELECT id FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()[0]
    with pytest.raises(crop.CantCrop):
        crop.apply(lib, pid, [0.1, 0.1, 0.9, 0.9])


def test_crop_api_needs_confirmation(server, env):
    st, body, _ = call(server, "/api/drives")
    vid = json.loads(body)["drives"][0]["volume_id"]
    call(server, "/api/scan", {"volume_id": vid, "store": "drive", "name": "Fam"})
    for _ in range(300):
        s = json.loads(call(server, "/api/scan")[1])
        if s["state"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.1)
    call(server, "/api/open", {"volume_id": vid})
    items = json.loads(call(server, "/api/photos?q=&limit=100")[1])["items"]
    pid = next(i["id"] for i in items if i["path"] == "Pictures/Maine/IMG_1001.jpg")
    path = os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")
    before = open(path, "rb").read()
    d = json.loads(call(server, f"/api/photo/{pid}")[1])
    assert d["can_crop"] is True and d["last_crop"] is None
    st, body, _ = call(server, "/api/crop", {"id": pid, "box": [0.1, 0.1, 0.9, 0.9]})
    assert st == 400 and open(path, "rb").read() == before
    st, body, _ = call(server, "/api/crop", {"id": pid, "box": [0.1, 0.1, 0.9, 0.9], "confirm": True})
    assert st == 200, body
    d = json.loads(call(server, f"/api/photo/{pid}")[1])
    assert d["last_crop"] and (d["width"], d["height"]) == (640, 480)
    assert call(server, "/api/crop/undo", {"id": pid})[0] == 200
    assert open(path, "rb").read() == before


def test_ai_mark_in_corner_and_metadata(tmp_path):
    from PIL import Image

    from familyphotos import aimark

    for size in ((1200, 900), (300, 400)):
        im = Image.new("RGB", size, (230, 230, 230))
        out = aimark.stamp(im)
        assert out.size == size and im.getpixel((size[0] - 20, size[1] - 20)) == (230, 230, 230)  # original untouched
        w, h = size
        corner = out.crop((w * 3 // 4, h * 7 // 8, w, h))
        assert corner.convert("L").getextrema()[0] < 120  # the dark label is in the bottom-right
        assert out.crop((0, 0, w // 2, h // 2)).getextrema()[0] == (230, 230)  # and nowhere else
    p = str(tmp_path / "x.jpg")
    exif = aimark.mark_exif(Image.Exif())
    aimark.stamp(Image.new("RGB", (640, 480), (200, 200, 200))).save(p, exif=exif.tobytes())
    with Image.open(p) as im:
        assert im.getexif()[0x010E] == "Edited with AI"


def _fake_engine(src, out):
    """Stands in for Real-ESRGAN in tests: 4x bigger and a little crisper."""
    from PIL import Image, ImageFilter

    with Image.open(src) as im:
        im.resize((im.width * 4, im.height * 4)).filter(ImageFilter.UnsharpMask(2, 150)).save(out)


@pytest.fixture()
def fake_engine(monkeypatch):
    from familyphotos import sharpen

    monkeypatch.setattr(sharpen, "ENGINE", _fake_engine)
    return sharpen


def test_sharper_copy_next_to_original(blur_lib, env, fake_engine):
    from PIL import Image

    from familyphotos import blur

    sharpen, lib = fake_engine, blur_lib
    c = lib.conn()
    rel = "Pictures/Focus/soft.jpg"
    src = c.execute("SELECT * FROM photos WHERE path=?", (rel,)).fetchone()
    lib.set_tag(src["id"], "Things", "sled", "user", 1.0, "ok")
    c.commit()
    original = open(lib.abs_path(rel), "rb").read()
    r = sharpen.sharpen_photo(lib, src["id"])
    assert r["path"] == "Pictures/Focus/soft (sharpened).jpg"
    assert open(lib.abs_path(rel), "rb").read() == original  # the original is never changed
    new = c.execute("SELECT * FROM photos WHERE id=?", (r["id"],)).fetchone()
    assert (new["width"], new["height"]) == (src["width"], src["height"])
    assert new["taken_at"] == src["taken_at"] and new["event_id"] == src["event_id"]
    assert any(t["name"] == "sled" and t["source"] == "user" for t in lib.photo_tags(r["id"]))
    with Image.open(lib.abs_path(r["path"])) as im:
        assert im.getexif()[0x010E] == "Edited with AI"
        w, h = im.size
        assert im.crop((w * 3 // 4, h * 7 // 8, w, h)).convert("L").getextrema()[0] < 60  # the label, bottom right
    assert new["sharpness"] > blur.BLURRY_BELOW  # the fake engine did sharpen it
    assert sharpen.source_of(lib, r["id"])["id"] == src["id"]
    assert [x["id"] for x in sharpen.copies_of(lib, src["id"])] == [r["id"]]
    from familyphotos import lineage

    o = lineage.origin(lib, r["id"])  # the copy points back to the untouched original
    assert o["orig_path"] == rel and o["content_key"] == src["content_key"]
    with pytest.raises(sharpen.CantSharpen):
        sharpen.sharpen_photo(lib, r["id"])  # not a copy of a copy
    # a second copy gets its own name; a rescan finds nothing new
    assert sharpen.sharpen_photo(lib, src["id"])["path"] == "Pictures/Focus/soft (sharpened 2).jpg"
    job = scan(lib)
    assert job.new == 0
    # copies never show up as blurry themselves
    ids = [i["id"] for i in search.find_photos(lib, {"blurry": ["1"], "limit": ["500"]})["items"]]
    assert src["id"] in ids and r["id"] not in ids


def test_sharpen_refused_when_catalog_is_on_computer(lib, fake_engine):
    lib.info["stored_on"] = "computer"
    pid = lib.conn().execute("SELECT id FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()[0]
    with pytest.raises(fake_engine.CantSharpen):
        fake_engine.sharpen_photo(lib, pid)


def test_sharpen_tool_install_checks_and_keeps_only_its_files(env, tmp_path):
    import hashlib
    import zipfile

    from familyphotos import sharpen

    z = tmp_path / "tool.zip"
    with zipfile.ZipFile(z, "w") as f:
        for n in sharpen.TOOL_FILES:
            f.writestr(n, b"x")
        f.writestr("../evil.txt", b"nope")
        f.writestr("onepiece_demo.mp4", b"big")
    digest = hashlib.sha256(z.read_bytes()).hexdigest()
    with pytest.raises(sharpen.CantSharpen):
        sharpen.install(url=z.as_uri(), sha256="0" * 64)
    assert sharpen.tool_exe() is None
    sharpen.install(url=z.as_uri(), sha256=digest)
    assert sharpen.tool_exe()
    kept = sorted(os.path.relpath(os.path.join(d, n), sharpen.tool_dir()).replace(os.sep, "/")
                  for d, _, files in os.walk(sharpen.tool_dir()) for n in files)
    assert kept == sorted(sharpen.TOOL_FILES)
    assert not (tmp_path / "evil.txt").exists() and not os.path.exists(os.path.join(sharpen.tool_dir(), "..", "evil.txt"))


def test_sharpen_api(server, env, fake_engine):
    _textured(os.path.join(env, "Pictures", "Focus", "soft.jpg"), blur_radius=10)
    st, body, _ = call(server, "/api/drives")
    vid = json.loads(body)["drives"][0]["volume_id"]
    call(server, "/api/scan", {"volume_id": vid, "store": "drive", "name": "Fam"})
    for _ in range(300):
        s = json.loads(call(server, "/api/scan")[1])
        if s["state"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.1)
    call(server, "/api/open", {"volume_id": vid})
    r = json.loads(call(server, "/api/blurry")[1])
    soft = next(i for i in r["items"] if i["filename"] == "soft.jpg")
    assert soft["copy_id"] is None
    assert json.loads(call(server, "/api/sharpen")[1])["setup"]["installed"]
    assert call(server, "/api/sharpen", {"ids": []})[0] == 400
    st, body, _ = call(server, "/api/sharpen", {"ids": [soft["id"]], "archive_original": False})
    assert st == 200, body
    for _ in range(100):
        j = json.loads(call(server, "/api/sharpen")[1])["job"]
        if j["state"] != "working":
            break
        time.sleep(0.1)
    assert j["state"] == "done" and len(j["made"]) == 1 and not j["errors"], j
    new_id = j["made"][0]["id"]
    d = json.loads(call(server, f"/api/photo/{soft['id']}")[1])
    assert [x["id"] for x in d["sharper_copies"]] == [new_id] and d["can_sharpen"]
    d2 = json.loads(call(server, f"/api/photo/{new_id}")[1])
    assert d2["sharpened_from"]["id"] == soft["id"] and not d2["can_sharpen"]
    r = json.loads(call(server, "/api/blurry")[1])
    assert next(i for i in r["items"] if i["id"] == soft["id"])["copy_id"] == new_id
    # the original is still in searches next to its copy: the Blurry page offers to archive it
    assert {"id": soft["id"], "copy_id": new_id} in r["sharpened_originals"]


def test_sharpen_archives_the_original_so_only_the_copy_shows(server, env, fake_engine):
    """2.3: with "archive the originals" ticked (the default), searches show only the sharpened copy."""
    _textured(os.path.join(env, "Pictures", "Focus", "soft.jpg"), blur_radius=10)
    vid = json.loads(call(server, "/api/drives")[1])["drives"][0]["volume_id"]
    call(server, "/api/scan", {"volume_id": vid, "store": "drive", "name": "Fam"})
    for _ in range(300):
        if json.loads(call(server, "/api/scan")[1])["state"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.1)
    call(server, "/api/open", {"volume_id": vid})
    soft = next(i for i in json.loads(call(server, "/api/blurry")[1])["items"] if i["filename"] == "soft.jpg")
    assert call(server, "/api/sharpen", {"ids": [soft["id"]]})[0] == 200
    for _ in range(100):
        j = json.loads(call(server, "/api/sharpen")[1])["job"]
        if j["state"] != "working":
            break
        time.sleep(0.1)
    assert j["state"] == "done" and j["archived"] == 1 and not j["errors"], j
    new_id = j["made"][0]["id"]
    d = json.loads(call(server, f"/api/photo/{soft['id']}")[1])
    assert d["archived"] and d["sharper_copies"][0]["id"] == new_id
    assert not json.loads(call(server, f"/api/photo/{new_id}")[1]).get("archived")
    assert not json.loads(call(server, "/api/blurry")[1])["sharpened_originals"]


def test_same_photo_resaved_in_another_folder_is_not_a_look_alike(env):
    """A copy re-saved by another program (different bytes, same pixels) is the same photo, not a 98% look-alike;
    a slightly changed picture stays a look-alike."""
    from PIL import Image, ImageDraw

    from familyphotos import dupes

    src = os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")
    os.makedirs(os.path.join(env, "Other folder"), exist_ok=True)
    with Image.open(src) as im:
        im.save(os.path.join(env, "Other folder", "IMG_1001.jpg"), quality=88)  # same size, other bytes
        changed = im.convert("RGB")
        ImageDraw.Draw(changed).rectangle([0, 0, changed.width // 3, changed.height // 3], fill=(250, 250, 250))
        changed.save(os.path.join(env, "Other folder", "edited.jpg"), quality=90)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    dupes.LookHasher(lib).start().thread.join(30)
    g = dupes.find_groups(lib)
    tier_of = {}
    for x in g["groups"]:
        for i in x["items"]:
            tier_of.setdefault(i["path"], set()).add(x["tier"])
    assert "same" in tier_of.get("Other folder/IMG_1001.jpg", set())
    assert "similar" not in tier_of.get("Other folder/IMG_1001.jpg", set())
    assert "same" not in tier_of.get("Other folder/edited.jpg", set())


# ---------------------------------------------------------------- Photos tab sorts
def _ids(lib, **params):
    return [i["id"] for i in search.find_photos(lib, {k: [str(v)] for k, v in params.items()} | {"limit": ["1000"]})["items"]]


def test_shuffle_is_random_but_steady_for_a_seed_and_pages_carry_on(lib):
    by_date = _ids(lib)
    a = _ids(lib, order="shuffle", seed=42)
    assert sorted(a) == sorted(by_date) and a != by_date
    assert _ids(lib, order="shuffle", seed=42) == a  # same seed, same order
    assert _ids(lib, order="shuffle", seed=43) != a  # Shuffle again deals a new one
    half = len(a) // 2
    p1 = [i["id"] for i in search.find_photos(lib, {"order": ["shuffle"], "seed": ["42"], "limit": [str(half)]})["items"]]
    p2 = [i["id"] for i in search.find_photos(lib, {"order": ["shuffle"], "seed": ["42"], "limit": ["1000"], "offset": [str(half)]})["items"]]
    assert p1 + p2 == a  # the next page picks up where the last one stopped, no repeats


def test_shuffle_key_mixes_neighbouring_ids():
    import sqlite3
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE photos(id INTEGER PRIMARY KEY)")
    c.executemany("INSERT INTO photos VALUES (?)", [(i,) for i in range(1, 2001)])
    order = [r[0] for r in c.execute(f"SELECT id FROM photos p ORDER BY {search.shuffle_key(7)}, p.id")]
    assert sorted(order) == list(range(1, 2001))
    # not a stride through the ids: neighbours in the list are rarely a fixed step apart
    steps = [b - a for a, b in zip(order, order[1:])]
    assert max(steps.count(s) for s in set(steps)) < 20
    # the first hundred come from all over the library, not one stretch of it
    first = order[:100]
    assert min(first) < 300 and max(first) > 1700


def test_other_sorts(lib):
    c = lib.conn()
    ids = _ids(lib)
    with c:
        c.execute("UPDATE photos SET priority=1 WHERE id=?", (ids[-1],))
    assert _ids(lib, order="favorites")[0] == ids[-1]
    assert _ids(lib, order="bogus") == ids  # unknown sorts fall back to newest first
    # most people first: the photos with the most People tags come first
    people = dict(c.execute("SELECT pt.photo_id, COUNT(*) FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                            " WHERE t.grp='People' AND pt.status!='rejected' GROUP BY pt.photo_id").fetchall())
    counts = [people.get(i, 0) for i in _ids(lib, order="people")]
    assert counts == sorted(counts, reverse=True)
    # this time of year: closest day of the year to today first, whatever the year
    from datetime import date
    rows = dict(c.execute("SELECT id, taken_at FROM photos").fetchall())
    today = date.today().timetuple().tm_yday

    def gap(i):
        t = rows[i]
        if not t:
            return 999
        d = abs(date.fromisoformat(t[:10]).timetuple().tm_yday - today)
        return min(d, 365 - d)
    gaps = [gap(i) for i in _ids(lib, order="season")]
    assert gaps == sorted(gaps)
