"""Manage › Screenshots: what is listed and why, what never is, what "Clear all" leaves alone, and that Thumbnails doesn't list them too."""
import json
import os
import shutil
import time

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from familyphotos import lineage, screenshots, search, tones, toolpics
from familyphotos.metadata import HEIF_OK

from .test_app import call, env, lib, scan, server  # noqa: F401
from .waiting import wait_for


def pic(root, rel, size=(300, 400), fmt=None, note=None, make=None, gps=False, xmp=None):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    im = Image.effect_noise((60, 80), 60).convert("RGB").resize(size)
    ex = Image.Exif()
    ex[274] = 1
    if make:
        ex[271] = make
    if note:
        ex.get_ifd(0x8769)[37510] = note
    if gps:
        g = ex.get_ifd(0x8825)
        g[1], g[2], g[3], g[4] = "N", (44.0, 23.0, 1.0), "W", (68.0, 12.0, 1.0)
    kw = {"exif": ex}
    if xmp:
        info = PngInfo()
        info.add_itxt("XML:com.adobe.xmp", xmp)
        kw["pnginfo"] = info
    im.save(p, fmt or {"jpg": "JPEG", "png": "PNG"}[rel.rsplit(".", 1)[1].lower()], **kw)
    return rel


def found(lib):  # noqa: F811
    return {r["path"]: (r["shot"], r["shot_why"]) for r in lib.conn().execute("SELECT path, shot, shot_why FROM photos WHERE shot > 0")}


ASCII = b"ASCII\0\0\0Screenshot"


def test_each_reason_finds_its_pictures(lib, env):  # noqa: F811
    want = {
        pic(env, "Phone/IMG_1234.PNG", note=ASCII): (2, "note"),
        pic(env, "Phone/IMG_1235.jpg", note=ASCII): (2, "note"),
        pic(env, "Phone/IMG_1236.png", xmp='<x:xmpmeta xmlns:x="adobe:ns:meta/"><exif:UserComment><rdf:Alt><rdf:li xml:lang="x-default">Screenshot</rdf:li>'
                                           '</rdf:Alt></exif:UserComment></x:xmpmeta>'): (2, "note"),
        pic(env, "A/Screenshot_20230104-101500.jpg"): (2, "name"),
        pic(env, "A/Screenshot 2023-01-04 at 10.15.00.png"): (2, "name"),
        pic(env, "A/Screen Shot 2019-03-01 at 9.00.00 AM.png"): (2, "name"),
        pic(env, "A/Screenshot (12).png"): (2, "name"),
        pic(env, "A/Bildschirmfoto 2020-01-01 um 10.00.00.png"): (2, "name"),
        pic(env, "A/Capture d’e\u0301cran 2020-01-01.png"): (2, "name"),
        pic(env, "A/Captura de pantalla 2020.png"): (2, "name"),
        pic(env, "Phone/Screenshots/20230104.jpg"): (2, "folder"),
        pic(env, "Phone/IMG_2000.png", (1170, 2532)): (1, "size"),
        pic(env, "Phone/IMG_2001.png", (2732, 2048)): (1, "size"),
    }
    scan(lib)
    assert found(lib) == want


@pytest.mark.skipif(not HEIF_OK, reason="needs pi-heif")
def test_the_note_in_an_exif_block_of_any_kind():
    assert screenshots.says_so(ASCII) and screenshots.says_so("Screenshot") and screenshots.says_so(b"\0" * 8 + b"Screenshot\0")
    assert screenshots.says_so(b"UNICODE\0" + "Screenshot".encode("utf-16-le")) and screenshots.says_so(b"UNICODE\0" + "Screenshot".encode("utf-16-be"))
    assert not screenshots.says_so(b"ASCII\0\0\0Screenshot of the lake") and not screenshots.says_so(None) and not screenshots.says_so(b"")


