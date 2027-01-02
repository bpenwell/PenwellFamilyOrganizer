"""Browser tests: waiting is cheap to draw, and calm to look at. A bar that slides at every frame of the screen, or a dialog that blurs the page behind
it, keeps the graphics card busy for as long as a long job runs."""
import re
from pathlib import Path

from .test_app import env  # noqa: F401  (fixture)
from .test_ui_polish import app_url, page, settle  # noqa: F401  (fixtures)

WEB = Path(__file__).resolve().parent.parent / "familyphotos" / "web"
# how each endless animation on the page is timed, and whether anything on it (or a dialog) blurs what is behind it
MOVING = """() => document.getAnimations({ subtree: true })
  .filter((a) => a.effect.getComputedTiming().iterations === Infinity)
  .map((a) => [a.animationName, getComputedStyle(a.effect.target, a.effect.pseudoElement).animationTimingFunction])"""
BLURS = """() => [...document.querySelectorAll('*')].filter((e) => getComputedStyle(e).backdropFilter !== 'none').map((e) => e.className)"""


def test_the_bar_and_activity_are_cheap_to_draw(page):  # noqa: F811
    settle(page)   # the page's own look at the jobs is answered first: "nothing is running" would take the made-up job off the bar
    page.evaluate("""async () => { await watchJobs(); clearTimeout(jobsTimer); watchJobs = async () => {};
      WORK.job = { key: 'delete', label: 'Deleting Photos', done: 0, total: 0, note: 'Checking', state: 'working', count: 1 };
      renderWorkbar(); openJobs(); }""")
    page.wait_for_selector(".modal .meters")
    moving = page.evaluate(MOVING)
    assert "breathe" in [name for name, _ in moving]  # it glows where it stands: nothing slides along it
    assert all(timing.startswith("steps(") for _, timing in moving), moving
    assert page.evaluate(BLURS) == []

    # with a known total the bar goes straight to its new length: nothing moves in between
    page.evaluate("() => { WORK.job = { ...WORK.job, note: '', done: 100, total: 400 }; renderWorkbar(); }")
    page.evaluate("() => { WORK.job.done = 200; renderWorkbar(); }")
    track, bar = (page.evaluate(f"document.querySelector('#workbar {s}').getBoundingClientRect().width") for s in (".wb-track", ".wb-track i"))
    assert abs(bar - track / 2) < 1
    assert page.evaluate(MOVING) == []
    assert page.errors == []


def test_opening_a_window_or_a_photo_is_cheap_to_draw(page):  # noqa: F811
    page.evaluate("() => { clearTimeout(jobsTimer); watchJobs = async () => {}; openJobs(); }")
    page.wait_for_selector(".modal .meters")
    assert page.evaluate("getComputedStyle(document.querySelector('.modal')).animationName") == "none"
    page.keyboard.press("Escape")
    page.goto(page.base + "#/photos?mode=gallery")
    page.wait_for_selector("#grid .cell")
    # a photo that can be shown: the made-up drive has a video and a damaged file too
    page.evaluate("() => openViewer(S.items.findIndex((i) => i.kind === 'photo' && i.width))")
    page.wait_for_selector(".viewer .info dl")
    page.wait_for_selector(".viewer .stage img")
    assert page.evaluate(BLURS) == []
    assert page.evaluate("getComputedStyle(document.querySelector('.viewer .stage img')).filter") == "none"
    assert page.errors == []


def test_nothing_shown_beside_a_long_job_moves_at_every_frame():
    for name in ("style.css", "look.css", "manage.css", "gallery.css", "phones.css"):
        css = (WEB / name).read_text(encoding="utf-8")
        for rule in re.findall(r"animation:[^;}]*\binfinite\b[^;}]*", css):
            # (the shine over the words while a phone gets its photos ready: a few minutes at most)
            assert "steps(" in rule or "ph-glisten" in rule, f"{name}: {rule}"
        for selector in re.findall(r"([^{}]+)\{[^}]*backdrop-filter", css):
            raise AssertionError(f"{name}: {selector.strip()}")


THREE = """(n) => { clearTimeout(jobsTimer); watchJobs = async () => {};
  WORK.jobs = [{ key: 'phone_wifi', phone: true, label: 'Importing from iPhone', note: '1,531 so far', done: 0, total: 0, state: 'working' },
    { key: 'faces', label: 'Finding Family and Friends', done: 30, total: 100, state: 'working', eta_seconds: 600 },
    { key: 'tiles', label: 'Making Photo Thumbnails', done: 50, total: 100, state: 'paused' },
    { key: 'looks', label: 'Finding Duplicates', done: 0, total: 9, state: 'waiting', waiting_for: 'Finding Family and Friends' }].slice(0, n); renderWorkbar(); }"""
SEGS = """() => [...document.querySelectorAll('#workbar .wb-seg')].map((s) => [s.querySelector('.wb-text').textContent, s.querySelector('.wb-num').textContent,
  s.classList.contains('moving'), Math.round(100 * s.querySelector('i').offsetWidth / s.querySelector('.wb-track').offsetWidth)])"""


def test_tasks_side_by_side_share_the_bar(page):  # noqa: F811
    settle(page)
    page.evaluate(THREE, 4)
    assert page.evaluate(SEGS) == [["Importing from iPhone · 1,531 so far", "", True, 100], ["Finding Family and Friends", "30%", False, 30],
                                   ["Paused: Making Photo Thumbnails", "", False, 50]]
    assert page.inner_text("#workbar .wb-more") == "1 more"
    # a page that loads meanwhile moves nothing
    where = "[...document.querySelectorAll('#workbar .wb-seg')].map((s) => s.getBoundingClientRect().left)"
    before = page.evaluate(where)
    page.evaluate("() => { WORK.pending.set(-1, 'Loading photos'); renderWorkbar(); }")
    assert page.is_visible("#workbar .wb-loading") and page.evaluate(where) == before
    page.evaluate("() => { WORK.pending.delete(-1); renderWorkbar(); }")
    page.set_viewport_size({"width": 800, "height": 800})
    page.wait_for_function("document.querySelectorAll('#workbar .wb-seg').length === 2")
    assert page.inner_text("#workbar .wb-more") == "2 more"
    page.set_viewport_size({"width": 1280, "height": 900})
    page.evaluate(THREE, 2)
    assert len(page.evaluate(SEGS)) == 2 and page.inner_text("#workbar .wb-more") == "Details"
    # the import page shows the import itself: no second bar for it
    page.evaluate("() => { S.view = 'manage'; S.tool = 'phones'; renderWorkbar(); }")
    assert page.evaluate("!document.querySelector('#workbar.on')")
    assert page.errors == []
