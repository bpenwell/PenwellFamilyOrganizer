"""Run the Hand-Down Drive website on this computer, with fake payments and a fake mailbox.

    python website/dev_server.py            then open http://localhost:8080
    python website/dev_server.py --port 9000 --reset
    python website/dev_server.py --on-sale  the site as it will look once sales open (tiers.json "sales_open")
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
import shutil
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "backend"))

from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402
from kinshelf_web.licence import new_private_key  # noqa: E402

SITE = HERE / "site"
LOCAL = HERE / ".local"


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
            path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
            if path.endswith("/"):
                path += "index.html"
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


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--reset", action="store_true", help="forget local orders, keys and emails")
    p.add_argument("--on-sale", action="store_true",
                   help="preview the site with sales open, whatever tiers.json says")
    p.add_argument("--stripe", action="store_true",
                   help="pay on Stripe's test-mode page (needs STRIPE_SECRET_KEY=sk_test_... and "
                        "STRIPE_WEBHOOK_SECRET from `stripe listen`); emails stay in the mock mailbox")
    a = p.parse_args(argv)
    if a.reset and LOCAL.exists():
        shutil.rmtree(LOCAL)
    site_url = f"http://localhost:{a.port}"
    s = Settings(site_url=site_url, store="file", store_path=str(LOCAL / "store.json"),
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
          f"Mock mailbox: {site_url}/dev-inbox.html   Stop with Ctrl+C", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