def test_these_are_never_listed(lib, env):  # noqa: F811
    for rel, kw in {
        "Scans/print 1.jpg": {},                                                   # no camera note, like any scan
        "WhatsApp/IMG-20200101-WA0001.jpg": {"size": (1080, 2400)},                # a chat app's copy of a real photo
        "Desk/wallpaper.png": {"size": (1920, 1080)},                              # as big as a computer screen
        "Phone/Screenshot_of_us.jpg": {"make": "Apple"},                           # taken by a camera
        "Phone/Screenshots/beach.jpg": {"make": "samsung"},
        "Phone/IMG_3000.png": {"size": (1170, 2532), "make": "Apple"},
        "Phone/IMG_3001.png": {"size": (1170, 2532), "gps": True},
        "Trip/Screenshotty name.jpg": {},
        "Trip/My Screenshot album.jpg": {},
    }.items():
        pic(env, rel, **kw)
    scan(lib)
    assert found(lib) == {}


def test_found_by_the_first_folder_after_sorting_and_by_new_rules(lib, env, monkeypatch):  # noqa: F811
    pic(env, "Phone/Screenshots/20230104.jpg")
    scan(lib)
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path='Phone/Screenshots/20230104.jpg'").fetchone()[0]
    lineage.record(lib, pid, "sorted", "2023/2023-01/20230104.jpg")
    os.makedirs(os.path.join(env, "2023", "2023-01"))
    shutil.move(os.path.join(env, "Phone", "Screenshots", "20230104.jpg"), os.path.join(env, "2023", "2023-01", "20230104.jpg"))
    c.execute("UPDATE photos SET path='2023/2023-01/20230104.jpg', folder='2023/2023-01' WHERE id=?", (pid,))
    c.commit()
    monkeypatch.setattr(screenshots, "RULES", 99)
    screenshots.judge_all(lib)
    assert found(lib) == {"2023/2023-01/20230104.jpg": (2, "folder")}
    screenshots.set_ok(lib, [pid])  # kept: not listed again, whatever the rules or a scan say
    monkeypatch.setattr(screenshots, "RULES", 100)
    screenshots.judge_all(lib)
    os.utime(os.path.join(env, "2023", "2023-01", "20230104.jpg"), (1e9, 1e9))
    scan(lib)
    assert screenshots.count(lib) == 0 and screenshots.page(lib, kept=True)["total"] == 1


def test_an_older_library_is_judged_from_the_catalog_then_the_files_are_asked(lib, env):  # noqa: F811
    pic(env, "A/Screenshot_1.png")
    pic(env, "Phone/IMG_1234.png", note=ASCII)
    pic(env, "Phone/IMG_1235.png")
    scan(lib)
    c = lib.conn()
    c.execute("UPDATE photos SET shot=NULL, shot_why=NULL, shot_v=NULL, shot_note=NULL")
    c.commit()
    f = screenshots.Finder(lib).start()
    f.thread.join(30)
    assert f.state == "done" and f.judged.is_set()
    assert found(lib) == {"A/Screenshot_1.png": (2, "name"), "Phone/IMG_1234.png": (2, "note")}
    assert c.execute("SELECT shot_note FROM photos WHERE path='A/Screenshot_1.png'").fetchone()[0] is None  # nothing to ask
    again = screenshots.Finder(lib).start()
    again.thread.join(30)
    assert again.total == 0  # each file is asked once


def test_clear_all_leaves_what_somebody_did_something_with(lib, env):  # noqa: F811
    names = ["plain", "story", "heart", "person", "tag", "date", "kept"]
    for n in names:
        pic(env, f"A/Screenshot_{n}.png")
    pic(env, "A/maybe.png", (1170, 2532))
    scan(lib)
    c = lib.conn()
    ids = {n: c.execute("SELECT id FROM photos WHERE path=?", (f"A/Screenshot_{n}.png",)).fetchone()[0] for n in names}
    c.execute("INSERT INTO stories(target, target_key, body, created_at) VALUES ('photo','A/Screenshot_story.png','Our first chat','2024-01-01')")
    c.execute("UPDATE photos SET priority=1 WHERE id=?", (ids["heart"],))
    c.execute("UPDATE photos SET date_source='user' WHERE id=?", (ids["date"],))
    lib.set_tag(ids["person"], "People", "Alex", "user")
    lib.set_tag(ids["tag"], "Keywords", "recipe", "user")
    c.commit()
    screenshots.set_ok(lib, [ids["kept"]])
    assert screenshots.clearable(lib) == [ids["plain"]]
    assert set(screenshots.to_clear(lib)["used"]) == {ids[n] for n in ("story", "heart", "person", "tag", "date")}
    p = screenshots.page(lib)
    assert (p["sure"], p["maybe"], p["kept"], p["all"]) == (6, 1, 1, 1)
    assert {x["filename"]: x["held"] for x in p["items"]}["Screenshot_story.png"] == "Has a story"
    # one that is being archived right now is gone from the list, the counts and "Clear all"
    p = screenshots.page(lib, leaving={ids["plain"]})
    assert (p["sure"], p["all"], len(p["items"])) == (5, 0, 5) and screenshots.count(lib, {ids["plain"]}) == 6


