"""Another page opens at its top; the same page drawn again, and Back, keep their place."""
from .test_app import env  # noqa: F401  (fixture)
from .test_ui_manage import page  # noqa: F401  (fixture)


def _scroll_down(page):  # noqa: F811
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    assert page.evaluate("scrollY") > 50
    page.wait_for_timeout(200)


def test_a_box_opens_at_the_top(page):  # noqa: F811
    page.set_viewport_size({"width": 1000, "height": 420})
    page.evaluate("PREF.set('moreTools', true)")
    page.wait_for_selector(".box-card[data-box=settings]")
    page.wait_for_timeout(500)
    _scroll_down(page)
    was = page.evaluate("scrollY")
    page.click(".box-card[data-box=settings]")
    page.wait_for_selector(".box-row[data-tool=help]")
    page.wait_for_timeout(300)
    assert page.evaluate("document.documentElement.scrollHeight - innerHeight") > 50  # long enough to be scrolled
    assert page.evaluate("scrollY") == 0
    # Back goes to the place somebody left on Manage
    page.go_back()
    page.wait_for_selector(".box-card[data-box=settings]")
    page.wait_for_timeout(500)
    assert abs(page.evaluate("scrollY") - was) < 60
    assert not page.errors


def test_every_page_under_manage_opens_at_the_top(page):  # noqa: F811
    page.set_viewport_size({"width": 1000, "height": 300})
    keys = page.evaluate("[...BOXES.map((b) => boxKey(b.key)), ...TOOLS.filter((t) => !t.available || t.available()).map((t) => t.key)]")
    views = ["people", "events", "review", "archive", "vault", "photos", "videos"]
    opens = [f"openTool('{k}')" for k in keys if k not in ("drives", "quit", "box-settings")] + [f"openTab('{v}')" for v in views]
    wrong = []
    for go in opens:
        page.evaluate("openTool('box-settings')")
        page.wait_for_selector(".box-row[data-tool=help]")
        page.evaluate("scrollTo(0, 400)")
        assert page.evaluate("scrollY") > 50
        page.evaluate(f"() => {{ {go}; }}")
        page.wait_for_timeout(250)
        if page.evaluate("scrollY") != 0:
            wrong.append(go)
    assert not wrong
    assert not page.errors


def test_the_same_page_drawn_again_stays_put(page):  # noqa: F811
    page.set_viewport_size({"width": 1000, "height": 420})
    page.evaluate("openTool('box-settings')")
    page.wait_for_selector(".box-row[data-tool=help]")
    page.wait_for_timeout(300)
    page.evaluate("scrollTo(0, 120)")
    page.evaluate("keepScroll(renderView)")
    page.wait_for_timeout(300)
    assert page.evaluate("scrollY") == 120
