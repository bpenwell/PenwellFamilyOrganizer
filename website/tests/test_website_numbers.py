"""The owner's numbers page: who may open it, what is counted, and that only real sales become money."""
import json
import re
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "backend"))
sys.path.insert(0, str(HERE))

from kinshelf_web import auth, licence, numbers  # noqa: E402
from kinshelf_web.analytics import Recorder  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402
from kinshelf_web.payments import PaymentError, StripePayments, sign_stripe  # noqa: E402
from kinshelf_web.store import ORDER_FACTS, WAITLIST_FACTS, FileStore, MemoryStore  # noqa: E402

BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0)", "X-Forwarded-For": "1.2.3.4"}
OWNER = "owner@example.com"


@pytest.fixture
def app():
    return App(Settings(licence_key="11" * 32, support_email="help@example.com", orders_email="ship@example.com",
                        numbers_email=OWNER), analytics=Recorder())


def call(app, method, path, body=None, headers=None, query=None):
    st, _, out = app.handle(Request(method, path, query, headers or {}, json.dumps(body or {}).encode()))
    return st, json.loads(out)


def signed_in(app):
    link = numbers.make_link(app.s.session_key, app.s.site_url).split("#link=")[1]
    st, out = call(app, "POST", "/api/numbers/session", {"link": link})
    assert st == 200
    return {"Authorization": "Bearer " + out["token"]}


def page(app, days=30):
    app.numbers._cache = None
    st, out = call(app, "GET", "/api/numbers", headers=signed_in(app), query={"days": str(days)})
    assert st == 200, out
    return out


def order(app, oid, **kw):
    now = int(time.time())
    app.store.put_order({"id": oid, "status": "fulfilled", "tier": "personal", "drive": None, "email": "buyer@example.com",
                         "amount": 3900, "live": True, "created_at": now, "paid_at": now, **kw})


# ---- who may open it ----
def test_nobody_else_gets_in(app):
    key = app.s.session_key
    customer = auth.make_token(key, OWNER, 1)
    for token in ("", "junk", customer, auth.make_token(key, "owner", 1, "owner"),   # signed with the buyers' key
                  numbers.make_link(key, "").split("=")[1], numbers.make_session("another key" * 4),
                  numbers.make_session(key, now=time.time() - 31 * 86400)):
        h = {"Authorization": "Bearer " + token}
        for method, path in (("GET", "/api/numbers"), ("POST", "/api/numbers/note"), ("POST", "/api/numbers/undo"),
                             ("POST", "/api/numbers/give"), ("POST", "/api/numbers/buy")):
            assert call(app, method, path, {"kind": "question"}, h)[0] == 401
    assert app.store.notes() == []


def test_a_helpers_code_reads_the_numbers_and_nothing_else(app):
    key = app.s.session_key
    assert call(app, "POST", "/api/numbers/reader")[0] == 401
    st, out = call(app, "POST", "/api/numbers/reader", headers=signed_in(app))
    h = {"Authorization": "Bearer " + out["token"]}
    assert st == 200 and out["days"] == 90
    assert call(app, "GET", "/api/numbers", headers=h)[1]["totals"] == page(app)["totals"]
    for (method, path), _ in app.numbers.routes().items():
        if path not in ("/api/hit", "/api/numbers/link", "/api/numbers/session", "/api/numbers", "/api/numbers/device"):
            assert call(app, method, path, {"kind": "question", "tier": "family", "pcs": 1, "email": "a@example.com"}, h)[0] == 401, path
    assert call(app, "POST", "/api/numbers/session", {"link": out["token"]})[0] == 401
    assert call(app, "GET", "/api/account", headers=h)[0] == 401
    old = {"Authorization": "Bearer " + numbers.make_reader(key, now=time.time() - 91 * 86400)}
    assert call(app, "GET", "/api/numbers", headers=old)[0] == 401
    assert app.store.notes() == []


def test_the_lasting_link_shows_the_numbers_until_it_is_replaced(app, monkeypatch):
    def see(v):
        return call(app, "GET", "/api/numbers", headers={"Authorization": "Bearer " + v})
    h = signed_in(app)
    first = page(app)["view"]
    st, out = see(first)
    assert st == 200 and out["totals"] == page(app)["totals"] and "view" not in out
    for method, path in app.numbers.routes():
        if path not in ("/api/hit", "/api/numbers/link", "/api/numbers/session", "/api/numbers", "/api/numbers/device"):
            assert call(app, method, path, {"kind": "question", "tier": "family", "pcs": 1, "email": "a@example.com"},
                        {"Authorization": "Bearer " + first})[0] == 401, path
    assert call(app, "POST", "/api/numbers/session", {"link": first})[0] == 401
    assert call(app, "GET", "/api/account", headers={"Authorization": "Bearer " + first})[0] == 401
    # a helper's code runs out, so it never learns the link that doesn't
    helper = call(app, "POST", "/api/numbers/reader", headers=h)[1]["token"]
    assert "view" not in see(helper)[1]
    # replaced twice within a second: only the newest works, and taking back a log line can't bring an old one to life
    second = call(app, "POST", "/api/numbers/view", headers=h)[1]["view"]
    third = call(app, "POST", "/api/numbers/view", headers=h)[1]["view"]
    call(app, "POST", "/api/numbers/undo", {"id": numbers.VIEW}, h)
    assert [see(v)[0] for v in (first, second, third)] == [401, 401, 200]
    assert page(app)["view"].split(".")[0] and page(app)["notes"] == []
    now = time.time()
    monkeypatch.setattr(auth.time, "time", lambda: now + 20 * 365 * 86400)
    assert see(third)[0] == 200


