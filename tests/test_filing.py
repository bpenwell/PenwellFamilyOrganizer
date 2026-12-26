"""Photos from a phone are read, sorted into the family's folders and shown under their years without anyone asking;
and changing how folders look reaches every photo, not only new ones."""
import json
import os
import time
from datetime import datetime

from familyphotos import filing, phones, reorganize
from familyphotos.catalog import Library

from .sample_drive import _img
from .test_app import call, env, scan  # noqa: F401  (fixture and helpers)
from .test_phones import _files, _get, _req, base, setup  # noqa: F401  (fixtures and helpers)


def _state():
    from familyphotos import server as srv_mod

    return srv_mod.STATE


def _until(check, secs=30):
    end = time.time() + secs
    while time.time() < end:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("it took too long")


def _start(url):
    st, raw, _ = call(url, "/api/phones/wifi/start", {"dest": "From phones"})
    assert st == 200, raw
    rx = _state().wifi
    rx.QUIET_ADD = 0.3
    return rx


def _send(rx, tmp_path, name, color, exif=None, phone_date=None):
    p = str(tmp_path / name)
    _img(p, color, exif_date=exif, **({"make": "Apple", "model": "iPhone 15"} if exif else {}))
    data = open(p, "rb").read()
    q = f"&modified={int(datetime.fromisoformat(phone_date).timestamp() * 1000)}" if phone_date else ""
    st, raw = _req(rx, "POST", f"/{rx.token}/upload?name={name}&size={len(data)}&offset=0{q}", data)
    assert st == 200, raw
    return json.loads(raw)["path"]


def _photo(lib, name):
    return lib.conn().execute("SELECT * FROM photos WHERE filename=?", (name,)).fetchone()


def _years(url):
    return {y["y"]: y["n"] for y in _get(url, "/api/facets?novideo=1&nodocs=1")["years"]}


def test_wifi_photos_are_sorted_and_in_their_years(base, tmp_path):  # noqa: F811
    url, lib = base
    before = _years(url)
    # moments are kept in whole seconds: on a fast computer the drive's own photos could come in in the same one as the phone's
    lib.conn().execute("UPDATE photos SET added_at='2020-01-01T12:00:00'")
    lib.conn().commit()
    rx = _start(url)
    _send(rx, tmp_path, "IMG_7001.JPG", (10, 20, 200), exif="2014:06:02 10:00:00")
    _send(rx, tmp_path, "IMG_7002.JPG", (200, 20, 20), exif="2025:03:04 10:00:00")
    # a screenshot: no date inside, only the one the phone has for it
    _send(rx, tmp_path, "Screen.JPG", (20, 200, 20), phone_date="2019-08-15T12:00:00")
    # a picture whose phone date is only the day it was sent
    _send(rx, tmp_path, "Saved.JPG", (90, 90, 20), phone_date=datetime.now().isoformat())
    _until(lambda: rx.in_library == 4 and not rx.scanning_now)
    root = lib.drive_root
    assert _files(root, "Photos") >= {"2014/June/IMG_7001.JPG", "2025/March/IMG_7002.JPG", "2019/August/Screen.JPG"}
    assert _photo(lib, "Screen.JPG")["taken_at"][:10] == "2019-08-15" and _photo(lib, "Screen.JPG")["date_source"] == "phone"
    saved = _photo(lib, "Saved.JPG")  # not 1 January: today, and marked as a guess
    assert saved["taken_at"][:10] == datetime.now().date().isoformat() and saved["date_source"] == "file"
    assert saved["path"].startswith("Photos/Date unknown/") and os.path.isfile(lib.abs_path(saved["path"]))
    assert not _files(root, "From phones")
    now_ = _years(url)
    for y in ("2014", "2019", "2025"):
        assert now_[y] == before.get(y, 0) + 1, y
    s = _get(url, "/api/phones/shown?after=-1")
    assert s["shown"] == 4 and not s["not_shown"]
    assert {y["y"]: y["about"] for y in s["years"]}["2019"] == 0 and sum(y["about"] for y in s["years"]) == 1
    assert _get(url, f"/api/photos?since={s['since']}")["total"] == 4
    assert _get(url, "/api/phones/shown?after=2")["shown"] == 1  # what a later finish screen counts
    assert filing.pending(lib) == []
    assert rx.arrived(0)  # its little preview is found where it was sorted to
    # sent again: it's here, wherever it was sorted
    data = open(tmp_path / "IMG_7001.JPG", "rb").read()
    st, raw = _req(rx, "POST", f"/{rx.token}/upload?name=IMG_7001.JPG&size={len(data)}&offset=0", data)
    assert json.loads(raw)["outcome"] == "dupe"
    # it can be undone like any other sorting, and then stays that way
    run = reorganize.runs(lib)[0]
    assert run["moved"] == 4
    assert call(url, "/api/reorganize/undo", {"run": run["run"], "confirm": True})[0] == 200
    _until(lambda: not _state().reorganizing.running())
    assert len(_files(root, "From phones")) == 4 and filing.pending(lib) == []


