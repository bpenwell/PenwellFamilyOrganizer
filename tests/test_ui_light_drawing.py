"""Browser tests: waiting is cheap to draw. A bar that slides at every frame of the screen, or a dialog that blurs the page behind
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
      WORK.job = { key: 'delete', label: 'Deleting photos', done: 0, total: 0, note: 'Checking', state: 'working', count: 1 };
      renderWorkbar(); openJobs(); }""")
    page.wait_for_selector(".modal .meters")
    moving = page.evaluate(MOVING)
    assert "workbar" in [name for name, _ in moving]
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
    for name in ("style.css", "look.css", "manage.css", "gallery.css"):
        css = (WEB / name).read_text(encoding="utf-8")
        for rule in re.findall(r"animation:[^;}]*\binfinite\b[^;}]*", css):
            assert "steps(" in rule, f"{name}: {rule}"
        for selector in re.findall(r"([^{}]+)\{[^}]*backdrop-filter", css):
            raise AssertionError(f"{name}: {selector.strip()}")
