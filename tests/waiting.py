"""`until(page, "(await api('/api/scan')).state === 'done'")`: wait until something the page has to ask for is true.

`page.wait_for_function` can't do that: it takes an async function's promise for a yes and goes on at once.
"""
from time import monotonic


def until(page, js: str, timeout: float = 30) -> None:
    end = monotonic() + timeout
    while not page.evaluate(f"async () => !!({js})"):
        assert monotonic() < end, f"still not true after {timeout} seconds: {js}"
        page.wait_for_timeout(50)