def test_clear_all_takes_what_only_the_app_put_a_name_on(lib, env):  # noqa: F811
    """A person or pet found by itself, the AI's tags and the name of a whole event left hundreds of screenshots behind."""
    from familyphotos import faces, pets

    for n in range(200):
        pic(env, f"A/Screenshot_{n}.png")
    scan(lib)
    c = lib.conn()
    faces.ensure_schema(c)
    pets.ensure_schema(c)
    ids = [r[0] for r in c.execute("SELECT id FROM photos WHERE shot=2 ORDER BY id")]
    eid = c.execute("INSERT INTO events(folder, name, place, source, status) VALUES ('A', 'Lake trip', 'Lakeside', 'user', 'confirmed')").lastrowid
    c.execute(f"UPDATE photos SET event_id=? WHERE id IN ({','.join(map(str, ids[:100]))})", (eid,))
    for i in ids[:100]:
        lib.set_tag(i, "Events", "Lake trip", "user")
        lib.set_tag(i, "Places", "Lakeside", "user")
    for i in ids[100:130]:
        c.execute("INSERT INTO faces (photo_id, person, person_source) VALUES (?, 'Alex', 'auto')", (i,))
        lib.set_tag(i, "People", "Alex", "face", 0.8)
    for i in ids[130:160]:
        lib.set_tag(i, "People", "Alex", "claude", 0.9)
    for i in ids[160:180]:
        c.execute("INSERT INTO pets (photo_id, name, source) VALUES (?, 'Rex', 'auto')", (i,))
        lib.set_tag(i, "Pets", "Rex", "pet", 0.8)
    c.commit()
    assert len(ids) == 200 and screenshots.to_clear(lib) == {"ids": ids, "used": []}
    # what the page counts is what "Clear all" takes
    p = screenshots.page(lib)
    assert p["sure"] == p["all"] == p["total"] == screenshots.count(lib) == 200 and not any(x["held"] for x in p["items"])
    # named by hand is another matter
    c.execute("INSERT INTO faces (photo_id, person, person_source) VALUES (?, 'Alex', 'user')", (ids[0],))
    c.execute("INSERT INTO pets (photo_id, name, source) VALUES (?, 'Rex', 'user')", (ids[1],))
    lib.set_tag(ids[2], "Events", "Birthday", "user")
    c.commit()
    assert screenshots.to_clear(lib) == {"ids": ids[3:], "used": ids[:3]}


def test_a_picture_is_on_one_list_only(lib, env):  # noqa: F811
    """Thumbnails and Plain photos leave out what Screenshots lists, also after somebody kept it there."""
    pic(env, "Phone/Screenshot_1-150x300.png", (150, 300))
    pic(env, "Phone/IMG_1-150x300.jpg", (150, 300))
    for rel in ("Phone/Screenshot_black.png", "Phone/black.png"):
        Image.new("RGB", (900, 1200)).save(os.path.join(env, *rel.split("/")))
    scan(lib)
    c = lib.conn()
    ids = {r["path"].rpartition("/")[2]: r["id"] for r in c.execute("SELECT id, path FROM photos")}
    tones.Measurer(lib, tones.missing(lib), True)._run()
    assert {ids["Screenshot_black.png"], ids["black.png"]} <= tones.plain(lib)

    def lists():
        shot = {x["id"] for x in screenshots.page(lib)["items"]}
        plain = {x["id"] for x in toolpics.listing(lib, toolpics.look(lib), {"group": ["plain"]})["items"]}
        return shot, toolpics.found(lib).keys() & set(ids.values()), plain
    shot, thumbs, plain = lists()
    assert {ids["Screenshot_1-150x300.png"], ids["Screenshot_black.png"]} <= shot
    assert ids["IMG_1-150x300.jpg"] in thumbs and ids["black.png"] in plain
    assert not shot & thumbs and not shot & plain and not thumbs & plain
    screenshots.set_ok(lib, [ids["Screenshot_1-150x300.png"], ids["Screenshot_black.png"]])
    assert lists() == (set(), thumbs, plain)


