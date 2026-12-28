"""Nothing of one test may still be at work in the next one, and which tests this machine runs (`--shard 1/2`).

The app does a lot behind the page: it scans what a phone sent, makes previews, checks for look-alikes. A test ends
without waiting for that, and what went on afterwards got in the way of whichever test came next: a second scan stops
the first one, a busy job keeps an older answer on the screen, a file still open can't be moved on Windows. That is why
tests failed in the full run and passed alone.
"""
import os
import sys
import threading
from time import monotonic, sleep  # their own names: some tests put another clock in the time module

import pytest


def pytest_addoption(parser):
    parser.addoption("--shard", default="1/1", help="2/3: the second of three parts (every third test, so slow files are spread out)")


def pytest_collection_modifyitems(config, items):
    n, of = (int(x) for x in config.getoption("--shard").split("/"))
    if not 1 <= n <= of:
        raise pytest.UsageError(f"--shard {n}/{of}: there is no such part")
    config.hook.pytest_deselected(items=[x for i, x in enumerate(items) if i % of != n - 1])
    items[:] = items[n - 1::of]


class NameFailures:
    """Says which test failed, and why, as soon as it does: a run that is cut off later never gets to its summary."""

    def __init__(self, config):
        self.config = config

    def pytest_runtest_logreport(self, report):
        if report.failed:
            crash = getattr(report.longrepr, "reprcrash", None)
            why = (crash.message if crash else str(report.longrepr)).strip().splitlines()[:1]
            self.config.pluginmanager.get_plugin("terminalreporter").write_line(f"\nFAILED ({report.when}) {report.nodeid}: {''.join(why)[:300]}")


def pytest_configure(config):
    if not hasattr(config, "workerinput"):  # with -n the tests run in workers, and this is told about each
        config.pluginmanager.register(NameFailures(config))


# not waited for: the one behind the Activity panel's charts and the one that looks for locks never end and change nothing
QUIET = {"usage", "catalog-watch"}


@pytest.fixture(autouse=True)
def nothing_left_running(monkeypatch):
    """Comes after the test's own clean-up and before its settings (monkeypatch) are taken back."""
    before = set(threading.enumerate())
    # tests run side by side: each gets its own ports, so a phone page never finds another test's computer
    side = int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:])
    from familyphotos import jobs, phones, snapshots

    open_at = phones._PhoneServer.__init__
    monkeypatch.setattr(phones._PhoneServer, "__init__", lambda self, at, handler:
                        open_at(self, (at[0], at[1] and at[1] + 10 * side), handler))
    # every server a test makes started one more loop that looks for tag files every 5 minutes and never ended: late in
    # a long run hundreds of them went through the library of whatever test was running
    monkeypatch.setenv("FAMILYPHOTOS_NO_AUTOIMPORT", "1")
    keepers, start = [], snapshots.Keeper.start
    monkeypatch.setattr(snapshots.Keeper, "start", lambda self: keepers.append(self) or start(self))
    yield
    server = sys.modules.get("familyphotos.server")
    rx = server and server.STATE.wifi
    if rx and rx.on:
        rx.on_quiet = rx.on_stop = None
        rx.GOODBYE = 0
        rx.stop("closed", wait=False)
    for x in [*keepers, *(vars(server.STATE).values() if server else ())]:
        if isinstance(getattr(x, "stop", None), threading.Event):
            x.stop.set()
    with jobs._lock:
        left = list(jobs._jobs.values())
        jobs._jobs.clear()
    for j in left:
        j.halt()
    end = monotonic() + 5
    for t in set(threading.enumerate()) - before:
        if t.name not in QUIET:
            while not t.is_alive() and t in threading.enumerate() and monotonic() < end:
                sleep(0.01)  # just being started: it can't be waited for yet
            if not t.is_alive():
                continue
            t.join(max(0, end - monotonic()))
