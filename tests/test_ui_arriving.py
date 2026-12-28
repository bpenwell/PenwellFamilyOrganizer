"""Looking around while the drive is still being read: the button, the note, new photos on request, and the end of the scan."""
import json
import os
import time
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from familyphotos import scanner

from .test_app import call, env, server  # noqa: F401  (fixtures)
from .test_ui_organize import page  # noqa: F401  (fixture)


def test_latest_folders_are_read_first_and_stay_together():
    files = [(p, "", 0, 0) for p in ("Attic/1.jpg", "Scans 1994/1.jpg", "Trips/2019-07 Lake/1.jpg", "Trips/2019-07 Lake/2.jpg",
                                    "Trips/2023 Fair/1.jpg", "Zoo/1.jpg", "The year 2049/1.jpg")]
    got = [f[0] for f in scanner.newest_first(files)]
    assert got[:3] == ["Trips/2023 Fair/1.jpg", "Trips/2019-07 Lake/1.jpg", "Trips/2019-07 Lake/2.jpg"]
    assert got[-3:] == ["Attic/1.jpg", "Zoo/1.jpg", "The year 2049/1.jpg"] and sorted(got) == sorted(f[0] for f in files)


def test_photos_can_be_browsed_while_the_first_scan_runs(server, env):  # noqa: F811
    from familyphotos import server as srv

    im = Image.effect_noise((160, 120), 60).convert("RGB")
    for i in range(300):
        p = os.path.join(env, "Many", f"{2000 + i % 20} Trip", f"a{i}.jpg")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        im.save(p, quality=60 + i % 30)
        with open(p, "ab") as f:
            f.write(os.urandom(6000))
    get = lambda p: json.loads(call(server, p)[1])  # noqa: E731
    vid = get("/api/drives")["drives"][0]["volume_id"]
    call(server, "/api/scan", {"volume_id": vid, "store": "drive", "name": "Fam"})
    until = time.time() + 60
    while get("/api/scan")["new"] < 60 and time.time() < until:
        time.sleep(0.02)
    srv.STATE.scan.ctl.pause()
    s = get("/api/scan")
    assert s["state"] == "reading" and s["done"] < s["found"]
    r = get("/api/photos?limit=50")
    assert r["total"] >= 60 and len(r["items"]) == 50
    assert call(server, f"/thumb/{r['items'][0]['id']}")[0] == 200 and get(f"/api/photo/{r['items'][0]['id']}")["path"]
    assert any(x["what"] == "scan" for x in get("/api/manage")["still"])
    call(server, "/api/scan/cancel", {})  # stopping keeps what is there, and starting again carries on
    srv.STATE.scan.ctl.resume()
    srv.STATE.scan._thread.join(30)
    kept = get("/api/photos?limit=1")["total"]
    assert kept >= r["total"]
    call(server, "/api/scan", {})
    srv.STATE.scan._thread.join(60)
    assert srv.STATE.scan.new == s["found"] - srv.STATE.scan.done + srv.STATE.scan.new and get("/api/photos?limit=1")["total"] >= 300


def test_start_looking_around_and_the_note(page):  # noqa: F811
    state = {"state": "reading", "found": 5000, "done": 90, "new": 90, "paused": False, "eta_seconds": 900, "current": "", "recent": [], "message": ""}
    page.route("**/api/scan", lambda r: r.fulfill(json=state))

    def status(r):
        r.fulfill(json={**r.fetch().json(), "scan": state})
    page.route("**/api/status", status)
    page.evaluate("showScan(null, 'Test')")
    page.wait_for_function("document.body.innerText.includes('Reading 90 of 5,000')")
    assert page.is_disabled(".scan-around button") and "looking around in" in page.inner_text(".scan-around button")  # too few to look at yet
    state.update(done=400, new=400)
    page.wait_for_selector(".scan-around button:enabled", timeout=8000)
    shots = os.environ.get("SHOTS_DIR")
    if shots:
        page.screenshot(path=f"{shots}/scan.png")
    page.click(".scan-around button")
    page.wait_for_selector("#grid .cell")
    page.wait_for_function("() => stillArriving()")
    assert page.locator("#arriving").count() == 0  # nothing at the top: the bar at the bottom has it
    if shots:
        for scheme, width in (("light", 1280), ("dark", 1280), ("light", 390)):
            page.emulate_media(color_scheme=scheme)
            page.set_viewport_size({"width": width, "height": 800})
            page.wait_for_timeout(250)
            page.screenshot(path=f"{shots}/around-{scheme}-{width}.png")
        page.set_viewport_size({"width": 1280, "height": 800})
    assert not page.is_visible(".wb-new")  # what is shown is all there is so far
    state.update(done=520, new=520)
    page.click(".wb-new:has-text('Show 120 new ones')")
    page.wait_for_selector(".wb-new", state="hidden")
    # a search that finds nothing says that more is coming
    page.fill("header.top input[type=search]", "zzqqx")
    page.wait_for_selector(".empty:has-text('still reading your drive')")
    page.fill("header.top input[type=search]", "")
    page.wait_for_selector(".empty", state="detached")
    page.reload()  # opened again during the scan: back to the photos, not to the progress page
    page.wait_for_function("() => typeof stillArriving === 'function' && stillArriving()")
    page.wait_for_selector("header.top")
    state.update(state="done", done=5000, new=5000, message="All done: 5,000 files added.")
    page.wait_for_selector(".wb-new:has-text('Show them')")
    assert "5,000 files added" in page.inner_text("#toast")
    page.click(".wb-new:has-text('Show them')")
    page.wait_for_selector(".wb-new", state="hidden")
    page.reload()
    page.wait_for_selector("header.top")
    assert not page.is_visible(".wb-new") and not page.errors


