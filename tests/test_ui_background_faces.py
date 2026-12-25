"""Browser tests: people in the background are folded away in the viewer, and a spinner stands in for the ✓ until it's saved.
Skipped when Playwright or a Chromium build isn't installed."""
from familyphotos import faces

from .test_app import env  # noqa: F401  (fixture)
from .test_faces import run_faces
from .test_ui import app_url, page  # noqa: F401  (fixtures)


def _photo_with_a_stranger(page):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    run_faces(lib)
    c = lib.conn()
    pid, a, b = c.execute("SELECT photo_id, MIN(id), MAX(id) FROM faces GROUP BY photo_id HAVING COUNT(*)=2").fetchone()
    c.execute("UPDATE faces SET person='Alex', person_source='suggested', match=0.45 WHERE id=?", (a,))
    c.execute("UPDATE faces SET w=0.05, h=0.07, person=NULL, person_source=NULL WHERE id=?", (b,))
    c.commit()
    faces.mark_background(lib, [pid])
    page.evaluate("id => openFacePhoto(id)", pid)
    page.wait_for_selector(".viewer .vface")
    return lib, a, b


def test_background_folded_and_spinner_in_place_of_the_button(page):  # noqa: F811
    lib, a, b = _photo_with_a_stranger(page)
    assert page.locator(".vface:visible").count() == 1
    page.click("summary:has-text('1 person in the background')")
    assert page.locator(".vface:visible").count() == 2
    held, checks = [], []
    page.route("**/api/faces/confirm", lambda r: held.append(r))
    page.route("**/api/faces/match", lambda r: checks.append(r))  # the check of the others takes long
    page.locator(".vface button:text-is('Yes')").click()
    page.wait_for_selector(".vface .spin")
    assert page.locator(".vface button:text-is('Yes')").count() == 0
    while not held:
        page.wait_for_timeout(20)
    held.pop().continue_()
    page.wait_for_selector(".vface:has-text('named by you')")
    assert page.locator(".vface .spin").count() == 0
    # a change made during that check is drawn when it is saved, though the check goes on
    while not checks:
        page.wait_for_timeout(20)
    page.locator(".vface-back input").fill("Robin")
    page.locator(".vface-back input").press("Enter")
    page.wait_for_function("document.querySelectorAll('.viewer-faces > .vface').length === 2")
    assert len(checks) == 1
    while checks or page.evaluate("savesOn()"):
        if checks:
            checks.pop().continue_()
        page.wait_for_timeout(50)
    assert faces.photo_faces(lib, lib.conn().execute("SELECT photo_id FROM faces WHERE id=?", (b,)).fetchone()[0])
    assert not page.errors


def test_confirm_that_didnt_save_gets_its_button_back(page):  # noqa: F811
    _photo_with_a_stranger(page)
    page.route("**/api/faces/confirm", lambda r: r.abort())
    page.locator(".vface button:text-is('Yes')").click()
    page.wait_for_selector("#workbar .wb-failed:not([hidden])")
    page.wait_for_selector(".vface button:text-is('Yes')")  # the bar is drawn first, the button a moment later
    assert page.locator(".vface button:text-is('Yes')").count() == 1 and page.locator(".vface .spin").count() == 0


def test_background_list_and_choice(page):  # noqa: F811
    lib, _a, _b = _photo_with_a_stranger(page)
    faces.match_all(lib)
    page.keyboard.press("Escape")
    page.evaluate("S.view = 'people'; S.sub = null; renderView()")
    page.click("summary:has-text('In the background (1)')")
    page.wait_for_selector(".pile .sorter-face")
    page.evaluate("facesToolPanel(document.querySelector('main'))")
    page.locator(".show-background").check()
    page.wait_for_function("(async () => (await (await fetch('/api/faces/status')).json()).summary.show_background)()")
    for _ in range(100):
        if not lib.conn().execute("SELECT 1 FROM faces WHERE background=1").fetchone():
            break
        page.wait_for_timeout(50)
    else:
        raise AssertionError("still left out")
    assert not page.errors