def test_the_owners_tokens_open_no_buyers_page(app):
    app.store.put_user(app._new_user("owner", "owner"))
    assert call(app, "GET", "/api/account", headers=signed_in(app))[0] == 401
    link = numbers.make_link(app.s.session_key, "").split("=")[1]
    assert call(app, "POST", "/api/session", {"link": link})[0] == 401
    buyer = auth.make_token(app.s.session_key, "owner", 1, "link")
    assert call(app, "POST", "/api/numbers/session", {"link": buyer})[0] == 401


def test_give_a_free_key_that_works_like_a_bought_one(app):
    ann, kid, h = "ann@example.com", "kid@example.com", signed_in(app)
    def give(**kw):
        return call(app, "POST", "/api/numbers/give", {"email": ann, "tier": "family", "pcs": 20, **kw}, h)
    for wrong in ({"tier": "free"}, {"tier": None}, {"pcs": 0}, {"pcs": "2"}, {"pcs": True}, {"pcs": 101}, {"email": "ann"}, {"email": "ann@gmial.com"}):
        assert give(**wrong)[0] == 400, wrong
    assert app.store.get_user(ann) is None and app.mail.sent == []
    assert give(email="Ann@Example.com ") == (200, {"ok": True, "email": ann, "sent": True})
    (lic,), text = app.store.get_user(ann)["licences"], app.mail.sent[-1]["text"]
    claims = licence.read_key(app.public_key, lic["key"])
    assert (claims["tier"], claims["email"], claims["pcs"]) == ("family", ann, 20)
    assert lic["key"] in text and "20 of your computers" in text and "buying" not in text and "refund" not in text
    # the app can ask that email to unlock, and yes hands over this key
    _, asked = call(app, "POST", "/api/unlock/ask", {"email": ann})
    buyer = {"Authorization": "Bearer " + auth.make_token(app.s.session_key, ann, 1)}
    assert call(app, "POST", "/api/unlock/answer", {"yes": True, "at": app.store.get_user("ann@example.com")["unlock"]["at"]}, buyer)[0] == 200
    assert call(app, "POST", "/api/unlock/check", {"email": ann, "ask": asked["ask"]})[1] == {"state": "yes", "key": lic["key"]}
    # Family has keys to send; nobody with a working key gets a second one, and nothing counts as a sale
    assert call(app, "POST", "/api/invites", {"email": kid}, buyer)[0] == 200
    assert give()[0] == give(email=kid)[0] == 409
    assert len(app.store.get_user(ann)["licences"]) == 1 and app.store.get_user(kid)["role"] == "member"
    assert page(app)["sales"]["orders"] == 0 and page(app)["goal"]["first_order"] is None


@pytest.mark.parametrize("stripe_key, live, amount", [("sk_test_x", False, 6900), ("sk_live_x", True, 0)])
def test_the_owner_can_buy_while_sales_are_closed(app, stripe_key, live, amount):
    asked = []
    def stripe(method, path, params=None, idempotency_key=None):
        asked.append(params)
        return {"id": "cs_1", "url": "https://checkout.stripe.com/c/1"}
    s = app.s
    s.payments, s.stripe_secret_key, s.stripe_webhook_secret, s.tiers = "stripe", stripe_key, "whsec_x", {**s.tiers, "sales_open": False}
    s.stripe_automatic_tax = True
    app.pay = StripePayments(s, http=stripe)
    body = {"email": "ann@example.com", "tier": "family"}
    assert call(app, "POST", "/api/checkout", body)[0] == 403   # still closed to everybody else
    assert call(app, "POST", "/api/checkout", body, signed_in(app))[0] == 403
    assert call(app, "POST", "/api/numbers/buy", {**body, "tier": "x"}, signed_in(app))[0] == 400
    st, out = call(app, "POST", "/api/numbers/buy", body, signed_in(app))
    assert st == 200 and out["url"].startswith("https://checkout.stripe.com/")
    assert [x["price_data"]["unit_amount"] for x in asked[0]["line_items"]] == [amount]
    assert "automatic_tax" not in asked[0]   # Stripe refuses the page until Stripe Tax is set up in that mode
    paid = json.dumps({"type": "checkout.session.completed", "livemode": live, "data": {"object": {
        "id": "cs_1", "mode": "payment", "payment_status": "paid" if amount else "no_payment_required", "amount_total": amount,
        "client_reference_id": out["session"], "payment_intent": "pi_1" if amount else None, "customer_details": {"email": body["email"]}}}}).encode()
    st, _, _ = app.handle(Request("POST", "/api/stripe/webhook", {}, {"Stripe-Signature": sign_stripe(paid, "whsec_x")}, paid))
    assert st == 200
    (lic,) = app.store.get_user(body["email"])["licences"]
    assert lic["key"] in app.mail.sent[-1]["text"]
    d = page(app)
    assert d["sales"]["orders"] == d["totals"]["checkouts"] == 0 and d["goal"]["first_order"] is None
    assert not [e for e in app.analytics.sent if e["event"] == "order_fulfilled"]


def test_only_the_owner_reads_why_stripe_refused(app):
    def refuse(*a, **kw):
        raise PaymentError("No such product")
    app.pay.checkout = refuse
    app.s.tiers = {**app.s.tiers, "sales_open": True}
    body = {"email": "ann@example.com", "tier": "family"}
    st, out = call(app, "POST", "/api/numbers/buy", body, signed_in(app))
    assert st == 502 and "No such product" in out["error"]
    st, out = call(app, "POST", "/api/checkout", body)
    assert st == 502 and "No such product" not in out["error"]


def test_a_free_key_is_kept_when_its_email_fails(app):
    app.mail.send = lambda *a: 1 / 0
    body = {"email": "ann@example.com", "tier": "personal", "pcs": 2}
    st, out = call(app, "POST", "/api/numbers/give", body, signed_in(app))
    assert st == 200 and out["sent"] is False
    assert app.store.get_user("ann@example.com")["tier"] == "personal"


