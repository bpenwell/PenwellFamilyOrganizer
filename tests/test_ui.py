"""Browser tests for the filter sidebar and the address bar (Back/Forward), run in headless Chromium.

Skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
import os
import threading

import pytest

from familyphotos import drives
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401  (fixture and helper)
from .manage_boxes import open_tool

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def app_url(env, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/"
    srv.shutdown()
    srv.server_close()
    for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
        if job:
            job.stop.set()


@pytest.fixture()
def page(app_url):
    with playwright.sync_playwright() as p:
        exe = next((x for x in ("/usr/bin/google-chrome", "/opt/pw-browsers/chromium") if os.path.exists(x)), None)
        try:
            browser = p.chromium.launch(executable_path=exe) if exe and exe.endswith("chrome") else p.chromium.launch()
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        # these tests use the gallery with the filter sidebar open
        pg.add_init_script("localStorage.setItem('fp.side', 'true')")
        pg.goto(app_url + "#/photos?mode=gallery")
        pg.wait_for_selector(".cell")
        pg.errors = errors
        yield pg
        browser.close()


def total(pg) -> int:
    return int(pg.inner_text("#chips .total").split()[0].replace(",", ""))


def settle(pg):
    pg.wait_for_load_state("networkidle")
    pg.wait_for_timeout(150)


def year_facet(pg, year):
    """The year in the Year list, which is opened first."""
    if not pg.locator("#side .yp-list").count():
        pg.click("#side .yp-btn")
    return pg.locator(f"#side .yp-rows [data-pick='{year}']")


def test_select_and_clear_year(page):
    everything = total(page)
    year_facet(page, 2005).click()
    settle(page)
    in_2005 = total(page)
    assert 0 < in_2005 < everything
    assert "year=2005" in page.url
    assert page.locator("#chips .chip", has_text="Year 2005").count() == 1
    # clicking the selected year again clears it
    page.locator("#side .yp-rows .year input:checked").first.click()
    settle(page)
    assert total(page) == everything
    assert "year=" not in page.url
    assert page.locator("#side .yearpick.on").count() == 0
    # the × on the filter chip clears it too
    year_facet(page, 2005).click()
    settle(page)
    page.locator("#chips .chip", has_text="Year 2005").locator("button").click()
    settle(page)
    assert total(page) == everything and "year=" not in page.url
    assert not page.errors


def test_fast_double_click_ends_unfiltered(page):
    everything = total(page)
    for _ in range(3):
        year_facet(page, 2005).click()
        page.wait_for_timeout(30)
        year_facet(page, 2005).click()
    settle(page)
    assert total(page) == everything
    assert page.locator("#side .yearpick.on").count() == 0
    assert "year=" not in page.url


def test_back_forward_and_clear_after_back(page):
    everything = total(page)
    year_facet(page, 2005).click()
    settle(page)
    in_2005 = total(page)
    page.go_back()
    settle(page)
    assert total(page) == everything and page.locator("#side .yearpick.on").count() == 0
    page.go_forward()
    settle(page)
    assert total(page) == in_2005 and page.locator("#side .yearpick.on").count() == 1
    # a filter restored from the address bar can still be cleared by clicking it
    page.locator("#side .yp-rows .year input:checked").first.click()
    settle(page)
    assert total(page) == everything and "year=" not in page.url


def test_refresh_keeps_filter_and_it_still_clears(page):
    everything = total(page)
    year_facet(page, 2005).click()
    settle(page)
    in_2005 = total(page)
    page.reload()
    page.wait_for_selector(".cell")
    settle(page)
    assert total(page) == in_2005
    year_facet(page, 2005).click()
    settle(page)
    assert total(page) == everything


def test_year_and_type_together(page):
    everything = total(page)
    year_facet(page, 2005).click()
    settle(page)
    page.locator("#side .facet", has_text="Photos").first.click()
    settle(page)
    both = total(page)
    assert "year=2005" in page.url and "kind=photo" in page.url
    page.locator("#chips .chip", has_text="Year 2005").locator("button").click()
    settle(page)
    assert "year=" not in page.url and "kind=photo" in page.url and total(page) >= both
    page.click("#chips >> text=Clear all")
    settle(page)
    # the count can be redrawn a moment after the network goes quiet: wait for it rather than read it once
    page.wait_for_function("(n) => { const t = document.querySelector('#chips .total'); return t && parseInt(t.innerText.replace(/,/g, '')) === n; }",
                           arg=everything, timeout=5000)
    assert total(page) == everything and page.locator("#side .yearpick.on").count() == 0


def test_slow_drive_clear_shows_at_once(page):
    """On a slow drive the old sidebar used to stay highlighted while loading, and clicking it again
    switched the filter back on. Now the highlight changes at once and the old grid is dimmed."""
    everything = total(page)
    year_facet(page, 2005).click()
    settle(page)

    def slow(route):
        page.wait_for_timeout(1200)
        route.continue_()

    page.route("**/api/photos?*", slow)
    page.route("**/api/facets?*", slow)
    page.locator("#side .yp-rows .year input:checked").first.click()
    assert page.locator("#side .yearpick.on").count() == 0  # straight away, before the answer
    assert "stale" in (page.get_attribute("#grid", "class") or "")
    page.wait_for_timeout(2500)
    settle(page)
    page.unroute("**/api/photos?*")
    page.unroute("**/api/facets?*")
    assert total(page) == everything
    assert "stale" not in (page.get_attribute("#grid", "class") or "")
    assert "year=" not in page.url and not page.errors


def test_failed_load_retries(page):
    everything = total(page)
    year_facet(page, 2005).click()
    settle(page)
    fails = {"n": 0}

    def flaky(route):
        if fails["n"] < 1:
            fails["n"] += 1
            route.fulfill(status=500, body='{"error": "database is busy"}', content_type="application/json")
        else:
            route.continue_()

    page.route("**/api/photos?*", flaky)
    page.locator("#side .yp-rows .year input:checked").first.click()
    page.wait_for_timeout(800)
    settle(page)
    page.unroute("**/api/photos?*")
    assert fails["n"] == 1 and total(page) == everything


def test_name_a_face_group(page):
    """People tab: click away a face that doesn't belong, name the group, and search finds the person."""
    from familyphotos import faces, search
    from familyphotos import server as srv_mod

    from .test_faces import run_faces

    lib = srv_mod.STATE.lib
    run_faces(lib)
    page.click("nav.tabs button:has-text('Manage')")
    open_tool(page, "people")
    page.wait_for_selector(".facegroup .face")
    card = page.locator(".facegroup").first
    card.locator(".face").nth(1).click()
    assert "off" in card.locator(".face").nth(1).get_attribute("class")
    card.locator("input").fill("Alex")
    card.locator("button.primary").click()
    page.wait_for_function("document.querySelector('#toast').textContent.includes('Named 3 pictures Alex')")
    fresh = Library(lib.drive_root, lib.lib_dir)
    assert search.find_photos(fresh, {"q": ["Alex"]})["total"] == 4
    assert fresh.conn().execute("SELECT COUNT(*) FROM faces WHERE rejected LIKE '%Alex%'").fetchone()[0] == 1
    assert faces.person_faces(fresh, "Alex")["user"]
    assert not page.errors


