"""Browser tests: several "Not them" in a row, a change that didn't save (Try again), and Add tag on a slow library.
Skipped when Playwright or a Chromium build isn't installed."""
from familyphotos import faces

from .test_app import env  # noqa: F401  (fixture)
from .test_faces import run_faces
from .test_ui import app_url, page  # noqa: F401  (fixtures)
from .test_ui_people import _toast


def _named_photo(page, name="Alex"):
    """Every look-alike group named, then the viewer opened on a photo with the most faces."""
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    run_faces(lib)
    c = lib.conn()
    pid = c.execute("SELECT photo_id FROM faces WHERE status='ok' GROUP BY photo_id ORDER BY COUNT(*) DESC").fetchone()[0]
    ids = [r[0] for r in c.execute("SELECT id FROM faces WHERE photo_id=? AND status='ok' ORDER BY x", (pid,))]
    for i, fid in enumerate(ids):
        faces.name_faces(lib, [fid], ["Alex", "Robin", "Casey"][i])
    page.evaluate("id => openFacePhoto(id)", pid)
    page.wait_for_selector(".viewer .vface")
    return lib, pid, ids


def _off(page, i):
    page.locator(".vface").nth(i).locator("button:has-text('Not '):not(.vface-notface)").click()


def test_removals_in_a_row_save_first_and_check_once(page):
    lib, _pid, ids = _named_photo(page)
    assert len(ids) >= 2
    held, checks = [], []
    page.route("**/api/faces/not", lambda r: held.append(r))
    page.route("**/api/faces/match", lambda r: (checks.append(1), r.continue_()))
    _off(page, 0)
    _off(page, 1)
    page.wait_for_selector("#workbar .wb-text:has-text('1/2 · Taking Alex off a picture')")
    page.wait_for_selector("#workbar .wb-slow:has-text('seconds')", timeout=9000)  # slow, and it says so
    held.pop(0).continue_()
    page.wait_for_selector("#workbar .wb-text:has-text('2/2 · Taking Robin off a picture')")
    assert not checks
    held.pop(0).continue_()
    page.wait_for_function("!savesOn() && !SAVES.match")
    assert len(checks) == 1
    c = lib.conn()
    assert [c.execute("SELECT person FROM faces WHERE id=?", (i,)).fetchone()[0] for i in ids[:2]] == [None, None]
    assert not page.errors


def test_the_page_answers_while_the_other_faces_are_checked(page):
    lib, _pid, ids = _named_photo(page)
    held = []
    page.route("**/api/faces/match", lambda r: r.continue_() if held else held.append(r))  # only the first waits
    _off(page, 0)
    page.wait_for_selector("#workbar .wb-text:has-text('Checking everyone else')")
    page.wait_for_function("document.querySelector('.vface b').textContent !== 'Alex'")  # already off on the page
    page.locator(".vface button:has-text('Not Robin')").click()  # saved now, not after the check
    _toast(page, "Took Robin off this picture.")
    assert lib.conn().execute("SELECT person FROM faces WHERE id=?", (ids[1],)).fetchone()[0] is None
    held[0].continue_()
    page.wait_for_function("!savesOn() && !SAVES.match")
    assert not faces.match_due(lib)
    assert not page.errors


def test_a_change_that_failed_can_be_tried_again(page):
    lib, _pid, ids = _named_photo(page)
    tries = []

    def once(r):
        tries.append(1)
        if len(tries) == 1:
            r.fulfill(status=503, json={"error": "This wasn't saved, because your library was busy."})
        else:
            r.continue_()

    page.route("**/api/faces/not", once)
    _off(page, 0)
    _off(page, 1)
    page.wait_for_function("!savesOn() && !SAVES.match")
    # the second one went through; the first stays in the bar
    page.wait_for_selector("#workbar.on .wb-failed:has-text('Not saved: Taking Alex off a picture')")
    person = lambda i: lib.conn().execute("SELECT person FROM faces WHERE id=?", (ids[i],)).fetchone()[0]  # noqa: E731
    assert person(0) == "Alex" and person(1) is None
    page.click("#workbar .wb-retry")
    page.wait_for_function("!savesOn() && !SAVES.match && !document.querySelector('#workbar.on')")
    assert person(0) is None


def test_a_drive_that_stops_answering_does_not_hold_up_the_queue(page):
    _named_photo(page)
    page.route("**/api/faces/not", lambda r: None)  # never answered
    page.evaluate("window._t = AbortSignal.timeout; AbortSignal.timeout = () => window._t.call(AbortSignal, 700)")
    _off(page, 0)
    _off(page, 1)
    page.wait_for_selector("#workbar .wb-failed:has-text(\"2 changes weren't saved\")", timeout=5000)
    _toast(page, "didn't answer in time")
    page.click("#workbar .wb-dismiss")
    page.wait_for_function("!document.querySelector('#workbar.on')")


def test_add_tag_opens_at_once_and_only_once(page):
    from familyphotos import server as srv_mod

    held = []
    page.route("**/api/tags", lambda r: held.append(r) if r.request.method == "GET" else r.continue_())
    page.locator(".cell:has(img[src*='/thumb/'])").first.click()
    page.wait_for_selector(".viewer button:text-is('Add tag')")
    page.evaluate("S.tagsCache = null")
    page.evaluate("""() => { const b = [...document.querySelectorAll('.viewer button')].find((x) => x.textContent === 'Add tag');
      for (let i = 0; i < 10; i++) b.click(); }""")
    assert page.locator(".add-tag-dialog").count() == 1  # though the list of tags hasn't come in
    page.locator(".add-tag-dialog input").fill("Beach day")
    held[0].continue_()
    page.locator(".add-tag-dialog button.primary").click()
    _toast(page, "Tag added.")
    assert page.locator(".add-tag-dialog").count() == 0 and len(held) >= 1
    assert srv_mod.STATE.lib.conn().execute("SELECT COUNT(*) FROM tags WHERE name='Beach day'").fetchone()[0] == 1
    assert not page.errors
