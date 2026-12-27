"""A price for a while (tiers.json "deal"): on until it ends, then the usual price by itself, everywhere at once."""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings, apply_deal  # noqa: E402

KEY = "22" * 32


def deal(ends):
    return {"tier": "family", "name": "Launch price", "price_cents": 3900, "last_day": "January 10",
            "ends": datetime.fromtimestamp(ends).astimezone().isoformat()}


@pytest.fixture
def app():
    a = App(Settings(licence_key=KEY))
    a.s.tiers["deal"] = deal(time.time() + 3600)
    return a


def call(app, method, path, body=None):
    st, _, out = app.handle(Request(method, path, body=json.dumps(body).encode() if body else b""))
    return st, json.loads(out)


def prices(app):
    return {t["id"]: t["price_cents"] for t in call(app, "GET", "/api/tiers")[1]["tiers"]}


def paid(app, **order):
    st, d = call(app, "POST", "/api/checkout", {"email": "ann@example.com", **order})
    assert st == 200, d
    return app.store.get_order(d["session"])["amount"]


def test_the_deal_is_the_price_everywhere_and_ends_by_itself(app):
    assert prices(app) == {"personal": 3900, "family": 3900}
    family = call(app, "GET", "/api/tiers")[1]["tiers"][1]
    assert family["deal"]["then_cents"] == 6900 and family["deal"]["last_day"] == "January 10"
    assert paid(app, tier="family") == 3900 and paid(app, tier="family", drive="drive-2tb") == 20900
    app.s.tiers["deal"] = deal(time.time() - 1)   # the same running copy, a moment later
    assert paid(app, tier="family") == 6900 and paid(app, tier="family", drive="drive-2tb") == 23900
    assert prices(app) == {"personal": 3900, "family": 6900}
    assert "deal" not in call(app, "GET", "/api/tiers")[1]["tiers"][1]


def test_stripe_is_asked_for_the_deal_price(app):
    from kinshelf_web.payments import StripePayments
    s = app.s
    s.payments, s.stripe_secret_key = "stripe", "sk_test_x"
    apply_deal(s.tiers)
    p = StripePayments(s).session_params("ord_1", s.tiers["tiers"][1], "ann@example.com", "https://example.com")
    assert p["line_items"][0]["price_data"]["unit_amount"] == 3900


def test_the_deal_in_tiers_json_ends_when_it_says():
    """Through the last day everywhere in the United States, and not a day longer."""
    d = json.loads((BACKEND / "tiers.json").read_text("utf-8"))
    if not d.get("deal"):
        return
    tier = next(t for t in d["tiers"] if t["id"] == d["deal"]["tier"])
    usual = tier["price_cents"]
    from datetime import timedelta, timezone
    ends = datetime.fromisoformat(d["deal"]["ends"].replace("Z", "+00:00"))
    last = (ends - timedelta(seconds=1)).astimezone(timezone(timedelta(hours=-10)))   # Hawaii
    assert f"{last:%B} {last.day}" == d["deal"]["last_day"] and last.hour == 23
    apply_deal(d, ends.timestamp() - 1)
    assert tier["price_cents"] == d["deal"]["price_cents"] < usual
    apply_deal(d, ends.timestamp())
    assert tier["price_cents"] == usual
