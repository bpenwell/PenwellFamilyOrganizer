"""Waiting for something that happens in the background.

`wait_for(ask, "the sort")`: until `ask()` answers with something, and that answer. GitHub's Windows computers can stand still for more
than half a minute, so it is patient: a test that waits less fails now and then with nothing wrong. When it does give up it prints
where every thread is, which tells a job that is stuck from one that is slow.

`until(page, "(await api('/api/scan')).state === 'done'")`: until something the page has to ask for is true.
`page.wait_for_function` can't do that: it takes an async function's promise for a yes and goes on at once.
"""
import sys
import traceback
from time import monotonic, sleep

PATIENCE = 120


def wait_for(ask, what: str, seconds: float = PATIENCE):
    end = monotonic() + seconds
    while not (got := ask()):
        if monotonic() > end:
            for ident, frame in sys._current_frames().items():
                print(f"--- thread {ident}\n{''.join(traceback.format_stack(frame)[-8:])}")
            raise AssertionError(f"{what}: not there after {seconds} seconds (what every thread was doing is printed above)")
        sleep(0.05)
    return got


def until(page, js: str, timeout: float = 30) -> None:
    end = monotonic() + timeout
    while not page.evaluate(f"async () => !!({js})"):
        assert monotonic() < end, f"still not true after {timeout} seconds: {js}"
        page.wait_for_timeout(50)
