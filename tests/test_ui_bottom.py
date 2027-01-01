"""Browser tests: whatever floats at the bottom of the window stacks, and nothing covers anything else."""
import itertools

import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_ui_polish import app_url, page  # noqa: F401  (fixtures)

UPDATE = """() => { UPD.dismissed = null; UPD.status = { state: 'idle', available: true, latest: '9.9.9', current: '9.9.8',
  can_install: true }; renderUpdateBar(); }"""
STRIP = """() => { WORK.job = { label: 'Importing photos', done: 100, total: 574, state: 'working', count: 1 };
  renderWorkbar(); }"""
BOXES = """() => Object.fromEntries(Object.entries({ update: '#update-bar', strip: '#workbar.on', picked: '.actionbar',
  toast: '#toast.on', sharpen: '#sharpen-status' })
  .map(([k, s]) => [k, document.querySelector(s)]).filter(([, el]) => el && el.offsetHeight)
  .map(([k, el]) => { const r = el.getBoundingClientRect(); return [k, [r.left, r.top, r.right, r.bottom]]; }))"""


def overlaps(boxes):
    return [(a, b) for a, b in itertools.combinations(boxes, 2)
            if boxes[a][0] < boxes[b][2] and boxes[b][0] < boxes[a][2]
            and boxes[a][1] < boxes[b][3] and boxes[b][1] < boxes[a][3]]


@pytest.mark.parametrize("width", [1280, 760])
def test_nothing_at_the_bottom_covers_anything_else(page, width):  # noqa: F811
    page.set_viewport_size({"width": width, "height": 800})
    page.wait_for_load_state("networkidle")
    page.evaluate(UPDATE)
    before = page.evaluate(BOXES)["update"]

    page.evaluate(STRIP)
    page.wait_for_timeout(400)  # the strip slides in
    boxes = page.evaluate(BOXES)
    assert set(boxes) == {"update", "strip"}
    assert overlaps(boxes) == []
    assert boxes["update"] == before  # the banner's buttons don't jump when the strip shows

    page.evaluate("""() => { S.selected.add(1); renderActionBar(); toastAction('Photo removed.', 'Undo', () => {});
      document.body.append(h('div', { id: 'sharpen-status', class: 'sharpen-status' }, 'Making sharper copies: 1 of 2…')); }""")
    page.wait_for_timeout(100)
    boxes = page.evaluate(BOXES)
    assert set(boxes) == {"update", "strip", "picked", "toast", "sharpen"}
    assert overlaps(boxes) == []
    assert all(b[1] >= 0 for b in boxes.values())

    page.evaluate("() => { WORK.job = null; renderWorkbar(); }")
    page.wait_for_timeout(400)
    boxes = page.evaluate(BOXES)
    assert "strip" not in boxes and overlaps(boxes) == []

    page.evaluate("() => { S.selected.clear(); renderActionBar(); }")
    page.wait_for_timeout(100)
    boxes = page.evaluate(BOXES)
    assert boxes["update"] == before and overlaps(boxes) == []
    assert page.errors == []


def test_the_message_about_an_error_can_be_closed(page):  # noqa: F811
    page.wait_for_load_state("networkidle")
    page.evaluate("() => toast(\"This wasn't saved, because your library was busy.\", Object.assign(new Error('x'), { status: 503, errorId: 'E1' }))")
    page.wait_for_selector("#toast.on .copy-details")
    page.click("#toast .toast-close")
    page.wait_for_selector("#toast:not(.on)", state="attached")
    page.evaluate("() => toast('Saved')")
    assert page.locator("#toast .toast-close").count() == 0
    assert page.errors == []