def test_new_photos_on_top_never_repeat_or_stop_the_pages(page):  # noqa: F811
    """More photos than one page holds come in above the ones on screen: every older one is still reached, once."""
    page.evaluate("S.mode = 'gallery'; S.view = 'photos'; showLibrary()")
    page.wait_for_selector("#grid .cell")
    state = {"state": "reading", "found": 5000, "done": 400, "new": 400, "paused": False, "eta_seconds": 9}
    page.route("**/api/scan", lambda r: r.fulfill(json=state))
    photo = lambda i: {"id": i, "filename": f"n{i}.jpg", "path": f"n{i}.jpg", "taken_at": "2020-01-01T00:00:00", "kind": "photo"}  # noqa: E731
    all_, asked = [photo(10000 + i) for i in range(900)], []

    def photos(r):
        q = {k: v[0] for k, v in parse_qs(urlsplit(r.request.url).query).items()}
        at, n = int(q["offset"]), int(q["limit"])
        if at and not asked:
            all_[:0] = [photo(20000 + i) for i in range(700)]
        if at:
            asked.append(at)
        r.fulfill(json={"items": all_[at:at + n], "total": len(all_), "chips": [], "people": []})
    page.route("**/api/photos?**", photos)
    ids = page.evaluate("""async () => {
      window.followScan();
      await loadPhotos(true);
      for (let i = 0; i < 12; i++) await loadPhotos(false);
      return S.items.map((x) => x.id);
    }""")
    assert len(ids) == len(set(ids)) and {10000 + i for i in range(900)} <= set(ids)
    assert not page.errors


def test_counts_from_during_the_scan_are_not_kept_when_it_ends(monkeypatch):
    """The scan page asks how much is in already. When the scan ended, the answer from a moment before said there was
    nothing yet, and somebody with a few photos was told their library is empty."""
    from types import SimpleNamespace

    from familyphotos import server

    said = [{"photos": 0}, {"photos": 13}]
    lib = SimpleNamespace(db_path="kept-counts", describe=lambda: said.pop(0))
    gen = iter(range(9))
    monkeypatch.setattr(server, "_catalog_generation", lambda lib: next(gen))
    monkeypatch.setattr(server, "_busy_writing", lambda: True)
    monkeypatch.setattr(server.STATE, "scan", SimpleNamespace(state="reading"))
    try:
        assert server.library_summary(lib)["photos"] == server.library_summary(lib)["photos"] == 0
        server.STATE.scan.state = "done"
        assert server.library_summary(lib)["photos"] == 13
    finally:
        server._summary_last.pop("kept-counts", None)


def test_the_button_is_there_from_the_start_and_opens_after_ten_seconds(page):  # noqa: F811
    state = {"state": "finding", "found": 40, "done": 0, "new": 0, "paused": False, "eta_seconds": None, "current": "", "recent": [], "message": ""}
    page.route("**/api/scan", lambda r: r.fulfill(json=state))
    page.clock.install()
    page.evaluate("showScan(null, 'Test')")
    page.wait_for_selector(".scan-around button:has-text('looking around in 10')")
    page.clock.run_for(4000)
    assert page.is_disabled(".scan-around button")
    page.clock.run_for(7000)
    assert page.is_enabled(".scan-around button") and page.inner_text(".scan-around button") == "Start looking around"
    page.click(".scan-around button")
    page.wait_for_selector("header.top [data-phones]")