def test_typo_offers_did_you_mean(page):
    box = page.locator("header.top input[type=search]")
    box.fill("Alxe")
    page.wait_for_timeout(600)
    settle(page)
    assert total(page) == 0
    dym = page.locator("#chips .dym")
    assert "Alex" in dym.inner_text()
    dym.locator("button").click()
    settle(page)
    assert total(page) >= 1 and box.input_value() == "Alex"


def test_crop_by_hand_needs_the_check(page, env):  # noqa: F811
    from PIL import Image

    path = os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")
    before = open(path, "rb").read()
    page.locator('.cell img[alt="IMG_1001.jpg"]').click()
    page.get_by_role("button", name="Crop…").click()
    # wait until the picture has fully loaded and the dialog has its final size (the size note appears on load)
    page.wait_for_function("document.querySelector('.crop-img') && document.querySelector('.crop-img').complete"
                           " && document.querySelector('.crop-img').naturalWidth > 0"
                           " && /New size/.test(document.querySelector('.modal').innerText)")
    page.wait_for_timeout(200)
    # pull the top-left and bottom-right corners in to a quarter of the way
    for hnd, frac in (("nw", 0.25), ("se", 0.75)):
        page.locator(f".crop-h.{hnd}").scroll_into_view_if_needed()
        stage = page.locator(".crop-stage").bounding_box()
        b = page.locator(f".crop-h.{hnd}").bounding_box()
        page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
        page.mouse.down()
        page.mouse.move(stage["x"] + stage["width"] * frac, stage["y"] + stage["height"] * frac, steps=5)
        page.mouse.up()
    page.get_by_role("button", name="Next: check it").click()
    go = page.get_by_role("button", name="Crop the photo")
    assert go.is_disabled()  # not until the after picture is checked
    assert open(path, "rb").read() == before
    page.locator(".crop-sure input").check()
    go.click()
    page.get_by_role("button", name="Put the original back").wait_for()
    with Image.open(path) as im:
        w, h = im.size
    assert abs(w - 400) <= 8 and abs(h - 300) <= 8, (w, h)
    page.get_by_role("button", name="Put the original back").click()
    page.get_by_role("button", name="Put it back").click()
    page.get_by_role("button", name="Put the original back").wait_for(state="detached")
    assert open(path, "rb").read() == before
    assert not page.errors


