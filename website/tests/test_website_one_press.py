"""One press leads to the payment page: the order has no email until Stripe says who paid."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from test_website_api import app, call, event, key_from, last_mail, paid, post_event, stripe_app  # noqa: E402,F401


def start(app, **order):
    st, d = call(app, "POST", "/api/checkout", {"tier": "personal", **order})
    assert st == 200, d
    return d["session"]


def test_stripe_asks_for_the_email_and_the_key_goes_there():
    app = stripe_app()
    sid = start(app)
    from kinshelf_web.payments import form_encode
    assert not [k for k, _ in form_encode(app.pay.http.calls[0][2]) if k.startswith("customer")]
    assert app.store.get_order(sid)["email"] == "" and call(app, "GET", "/api/checkout/status", query={"session": sid})[1]["email"] == ""
    assert post_event(app, event("checkout.session.completed", paid(sid, email="Ann@Example.com", tier="personal")))[0] == 200
    assert key_from(app, "ann@example.com") and app.store.get_order(sid)["email"] == "ann@example.com"
    assert call(app, "GET", "/api/checkout/status", query={"session": sid})[1]["email"] == "an…@example.com"


@pytest.mark.parametrize("order", [{"gift": True}, {"drive": "drive-2tb"}])
def test_gifts_and_drives_need_no_email_first_either(order):
    app = stripe_app()
    sid = start(app, **order)
    assert post_event(app, event("checkout.session.completed", paid(sid, email="ann@example.com", tier="personal")))[0] == 200
    assert last_mail(app, "ann@example.com") and not app.store.get_order(sid)["emails_left"]


@pytest.mark.parametrize("bad", [None, "", "not an address"])
def test_paid_without_a_usable_email_raises_the_alarm_and_is_tried_again(bad):
    app = stripe_app()
    sid = start(app)
    assert post_event(app, event("checkout.session.completed", paid(sid, email=bad, tier="personal")))[0] == 500
    assert app.store.get_order(sid)["status"] == "pending" and not app.store.get_user("") and not app.mail.sent
    for _ in range(2):
        assert post_event(app, event("checkout.session.completed", paid(sid, email="ann@example.com", tier="personal")))[0] == 200
    assert len([m for m in app.mail.sent if m["to"] == "ann@example.com"]) == 1


@pytest.mark.parametrize("who", ["ann@example.com", None])
def test_a_refund_that_comes_before_paid_doesnt_go_round_forever(who):
    app = stripe_app()
    sid = start(app)
    charge = {"refunded": True, "payment_intent": "pi_1", "metadata": {"order": sid}, "billing_details": {"email": who}}
    assert post_event(app, event("charge.refunded", charge))[0] == 200
    assert [m["to"] for m in app.mail.sent] == ([who] if who else [])
    assert app.store.get_order(sid)["status"] == "refunded"


def test_a_slip_in_the_email_is_asked_about_after_paying():
    app = stripe_app()
    sid = start(app)
    post_event(app, event("checkout.session.completed", paid(sid, email="ann@gmial.com", tier="personal")))
    assert call(app, "GET", "/api/checkout/status", query={"session": sid})[1]["meant"] == "gmail.com"
    assert call(app, "POST", "/api/checkout", {"tier": "personal", "email": "ann@gmial.com"})[0] == 400   # sent along, as before


def test_payment_pages_cant_be_made_without_end(app):  # noqa: F811
    head = {"x-viewer-ip": "9.9.9.9"}
    codes = [call(app, "POST", "/api/checkout", {"tier": "personal"}, headers=head)[0] for _ in range(31)]
    assert codes == [200] * 30 + [429]


def test_the_pretend_page_asks_for_the_email_too(app):  # noqa: F811
    sid = start(app)
    assert call(app, "POST", "/api/mock/complete", {"session": sid})[0] == 400
    assert call(app, "POST", "/api/mock/complete", {"session": sid, "email": "ann@example.com"})[0] == 200
    assert key_from(app, "ann@example.com")


def test_with_sales_tax_on_the_page_asks_only_for_the_address_the_tax_needs():
    app = stripe_app(stripe_automatic_tax=True)
    start(app)
    p = app.pay.http.calls[0][2]
    assert p["billing_address_collection"] == "auto" and p["automatic_tax"] == {"enabled": True}
