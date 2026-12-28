"""Browser tests: the details beside a photo stay scrolled where they were while names and tags are changed.
Skipped when Playwright or a Chromium build isn't installed."""
from .test_app import env  # noqa: F401  (fixture)
from .test_faces import run_faces
from .test_ui import app_url, page  # noqa: F401  (fixtures)

# where the list is scrolled to and where a face is on the screen, on every frame until __stop()
WATCH = """id => {
  const seen = [], el = () => document.querySelector(`.vface[data-face="${id}"]`);
  let on = true;
  const look = () => {
    if (!on) return;
    seen.push([document.querySelector('.viewer .info').scrollTop, el() ? el().getBoundingClientRect().top : null]);
    requestAnimationFrame(look);
  };
  look();
  window.__stop = () => { on = false; return seen; };
}"""


def _crowd(page, n=24):  # noqa: F811
    """A photo with many faces, all guesses, opened in the viewer and scrolled down to the last ones."""
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    run_faces(lib)
    c = lib.conn()
    pid = c.execute("SELECT photo_id FROM faces WHERE status='ok' GROUP BY photo_id ORDER BY COUNT(*) DESC").fetchone()[0]
    cols = [r[1] for r in c.execute("PRAGMA table_info(faces)") if r[1] != "id"]
    one = dict(zip(cols, c.execute(f"SELECT {','.join(cols)} FROM faces WHERE photo_id=? AND status='ok'", (pid,)).fetchone()))
    c.execute("DELETE FROM faces WHERE photo_id=?", (pid,))
    for i in range(n):
        one.update(x=0.02 + i * 0.9 / n, w=0.03, person=f"Cousin {i + 1}", person_source="suggested", match=0.45)
        c.execute(f"INSERT INTO faces({','.join(cols)}) VALUES({','.join('?' * len(cols))})", [one[k] for k in cols])
    c.commit()
    ids = [r[0] for r in c.execute("SELECT id FROM faces WHERE photo_id=? ORDER BY x", (pid,))]
    page.set_viewport_size({"width": 1200, "height": 640})
    page.evaluate("id => openFacePhoto(id)", pid)
    page.wait_for_selector(".viewer .vface")
    page.wait_for_function("document.querySelector('.similar') && !document.querySelector('.similar').textContent.includes('Looking')")
    return lib, pid, ids


def _face(page, fid):  # noqa: F811
    return page.locator(f'.vface[data-face="{fid}"]')


def _done(page):  # noqa: F811
    page.wait_for_function("!savesOn() && !SAVES.match")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(300)
    return page.evaluate("window.__stop ? __stop() : []")


def test_the_list_stays_put_while_names_are_confirmed_and_changed(page):  # noqa: F811
    _lib, _pid, ids = _crowd(page)
    above, mine = ids[8], ids[9]
    page.evaluate("""id => { const i = document.querySelector('.viewer .info');
      i.scrollTop += document.querySelector(`.vface[data-face="${id}"]`).getBoundingClientRect().top - i.getBoundingClientRect().top - 40; }""", above)
    page.wait_for_timeout(100)
    assert page.evaluate("document.querySelector('.viewer .info').scrollTop") > 300
    # room below, or the list has to move when the bar at the bottom closes
    assert page.evaluate("(i => i.scrollHeight - i.clientHeight - i.scrollTop)(document.querySelector('.viewer .info'))") > 100
    page.evaluate(WATCH, above)

    _face(page, mine).locator("button:text-is('Yes')").click()
    page.wait_for_selector(f'.vface[data-face="{mine}"]:has-text("named by you")')
    # the name joined the People above, so the tags take more room, and still nothing moves
    page.wait_for_selector(".viewer .info .tag:has-text('Cousin 10')")
    _face(page, mine).locator("button:has-text('Someone else')").click()
    _face(page, mine).locator("input").fill("Grandma Rose")
    _face(page, mine).locator("input").press("Enter")
    page.wait_for_selector(f'.vface[data-face="{mine}"]:has-text("Grandma Rose")')
    page.wait_for_selector(".viewer .info .tag:has-text('Grandma Rose')")
    _face(page, mine).locator("button:has-text('Not '):not(.vface-notface)").click()
    page.wait_for_selector(".viewer .info .tag:has-text('Grandma Rose')", state="detached")

    seen = _done(page)
    assert all(top > 300 for top, _ in seen), seen
    spots = [y for _, y in seen]
    assert None not in spots and max(spots) - min(spots) <= 2, (min(spots), max(spots))
    assert page.locator(".viewer .similar").count() == 1
    assert not page.errors


def test_the_very_end_of_the_list_stays_too(page):  # noqa: F811
    _lib, _pid, ids = _crowd(page)
    page.evaluate("const i = document.querySelector('.viewer .info'); i.scrollTop = i.scrollHeight")
    page.wait_for_timeout(100)
    page.evaluate(WATCH, ids[-2])
    _face(page, ids[-1]).locator("button:text-is('Yes')").click()
    page.wait_for_selector(".viewer .info .tag:has-text('Cousin 24')")
    seen = _done(page)
    assert min(top for top, _ in seen) > 300
    assert not page.errors


def test_an_open_name_box_outlives_a_redraw(page):  # noqa: F811
    """The answer to the face before arrives while they are at the next one: what they opened and typed stays, unsaved."""
    _lib, _pid, ids = _crowd(page, 4)
    asked = []
    page.on("request", lambda r: asked.append(r.url) if r.url.endswith("/api/faces/name") else None)
    _face(page, ids[1]).locator("button:has-text('Someone else')").click()
    for typed in ("", "Grandma R"):
        page.keyboard.type(typed)
        page.evaluate("document.querySelector('.viewer .info .viewer-faces').id = 'old'")
        page.evaluate("renderViewer()")
        page.wait_for_selector(".viewer .info .viewer-faces:not(#old)")
        box = _face(page, ids[1]).locator("input")
        assert box.input_value() == typed
        assert box.evaluate("el => el === document.activeElement")
    page.keyboard.type("ose")
    assert not asked
    page.keyboard.press("Enter")
    page.wait_for_selector(f'.vface[data-face="{ids[1]}"]:has-text("Grandma Rose")')
    _done(page)
    assert len(asked) == 1
    assert not page.errors


def test_another_photo_starts_at_the_top(page):  # noqa: F811
    _crowd(page)
    page.keyboard.press("Escape")
    page.locator(".cell:has(img[src*='/thumb/'])").first.click()
    page.wait_for_selector(".viewer button:text-is('Add tag')")
    page.set_viewport_size({"width": 1200, "height": 300})
    page.evaluate("document.querySelector('.viewer .info').scrollTop = 200")
    assert page.evaluate("document.querySelector('.viewer .info').scrollTop") > 50
    page.keyboard.press("ArrowRight")
    page.wait_for_function("document.querySelector('.viewer .info').scrollTop === 0 && document.querySelector('.viewer .info h2')")
    assert not page.errors