def test_crop_corners_can_be_pulled_from_the_edge_of_the_photo(page):
    """Reset gives the whole photo: its handles are at the very edge then, and still have to be there to take."""
    page.locator('.cell img[alt="IMG_1001.jpg"]').click()
    page.locator(".rotate-tools").get_by_role("button", name="Crop…").click()
    page.wait_for_function("/New size/.test((document.querySelector('.crop') || {}).innerText)")
    page.wait_for_timeout(200)
    page.get_by_role("button", name="Reset").click()
    x, y, w, h = page.locator(".crop-stage").bounding_box().values()
    for start, end in (((4, 4), (w * .3, h * .2)), ((w - 4, h * .6), (w * .7, h * .6))):  # a corner, then the right side
        page.mouse.move(x + start[0], y + start[1])
        page.mouse.down()
        page.mouse.move(x + end[0], y + end[1], steps=4)
        page.mouse.up()
    box = page.evaluate("(() => { const r = document.querySelector('.crop-rect').style; return [r.left, r.top, r.width, r.height].map(parseFloat); })()")
    assert all(abs(got - want) < 1.5 for got, want in zip(box, (30, 20, 40, 80))), box
    assert not page.errors


def test_blurry_tab_opens(page):
    page.click("nav.tabs button:has-text('Manage')")
    open_tool(page, "blurry")
    page.wait_for_selector("h2:has-text('Blurry')")
    page.get_by_label("Show ones marked fine").check()
    page.wait_for_selector("text=marked as fine")
    assert not page.errors


def test_background_work_pause_and_limit(page):
    """A long task shows in the header; it can be paused, resumed and stopped, and the limit can be changed."""
    import time as _t

    from familyphotos import jobs

    job = jobs.register(jobs.Job("uitest", "Test task", unit="photos"))
    stop = threading.Event()

    def work():
        i = 0
        while job.checkpoint() and not stop.is_set():
            _t.sleep(0.05)
            i += 1
            job.progress(i, 100_000)

    t = threading.Thread(target=work, daemon=True)
    t.start()
    try:
        page.evaluate("watchJobs()")
        page.wait_for_selector("#workbar.on .wb-text:has-text('Test task')")
        assert "Test task" not in page.inner_text("header.top")  # only the bottom bar says it
        page.click("#workbar .wb-more")
        row = page.locator(".modal .job", has_text="Test task")
        row.locator("button", has_text="Pause").click()
        page.wait_for_function("() => document.querySelector('.modal .job.paused')")
        assert job.paused
        page.locator(".modal .job", has_text="Test task").locator("button", has_text="Resume").click()
        page.wait_for_timeout(300)
        assert not job.paused
        # live usage against the limits, refreshed while the panel is open
        page.wait_for_function("() => /%/.test(document.querySelector('.modal .meter .meter-now').textContent)")
        assert "no limit" not in page.inner_text(".modal").lower()
        page.locator(".modal .preset", has_text="Quiet").click()
        page.wait_for_function("() => document.querySelector('.modal .preset.on[data-preset=quiet]')")
        assert (jobs.cpu_limit(), jobs.mem_limit()) == (25, 25)
        page.wait_for_selector(".modal .meter[aria-label$='limit 25%']")
        page.click(".modal .fine-tune summary")
        cpu = page.get_by_label("Processor limit for Hand-Down Drive")
        cpu.fill("30")
        cpu.dispatch_event("change")
        page.wait_for_timeout(300)
        assert jobs.cpu_limit() == 30
        mem = page.get_by_label("Memory limit for Hand-Down Drive")
        mem.fill("25")
        mem.dispatch_event("change")
        page.wait_for_timeout(300)
        assert jobs.mem_limit() == 25
        page.wait_for_function("() => !document.querySelector('.modal .preset.on')")  # own limits: no preset lit
        # opened again with own limits: they stay folded, and nothing is said about them or about other programs
        page.locator(".modal button", has_text="Close").last.click()
        page.click("#workbar .wb-more")
        page.wait_for_function("() => / GB$/.test((document.querySelector('.modal .meter[aria-label^=Memory] .meter-now') || {}).textContent)")
        assert page.locator(".modal .fine-tune[open]").count() == 0
        said = page.inner_text(".modal .jobs")
        assert "Your own limits" not in said and "whole computer is using" not in said
        jobs.set_mem_limit(jobs.DEFAULT_MEM_LIMIT)
        jobs.set_cpu_limit(jobs.DEFAULT_LIMIT)
        page.locator(".modal .job", has_text="Test task").locator("button", has_text="Stop").click()
        t.join(5)
        assert not t.is_alive()
    finally:
        stop.set()
        jobs.forget("uitest")
    assert not page.errors


