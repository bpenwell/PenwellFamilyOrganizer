"""website/stripe_setup.py against a pretend Stripe: products and the webhook, safe to run again."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stripe_setup  # noqa: E402


class FakeStripe:
    def __init__(self):
        self.products, self.hooks, self.calls = {}, {}, []

    def __call__(self, method, path, params=None):
        self.calls.append((method, path))
        if path.startswith("/products/"):
            pid = path.split("/")[2]
            return self.products.get(pid) or {"missing": True}
        if path == "/products":
            self.products[params["id"]] = params
            return params
        if path == "/webhook_endpoints" and method == "GET":
            return {"data": list(self.hooks.values())}
        if path == "/webhook_endpoints":
            hid = f"we_{len(self.hooks) + len(self.calls)}"
            self.hooks[hid] = {"id": hid, "url": params["url"], "enabled_events": params["enabled_events"],
                               "status": "enabled"}
            return {**self.hooks[hid], "secret": "whsec_" + hid}
        if path.startswith("/webhook_endpoints/") and method == "DELETE":
            self.hooks.pop(path.split("/")[2])
            return {}
        if path.startswith("/webhook_endpoints/"):
            self.hooks[path.split("/")[2]]["enabled_events"] = params["enabled_events"]
            return {}
        raise AssertionError(path)


def test_products_made_once():
    s = FakeStripe()
    ids = ["kinshelf_personal", "kinshelf_family", "handdown_drive_2tb", "handdown_drive_4tb"]
    assert stripe_setup.ensure_products(s) == [(i, "made") for i in ids]
    p = s.products["kinshelf_family"]
    assert p["tax_code"] == "txcd_10202000" and p["default_price_data"]["unit_amount"] > 0
    assert s.products["handdown_drive_2tb"]["tax_code"] == "txcd_99999999"  # a drive is tangible goods
    assert stripe_setup.ensure_products(s) == [(i, "already there") for i in ids]


def test_webhook_made_then_kept_then_replaced():
    s, url = FakeStripe(), "https://k.example/api/stripe/webhook"
    ep, secret = stripe_setup.ensure_webhook(s, url)
    assert secret.startswith("whsec_") and s.hooks[ep]["enabled_events"] == stripe_setup.WEBHOOK_EVENTS
    s.hooks[ep]["enabled_events"] = ["charge.refunded"]
    assert stripe_setup.ensure_webhook(s, url) == (ep, "")          # kept, events fixed
    assert sorted(s.hooks[ep]["enabled_events"]) == sorted(stripe_setup.WEBHOOK_EVENTS)
    ep2, secret2 = stripe_setup.ensure_webhook(s, url, new_secret=True)
    assert ep2 != ep and secret2 and list(s.hooks) == [ep2]


def test_events_match_what_the_site_handles():
    app = (Path(__file__).resolve().parents[1] / "backend" / "kinshelf_web" / "app.py").read_text()
    for ev in stripe_setup.WEBHOOK_EVENTS:
        assert ev in app
