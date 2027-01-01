"""The local dev server serves the site and the API together."""
import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "backend"))

import dev_server  # noqa: E402
from kinshelf_web.app import App  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402


def test_dev_server_serves_site_and_api():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), dev_server.make_handler(App(Settings())))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        html = urllib.request.urlopen(base + "/").read().decode()
        assert "Hand-Down Drive" in html and "site.js" in urllib.request.urlopen(base + "/prices").read().decode()
        assert urllib.request.urlopen(base + "/?ref=ad-full-2&x=1").url == base + "/phone-photos?ref=ad-full-2&x=1"   # the phone ads have a page of their own
        assert urllib.request.urlopen(base + "/?ref=ad-story-2").url == base + "/?ref=ad-story-2"
        assert "analytics.js" in html and urllib.request.urlopen(base + "/analytics.js").status == 200
        assert json.loads(urllib.request.urlopen(base + "/api/config").read()) == {}
        tiers = json.loads(urllib.request.urlopen(base + "/api/tiers").read())
        assert len(tiers["tiers"]) == 2
        req = urllib.request.Request(base + "/api/checkout", method="POST",
                                     data=json.dumps({"tier": "personal", "email": "a@b.co"}).encode())
        assert json.loads(urllib.request.urlopen(req).read())["url"].startswith("/mock-checkout.html")
        try:
            urllib.request.urlopen(base + "/../../CLAUDE.md")
            raise AssertionError("served a file outside the site folder")
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        srv.shutdown()


def test_preflight_lists_what_is_left():
    import preflight
    todo = preflight.problems()
    # the legal drafts still have highlighted fill-ins until they're reviewed
    assert all(isinstance(t, str) for t in todo)
    assert not [t for t in todo if "footer has no link" in t]