def test_activity_graph_says_how_far_back_it_goes(page):
    """A time under the graph, readings drawn where they belong in time, and no line across a time nothing was read."""
    drawn = page.evaluate("""() => {
      const canvas = h('canvas', { class: 'usage-graph', style: { width: '240px', height: '125px' } });
      document.body.append(canvas);
      const g = canvas.getContext('2d'), words = [], lines = [];
      g.fillText = (t, x) => words.push([t, x]);
      let path = [];
      g.beginPath = () => { path = []; };
      g.moveTo = g.lineTo = (x) => path.push(x);
      g.stroke = () => { if (g.lineWidth === 1.5) lines.push(path.slice()); };
      usageGraph(canvas, [90, 10, 20, null, 30, 40], [300, 120, 118, 116, 2, 0], 100);
      canvas.remove();
      return { words, lines };
    }""")
    times = {t: x for t, x in drawn["words"] if "%" not in t}
    assert list(times) == ["2 min ago", "1 min ago", "now"]
    old, new = drawn["lines"]  # two pieces: nothing was read in between, and the reading of 5 minutes ago is left out
    assert len(old) == len(new) == 2
    assert old[0] == pytest.approx(times["2 min ago"]) and new[1] == pytest.approx(times["now"])


def test_activity_fills_in_after_an_answer_that_failed(page):
    """One failed answer used to leave the window empty until it was closed."""
    page.evaluate("clearTimeout(jobsTimer)")
    asked = []

    def once(route):
        asked.append(1)
        route.fulfill(status=500, body="{}") if len(asked) == 1 else route.continue_()

    page.route("**/api/jobs", once)
    page.evaluate("openJobs()")
    page.wait_for_selector(".modal .jobs-late")
    assert "Still trying" in page.inner_text(".modal .jobs-late")
    page.wait_for_selector(".modal .jobs-late", state="detached")
    assert page.locator(".modal .presets").count() == 1 and page.locator(".modal .jobs-loading").count() == 0
    page.unroute("**/api/jobs")


def test_activity_says_what_it_waits_for(page):
    """Before the first answer there is nothing to show yet."""
    held = []
    page.evaluate("clearTimeout(jobsTimer); WORK.last = null")
    page.route("**/api/jobs", lambda route: held.append(route))
    page.evaluate("openJobs()")
    page.wait_for_selector(".modal .jobs-loading")
    page.wait_for_selector(".modal .jobs-late")
    page.unroute("**/api/jobs")  # lets the held one go
    page.wait_for_selector(".modal .presets")
    assert page.locator(".modal .jobs-late, .modal .jobs-loading").count() == 0


@pytest.fixture()
def five_tasks():
    from familyphotos import jobs

    keys = ("t_one", "t_two", "t_three", "t_four", "t_five")
    for n, key in enumerate(keys, 1):
        ctl = jobs.register(jobs.Job(key, f"Task number {n}", stop=threading.Event()))
        ctl.total, ctl.done = 100, n * 10
    yield keys
    for key in keys:
        jobs.forget(key)


def test_activity_opens_with_every_task_while_the_answer_is_late(page, five_tasks):
    """It named only the first task until the answer came, with five under way."""
    page.wait_for_function("WORK.last && WORK.last.jobs.length >= 5")
    held = []
    page.route("**/api/jobs", lambda route: held.append(route))
    page.evaluate("openJobs()")
    assert page.locator(".modal .job", has_text="Task number").count() == 5
    page.wait_for_selector(".modal .jobs-late")
    assert "a moment ago" in page.inner_text(".modal .jobs-late")
    assert page.locator(".modal .job", has_text="Task number").count() == 5
    page.unroute("**/api/jobs")
    page.wait_for_selector(".modal .jobs-late", state="detached")
    assert not page.errors