def test_an_old_link_has_run_out(app):
    old = numbers.make_link(app.s.session_key, "", now=time.time() - 3700).split("=")[1]
    assert call(app, "POST", "/api/numbers/session", {"link": old})[0] == 401


def test_the_link_is_emailed_to_the_owner_only_and_not_too_often(app):
    # not even the addresses that get support and order mail
    tried = ("x@example.com", "help@example.com", "ship@example.com", "", 7, OWNER.upper(), OWNER)
    assert [call(app, "POST", "/api/numbers/link", {"email": e}) for e in tried] == [(200, {"ok": True})] * len(tried)
    assert [m["to"] for m in app.mail.sent] == [OWNER]
    text = app.mail.sent[0]["text"]
    assert "/numbers#link=" in text
    view = re.search(r"/numbers#view=(\S+)", text)[1]
    assert call(app, "GET", "/api/numbers", headers={"Authorization": "Bearer " + view})[0] == 200


def test_without_an_owners_address_nobody_is_emailed(app):
    app.s.numbers_email = ""
    for e in ("", "help@example.com", OWNER):
        assert call(app, "POST", "/api/numbers/link", {"email": e}) == (200, {"ok": True})
    assert app.mail.sent == []


def test_a_failed_email_gives_the_same_answer(app):
    app.mail.send = lambda *a: 1 / 0
    assert call(app, "POST", "/api/numbers/link", {"email": OWNER}) == (200, {"ok": True})


# ---- counting ----
def test_hits_count_only_what_is_on_the_list(app):
    for event in ("visit", "visit", "pricing", "app", "ref:x", "orders", None, 5, ["visit"]):
        if isinstance(event, list):
            continue
        assert call(app, "POST", "/api/hit", {"event": event, "ref": " Ask-Leo "}, BROWSER) == (200, {"ok": True})
    (counts,) = app.store.stats("2000").values()
    assert counts == {"visit": 2, "on-windows": 2, "ref:ask-leo": 2, "ref:ask-leo:on-windows": 2, "pricing": 1, "ref:ask-leo:pricing": 1}


PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 [FBAN/FBIOS;FBAV/540]"