def test_photos_sent_right_after_the_drive_was_opened_are_on_the_finish_screen(base, tmp_path, monkeypatch):  # noqa: F811
    """What the opening of the drive finishes by itself takes them along, and the import still knows where they are."""
    import threading

    from familyphotos import server

    url, lib = base
    began, go, real = threading.Event(), threading.Event(), filing.names_again

    def slow(own):
        began.set()
        assert go.wait(30)
        return real(own)
    monkeypatch.setattr(filing, "names_again", slow)
    server._finish_imports(lib)
    assert began.wait(30)
    rx = _start(url)
    _send(rx, tmp_path, "IMG_7001.JPG", (10, 20, 200), exif="2014:06:02 10:00:00")
    go.set()
    _until(lambda: rx.in_library == 1 and not rx.scanning_now)
    assert "2014/June/IMG_7001.JPG" in _files(lib.drive_root, "Photos")
    s = _get(url, "/api/phones/shown?after=-1")
    assert s["shown"] == 1 and not s["not_shown"]


def test_a_card_read_while_the_drive_is_still_being_opened_shows_its_photos(base, monkeypatch):  # noqa: F811
    """What waits when the drive opens is sorted first, and the card's photos went along: the last page said 0 photos."""
    import threading

    from familyphotos import server

    url, lib = base
    began, go = threading.Event(), threading.Event()
    real = filing.names_again

    def slow(own):
        began.set()
        assert go.wait(30)
        return real(own)
    monkeypatch.setattr(filing, "names_again", slow)
    server._finish_imports(lib)
    assert began.wait(30)
    (src,) = _get(url, "/api/phones")["sources"]
    _until(lambda: _get(url, f"/api/phones/preview?source={src['id']}")["state"] == "ready")
    assert call(url, "/api/phones/import", {"source": src["id"], "dest": "From phones", "name": "Card"})[0] == 200
    _until(lambda: _get(url, "/api/phones/job")["phase"] == "adding")
    go.set()
    _until(lambda: _get(url, "/api/phones/job")["phase"] == "done")
    s = _get(url, "/api/phones/shown")
    assert s["shown"] == 3 and not s["not_shown"]


def test_an_import_follows_the_layout_that_was_picked(base, tmp_path):  # noqa: F811
    url, lib = base
    reorganize.save_options(lib, {**reorganize.default_options(), "layout": "year_month", "months": "number", "dest": "Family",
                                  "names": "date", "decades": True, "applied": "2026-01-01T00:00:00"})
    kept = reorganize.saved_options(lib)
    assert _get(url, "/api/phones")["sorts_into"] == "Family/2000s/2009/07"
    rx = _start(url)
    _send(rx, tmp_path, "IMG_7001.JPG", (10, 20, 200), exif="2014:06:02 10:00:00")
    call(url, "/api/phones/wifi/stop", {"finish": True})  # Finish at once: the same happens
    _until(lambda: not rx.adding and not rx.scanning_now)
    assert _files(lib.drive_root, "Family") == {"2010s/2014/06/2014-06-02 IMG_7001.JPG"}
    assert reorganize.saved_options(lib) == kept


def test_a_card_is_sorted_with_its_live_clip(base):  # noqa: F811
    url, lib = base
    (src,) = _get(url, "/api/phones")["sources"]
    _until(lambda: _get(url, f"/api/phones/preview?source={src['id']}")["state"] == "ready")
    assert call(url, "/api/phones/import", {"source": src["id"], "dest": "From phones", "name": "Card"})[0] == 200
    _until(lambda: _get(url, "/api/phones/job")["phase"] == "done")
    j = _get(url, "/api/phones/job")
    assert j["added"] == 4 and j["scan"]["state"] == "done"
    got = _files(lib.drive_root, "Photos")
    assert {"2024/July/IMG_0001.JPG", "2024/July/IMG_0001.MOV", "2024/July/IMG_0001.AAE", "2024/August/IMG_0002.JPG",
            "2024/August/IMG_0003.MOV"} <= got
    assert _photo(lib, "IMG_0001.JPG")["live"] == 1
    s = _get(url, "/api/phones/shown")
    assert s["shown"] == 3 and not s["not_shown"] and [y["y"] for y in s["years"]] == ["2024"]
    # nothing on the card is new now
    _get(url, f"/api/phones/preview?source={src['id']}&refresh=1")  # once, like the page: each one reads the card again
    _until(lambda: _get(url, f"/api/phones/preview?source={src['id']}")["state"] == "ready")
    assert _get(url, f"/api/phones/preview?source={src['id']}")["new"] == 0


