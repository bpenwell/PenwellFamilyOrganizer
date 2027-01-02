"""Run the Hand-Down Drive website on this computer, with fake payments and a fake mailbox.

    python website/dev_server.py            then open http://localhost:8080
    python website/dev_server.py --port 9000 --reset
    python website/dev_server.py --on-sale  the site as it will look once sales open (tiers.json "sales_open")
    python website/dev_server.py --sample   the owner's numbers page with made-up visits and orders
    python website/dev_server.py --stripe   real Stripe test mode (see website/README.md)

Nothing leaves the computer: "payments" go to a fake card page, emails are printed here and
shown at /dev-inbox.html, and orders and keys are kept in website/.local/store.json. Licence keys are
signed with a test key made on first run (website/.local/licence-signing-key.txt), never the real one.
Cloud tagging (POST /api/tag) answers with made-up tags here (no Anthropic key, nothing sent anywhere); point the
app at it with KINSHELF_AI_CLOUD_URL=http://localhost:8080 when running the app from source (docs/ai-tags.md).
"""
import argparse
import mimetypes
import os
import re
import shutil
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "backend"))

from kinshelf_web import experiments, numbers  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402
from kinshelf_web.licence import new_private_key  # noqa: E402
from kinshelf_web.numbers import make_link  # noqa: E402

SITE = HERE / "site"
LOCAL = HERE / ".local"
RUNNING = experiments.load()