@pytest.mark.parametrize("agent,device", [(BROWSER["User-Agent"], "windows"), (PHONE, "phone"), ("Mozilla/5.0 (Linux; Android 16)", "phone"),
                                          ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", "mac"), ("Mozilla/5.0 (X11; Linux x86_64)", "other")])
def test_devices(agent, device):
    assert numbers.device_of(agent) == device


@pytest.mark.parametrize("agent,touch,tablet", [("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", True, 1), ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", False, 0),
                                                ("Mozilla/5.0 (Linux; Android 16; SM-X710) Chrome/140 Safari/537.36", True, 1), (PHONE, True, 0), (BROWSER["User-Agent"], True, 0)])
def test_a_tablet_is_counted_beside_the_phones(app, agent, touch, tablet):
    """It can't run the app, and an iPad says it's a Mac."""
    call(app, "POST", "/api/hit", {"event": "visit", "ref": "ad-story-3", "touch": touch}, {**BROWSER, "User-Agent": agent})
    d = page(app)
    (row,) = [r for r in d["refs"] if r["ref"]]
    assert (row["tablet"], d["totals"]["on-tablet"]) == (tablet, tablet) and row["phone"] >= tablet and row["phone"] + row["computer"] == row["visits"] == 1


def test_each_ad_shows_how_far_its_visitors_got(app):
    app.s.tiers["sales_open"] = False   # the launch list is only open until then
    def came(agent, ref, *steps):
        for event in ("visit", *steps):
            call(app, "POST", "/api/hit", {"event": event, "ref": ref}, {**BROWSER, "User-Agent": agent})
    came(BROWSER["User-Agent"], "ad-tapes", "video", "pricing", "waitbox", "download")
    came(PHONE, "ad-tapes", "sent")
    came(PHONE, "", "pricing", "waitbox")
    for platform in ("windows", "ios"):
        call(app, "POST", "/api/waitlist", {"platform": platform, "email": f"{platform}@example.com", "consent": True, "ref": "ad-tapes"}, BROWSER)
    d = page(app)
    rows = {r.pop("ref"): r for r in d["refs"]}
    assert rows["ad-tapes"] == {"visits": 2, "computer": 1, "phone": 1, "tablet": 0, "sent": 1, "video": 1, "pricing": 1, "opened": 1, "download": 1, "checkouts": 0, "waitlist": 2, "waitlist_windows": 1,
                                "orders": 0, "revenue": 0}
    assert (rows[""]["visits"], rows[""]["phone"], rows[""]["pricing"], rows[""]["opened"], rows[""]["waitlist"]) == (1, 1, 1, 1, 0)
    assert d["totals"]["on-phone"] == 2 and d["totals"]["video"] == 1


def test_a_list_instead_of_an_event_is_ignored(app):
    assert call(app, "POST", "/api/hit", {"event": ["visit"]}, BROWSER)[0] == 200
    assert app.store.stats("2000") == {}


@pytest.mark.parametrize("extra", [{"DNT": "1"}, {"Sec-GPC": "1"}, {"User-Agent": "Googlebot/2.1"}, {"User-Agent": ""},
                                   {"User-Agent": "HeadlessChrome"}, {"User-Agent": "facebookexternalhit/1.1"}])
def test_people_who_asked_and_robots_are_not_counted(app, extra):
    assert call(app, "POST", "/api/hit", {"event": "visit"}, {**BROWSER, **extra})[0] == 200
    assert app.store.stats("2000") == {}


def test_one_visitor_cannot_run_the_count_up(app):
    for _ in range(150):
        call(app, "POST", "/api/hit", {"event": "visit"}, BROWSER)
    (counts,) = app.store.stats("2000").values()
    assert counts["visit"] == 120


def test_each_page_counts_how_far_people_got(app):
    def steps(page, names, ref="", agent=None, **more):
        call(app, "POST", "/api/hit", {"page": page, "steps": names, "ref": ref, **more}, {**BROWSER, **({"user-agent": agent} if agent else {})})
    steps("home", ["open", "s25", "s25", "b-hero-download", "made-up", 7, "q-warning"], "ad-story-2")
    steps("home", ["open", "did"])
    steps("blog-some-post", ["open"])
    steps("../etc", ["open"], "<b>")
    steps("home", ["open"], agent="Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X)")
    steps("home", ["open"], agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", touch=True)   # an iPad
    for nothing in ({"steps": []}, {"steps": "open"}, {"steps": [["open"]]}, {"steps": ["nope"]}):
        call(app, "POST", "/api/hit", {"page": "home", **nothing}, BROWSER)
    for left_out in ({"dnt": "1"}, {"sec-gpc": "1"}, {"user-agent": "HandDownDrive-check"}, {"user-agent": "facebookexternalhit/1.1"}):
        call(app, "POST", "/api/hit", {"page": "home", "steps": ["open"]}, {**BROWSER, **left_out})
    steps("home", ["open"], "mine")
    rows = {(r["page"], r["device"], r["ref"]): r["steps"] for r in numbers.page_rows(app.store.stats("2000", "PAGES"), "2000")}
    assert rows == {("home", "pc", None): {"open": 2, "s25": 1, "b-hero-download": 1, "q-warning": 1, "did": 1},
                    ("home", "pc", "ad-story-2"): {"open": 1, "s25": 1, "b-hero-download": 1, "q-warning": 1},
                    ("home", "phone", None): {"open": 2}, ("blog", "pc", None): {"open": 1}, ("other", "pc", None): {"open": 1}}
    assert app.store.stats("2000") == {}   # apart from the visits


def test_made_up_ref_names_stop_at_the_days_limit():
    st = MemoryStore()
    for i in range(numbers.REFS_A_DAY + 5):
        st.add_stats("2026-12-24", ["visit", "on-mac"], f"n{i}", numbers.REFS_A_DAY)
    st.add_stats("2026-12-24", ["visit"], "n0", numbers.REFS_A_DAY)
    counts = st.stats("2026")["2026-12-24"]
    assert counts["visit"] == 46 and counts["ref:n0"] == 2 and len(counts) == 2 + 2 * numbers.REFS_A_DAY


@pytest.mark.parametrize("given,kept", [("ask-leo", "ask-leo"), (" FB ", "fb"), ("a" * 21, ""), ("<b>", ""), ("a b", ""),
                                        ("x\n", "x"), (None, ""), (3, ""), (["x"], "")])
def test_ref_names(given, kept):
    assert numbers.clean_ref(given) == kept


def test_a_broken_count_never_breaks_the_apps_check(app):
    app.store.add_stats = lambda *a: 1 / 0
    assert call(app, "GET", "/api/licences/revoked", headers={"User-Agent": "HandDownDrive"}) == (200, {"revoked": []})


def test_the_apps_check_is_counted(app):
    call(app, "GET", "/api/licences/revoked", headers={"User-Agent": "HandDownDrive"})
    call(app, "GET", "/api/licences/revoked", headers=BROWSER)
    assert page(app)["totals"]["app"] == 1


# ---- the last 24 hours, and one press at a time ----
def at(monkeypatch, t):
    monkeypatch.setattr(numbers.time, "time", lambda: t)


def test_the_last_24_hours_are_counted_by_the_hour(app, monkeypatch):
    now = 1_798_862_400   # January 2, 2027, 04:00 UTC: still January 1 in Seattle
    for ago, event in ((50, "visit"), (30, "visit"), (30, "visit"), (23, "visit"), (5, "download"), (0, "visit")):
        at(monkeypatch, now - ago * 3600)
        call(app, "POST", "/api/hit", {"event": event, "ref": "fb"}, BROWSER)
        call(app, "POST", "/api/hit", {"page": "home", "steps": ["open"]}, BROWSER)
    d = page(app, 1)
    assert d["days"] == 1 and len(d["series"]) == 24 and d["from"] == numbers.hour_of(now - 23 * 3600) and d["series"][-1]["day"] == numbers.hour_of(now)
    assert d["totals"]["visit"] == 2 and d["totals"]["download"] == 1 and d["refs"][0]["visits"] == 2
    assert next(r for r in d["pages"] if r["ref"] is None)["steps"] == {"open": 3}
    assert d["before"]["visit"] == 2 and d["hours_since"] is None   # the day before, whole
    week = page(app, 7)
    assert week["totals"]["visit"] == 5 and week["before"] is None and week["hours_since"] is None


def test_a_day_not_yet_counted_whole_by_the_hour_says_since_when(app, monkeypatch):
    now = time.time()
    app.store.add_stats(numbers.day_of(now), ["visit"], "", 40)   # from before there were hours
    at(monkeypatch, now - 2 * 3600)
    call(app, "POST", "/api/hit", {"event": "visit"}, BROWSER)
    at(monkeypatch, now)
    d = page(app, 1)
    assert d["totals"]["visit"] == 1 and d["hours_since"] == numbers.hour_of(now - 2 * 3600) and d["before"] is None


def test_orders_and_sign_ups_of_the_last_24_hours(app):
    now = int(time.time())
    for i, ago in enumerate((3600, 30 * 3600)):
        app.store.orders[f"o{i}"] = {"id": f"o{i}", "tier": "personal", "amount": 3900, "status": "fulfilled", "live": True, "created_at": now - ago, "paid_at": now - ago}
        app.store._waitlist[f"ios {i}"] = {"platform": "ios", "email": f"{i}@example.com", "joined_at": now - ago}
    d = page(app, 1)
    assert (d["sales"]["orders"], d["totals"]["orders"], d["totals"]["waitlist"], d["waitlist"]["total"]) == (1, 1, 1, 2)


def test_the_owner_can_take_a_press_of_their_own_out_and_put_it_back(app):
    old = numbers.day_of(time.time() - 2 * 86400)
    app.store.add_stats(old, ["buy"], "", 40)   # from before the hour was kept
    call(app, "POST", "/api/hit", {"event": "buy", "page": "prices", "ref": "fb"}, {**BROWSER, "User-Agent": PHONE})
    d, h = page(app, 7), signed_in(app)
    new, before = d["presses"]
    assert (new["page"], new["device"], new["ref"], new["count"]) == ("prices", "phone", "fb", 1) and new["at"]
    assert (before["day"], before["at"], before["device"]) == (old, None, "") and d["totals"]["buy"] == 2
    assert call(app, "POST", "/api/numbers/press", {"id": before["id"]})[0] == 401
    for one in (before, new):
        assert call(app, "POST", "/api/numbers/press", {"id": one["id"]}, h)[0] == 200
        assert call(app, "POST", "/api/numbers/press", {"id": one["id"]}, h)[0] == 400   # only once
    assert call(app, "POST", "/api/numbers/press", {"id": ["x"]}, h)[0] == 400
    for days in (1, 7):
        d = page(app, days)
        assert d["totals"]["buy"] == 0 and d["presses"] == [] and not any(r["opened"] for r in d["refs"])
    assert {n["press"] for n in d["notes"]} == {before["id"].split("|")[0], new["at"]}
    call(app, "POST", "/api/numbers/undo", {"id": d["notes"][0]["id"]}, h)
    assert page(app, 7)["totals"]["buy"] == 1


def test_the_owners_browser_is_known_by_its_cookie(app):
    def device(mine):
        st, headers, _ = app.handle(Request("POST", "/api/numbers/device", None, BROWSER, json.dumps({"mine": mine}).encode()))
        assert st == 200
        return headers["Set-Cookie"]
    assert device(True).startswith("handdowndrive_mine=1; Path=/; Max-Age=34560000; SameSite=Lax") and "Max-Age=0" in device(False)
    mine = {**BROWSER, "Cookie": "a=b; handdowndrive_mine=1"}
    for body in ({"event": "buy"}, {"page": "home", "steps": ["open"]}):
        call(app, "POST", "/api/hit", body, mine)
    assert app.store.stats("2000") == app.store.stats("2000", "PAGES") == app.store.stats("2000", "HOURS") == {}
    call(app, "POST", "/api/waitlist", {"platform": "ios", "email": "me@example.com", "consent": True, "ref": "fb"}, mine)
    assert app.store.waitlist()[0]["ref"] == numbers.OWN
    call(app, "POST", "/api/hit", {"event": "visit"}, {**BROWSER, "Cookie": "handdowndrive_mine="})
    assert len(app.store.stats("2000")) == 1
    assert "Set-Cookie" not in app.handle(Request("POST", "/api/hit", None, BROWSER, b'{"event": "visit"}'))[1]   # nobody else gets one


def test_cookies_on_aws(app, monkeypatch):
    from kinshelf_web import lambda_entry
    monkeypatch.setattr(lambda_entry, "_app", app)
    def ask(path, body, **more):
        return lambda_entry.handler({"requestContext": {"http": {"method": "POST"}}, "rawPath": path, "body": json.dumps(body), "headers": {"user-agent": BROWSER["User-Agent"]}, **more}, None)
    out = ask("/api/numbers/device", {"mine": True})
    assert out["cookies"][0].startswith("handdowndrive_mine=1") and "Set-Cookie" not in out["headers"]
    ask("/api/hit", {"event": "visit"}, cookies=["x=y", "handdowndrive_mine=1"])
    assert app.store.stats("2000") == {} and "cookies" not in ask("/api/hit", {"event": "visit"})


# ---- the ref name follows a sign-up and an order ----
def test_ref_is_kept_with_the_order_and_the_sign_up(app):
    call(app, "POST", "/api/checkout", {"tier": "family", "email": "a@example.com", "ref": "ask-leo"})
    call(app, "POST", "/api/waitlist", {"platform": "ios", "email": "b@example.com", "consent": True, "ref": "FB"})
    call(app, "POST", "/api/waitlist", {"platform": "ios", "email": "c@example.com", "consent": True, "ref": "<x>"})
    (o,) = app.store.orders.values()
    assert o["ref"] == "ask-leo" and o["live"] is False
    assert [w.get("ref") for w in app.store.waitlist()] == ["fb", None]
    app.fulfill(o["id"])
    sent = {e["event"]: e["properties"] for e in app.analytics.sent}
    assert sent["order_fulfilled"]["ref"] == "ask-leo" and sent["order_fulfilled"]["live"] is False


def test_each_link_shows_who_went_to_pay(app):
    """Paid or not; never an order of the owner's, a test one, or one of another link."""
    for who, ref, live, pays in (("a", "ad-story-3", True, True), ("b", "ad-story-3", True, False), ("c", "", True, False), ("d", "mine", True, False), ("e", "ad-tapes", False, False)):
        _, out = call(app, "POST", "/api/checkout", {"tier": "family", "email": f"{who}@example.com", "ref": ref}, BROWSER)
        app.store.orders[out["session"]]["live"] = live
        if pays:
            app.fulfill(out["session"])
    d = page(app)
    assert {r["ref"]: (r["checkouts"], r["orders"]) for r in d["refs"]} == {"ad-story-3": (2, 1), "": (1, 0)}
    assert d["totals"]["checkouts"] == 3   # the same ones, all links together


# ---- the owner's own visits ----
def from_ip(ip):
    return {**BROWSER, "X-Viewer-Ip": ip}


def everything(app, headers, ref="fb", who="a"):
    """A visit, a sign-up, an order and an app check-in."""
    call(app, "POST", "/api/hit", {"event": "visit", "ref": ref}, headers)
    call(app, "POST", "/api/waitlist", {"platform": "ios", "email": f"{who}@example.com", "consent": True, "ref": ref}, headers)
    st, out = call(app, "POST", "/api/checkout", {"tier": "personal", "email": f"{who}@example.com", "ref": ref}, headers)
    assert st == 200
    app.store.orders[out["session"]]["live"] = True
    app.fulfill(out["session"])
    call(app, "GET", "/api/licences/revoked", headers={**headers, "User-Agent": "HandDownDrive"})


def counted(app):
    d = page(app)
    t = d["totals"]
    return t["visit"], t["waitlist"], d["waitlist"]["total"], t["checkouts"], t["orders"], d["sales"]["orders"], t["app"]


def test_a_network_left_out_counts_nowhere(app):
    home, phone = "203.0.113.7", "2001:db8:1:2:aaaa::1"
    h = signed_in(app)
    assert call(app, "GET", "/api/config", headers=from_ip(home))[1]["posthog"]
    for ip in (home, phone):
        assert call(app, "POST", "/api/numbers/network", {"out": True}, {**h, "X-Viewer-Ip": ip}) == (200, {"ok": True})
    everything(app, from_ip(home), who="a")
    everything(app, from_ip("2001:db8:1:2:bbbb::9"), who="b")   # another device on the same home network
    assert counted(app) == (0,) * 7 and app.analytics.sent == []
    assert call(app, "GET", "/api/config", headers=from_ip(home)) == (200, {})   # so the pages never start PostHog
    assert page(app)["own"] == {"waitlist": 2, "orders": 2} and page(app)["goal"]["first_order"] is None
    everything(app, from_ip("203.0.113.8"), who="c")            # a neighbour
    assert counted(app) == (1,) * 7 and {e["event"] for e in app.analytics.sent} == {"waitlist_joined", "order_fulfilled"}
    d = call(app, "GET", "/api/numbers", headers={**h, "X-Viewer-Ip": home})[1]
    assert d["network"] == {"known": True, "out": True, "others": 1} and d["notes"] == []
    assert home not in json.dumps(app.store.notes()) and "2001" not in json.dumps(app.store.notes())
    call(app, "POST", "/api/numbers/network", {"others": True}, {**h, "X-Viewer-Ip": home})
    call(app, "POST", "/api/numbers/network", {"out": False}, {**h, "X-Viewer-Ip": home})
    assert app.store.notes() == []
    call(app, "POST", "/api/hit", {"event": "visit"}, from_ip(home))
    assert counted(app)[0] == 2


def test_the_owners_device_is_not_counted_either(app):
    everything(app, from_ip("203.0.113.9"), ref="mine")
    assert counted(app)[:6] == (0,) * 6 and app.analytics.sent == []
    assert page(app)["refs"] == []


def test_our_own_checks_are_not_counted(app):
    for ua in ("HandDownDrive-check", "HandDownDrive-health-check", "Mozilla/5.0 (Windows NT 10.0) HandDownDrive-check/1"):
        h = {**from_ip("203.0.113.9"), "User-Agent": ua}
        call(app, "POST", "/api/hit", {"event": "visit"}, h)
        call(app, "POST", "/api/waitlist", {"platform": "ios", "email": "check@example.com", "consent": True}, h)
        call(app, "GET", "/api/licences/revoked", headers=h)
        assert call(app, "GET", "/api/config", headers=h) == (200, {})
    assert counted(app) == (0,) * 7 and app.analytics.sent == []
    import health_check
    assert numbers.CHECK.search(Path(health_check.__file__).read_text("utf-8").split('"User-Agent": "')[1].split('"')[0])


def test_an_own_drive_order_still_has_to_be_sent(app):
    order(app, "o1", drive="drive-2tb", amount=20900, ship_status="to_set_up", ref="mine")
    d = page(app)
    assert d["to_ship"]["count"] == 1 and d["sales"]["orders"] == 0 and d["sales"]["left"] == 0


def test_only_the_owner_leaves_a_network_out_and_only_a_known_one(app):
    assert call(app, "POST", "/api/numbers/network", {"out": True}, from_ip("203.0.113.7"))[0] == 401
    assert call(app, "POST", "/api/numbers/network", {"out": True}, signed_in(app))[0] == 400
    assert app.store.notes() == []


def test_an_unreadable_list_of_networks_stops_nobody(app):
    app.store.notes = lambda: 1 / 0
    call(app, "POST", "/api/hit", {"event": "visit"}, from_ip("203.0.113.7"))
    assert sum(c["visit"] for c in app.store.stats("2000").values()) == 1
    assert call(app, "GET", "/api/config", headers=from_ip("203.0.113.7"))[1]["posthog"]


# ---- the sums ----
def test_only_real_paid_orders_are_money(app):
    order(app, "o1", ref="ask-leo")
    order(app, "o2", live=False)
    order(app, "o3", live=None)
    order(app, "o4", status="pending")
    order(app, "o5", status="refunded")
    app.store.put_order({"id": "pi_1", "status": "link", "order": "o1"})
    d = page(app)
    s = d["sales"]
    assert (s["orders"], s["revenue"], s["refunded"], s["test_orders"]) == (1, 3900, 1, 2)
    assert s["left"] == round(3757 - .1 - 143.1) == 3614      # one kept sale, less Stripe's fee on the refunded one
    assert d["goal"]["first_order"] == numbers.day_of(time.time())
    assert d["totals"]["checkouts"] == 3   # o1, o4, o5
    assert d["refs"][0] == {"ref": "ask-leo", "visits": 0, "computer": 0, "phone": 0, "tablet": 0, "sent": 0, "video": 0, "pricing": 0, "opened": 0, "download": 0, "checkouts": 1, "waitlist": 0,
                            "waitlist_windows": 0, "orders": 1, "revenue": 3900}


def test_sales_tax_and_a_discount_are_not_income(app):
    order(app, "o1", amount=3900, amount_paid=3300, tax=300)
    s = page(app)["sales"]
    assert s["revenue"] == 3000 and s["left"] == round(3000 - 3300 * .029 - 30)


def test_drives_waiting_and_ads(app):
    now = int(time.time())
    order(app, "o1", tier="family", drive="drive-2tb", amount=23900, ship_status="to_set_up", paid_at=now - 14 * 86400)
    order(app, "o2", tier="personal", drive="drive-2tb", amount=20900, ship_status="shipped")
    order(app, "o3", tier=None, drive="drive-2tb", amount=20900, ship_status="cancelled", status="refunded")
    order(app, "o4", tier=None, drive="drive-gone", amount=20900, ship_status="shipped")
    h = signed_in(app)
    assert call(app, "POST", "/api/numbers/note", {"kind": "ads", "cents": 1250}, h)[0] == 200
    d = page(app)
    assert d["to_ship"] == {"count": 1, "promise": 5, "oldest": 10}
    assert d["ads"] == 1250 and d["sales"]["with_drive"] == 3 and d["sales"]["cost_unknown"] == 1
    kinds = {k["name"]: k for k in d["kinds"]}
    assert len(kinds) == 5 and kinds["2 TB drive + Family key"]["price"] == 23900
    assert kinds["2 TB drive + Personal key"]["sold"] == 1 and kinds["2 TB drive + Personal key"]["left"] == 4744


def test_the_range_leaves_older_days_out(app):
    old = int(time.time()) - 20 * 86400
    order(app, "o1", created_at=old, paid_at=old)
    assert page(app, 30)["sales"]["orders"] == 1
    d = page(app, 7)
    assert d["sales"]["orders"] == 0 and len(d["series"]) == 7 and d["goal"]["first_order"]
    assert page(app, 12345)["days"] == 30


def test_business_days_skip_the_weekend():
    thursday = time.mktime(time.strptime("2026-12-24 20:00", "%Y-%m-%d %H:%M")) - time.timezone
    assert [numbers.business_days(thursday, thursday + n * 86400) for n in (0, 1, 2, 3, 4)] == [0, 1, 1, 1, 2]


def test_the_log_can_be_undone(app):
    h = signed_in(app)
    st, out = call(app, "POST", "/api/numbers/note", {"kind": "import_failed", "text": "Ann rang"}, h)
    assert st == 200 and page(app)["log"]["import_failed"] == 1
    assert "Ann" not in json.dumps(app.store.notes())
    call(app, "POST", "/api/numbers/undo", {"id": out["id"]}, h)
    assert page(app)["log"]["import_failed"] == 0 and page(app)["notes"] == []
    for bad in ({"kind": "nope"}, {"kind": "ads"}, {"kind": "aws", "cents": -1}, {"kind": "aws", "cents": True}, {"kind": "aws", "cents": 1.5}):
        assert call(app, "POST", "/api/numbers/note", bad, h)[0] == 400


def test_the_answer_names_nobody(app):
    order(app, "o1", drive="drive-2tb", amount=23800, ship_to={"name": "Ann Buyer", "address": {"line1": "1 Elm St"}})
    app.store.put_user({**app._new_user("cousin@example.com", "member"), "licences": [{"id": "k1", "key": "KS1.secret"}]})
    call(app, "POST", "/api/waitlist", {"platform": "ios", "email": "waiting@example.com", "consent": True})
    d = page(app)
    signed = d.pop("view")   # its signature is random letters, which can spell any of these
    assert auth.read_token(numbers._owner_key(app.s.session_key), signed, kind="numbers-view") == ("viewer", 1)
    text = json.dumps(d)
    for private in ("@", "Ann", "Elm", "KS1", "o1"):
        assert private not in text
    assert d["family_keys"] == 1 and d["waitlist"]["total"] == 1
    assert not {"email", "ship_to", "id", "payment_intent"} & set(ORDER_FACTS + WAITLIST_FACTS)


def test_an_unreadable_waitlist_leaves_the_rest(app):
    app.store.waitlist_facts = lambda: 1 / 0
    order(app, "o1")
    d = page(app)
    assert d["waitlist"]["readable"] is False and d["sales"]["orders"] == 1


def test_live_payments_are_marked_by_stripes_mode():
    class Pay:
        name = "stripe"

        def checkout(self, *a, **kw):
            return {"url": "https://checkout.stripe.com/x"}
    app = App(Settings(licence_key="11" * 32, payments="stripe", stripe_secret_key="sk_live_x", stripe_webhook_secret="whsec_x"),
              payments=Pay())
    call(app, "POST", "/api/checkout", {"tier": "personal", "email": "a@example.com"})
    (o,) = app.store.orders.values()
    assert o["live"] is True
    event = json.dumps({"type": "checkout.session.completed", "livemode": True, "data": {"object": {
        "id": "cs_1", "mode": "payment", "payment_status": "paid", "client_reference_id": o["id"], "amount_total": 4300,
        "total_details": {"amount_tax": 400}, "payment_intent": "pi_1"}}}).encode()
    st, _, _ = app.handle(Request("POST", "/api/stripe/webhook", {}, {"Stripe-Signature": sign_stripe(event, "whsec_x")}, event))
    o = app.store.get_order(o["id"])
    assert st == 200 and o["tax"] == 400 and o["paid_at"]
    assert page(app)["sales"]["revenue"] == 3900


def test_everything_survives_a_restart_of_the_local_site(tmp_path):
    st = FileStore(tmp_path / "s.json")
    st.add_stats("2026-12-24", ["visit"], "fb", 40)
    st.add_note({"id": "1", "at": 1, "kind": "question"})
    assert st.once_every("x", 60) and not st.once_every("x", 60)
    again = FileStore(tmp_path / "s.json")
    assert again.stats("2026")["2026-12-24"]["ref:fb"] == 1 and len(again.notes()) == 1 and not again.once_every("x", 60)


def test_sample_data_fills_the_page(tmp_path):
    import dev_server
    dev_server.sample_data(tmp_path / "sample.json")
    app = App(Settings(licence_key="11" * 32, support_email=OWNER), store=FileStore(tmp_path / "sample.json"))
    d = page(app)
    assert d["sales"]["orders"] == 5 and d["totals"]["visit"] > 100 and d["to_ship"]["count"] == 2


# ---- the same on AWS ----
class Table:
    """Just enough DynamoDB for these calls: it checks what is asked for and pages one item at a time."""

    def __init__(self, rows=()):
        self.calls, self.rows, self.fail = [], list(rows), False

    def update_item(self, **kw):
        self.calls.append(kw)
        if self.fail and "ConditionExpression" in kw:
            import botocore.exceptions
            raise botocore.exceptions.ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")

    def query(self, **kw):
        self.calls.append(kw)
        i = kw.get("ExclusiveStartKey", 0)
        return {"Items": self.rows[i:i + 1], **({"LastEvaluatedKey": i + 1} if i + 1 < len(self.rows) else {})}

    scan = query


def dynamo(table):
    pytest.importorskip("botocore.exceptions")
    from kinshelf_web.store import DynamoStore
    s = DynamoStore.__new__(DynamoStore)
    s.table = s.waitlist_table = table
    return s


def test_dynamo_counts_with_one_write():
    t = Table()
    s = dynamo(t)
    s.add_stats("2026-12-24", ["visit", "on-phone"], "fb", 40)
    s.add_stats("2026-12-24", ["pricing"], "", 40)
    assert len(t.calls) == 2 and t.calls[0]["ExpressionAttributeNames"] == {
        "#n0": "visit", "#n1": "on-phone", "#n2": "ref:fb", "#n3": "ref:fb:on-phone"}
    assert t.calls[0]["UpdateExpression"] == "ADD #n0 :one, #n1 :one, #n2 :one, #n3 :one, ref_names :names"
    t.fail = True
    s.add_stats("2026-12-24", ["visit"], "one-too-many", 40)    # over the day's limit: still a visit, without its name
    assert t.calls[-1]["ExpressionAttributeNames"] == {"#n0": "visit"}
    assert s.once_every("numbers-link", 600) is False


def test_dynamo_counts_by_the_hour_go_by_themselves():
    t = Table()
    s = dynamo(t)
    s.add_stats("2026-12-24T05", ["visit"], "fb", 40, "HOURS", 1234)
    t.fail = True
    s.add_stats("2026-12-24T05", ["visit"], "one-too-many", 40, "HOURS", 1234)
    for c in (t.calls[0], t.calls[-1]):
        assert c["UpdateExpression"].endswith(" SET expires = :gone") and c["ExpressionAttributeValues"][":gone"] == 1234 and c["Key"]["pk"] == "HOURS"
    t = Table([{"pk": "HOURS", "sk": "2026-12-24T05", "visit": 2, "expires": 1234}])
    assert dynamo(t).stats("2026", "HOURS") == {"2026-12-24T05": {"visit": 2}}


def test_dynamo_reads_page_through_and_ask_for_no_emails():
    from decimal import Decimal
    t = Table([{"pk": "STATS", "sk": "2026-12-24", "visit": Decimal(3), "ref:fb": Decimal(2), "ref_names": {"fb"}},
               {"pk": "STATS", "sk": "2026-12-25", "visit": Decimal(1)}])
    assert dynamo(t).stats("2026-12-01") == {"2026-12-24": {"visit": 3, "ref:fb": 2}, "2026-12-25": {"visit": 1}}
    t = Table([{"status": "fulfilled", "live": True, "amount": Decimal(3900)}, {"status": "link"}, {"role": "member"}, {"role": "owner"}])
    s = dynamo(t)
    assert s.order_facts() == ([{"status": "fulfilled", "amount": 3900, "live": True}], 1)
    s.waitlist_facts()
    for c in t.calls:
        names = set(c["ExpressionAttributeNames"].values())
        assert names <= set(ORDER_FACTS + WAITLIST_FACTS + ("role",)) and "email" not in names
    assert t.calls[-1]["Select"] == "SPECIFIC_ATTRIBUTES"


def test_the_page_is_private_by_design():
    site = HERE / "site"
    html = (site / "numbers.html").read_text("utf-8")
    assert "noindex" in html and "analytics.js" not in html
    for f in [*site.glob("*.html"), site / "robots.txt", site / "site.js"]:
        if f.name != "numbers.html":
            assert not re.search(r"numbers\.html|[\"/]numbers[\"#?]", f.read_text("utf-8")), f.name