def test_an_import_the_app_was_closed_in_is_finished_at_the_next_start(base, tmp_path):  # noqa: F811
    from familyphotos import server as srv_mod

    url, lib = base
    st = _state()
    rx = _start(url)
    rx.on_quiet = rx.on_stop = None  # the app went away before it read them
    with srv_mod._SETTLE:  # opening the drive looks for earlier imports in the background: not while this one comes in
        path = _send(rx, tmp_path, "IMG_7001.JPG", (10, 20, 200), exif="2014:06:02 10:00:00")
        rx.stop("closed")
        assert _photo(lib, "IMG_7001.JPG") is None and filing.pending(lib) == [path]
        vid = st.drive["volume_id"]
        st.__init__()
    call(url, "/api/open", {"volume_id": vid})
    _until(lambda: not filing.pending(lib))
    assert _photo(lib, "IMG_7001.JPG")["path"] == "Photos/2014/June/IMG_7001.JPG"


def test_photos_an_earlier_version_imported_are_taken_along_once(setup):  # noqa: F811
    lib, _ = setup
    c = lib.conn()
    c.execute("DROP TABLE IF EXISTS phone_to_sort")
    phones.ensure_schema(c, "")
    p = "From phones/iPhone/2014-06/IMG_1.JPG"
    c.execute("INSERT INTO phone_imports(device,item_key,name,size,path,outcome,at) VALUES('d','k','IMG_1.JPG',1,?,'added','2026-01-01')", (p,))
    c.commit()
    filing._READY.clear()
    assert filing.pending(lib) == [p]
    filing.done(lib, [p])
    filing._READY.clear()
    assert filing.pending(lib) == []


def _apply(lib, **options):
    p = reorganize.plan(lib, {**reorganize.default_options(), **options})
    job = reorganize.Reorganizer(lib, p["run"]).start()
    job.thread.join(60)
    assert job.status()["state"] == "done" and not job.result["errors"], job.result
    return p


def test_changing_the_style_reaches_every_photo_and_loses_none(setup):  # noqa: F811
    lib, _ = setup
    root = lib.drive_root

    def names():
        return {os.path.basename(p): os.path.getsize(os.path.join(root, "Photos", p)) for p in _files(root, "Photos")}

    _apply(lib, names="date", months="legacy")
    dated, count = _files(root, "Photos"), lib.conn().execute(
        "SELECT COUNT(*) FROM photos WHERE status='ok' AND kind!='document'").fetchone()[0]
    assert any("/2012-08 August/2012-08-" in p for p in dated)
    # a new photo comes in the new way: the old ones don't match, and the app says so
    reorganize.save_options(lib, {**reorganize.saved_options(lib), "months": "name", "names": "keep"})
    out = reorganize.out_of_place(lib)
    assert out > 0
    p = _apply(lib)  # what the page sends: every photo
    assert len(p["moves"]) == out and reorganize.out_of_place(lib) == 0
    after = _files(root, "Photos")
    assert len(after) == len(dated) and "2012/August/IMG_1001.jpg" in after
    assert not [x for x in after if "2012-08 August" in x or "2012-08-" in os.path.basename(x)]  # folders and names follow
    assert sorted(names().values()) == sorted(os.path.getsize(os.path.join(root, "Photos", x)) for x in after)
    for r in Library(root, lib.lib_dir).conn().execute("SELECT path FROM photos WHERE status='ok'"):
        assert os.path.isfile(lib.abs_path(r[0]))
    assert count == lib.conn().execute("SELECT COUNT(*) FROM photos WHERE status='ok' AND kind!='document'").fetchone()[0]
    scan(lib)
    assert reorganize.out_of_place(lib) == 0


def test_a_fixed_date_moves_the_file_and_clears_the_folder(base):  # noqa: F811
    url, lib = base
    lost = os.path.join(lib.drive_root, "Pictures", "Box", "beach.jpg")
    _img(lost, (5, 90, 160))
    scan(lib)
    row = _photo(lib, "beach.jpg")
    # a library nobody sorted keeps its own folders
    r = json.loads(call(url, "/api/tags", {"ids": [row["id"]], "date": "June 1987"})[1])
    assert r["changed"] == 1 and r["moving"] == 0
    assert call(url, "/api/datefix/forget", {"ids": [row["id"]]})[0] == 200
    _apply(lib)
    assert _photo(lib, "beach.jpg")["path"] == "Photos/Date unknown/Box/beach.jpg"
    open(os.path.join(lib.drive_root, "Photos", "Date unknown", "Box", "Thumbs.db"), "w").close()
    shown = len(reorganize.runs(lib))
    r = json.loads(call(url, "/api/tags", {"ids": [row["id"]], "date": "July 4 1987"})[1])
    assert r["moving"] == 1
    _until(lambda: _photo(lib, "beach.jpg")["path"] == "Photos/1987/July/beach.jpg" and not filing.pending(lib))
    assert not os.path.exists(os.path.join(lib.drive_root, "Photos", "Date unknown", "Box"))
    assert os.path.isfile(os.path.join(lib.drive_root, "Photos", "1987", "July", "beach.jpg"))
    assert len(reorganize.runs(lib)) == shown  # not a sort of its own on the page
    # changed again, then taken back: it follows each time
    call(url, "/api/tags", {"ids": [row["id"]], "date": "1990-02-03"})
    _until(lambda: _photo(lib, "beach.jpg")["path"] == "Photos/1990/February/beach.jpg")
    call(url, "/api/datefix/forget", {"ids": [row["id"]]})
    _until(lambda: _photo(lib, "beach.jpg")["path"] == "Photos/Date unknown/Box/beach.jpg")