def test_pages_waiting_for_a_slow_drive_leave_room_for_activity(page, five_tasks, monkeypatch):
    """The browser has six connections to the app: eight slow pages took them all, and Activity and Pause got no answer."""
    from familyphotos import jobs, server

    go, asked = threading.Event(), []
    monkeypatch.setattr(server, "clone_info", lambda again=False: (asked.append(1), go.wait(60), {})[2])
    try:
        page.evaluate("""() => { window.slow = 0;
            for (let i = 0; i < 8; i++) api('/api/clone?n=' + i).then(() => { window.slow++; }); }""")
        page.wait_for_function("LANE.on === LANES && LANE.queue.length >= 4")
        page.evaluate("WORK.last = null; openJobs()")
        page.wait_for_selector(".modal .job:has-text('Task number 5')", timeout=3500)
        page.locator(".modal .job", has_text="Task number 2").get_by_role("button", name="Pause").click()
        page.wait_for_selector(".modal .job.paused:has-text('Task number 2')", timeout=3500)
        assert jobs.get("t_two").paused
    finally:
        go.set()
    page.wait_for_function("window.slow === 8 && LANE.on === 0")  # the ones that waited get their turn
    assert len(asked) == 8 and not page.errors


def test_activity_explains_the_tasks_it_starts_by_itself(page):
    """The ⓘ beside such a task says what it is for, and stays open while the list is redrawn."""
    import threading
    from familyphotos import jobs

    ctl = jobs.register(jobs.Job("tiles", "Making Photo Thumbnails", stop=threading.Event()))
    ctl.state, ctl.total, ctl.done = "working", 10, 3
    try:
        page.evaluate("openJobs()")
        row = page.locator(".modal .job", has_text="Making Photo Thumbnails")
        row.locator(".info-tip").click()
        page.wait_for_timeout(2600)  # the list is redrawn every 2 seconds
        assert row.locator(".info-tip.show").count() == 1
        assert "you scroll through" in row.locator(".info-tip").get_attribute("data-tip")
        ctl.done = 7
        page.locator(".modal h2").first.click()
        page.mouse.move(2, 2)
        page.wait_for_selector(".modal .job:has-text('7 of 10')")
    finally:
        jobs.forget("tiles")
    assert not page.errors


def test_manage_shows_speech_to_text(page):
    page.click("#tabs button:has-text('Manage')")
    open_tool(page, "transcribe")
    page.wait_for_selector("h2:has-text('Speech')")
    page.click(".back:text-is('Family, events and tags')")
    page.click(".back:text-is('Manage')")
    open_tool(page, "jobs")
    page.wait_for_selector(".panel.jobs .meter")
    page.wait_for_selector("h2:has-text('Activity')")
    assert not page.errors


def test_typed_tag_is_used_as_typed(page, app_url):
    """No "did you mean" question: a name close to an existing one is added as typed (same name in other
    capitals still reuses the existing spelling)."""
    from familyphotos import server as srv_mod

    page.evaluate("""() => fetch('/api/people', {method: 'POST', headers: {'Content-Type': 'application/json',
        'X-Family-Photos': '1'}, body: JSON.stringify({name: 'Alex Sample', add: true})})""")
    page.reload()
    page.wait_for_selector(".cell")
    names = lambda: {r[0] for r in srv_mod.STATE.lib.conn().execute(  # noqa: E731
        "SELECT name FROM tags WHERE grp='People'")}
    for typed in ("Alex Sampel", "alex sample"):
        if not page.locator(".actionbar").count():
            page.locator(".cell").first.click(modifiers=["Control"])
        page.locator(".actionbar button", has_text="Add tag").click()
        page.locator(".modal input[list=taglist]").fill(typed)
        page.locator(".modal .actions button", has_text="Add").click()
        page.wait_for_selector("text=Tag added.")
        assert not page.locator(".modal").count(), "no extra question"
        page.reload()
        page.wait_for_selector(".cell")
    assert {"Alex Sampel", "Alex Sample"} <= names() and "alex sample" not in names()
    assert not page.errors


def test_removing_a_tag_in_the_viewer_is_instant(page, app_url):
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    pid = lib.conn().execute("SELECT id FROM photos WHERE filename='IMG_1001.jpg'").fetchone()[0]
    lib.set_tag(pid, "People", "Robin Sample", "user")
    lib.conn().commit()
    page.reload()
    page.wait_for_selector(".cell")
    page.locator('.cell img[alt="IMG_1001.jpg"]').click()
    chip = page.locator(".tag", has_text="Robin Sample")
    chip.wait_for()
    chip.locator("button[aria-label='Remove tag']").click()
    page.wait_for_selector("text=Removed Robin Sample.")
    assert page.locator(".tag", has_text="Robin Sample").count() == 0
    st = lib.conn().execute("SELECT pt.status FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                            " WHERE pt.photo_id=? AND t.name='Robin Sample'", (pid,)).fetchone()[0]
    assert st == "rejected"
    assert not page.errors