def test_what_was_kept_as_a_thumbnail_is_not_asked_again(lib, env):  # noqa: F811
    pic(env, "Phone/Screenshot_1.png")
    pic(env, "Phone/Screenshot_2.png")
    scan(lib)
    c = lib.conn()
    one = c.execute("SELECT id FROM photos WHERE path='Phone/Screenshot_1.png'").fetchone()[0]
    c.execute("ALTER TABLE photos DROP COLUMN shot_ok")  # a library from before
    c.commit()
    toolpics.keep(lib, [one])
    screenshots.ensure_schema(c)
    assert [x["filename"] for x in screenshots.page(lib)["items"]] == ["Screenshot_2.png"]


def test_the_page_search_and_put_back(server, env):  # noqa: F811
    from familyphotos import server as srv

    pic(env, "A/Screenshot_1.png")
    pic(env, "A/Screenshot_2.png")
    get = lambda p: json.loads(call(server, p)[1])  # noqa: E731
    vid = get("/api/drives")["drives"][0]["volume_id"]
    call(server, "/api/scan", {"volume_id": vid, "store": "drive", "name": "Fam"})
    for _ in range(300):
        if json.loads(call(server, "/api/scan")[1])["state"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.1)
    call(server, "/api/open", {"volume_id": vid})
    lib_ = srv.STATE.lib
    ids = get("/api/screenshots?all=1")["ids"]
    assert len(ids) == 2 and get("/api/screenshots")["items"][0]["why"] == "Named as a screenshot"
    assert get("/api/photos?q=screenshots")["total"] == 2 and get("/api/photos?shots=1")["total"] == 2
    assert {ch["type"] for ch in search.parse_query(lib_, "screenshots 2005")} == {"shots", "years"}
    lib_.set_tag(ids[0], "Keywords", "map", "claude", 0.9, "ok")
    lib_.conn().commit()

    def job(action):
        st, body, _ = call(server, "/api/delete", {"action": action, "confirm": True, "sets": [{"ids": ids, "keep_id": None}]})
        assert st == 200, body
        wait_for(lambda: get("/api/delete")["state"] not in ("working", "waiting", "starting"), action)
    job("archive")
    assert get("/api/screenshots")["total"] == 0 and not os.path.exists(os.path.join(env, "A", "Screenshot_1.png"))
    job("restore")
    assert get("/api/screenshots")["total"] == 2 and os.path.exists(os.path.join(env, "A", "Screenshot_1.png"))
    assert any(t["name"] == "map" for t in lib_.photo_tags(ids[0]))
    assert call(server, "/api/screenshots/ok", {"ids": []})[0] == 400
    call(server, "/api/screenshots/ok", {"ids": ids[:1]})
    assert get("/api/screenshots")["total"] == 1


def test_fast_on_a_big_library(lib, env):  # noqa: F811
    c = lib.conn()
    c.execute("PRAGMA synchronous = OFF")  # times the app's work: the Windows build machine's disk took up to 1.4 s to confirm one save
    c.executemany("INSERT INTO photos(path, folder, filename, ext, kind, width, height, camera_make, status) VALUES (?,?,?,?,?,?,?,?,'ok')", (
        (f"Big/{i // 500}/{'Screenshot_' if i % 40 == 0 else 'IMG_'}{i}.jpg", f"Big/{i // 500}", f"IMG_{i}.jpg", ".jpg", "photo", 4000, 3000, "Canon" if i % 3 else None)
        for i in range(140_000)))
    c.commit()
    # processor time: on GitHub's Macs, which run other work at the same time, the clock on the wall once said 23 s
    t = time.process_time()
    screenshots.judge_all(lib)
    judged = time.process_time() - t
    t = time.process_time()
    p = screenshots.page(lib)
    paged = time.process_time() - t
    t = time.process_time()
    screenshots.count(lib)
    counted = time.process_time() - t
    print(f"judge {judged:.2f}s page {paged:.3f}s count {counted:.3f}s of {p['total']}")
    assert p["total"] > 1000 and judged < 45 and paged < 4 and counted < 1  # (5 s, 1 s on an idle computer; 29 s once on a busy Mac)