LOCAL_ONLY = ("mock-checkout.html", "dev-inbox.html")   # never deployed


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def _api(self):
            url = urllib.parse.urlsplit(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            req = Request(self.command, url.path, dict(urllib.parse.parse_qsl(url.query)),
                          dict(self.headers.items()), self.rfile.read(n) if n else b"")
            status, headers, body = app.handle(req)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _static(self):
            url = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(url.path)
            # addresses without .html, as on the live site (PAGE_ADDRESS_JS in infra/handdowndrive_infra/site_stack.py)
            if path == "/" and re.match(r"ad-(full|bill)(-|$)", dict(urllib.parse.parse_qsl(url.query)).get("ref", "").lower()):
                self.send_response(302)   # the phone ads have a page of their own
                self.send_header("Location", "/phone-photos?" + url.query)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            query = urllib.parse.parse_qsl(url.query, keep_blank_values=True)
            split = experiments.send_to(RUNNING, path, dict(query).get("ref", ""), self.client_address[0], self.headers.get("User-Agent", ""))
            if split:   # an experiment's visitor: on to their version of the page
                self.send_response(302)
                self.send_header("Location", split[0] + "?" + urllib.parse.urlencode([(k, split[1] if k == "ref" else v) for k, v in query]))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path.endswith(".html") and path.lstrip("/") not in LOCAL_ONLY:
                self.send_response(301)
                self.send_header("Location", "/" + url.path.lstrip("/")[:-5].removesuffix("index") + (url.query and "?" + url.query))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path.endswith("/"):
                path += "index.html"
            elif "." not in path.rsplit("/", 1)[-1]:
                path += ".html"
            f = (SITE / path.lstrip("/")).resolve()
            if not f.is_relative_to(SITE) or not f.is_file():
                f = SITE / "404.html"
                self.send_response(404)
            else:
                self.send_response(200)
            data = f.read_bytes()
            self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_GET(self):
            self._api() if self.path.startswith("/api/") else self._static()

        do_HEAD = _static

        def do_POST(self):
            if self.path.startswith("/api/"):
                self._api()
            else:
                self.send_error(405)

        def log_message(self, fmt, *args):
            if self.path.startswith("/api/"):
                super().log_message(fmt, *args)

    return Handler


def dev_licence_key():
    """A test signing key that lasts across restarts, so keys in the mock mailbox stay valid."""
    f = LOCAL / "licence-signing-key.txt"
    if not f.exists():
        LOCAL.mkdir(parents=True, exist_ok=True)
        f.write_text(new_private_key(), "utf-8")
    return f.read_text("utf-8").strip()


# what the numbers page shows with --sample while no real experiment is on
SAMPLE_EXPERIMENT = {"id": 9, "name": "Made-up experiment", "started": "2026-01-01", "running": True, "issue": 1, "page": "/", "refs": ["ad-tapes"], "enough": 110, "stop": 220,
                     "versions": [{"id": "a", "name": "Home page", "page": "/", "share": 50}, {"id": "b", "name": "Phone photos page", "page": "/phone-photos", "share": 50}]}


def sample_data(path, now=None):
    """Two weeks of made-up visits, sign-ups and orders, to look at the numbers page with. Nothing here is real."""
    import random
    import time
    from kinshelf_web.numbers import day_of, hour_of
    from kinshelf_web.store import FileStore
    path.unlink(missing_ok=True)
    now, rnd, day = now or time.time(), random.Random(4), 86400
    st = FileStore(path)
    names = ["ask-leo", "fb", "organizer", "ad-tapes", "ad-full"]
    for i in range(14):
        d = day_of(now - i * day)
        visits = rnd.randint(6, 34)
        st._stats[d] = {"visit": visits, "pricing": int(visits * .45), "buy": visits // 9, "waitbox": visits // 6,
                        "download": visits // 7, "app": rnd.randint(0, 2), "video": visits // 4, "sent": visits // 8,
                        "on-windows": visits - visits // 3 - visits // 6, "on-phone": visits // 3, "on-tablet": visits // 8, "on-mac": visits // 6}
        for name in rnd.sample(names, 3):
            n = st._stats[d][f"ref:{name}"] = rnd.randint(1, visits // 4)
            on_pc = rnd.randint(0, n)
            for step, count in (("on-windows", on_pc), ("on-phone", n - on_pc), ("sent", (n - on_pc) // 3), ("video", rnd.randint(0, n // 2)), ("waitbox", rnd.randint(0, n // 2))):
                st._stats[d][f"ref:{name}:{step}"] = count
        for name in ("", "ref:ad-story-3:", "ref:ad-tapes:"):
            for page in ("home", "download"):
                n = visits // (2 if not name else 5)
                for k, part in (("open", 1), ("did", .9), ("s25", .9), ("s50", .6), ("s75", .4), ("s100", .3), ("t10", .8), ("t30", .5), ("t60", .3), ("t180", .1),
                                ("at-top", .95), ("at-how", .6), ("at-price", .4), ("at-questions", .3), ("b-hero-download", .2), ("q-warning", .1)):
                    st._page_stats.setdefault(f"{d}#{page}.pc", {})[name + k] = int(n * part)
    hours, pages, presses = (st._kind(k) for k in ("HOURS", "HPAGES", "PRESSES"))
    for i in range(72):
        hour, n = hour_of(now - i * 3600), rnd.choice([0, 0, 1, 1, 2, 3, 5])
        if n:
            hours[hour] = {"visit": n, "on-windows": n - n // 2, "on-phone": n // 2, "pricing": n // 2, "download": n // 4, "ref:fb": n // 2, "ref:fb:on-phone": n // 2, "ref:fb:pricing": n // 3}
            pages[f"{hour}#home.pc"] = {"open": n, "did": n, "s25": n, "s50": n // 2, "at-top": n, "at-how": n // 2, "t10": n, "t30": n // 2, "b-hero-download": n // 4}
    for i, what in ((3, "buy|prices|phone"), (30, "buy|home|windows")):
        hour = hour_of(now - i * 3600)
        presses[hour] = {what: 1}
        hours.setdefault(hour, {"visit": 1})["buy"] = 1
    for i in range(19):
        st._waitlist[f"windows sample{i}@example.com"] = {
            "platform": rnd.choice(["windows"] * 3 + ["ios", "android"]), "email": f"sample{i}@example.com",
            "joined_at": int(now - rnd.random() * 13 * day), "ref": rnd.choice(names + [""]),
            "wants": rnd.choice([["family"], ["personal"], ["drive-2tb", "family"], ["viewer"]])}
    orders = [("personal", None, 3900, "fulfilled", 6), ("family", None, 6900, "fulfilled", 5), ("family", "drive-2tb", 23900, "fulfilled", 4),
              ("personal", "drive-2tb", 20900, "fulfilled", 2), ("personal", None, 3900, "refunded", 3), ("family", None, 6900, "fulfilled", 1),
              ("personal", None, 3900, "pending", 1), ("personal", None, 3900, "pending", 2)]
    for i, (tier, drive, cents, status, ago) in enumerate(orders):
        at = int(now - ago * day)
        st.orders[f"ord_sample{i}"] = {"id": f"ord_sample{i}", "tier": tier, "drive": drive, "amount": cents, "status": status,
                                       "email": f"buyer{i}@example.com", "live": True, "created_at": at, "ref": rnd.choice(names),
                                       **({"paid_at": at + 120} if status != "pending" else {}),
                                       **({"ship_status": "to_set_up"} if drive else {})}
    for i, (kind, cents) in enumerate([("question", None), ("import_ok", None), ("import_ok", None), ("import_failed", None),
                                       ("windows_blocked", None), ("ads", 2500), ("aws", 58)]):
        at = int(now - i * day / 2)
        st._notes[f"{at * 1000:013d}-sample"] = {"id": f"{at * 1000:013d}-sample", "at": at, "kind": kind,
                                                **({"cents": cents} if cents is not None else {})}
    for v, page, pcs, stayed, got in (("a", "home", 12, 4, 1), ("b", "phone-photos", 11, 7, 2)):
        for i in range(11):
            d, name = day_of(now - i * day), f"ref:ad-tapes-2-x9{v}"
            st._stats[d].update({name: pcs + 7, name + ":on-windows": pcs, name + ":on-phone": 7, name + ":download": got + 1, name + ":download-pc": got, name + ":sent": 1, name + ":pricing": got})
            st._page_stats.setdefault(f"{d}#{page}.pc", {}).update({name + ":open": pcs, name + ":t10": stayed})
    st._saved()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--reset", action="store_true", help="forget local orders, keys and emails")
    p.add_argument("--on-sale", action="store_true",
                   help="preview the site with sales open, whatever tiers.json says")
    p.add_argument("--sample", action="store_true", help="made-up visits and orders, for looking at the numbers page")
    p.add_argument("--stripe", action="store_true",
                   help="pay on Stripe's test-mode page (needs STRIPE_SECRET_KEY=sk_test_... and "
                        "STRIPE_WEBHOOK_SECRET from `stripe listen`); emails stay in the mock mailbox")
    a = p.parse_args(argv)
    if a.reset and LOCAL.exists():
        shutil.rmtree(LOCAL)
    site_url = f"http://localhost:{a.port}"
    store_path = LOCAL / ("sample-store.json" if a.sample else "store.json")
    if a.sample:
        sample_data(store_path)
        numbers.EXPERIMENTS = RUNNING or [SAMPLE_EXPERIMENT]
    s = Settings(site_url=site_url, store="file", store_path=str(store_path), support_email="owner@example.com",
                 numbers_email="owner@example.com",
                 orders_email="owner@example.com",   # so the "drive order to ship" emails show in the mock mailbox too
                 mail="outbox", outbox_dir=str(LOCAL / "outbox"), payments="mock",
                 licence_key=dev_licence_key(),
                 # analytics stay off locally unless you set POSTHOG_KEY (use a test project)
                 posthog_key=os.environ.get("POSTHOG_KEY", ""), posthog_host=os.environ.get("POSTHOG_HOST", ""))
    if a.on_sale:
        s.tiers["sales_open"] = True
    if a.stripe:
        key = os.environ.get("STRIPE_SECRET_KEY", "")
        if not key.startswith(("sk_test_", "rk_test_")):
            sys.exit("--stripe needs STRIPE_SECRET_KEY set to a test-mode key (sk_test_...). Live keys are refused here.")
        s.payments, s.stripe_secret_key = "stripe", key
        s.stripe_webhook_secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
        if os.environ.get("STRIPE_PRODUCTS"):
            from kinshelf_web.config import parse_prices
            s.stripe_products = {**s.stripe_products, **parse_prices(os.environ["STRIPE_PRODUCTS"])}
    app = App(s)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(app))
    if a.stripe:
        print(f"Stripe test mode. In another window: stripe listen --forward-to {site_url}/api/stripe/webhook", flush=True)
    print(f"Hand-Down Drive website (local test mode): {site_url}\n"
          f"Mock mailbox: {site_url}/dev-inbox.html   Stop with Ctrl+C\n"
          f"Your numbers: {make_link(s.session_key, site_url)}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