def test_dates_written_in_folder_and_file_names(setup):  # noqa: F811
    from familyphotos.metadata import date_from_filename, named_date

    for name, want in {"1994-07 Lake": (1994, 7, None), "07-04-1994": (1994, 7, 4), "25-12-1994": (1994, 12, 25),
                       "July 4, 1994 beach": (1994, 7, 4), "4th of July": None, "Christmas 1994": (1994, None, None),
                       "1994 July": (1994, 7, None), "19940704": (1994, 7, 4), "DSC01994": None, "1970s": None, "1994-1996": None,
                       "Downloads 2016-03-02": None, "Scanned 2016": None, "Mayor 2003": (2003, None, None)}.items():
        assert named_date(name) == want, name
    assert date_from_filename("July 4 1994 beach.jpg") == "1994-07-04T00:00:00"
    assert date_from_filename("IMG_1994.jpg") is None  # the camera's own number
    lib, _ = setup
    root = lib.drive_root
    for i, p in enumerate(("1994-07 Lake/a.jpg", "Boxes/Christmas 1993/b.jpg", "Boxes/07-04-1992/Photos/c.jpg", "Boxes/July 5 1991.jpg",
                           "Old/Scanned 2016/d.jpg", "Old/1970s/e.jpg")):
        _img(os.path.join(root, "Pictures", *p.split("/")), (i * 40, 90, 200 - i * 30))
    scan(lib)
    _apply(lib)
    got = _files(root, "Photos")
    assert {"1994/July/a.jpg", "1993/b.jpg", "1992/July/c.jpg", "1991/July/July 5 1991.jpg", "Date unknown/Scanned 2016/d.jpg",
            "Date unknown/1970s/e.jpg"} <= got, got
    assert reorganize.out_of_place(lib) == 0
    _apply(lib, layout="year_event")
    assert {"1994/July Lake/a.jpg", "1993/Christmas 1993/b.jpg"} <= _files(root, "Photos"), _files(root, "Photos")
    assert reorganize.out_of_place(lib) == 0


def test_photos_already_under_date_unknown_come_out_after_the_update(base):  # noqa: F811
    url, lib = base
    root = lib.drive_root
    _img(os.path.join(root, "Pictures", "July 4 1994", "a.jpg"), (40, 90, 200))
    scan(lib)
    _apply(lib)
    # how the version before left it
    was = _photo(lib, "a.jpg")
    os.makedirs(os.path.join(root, "Photos", "Date unknown", "July 4 1994"))
    old = "Photos/Date unknown/July 4 1994/a.jpg"
    os.rename(lib.abs_path(was["path"]), lib.abs_path(old))
    lib.conn().execute("UPDATE photos SET path=?, folder=?, taken_at='1994-01-01T00:00:00' WHERE id=?", (old, old.rpartition("/")[0], was["id"]))
    lib.conn().commit()
    lib.meta_set("names_read", "")
    st = _state()
    vid = st.drive["volume_id"]
    st.__init__()
    call(url, "/api/open", {"volume_id": vid})
    _until(lambda: _photo(lib, "a.jpg")["path"] == "Photos/1994/July/a.jpg")
    assert _photo(lib, "a.jpg")["taken_at"][:10] == "1994-07-04"
    _until(lambda: not os.path.exists(os.path.join(root, "Photos", "Date unknown", "July 4 1994")))  # emptied folders go last


def test_faces_start_by_themselves_after_the_first_import(base, tmp_path, monkeypatch):  # noqa: F811
    from .test_faces import _by_itself

    _, started = _by_itself(monkeypatch)
    rx = _start(base[0])
    _send(rx, tmp_path, "IMG_7101.JPG", (10, 20, 200), exif="2014:06:02 10:00:00")
    _until(lambda: rx.in_library == 1 and not rx.scanning_now)
    _until(lambda: started)  # duplicates first, then faces
