"""Product keys in the app (licensing.py): offline check of website keys, the admin override, the Viewer lock."""
import json
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from familyphotos import licensing, paths

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "website" / "backend"))
from .manage_boxes import open_tool  # noqa: E402
from kinshelf_web import licence as site_licence  # noqa: E402

PRIVATE = "22" * 32
PUBLIC = site_licence.public_key_hex(PRIVATE)
CLAIMS = {"id": "k7m2q9xd4b", "tier": "family", "email": "ann@example.com", "role": "owner", "by": "",
          "issued": "2026-12-20", "pcs": 2}


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    for k in ("KINSHELF_LICENCE_PUBLIC_KEY", "KINSHELF_SITE_URL", "KINSHELF_LICENCE_OVERRIDE", "KINSHELF_KEYS_REQUIRED"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(licensing, "PUBLIC_KEY_HEX", "")
    monkeypatch.setattr(licensing, "SITE_URL", "")
    monkeypatch.setattr(licensing, "_refreshing", False)  # another test's look at the website may still be under way
    from familyphotos import server as srv_mod
    monkeypatch.setattr(srv_mod.STATE, "lib", None)  # a drive another test left open could carry a key
    return tmp_path


@pytest.fixture()
def on_sale(data, monkeypatch):
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    return data


def key(**over):
    return site_licence.make_key(PRIVATE, {**CLAIMS, **over})


def test_reads_website_keys_offline(data):
    k = key()
    assert licensing.read_key(k, PUBLIC)["email"] == "ann@example.com"
    # line breaks from an email don't matter
    assert licensing.read_key(k[:30] + "\n  " + k[30:], PUBLIC)["tier"] == "family"
    # a changed payload, another site's key, or rubbish
    p, pl, sig = k.split(".")
    other = site_licence.make_key(PRIVATE, {**CLAIMS, "tier": "personal"}).split(".")[1]
    assert licensing.read_key(f"{p}.{other}.{sig}", PUBLIC) is None
    forged = site_licence.make_key("33" * 32, CLAIMS)
    assert licensing.read_key(forged, PUBLIC) is None
    assert licensing.read_key("KS1.abc", PUBLIC) is None
    assert licensing.read_key("", PUBLIC) is None
    assert licensing.read_key(k, "") is None


def test_a_key_pasted_the_way_people_paste_it(on_sale):
    k = key()
    lines = [k[i:i + 60] for i in range(0, len(k), 60)]
    for text in (f"  {k} \n", "\r\n".join(lines), "\n".join("> " + x for x in lines), k[:50] + "\u200b" + k[50:], k + ".",
                 f"Your product key (copy all of it, from KS1 to the end):\n\n{k}\n\nThe key works on 2 of your computers."):
        assert licensing.save_key(text)["level"] == "licensed", text
        assert paths.settings()["licence_key"] == k  # only the key is kept
    for text, says in (("", "Paste your key"), ("hello", "starts with KS1"), (k[:-9], "missing"), (k[:40], "missing"),
                       (k[:60] + ("A" if k[60] != "A" else "B") + k[61:], "doesn't work")):
        with pytest.raises(ValueError, match=says):
            licensing.save_key(text)
    assert paths.settings()["licence_key"] == k  # a bad paste leaves the good key alone


def test_looking_never_needs_a_key(on_sale):
    """Pages ask these by themselves (opening Events used to open the key dialog); changing something does need one."""
    assert licensing.allowed("/api/events/regroup", {"apply": False})
    assert licensing.allowed("/api/claude/cleanup", {}) and licensing.allowed("/api/ai/cleanup", {})
    assert licensing.allowed("/api/merge/look", {})
    assert licensing.allowed("/api/phones/wifi/stop", {})
    assert not licensing.allowed("/api/events/regroup", {"apply": True})
    assert not licensing.allowed("/api/claude/cleanup", {"apply": True})
    assert not licensing.allowed("/api/merge/start", {})
    assert not licensing.allowed("/api/events/regroup", ["apply"]) and not licensing.allowed("/api/events/regroup")


def test_admin_override_unlocks_until_keys_are_on_sale(data):
    st = licensing.status()
    assert st["level"] == "admin" and st["unlocked"] and not st["keys_on_sale"]
    assert st["override"] == "auto" and st["override_source"] == "default"
    assert licensing.allowed("/api/tags")
    # turned off: the Viewer, as a family without a key would see it
    licensing.set_override("off")
    st = licensing.status()
    assert st["level"] == "viewer" and not st["unlocked"]
    assert not licensing.allowed("/api/tags") and not licensing.allowed("/api/something-new")
    assert licensing.allowed("/api/open") and licensing.allowed("/api/jobs/scan/pause")
    assert licensing.allowed("/api/licence/override")
    licensing.set_override("auto")
    assert licensing.status()["unlocked"]
    with pytest.raises(ValueError):
        licensing.set_override("on")  # the page can never unlock for good


def test_keys_on_sale_need_a_key(on_sale):
    st = licensing.status()
    assert st["keys_on_sale"] and st["level"] == "viewer"  # "auto" stops unlocking once a public key is built in
    with pytest.raises(ValueError):
        licensing.save_key("hello")
    with pytest.raises(ValueError):
        licensing.save_key(site_licence.make_key("33" * 32, CLAIMS))
    st = licensing.save_key(key())
    assert st["level"] == "licensed" and st["key"]["tier"] == "family" and st["key"]["email"] == "ann@example.com"
    assert licensing.allowed("/api/tags")
    assert paths.settings()["licence_key"].startswith("KS1.")
    assert licensing.remove_key()["level"] == "viewer"


def test_work_the_app_starts_by_itself_needs_a_key_too(on_sale, drive, tmp_path):
    """AI tag files are picked up when a drive opens and every few minutes, without a request the lock could see."""
    from familyphotos import claude_tags
    from familyphotos.catalog import Library

    root = tmp_path / "photos"
    lib = Library.create(str(root), str(root / "_PhotoLibrary"), "Test", "vol", "drive")
    folder = root / "_PhotoLibrary" / "claude-tags"
    folder.mkdir(exist_ok=True)
    (folder / "one.json").write_text(json.dumps({"version": 1, "photos": []}))
    waiting = lambda: not lib.conn().execute("SELECT COUNT(*) FROM imports").fetchone()[0]  # noqa: E731
    out = claude_tags.refresh(lib)
    assert "imported" not in out and "error" not in out and waiting() and not licensing.unlocked_for(lib)
    # the key on that drive, or this computer's, lets it in
    (root / "_PhotoLibrary" / licensing.DRIVE_FILE).write_text(json.dumps({"key": key()}))
    lib.product_key = None
    assert licensing.unlocked_for(lib) and claude_tags.refresh(lib)["imported"]["files"] == 1 and not waiting()
    lib.product_key = ""
    assert not licensing.unlocked_for(lib)
    paths.save_settings({"licence_key": key()})
    assert licensing.unlocked_for(lib)
    lib.close()


def test_settings_changed_by_hand_unlock_nothing(on_sale, monkeypatch):
    monkeypatch.setenv("KINSHELF_SITE_URL", "https://site.invalid")
    revoked = lambda url: {"revoked": [CLAIMS["id"]]}  # noqa: E731
    p, pl, sig = key().split(".")
    for made_up in ("KS1.unlocked", f"{p}.{pl}.{'A' * 86}", {"tier": "family"}, 1, site_licence.make_key("33" * 32, CLAIMS)):
        paths.save_settings({"licence_key": made_up, "licence_override": "on", "unlocked": True, "level": "licensed"})
        assert licensing.status()["level"] == "viewer" and not licensing.allowed("/api/tags"), made_up
    # a refunded key can't be kept by saying the website was asked in the year 2100, or by breaking the list
    for saved in ({"ids": [], "checked": 4102444800}, {"ids": 5, "checked": "never"}, [], "x", {"checked": True}):
        paths.save_settings({"licence_key": key(), "licence_revoked": saved})
        assert licensing.status()["level"] == "licensed"
        assert licensing.refresh_revoked(fetch=revoked), saved
        assert licensing.status()["level"] == "viewer", saved


def test_prices_come_from_the_website(on_sale, monkeypatch):
    from kinshelf_web.config import TIERS_FILE
    monkeypatch.setattr(licensing, "_shop", {})
    asked = []

    def fetch(url):
        asked.append(url)
        return {"currency": "usd", **json.loads(TIERS_FILE.read_text("utf-8")), "sales_open": False}

    monkeypatch.setenv("KINSHELF_SITE_URL", "https://site.invalid")
    assert licensing.shop(lambda u: (_ for _ in ()).throw(OSError("offline"))) == {"open": None, "plans": []}
    out = licensing.shop(fetch)
    assert out["open"] is False and [p["id"] for p in out["plans"]] == ["personal", "family"]
    assert all(p["price"].startswith("$") and not p["price"].endswith(".00") for p in out["plans"])
    assert licensing.shop(fetch) == out and asked == ["https://site.invalid/api/tiers"]  # not asked again for an hour


def test_the_buyers_email_unlocks_once_they_say_yes(on_sale, monkeypatch):
    monkeypatch.setenv("KINSHELF_SITE_URL", "https://site.invalid")
    monkeypatch.setattr(licensing, "_asking", None)
    answer, sent = {"state": "waiting"}, []

    def post(path, body):
        sent.append((path, body))
        return {"ask": "secret", "code": "47", "wait": 1800} if path.endswith("/ask") else answer

    assert licensing.ask_status(post) == {"state": "none"} and not sent
    out = licensing.ask_buyer(" ann@example.com ", "kid@example.com", post)
    assert out["email"] and "ask" not in out  # the secret stays out of the page
    assert sent[0][1] == {"email": "ann@example.com", "mine": "kid@example.com", "computer": licensing.computer_id()}
    assert licensing.ask_status(post)["state"] == "waiting" and licensing.status()["level"] == "viewer"
    offline = lambda p, b: (_ for _ in ()).throw(ValueError("offline"))  # noqa: E731
    assert licensing.ask_status(offline)["state"] == "waiting"
    answer = {"state": "yes", "key": key()}
    assert licensing.ask_status(post)["licence"]["level"] == "licensed" and licensing.allowed("/api/tags")
    assert licensing.ask_status(post) == {"state": "none"}
    # an answer with a made-up key unlocks nothing; no, and no answer in time, end it
    licensing.remove_key()
    licensing.ask_buyer("ann@example.com", "", post)
    answer = {"state": "yes", "key": site_licence.make_key("33" * 32, CLAIMS)}
    with pytest.raises(ValueError, match="doesn't work"):
        licensing.ask_status(post)
    assert licensing.status()["level"] == "viewer"
    licensing.ask_buyer("ann@example.com", "", post)
    answer = {"state": "no"}
    assert licensing.ask_status(post)["state"] == "no" and licensing.ask_status(post)["state"] == "none"
    licensing.ask_buyer("ann@example.com", "", post)
    monkeypatch.setattr(licensing.time, "time", lambda now=licensing.time.time(): now + 3600)
    assert licensing.ask_status(post)["state"] == "over"
    with pytest.raises(ValueError, match="Type the email"):
        licensing.ask_buyer(" ", "", post)


def test_one_key_for_every_drive(on_sale, monkeypatch, tmp_path):
    """A relative with a key, and a new drive with other photos: unlocked already on their computer; on another
    computer their own email brings the same key and never uses up another family key. A third computer replaces one
    of the two, which goes back to the free version when it next asks."""
    from familyphotos.catalog import Library
    from kinshelf_web.app import App, Request
    from kinshelf_web.config import TIERS_FILE, Settings, load_tiers

    def drive(name):
        root = tmp_path / name
        root.mkdir()
        lib = Library.create(str(root), str(root / "_PhotoLibrary"), name, name, "drive")
        monkeypatch.setattr(licensing, "open_library", lambda: lib)

    opened = tmp_path / "tiers.json"
    opened.write_text(json.dumps({**json.loads(TIERS_FILE.read_text("utf-8")), "sales_open": True}), "utf-8")
    site = App(Settings(licence_key=PRIVATE, tiers=load_tiers(opened)))
    monkeypatch.setattr(site.store, "once_every", lambda *a: True)

    def post(path, body, token=""):
        status, _, out = site.handle(Request("POST", path, {}, {"Authorization": "Bearer " + token}, json.dumps(body).encode()))
        assert status == 200, out
        return json.loads(out)

    def signed_in(email):
        return post("/api/session", {"link": site._link(site.store.get_user(email))})["token"]

    post("/api/mock/complete", {"session": post("/api/checkout", {"tier": "family", "email": "ann@example.com"})["session"]})
    post("/api/invites", {"email": "dad@example.com"}, signed_in("ann@example.com"))
    dads = site.store.get_user("dad@example.com")["licences"][0]["key"]
    monkeypatch.setenv("KINSHELF_SITE_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(licensing, "_asking", None)
    monkeypatch.setattr(licensing, "_site_post", post)
    computers = []
    for n in range(3):
        other_computer()
        drive(f"drive{n}")
        assert licensing.status()["level"] == "viewer"
        licensing.ask_buyer("dad@example.com", post=post)
        at = site.store.get_user("dad@example.com")["unlock"]["at"]
        assert site.mail.sent[-1]["to"] == "dad@example.com"
        me = signed_in("dad@example.com")
        full = post_account(site, me)["asking"].get("full")
        assert [c["id"] for c in full or []] == (computers if n == 2 else [])
        post("/api/unlock/answer", {"yes": True, "at": at, **({"replace": computers[0]} if full else {})}, me)
        assert licensing.ask_status(post=post)["state"] == "yes"
        st = licensing.status()
        assert st["level"] == "licensed" and st["key_on_drive"] and st["key_on_computer"] and licensing.shown_key()["key"] == dads
        assert "KS1." not in json.dumps(st)
        computers.append(licensing.computer_id())
    drive("one more on the same computer")
    st = licensing.status()
    assert st["level"] == "licensed" and not st["key_on_drive"] and st["ask"] == "drive"
    assert site.store.get_user("ann@example.com")["members"] == ["dad@example.com"]
    # the first computer was replaced. Offline it carries on; once it hears back it's the free version, and says why
    paths.save_settings({"licence_key": dads, "computer_id": computers[0]})
    offline = lambda p, b: (_ for _ in ()).throw(ValueError("offline"))  # noqa: E731
    assert licensing.count_computer(dads, offline) is None and licensing.status()["level"] == "licensed"
    assert licensing.count_computer(dads) is False
    st = licensing.status()
    assert st["level"] == "viewer" and "already used on 2 computers" in st["key_problem"] and not licensing.allowed("/api/tags")
    with pytest.raises(ValueError, match="already used on 2 computers"):
        licensing.save_key(dads)
    # room made on the keys page: noticed without doing anything here
    post("/api/computers/remove", {"key": site.store.get_user("dad@example.com")["licences"][0]["id"], "computer": computers[1]},
         signed_in("dad@example.com"))
    assert licensing.count_computer(dads) is True and licensing.allowed("/api/tags")


def post_account(site, token):
    from kinshelf_web.app import Request
    return json.loads(site.handle(Request("GET", "/api/account", {}, {"Authorization": "Bearer " + token}, b""))[2])


def test_only_changing_something_counts_a_computer(on_sale, monkeypatch):
    monkeypatch.setenv("KINSHELF_SITE_URL", "https://site.invalid")
    paths.save_settings({"licence_key": key()})
    asked, done = [], threading.Event()

    def post(path, body):
        asked.append((path, body))
        done.set()
        return {"ok": True}
    monkeypatch.setattr(licensing, "_site_post", post)
    monkeypatch.setattr(licensing, "_counting", {})
    assert licensing.allowed("/api/scan") and licensing.status()["unlocked"] and not asked
    assert licensing.allowed("/api/tags") and done.wait(5)
    assert asked == [("/api/licences/use", {"key": key(), "computer": licensing.computer_id()})]
    assert licensing.allowed("/api/tags") and len(asked) == 1  # once a week is enough


def test_env_override(on_sale, monkeypatch):
    monkeypatch.setenv("KINSHELF_LICENCE_OVERRIDE", "on")
    st = licensing.status()
    assert st["level"] == "admin" and not st["override_changeable"]
    # the released exe never honours "on", nor a stand-in public key
    monkeypatch.setattr(licensing.sys, "frozen", True, raising=False)
    assert licensing.override() == ("auto", "default")
    assert licensing.public_key() == ""


def test_revoked_keys(on_sale, monkeypatch):
    licensing.save_key(key())
    assert licensing.refresh_revoked() is False  # no website address: never goes online
    monkeypatch.setenv("KINSHELF_SITE_URL", "https://site.invalid/")
    asked = []

    def fetch(url):
        asked.append(url)
        return {"revoked": ["k7m2q9xd4b"]}

    assert licensing.refresh_revoked(fetch=fetch)
    assert asked == ["https://site.invalid/api/licences/revoked"]
    st = licensing.status()
    assert st["level"] == "viewer" and st["key"]["revoked"] and "no longer works" in st["key_problem"]
    with pytest.raises(ValueError, match="no longer works"):  # a dead key can't be saved again, over a good one
        licensing.save_key(key())
    assert licensing.refresh_revoked(fetch=fetch) is False  # once a week is enough
    # offline: the list stays as it was, and the key's own check still works
    assert licensing.refresh_revoked(force=True, fetch=lambda u: (_ for _ in ()).throw(OSError("offline")))
    assert licensing.status()["key"]["revoked"]


def test_buy_unlock_and_refund_from_the_shop_to_the_app(on_sale, monkeypatch, tmp_path):
    """The whole sale: Stripe says paid, the email arrives, the app takes the key; a refund locks the app again."""
    from kinshelf_web.app import App, Request
    from kinshelf_web.config import TIERS_FILE, Settings, load_tiers
    from kinshelf_web.mailer import Outbox
    from kinshelf_web.payments import StripePayments, sign_stripe
    opened = tmp_path / "tiers.json"
    opened.write_text(json.dumps({**json.loads(TIERS_FILE.read_text("utf-8")), "sales_open": True}), "utf-8")
    s = Settings(site_url="https://site.invalid", payments="stripe", session_key="s" * 40, licence_key=PRIVATE,
                 stripe_secret_key="rk_live_x", stripe_webhook_secret="whsec_x", origin_secret="cf",
                 support_email="help@example.com", orders_email="help@example.com", tiers=load_tiers(opened))
    pay = StripePayments(s, http=lambda *a, **k: {"id": "cs_1", "url": "https://checkout.stripe.com/c/pay/cs_1"})
    site = App(s, mailer=Outbox(), payments=pay)

    def call(method, path, body=b"", **headers):
        status, _, out = site.handle(Request(method, path, {}, {"x-origin-secret": "cf", **headers}, body))
        assert status == 200, out
        return json.loads(out)

    def stripe_says(kind, obj):
        body = json.dumps({"id": "evt", "type": kind, "livemode": True, "data": {"object": obj}}).encode()
        call("POST", "/api/stripe/webhook", body, **{"stripe-signature": sign_stripe(body, "whsec_x")})

    order = call("POST", "/api/checkout", json.dumps(
        {"tier": "family", "drive": "drive-2tb", "email": "ann@example.com"}).encode())["session"]
    assert not site.mail.sent  # nothing before the money
    stripe_says("checkout.session.completed", {
        "id": "cs_1", "mode": "payment", "payment_status": "paid", "client_reference_id": order, "payment_intent": "pi_1",
        "customer_details": {"email": "ann@example.com"},
        "shipping_details": {"name": "Ann", "address": {"line1": "1 Main St", "city": "Town", "country": "US"}}})
    sent = {m["subject"]: m for m in site.mail.sent}
    assert any("being set up" in x for x in sent) and any(x.startswith("Drive order to ship") for x in sent)

    assert licensing.status()["level"] == "viewer" and not licensing.allowed("/api/tags")
    st = licensing.save_key(sent["Your Hand-Down Drive Family key"]["text"])  # the whole email, pasted
    assert st["level"] == "licensed" and st["key"]["email"] == "ann@example.com" and licensing.allowed("/api/tags")

    monkeypatch.setenv("KINSHELF_SITE_URL", "https://site.invalid")
    fetch = lambda url: call("GET", url.removeprefix("https://site.invalid"))  # noqa: E731
    assert licensing.refresh_revoked(force=True, fetch=fetch) and licensing.status()["level"] == "licensed"
    stripe_says("charge.refunded", {"payment_intent": "pi_1", "amount": 26800, "amount_refunded": 26800, "refunded": True})
    assert any(m["subject"].startswith("DON'T SHIP") for m in site.mail.sent)
    assert licensing.refresh_revoked(force=True, fetch=fetch)
    assert licensing.status()["level"] == "viewer" and not licensing.allowed("/api/tags")


def test_key_saved_before_keys_go_on_sale(data):
    st = licensing.save_key(key())
    assert st["level"] == "admin" and st["has_key"] and "checked once" in st["key_problem"]


class Drive:
    """As much of an open library as keys need; a new one is the drive opened again."""

    def __init__(self, d, **info):
        self.lib_dir, self.info = str(d), info


@pytest.fixture()
def drive(on_sale, monkeypatch):
    folder = on_sale / "_PhotoLibrary"
    folder.mkdir()

    def plug(**info):
        lib = Drive(folder, **info)
        monkeypatch.setattr(licensing, "open_library", lambda: lib)
        return folder / licensing.DRIVE_FILE

    return plug


def other_computer():
    paths.save_settings({})


def test_key_travels_with_the_drive(drive):
    f = drive()
    assert licensing.status()["ask"] == "key"
    st = licensing.save_key(key())
    assert st["key_on_drive"] and st["ask"] is None and json.loads(f.read_text())["key"] == key()
    other_computer()
    drive()  # unplugged and plugged into another computer
    st = licensing.status()
    assert st["level"] == "licensed" and st["key_on_drive"] and licensing.allowed("/api/tags")
    # a key that stopped working here doesn't hide the drive's good one
    paths.save_settings({"licence_key": key(id="dead000001"), "licence_revoked": {"ids": ["dead000001"], "checked": 1}})
    assert licensing.status()["key"]["id"] == CLAIMS["id"]
    assert licensing.remove_key()["level"] == "viewer" and not f.exists()
    drive()
    assert not licensing.status()["has_key"]


def test_a_key_from_before_is_offered_to_the_drive(drive):
    paths.save_settings({"licence_key": key()})
    f = drive()
    assert licensing.status()["ask"] == "drive" and not f.exists()  # never put there without asking
    st = licensing.keep_on_drive()
    assert st["ask"] is None and st["key_on_drive"] and f.exists()


def test_drives_that_are_never_asked_about(drive):
    drive(cloned_from="x")
    licensing_handed, licensing.handed_down = licensing.handed_down, lambda: True
    try:
        assert licensing.status()["ask"] is None
    finally:
        licensing.handed_down = licensing_handed
    f = drive(stored_on="computer")
    st = licensing.save_key(key())
    assert st["level"] == "licensed" and not st["drive_open"] and not f.exists()


def test_a_drive_that_cannot_keep_the_key(drive):
    f = drive()
    f.mkdir()  # nothing can be written over it
    st = licensing.save_key(key())
    assert st["level"] == "licensed" and not st["key_on_drive"] and st["ask"] == "drive"
    with pytest.raises(ValueError, match="couldn't be saved on the drive"):
        licensing.keep_on_drive()


def test_a_damaged_key_file_is_no_key(drive):
    for text in ("", "[]", "{", '{"key": 5}'):
        drive().write_text(text)
        assert licensing.status()["level"] == "viewer"


def test_keys_work_before_they_are_needed(drive, monkeypatch):
    monkeypatch.setenv("KINSHELF_KEYS_REQUIRED", "0")
    monkeypatch.setenv("KINSHELF_SITE_URL", "https://site.invalid")
    drive()
    st = licensing.status()
    assert st["level"] == "admin" and st["ask"] == "key" and st["buy_url"] is None and licensing.allowed("/api/tags")
    with pytest.raises(ValueError):
        licensing.save_key(site_licence.make_key("33" * 32, CLAIMS))
    assert licensing.save_key(key())["level"] == "licensed"
    paths.save_settings({**paths.settings(), "licence_revoked": {"ids": [CLAIMS["id"]], "checked": 1}})
    st = licensing.status()
    assert st["level"] == "admin" and "no longer works" in st["key_problem"]


def test_released_app_needs_a_key(monkeypatch, tmp_path):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(licensing.sys, "frozen", True, raising=False)
    st = licensing.status()
    assert st["level"] == "viewer" and not st["unlocked"] and st["keys_on_sale"] and len(licensing.public_key()) == 64
    assert not licensing.allowed("/api/tags") and licensing.allowed("/api/clone/start")


# ---- over HTTP ----
@pytest.fixture()
def server(data):
    from familyphotos import server as srv_mod

    srv_mod.STATE.__init__()
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def call(base, path, body=None):
    req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Family-Photos": "1"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_http_viewer_lock(server, monkeypatch):
    assert call(server, "/api/licence")[1]["level"] == "admin"
    # unlocked: a POST reaches its handler (no library open, so it says so)
    assert call(server, "/api/tags", {"ids": []})[0] != 402
    assert call(server, "/api/licence/override", {"mode": "off"})[1]["level"] == "viewer"
    st, body = call(server, "/api/tags", {"ids": []})
    assert st == 402 and body["licence_needed"] and "product key" in body["error"]
    assert call(server, "/api/licence/override", {"mode": "on"})[0] == 400
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    assert call(server, "/api/licence/key", {"key": "nope"})[0] == 400
    st, body = call(server, "/api/licence/key", {"key": key()})
    assert st == 200 and body["level"] == "licensed"
    assert call(server, "/api/tags", {"ids": []})[0] != 402


# ---- in the browser ----
@pytest.fixture()
def page(tmp_path, monkeypatch, data):
    """The Manage page of a scanned drive, in a browser."""
    import os

    if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
        import playwright.sync_api as playwright
    else:
        playwright = pytest.importorskip("playwright.sync_api")
    from familyphotos import drives
    from familyphotos import server as srv_mod
    from familyphotos.catalog import Library

    from .sample_drive import build
    from .test_app import scan

    root = build(str(tmp_path / "drive"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", root)
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    d = drives.list_drives()[0]
    scan(Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive"))
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    try:
        with playwright.sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as e:
                if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                    raise
                pytest.skip(f"no browser: {e}")
            pg = browser.new_page(viewport={"width": 1280, "height": 800})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(url + "#/manage")
            pg.wait_for_selector(".tool-card")
            pg.errors = errors
            yield pg
            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()
        for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
            if job:
                job.stop.set()


def test_ui_key_page_and_prompt(page):
    page.click(".box-card[data-box=settings]")
    page.wait_for_function("(document.querySelector('[data-tool=licence] .tool-status') || {}).textContent === 'Everything unlocked'")
    page.click(".box-row[data-tool=licence]")
    page.wait_for_selector("text=this version works without a product key")
    # override off: the Viewer; anything that organizes asks for a key
    page.click(".licence-admin summary")
    page.click(".licence-admin input[type=checkbox]")
    page.wait_for_selector(".licence-viewer")
    page.evaluate("apiRaw('/api/tags', {ids: []}).catch(() => 0)")
    page.wait_for_selector(".modal.licence-needed")
    page.click(".modal.licence-needed button:has-text('Not now')")
    page.wait_for_selector(".modal.licence-needed", state="detached")
    # back on
    page.click(".licence-admin input[type=checkbox]")
    page.wait_for_selector(".licence-admin")
    page.wait_for_function("!document.querySelector('.licence-viewer')")
    assert licensing.status()["level"] == "admin"
    assert not page.errors


def test_ui_viewer_buys_and_unlocks(page, monkeypatch):
    """What someone without a key sees once keys are on sale: told once on Manage, no dialog for just looking, one
    dialog (no error note beside it) for a locked action, and a pasted key unlocks it."""
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    monkeypatch.setenv("KINSHELF_SITE_URL", "http://127.0.0.1:9")  # nothing there: offline
    page.reload()
    page.click(".modal.licence-ask button:has-text('Use the free version')")  # asked once when the app opens
    page.click(".viewer-note button:has-text('See what a key adds')")
    page.wait_for_selector(".unlock-page a[href$='/?ref=app#pricing']")  # offline: the page and the link, without prices
    page.wait_for_selector(".unlock-chip:has-text('extra cop')")  # what the app found on this very drive
    assert not page.locator(".unlock-plan").count()
    page.evaluate("openTab('manage')")
    open_tool(page, "events")  # looks for mixed-up events by itself: that's not organizing
    page.wait_for_selector("button:has-text('Name it')")
    page.wait_for_timeout(500)
    assert not page.locator(".modal").count()
    page.evaluate("guard(() => api('/api/tags', {ids: []}))")
    dlg = page.locator(".modal.licence-needed")
    dlg.wait_for()
    assert dlg.locator("a:has-text('Get a key')").get_attribute("href").endswith("/?ref=app#pricing")  # the first time too
    assert "on" not in (page.locator("#toast").get_attribute("class") or "").split()
    dlg.locator("summary:has-text('Paste the key instead')").click()
    dlg.locator("textarea").fill(key()[:-12])
    dlg.get_by_role("button", name="Save key", exact=True).click()
    dlg.locator(".licence-says:has-text('Part of the key is missing')").wait_for()
    dlg.locator("textarea").fill(key())
    dlg.get_by_role("button", name="Save key", exact=True).click()
    dlg.wait_for(state="detached")
    assert licensing.status()["level"] == "licensed"
    page.click("nav.tabs button:has-text('Manage')")
    page.wait_for_function("!document.querySelector('.viewer-note')")
    # the key page: no switch meant for the maker of the app, and removing asks first
    open_tool(page, "licence")
    page.wait_for_selector(".licence-licensed")
    assert not page.locator(".licence-admin").count()
    # the key itself stays off the page until it's asked for
    assert key() not in page.content()
    page.click("button:has-text('Show my key')")
    page.wait_for_selector(".licence-key-text:not([hidden])")
    assert page.inner_text(".licence-key-text") == key()
    page.click("button:has-text('Hide my key')")
    assert key() not in page.content()
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.click("button:has-text('Copy my key')")
    page.wait_for_selector("text=Copied")
    assert page.evaluate("navigator.clipboard.readText()") == key() and key() not in page.content()
    page.click("button:has-text('Remove key')")
    page.click(".modal button:has-text('Keep it')")
    assert licensing.status()["level"] == "licensed"
    page.click("button:has-text('Remove key')")
    page.click(".modal button:has-text('Remove key')")
    page.wait_for_selector(".licence-viewer")
    assert not page.errors


def test_ui_asks_for_the_key_once(page, monkeypatch, tmp_path):
    """Before keys are needed: the app asks when it opens, nothing is locked, and the drive remembers the key."""
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    monkeypatch.setenv("KINSHELF_KEYS_REQUIRED", "0")
    page.reload()
    dlg = page.locator(".modal.licence-ask")
    dlg.locator("text=This version works without one").wait_for()
    dlg.locator("button:has-text('Not now')").click()
    dlg.wait_for(state="detached")
    page.reload()
    dlg.locator("textarea").fill(key())
    dlg.locator("button:has-text('Save key')").click()
    dlg.wait_for(state="detached")
    kept = list((tmp_path / "drive").rglob(licensing.DRIVE_FILE))
    assert len(kept) == 1
    other_computer()
    page.reload()
    page.wait_for_function("LIC.status && LIC.status.level === 'licensed'")
    page.wait_for_timeout(500)
    assert not dlg.count()
    kept[0].unlink()  # a key only this computer has: offered to the drive
    paths.save_settings({"licence_key": key()})
    from familyphotos import server as srv_mod
    srv_mod.STATE.lib.product_key = None
    page.reload()
    dlg.locator("button:has-text('Keep it on the drive')").click()
    dlg.wait_for(state="detached")
    assert kept[0].exists()
    licensing.remove_key()
    page.reload()
    dlg.locator("button:has-text('ask again')").click()
    page.reload()
    page.wait_for_selector(".tool-card")
    page.wait_for_timeout(500)
    assert not dlg.count() and not page.errors


def test_ui_key_or_free_version(page, monkeypatch):
    """Once keys are needed the app asks for one or the free version each time it opens, whatever was pressed before
    keys were needed, and the top bar says it's the free version until there's a key."""
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    monkeypatch.setenv("KINSHELF_SITE_URL", "http://127.0.0.1:9")
    page.evaluate("PREF.set('keyAsk.' + S.lib.id, true)")  # "Don't ask again" from an earlier version
    dlg, badge = page.locator(".modal.licence-choice"), page.locator(".free-badge")
    for _ in range(2):
        page.reload()
        dlg.wait_for()
        assert not dlg.locator("button:has-text('ask again'), button:has-text('Not now')").count()
        page.mouse.click(5, 400)  # a stray click beside it is no answer
        assert dlg.count()
        dlg.locator("button:has-text('Use the free version')").click()
        dlg.wait_for(state="detached")
        assert badge.is_visible()
    page.reload()
    dlg.locator("summary:has-text('Paste the key instead')").click()
    dlg.locator("textarea").fill(site_licence.make_key("33" * 32, CLAIMS))
    dlg.get_by_role("button", name="Save key", exact=True).click()
    dlg.locator(".licence-says:has-text('This key doesn')").wait_for()
    assert licensing.status()["level"] == "viewer"
    dlg.locator("textarea").fill(key())
    dlg.get_by_role("button", name="Save key", exact=True).click()
    dlg.wait_for(state="detached")
    badge.wait_for(state="hidden")
    page.reload()
    page.wait_for_function("LIC.status && LIC.status.level === 'licensed'")
    page.wait_for_timeout(500)
    assert not dlg.count() and not badge.is_visible() and not page.errors


def test_ui_unlock_with_the_buyers_email(page, monkeypatch, tmp_path):
    """The whole way against the real website code: a relative asks, the buyer approves on the keys page, the app unlocks."""
    from kinshelf_web.app import App, Request
    from kinshelf_web.config import TIERS_FILE, Settings, load_tiers
    opened = tmp_path / "tiers.json"
    opened.write_text(json.dumps({**json.loads(TIERS_FILE.read_text("utf-8")), "sales_open": True}), "utf-8")
    site = App(Settings(licence_key=PRIVATE, tiers=load_tiers(opened)))

    def post(path, body, token=""):
        status, _, out = site.handle(Request("POST", path, {}, {"Authorization": "Bearer " + token}, json.dumps(body).encode()))
        out = json.loads(out)
        if status != 200:
            raise ValueError(out["error"])
        return out

    order = post("/api/checkout", {"tier": "family", "email": "ann@example.com"})["session"]
    post("/api/mock/complete", {"session": order})
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    monkeypatch.setenv("KINSHELF_SITE_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(licensing, "_site_post", post)
    monkeypatch.setattr(licensing, "_asking", None)
    page.reload()
    dlg = page.locator(".modal.licence-choice")
    dlg.locator(".uw-buyer").fill("ann@gmial.com")
    dlg.locator("button[type=submit]").click()
    dlg.locator(".licence-says:has-text('Did you mean ann@gmail.com')").wait_for()
    dlg.locator(".uw-buyer").fill("ann@example.com")
    dlg.locator(".uw-relative").check()
    dlg.locator(".uw-mine").fill("kid@example.com")
    dlg.locator("button[type=submit]").click()
    dlg.locator(".uw-waiting:has-text('Ask them to check their email')").wait_for()
    at = site.store.get_user("ann@example.com")["unlock"]["at"]
    mail = site.mail.sent[-1]
    assert mail["to"] == "ann@example.com" and "kid@example.com" in mail["text"]
    assert licensing.status()["level"] == "viewer"
    page.reload()  # opened again while waiting: it carries on
    dlg.locator(".uw-waiting:has-text('ann@example.com')").wait_for()
    token = post("/api/session", {"link": mail["text"].split("#link=")[1].split()[0]})["token"]
    post("/api/unlock/answer", {"yes": True, "at": at}, token)
    dlg.wait_for(state="detached", timeout=15000)
    st = licensing.status()
    assert st["level"] == "licensed" and st["key"]["email"] == "kid@example.com" and st["key"]["by"] == "ann@example.com"
    assert not page.errors


def test_ui_the_locked_app_keeps_what_was_typed(page, monkeypatch):
    """Saying no to the key question loses nothing: a name on a group of faces, a name on a face in the photo, a birth
    date and a story are all still there, and go through once a key is pasted."""
    from familyphotos import server as srv_mod

    from .test_faces import run_faces

    lib = srv_mod.STATE.lib
    run_faces(lib)
    monkeypatch.setattr(licensing, "FREE_NAMES", 0)  # every free name is used
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    monkeypatch.setenv("KINSHELF_SITE_URL", "http://127.0.0.1:9")
    page.reload()
    page.click(".modal.licence-ask button:has-text('Use the free version')")
    dlg = page.locator(".modal.licence-needed")

    def not_now():
        dlg.wait_for()
        assert "writing stories" in dlg.inner_text() and dlg.locator("a:has-text('Get a key')").count()
        dlg.locator("button:has-text('Not now')").click()
        dlg.wait_for(state="detached")
        page.wait_for_function("!SAVES.total")  # the page has drawn itself again

    page.evaluate("openTab('people')")
    group = page.locator(".facegroup").first
    group.locator("input").fill("Grandma Jo")
    group.locator("input").press("Enter")
    not_now()
    assert group.locator("input").input_value() == "Grandma Jo"
    birth = page.locator("tr[data-person=Alex] input").nth(1)
    birth.fill("July 4 1950")
    birth.press("Enter")
    not_now()
    assert birth.input_value() == "July 4 1950"
    page.wait_for_selector(".save-state:has-text('Not saved')")

    pid = lib.conn().execute("SELECT id FROM photos WHERE path LIKE '%IMG_20090704%'").fetchone()[0]
    page.evaluate(f"openFacePhoto({pid})")
    face = page.locator(".vface input")
    face.fill("Uncle Bob")
    face.press("Enter")
    not_now()
    assert face.input_value() == "Uncle Bob"
    page.click(".viewer button:has-text('Add a story')")
    story = page.locator(".modal textarea").first
    story.fill("We drove all night.")
    page.mouse.click(5, 5)  # a stray click beside the box
    page.click(".modal button:text-is('Save')")
    not_now()
    assert story.input_value() == "We drove all night."
    page.click(".modal button:text-is('Save')")
    dlg.locator("summary:has-text('Paste the key instead')").click()
    dlg.locator("textarea").fill(key())
    dlg.get_by_role("button", name="Save key", exact=True).click()
    dlg.wait_for(state="detached")
    page.click(".modal button:text-is('Save')")
    page.wait_for_selector(".vstories:has-text('We drove all night.')")
    face.press("Enter")
    page.wait_for_selector(".vface b:has-text('Uncle Bob')")
    page.click(".viewer .vclose")
    birth.press("Enter")
    page.wait_for_selector(".save-state:has-text('Saved')")
    assert lib.conn().execute("SELECT birth_date FROM people WHERE name='Alex'").fetchone()[0] == "1950-07-04"
    assert not page.errors


def test_three_people_can_be_named_without_a_key(on_sale, tmp_path, monkeypatch):
    from familyphotos import faces
    from familyphotos.catalog import Library

    lib = Library.create(str(tmp_path), str(tmp_path / "lib"), "Test", "vol", "drive")
    c = lib.conn()
    faces.ensure_schema(c)
    for i in range(1, 8):
        c.execute("INSERT INTO photos(id, path, folder, filename, ext, status, kind) VALUES (?,?,'',?,'.jpg','ok','photo')", (i, f"{i}.jpg", f"{i}.jpg"))
        c.execute("INSERT INTO faces(id, photo_id) VALUES (?,?)", (i, i))
    c.commit()
    monkeypatch.setattr(licensing, "open_library", lambda: lib)

    def ask(what, ids, name=None):
        return licensing.allowed(f"/api/faces/{what}", {"face_ids": ids, **({"name": name} if name else {})})

    def is_now(fid, name, source="user"):
        c.execute("UPDATE faces SET person=?, person_source=? WHERE id=?", (name, source, fid))
        c.commit()

    assert licensing.allowed("/api/faces/scan", {}) and licensing.free_names() == {"limit": 3, "left": 3}
    assert ask("name", [1], "Mom and Dad")  # turned down later, as two people: it costs nothing
    for i, who in enumerate(["Mom", "Dad", "Jon"], 1):
        assert ask("name", [i], who)
        is_now(i, who)
    assert licensing.free_names()["left"] == 0
    assert not ask("name", [4], "Rose") and "given three names" in licensing.needed("/api/faces/name")
    assert ask("name", [4], "mom")  # more faces of the same three people
    assert ask("name", [3], "John")  # a typo put right doesn't use another place
    is_now(3, "John")
    assert not ask("name", [4], "Rose")
    # yes and no to the faces found for them, and nobody else's
    is_now(5, "Mom", "suggested")
    is_now(6, "Rose", "suggested")
    assert ask("confirm", [5]) and ask("not", [5]) and ask("not", [7])
    assert not ask("confirm", [5, 6]) and not ask("not", [6]) and not ask("confirm", [7])
    # setting aside a stranger or something that isn't a face
    for what in ("ignore", "unknown"):
        assert ask(what, [7]) and not ask(what, [6])
    # a typo put right on the People list, and only that
    def rename(old, new, **more):
        return licensing.allowed("/api/people", {"name": old, "rename_to": new, "birth_date": "", "aliases": "", **more})

    assert not rename("Rose", "Rosa") and not rename("Mom", "Mum", birth_date="1960") and not rename("Mom", "Mum", aliases="Ma")
    assert not rename("Mom", "Mum", merge=True) and not rename("Mom", "Mum", add=True)
    lib.set_person("Rose", None, "")
    assert not rename("Mom", "Rose")
    assert rename("Mom", "Mum")
    assert not ask("name", [4], "Rose")  # turned down after all, or saved: three are still taken
    is_now(1, "Mum")
    assert licensing.free_names()["left"] == 0 and not ask("name", [4], "Rose")
    # moving someone's only face to a name that's then turned down doesn't free a place either
    assert ask("name", [2], "Al and Bo") and not ask("name", [4], "Rose")
    for path in ("/api/people/merge", "/api/people/details", "/api/tags"):
        assert not licensing.allowed(path, {"face_ids": [1], "name": "Mom"})
    licensing.save_key(key())
    assert ask("name", [4], "Rose") and licensing.free_names() is None


def test_ui_the_free_viewer_names_three_people(page, monkeypatch):
    from familyphotos import server as srv_mod

    from .test_faces import run_faces

    lib = srv_mod.STATE.lib
    run_faces(lib)
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    page.reload()
    page.click(".modal.licence-ask button:has-text('Use the free version')")
    page.evaluate("openTab('people')")
    page.wait_for_selector(".free-names:has-text('name 3 family members or friends without a key')")
    group = page.locator(".facegroup").first
    group.locator("input").fill("Grandma Jo")
    group.locator("input").press("Enter")
    page.wait_for_selector("tr[data-person='Grandma Jo']")
    page.wait_for_selector(".free-names:has-text('name 2 more without')")
    # a typo put right in the list, and a stranger set aside: no key asked for, no name used up
    box = page.locator("tr[data-person='Grandma Jo'] input").first
    box.fill("Grandma Joan")
    box.press("Enter")
    page.wait_for_selector("tr[data-person='Grandma Joan']")
    page.wait_for_selector(".free-names:has-text('name 2 more without')")
    fid = lib.conn().execute("SELECT id FROM faces WHERE person IS NULL LIMIT 1").fetchone()[0]
    page.evaluate("id => apiRaw('/api/faces/unknown', {face_ids: [id]})", fid)
    assert not page.locator(".modal.licence-needed").count()
    monkeypatch.setattr(licensing, "FREE_NAMES", 1)
    page.evaluate("apiRaw('/api/faces/name', {face_ids: [99999], name: 'Rose'}).catch(() => 0)")
    page.wait_for_selector(".modal.licence-needed:has-text('A key lets you name everyone')")
    assert not page.errors


def test_ui_manage_never_scrolls_sideways(page):
    """Hidden ⓘ bubbles near the right edge made the Manage page wider than the window."""
    for w in (1280, 820):
        page.set_viewport_size({"width": w, "height": 700})
        tip = page.locator(".next-up h3 .info-tip")
        tip.hover()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_ui_a_key_on_two_other_computers_moves_with_one_button(page, monkeypatch):
    """The key is known, so nobody types an email: one button, then only what to do with the email is on the screen."""
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    monkeypatch.setenv("KINSHELF_SITE_URL", "http://127.0.0.1:9")
    asked = []

    def post(path, body):
        asked.append((path, body))
        return {"ask": "x", "code": "", "wait": 1800} if path == "/api/unlock/ask" else {"state": "waiting", "ok": False}
    monkeypatch.setattr(licensing, "_site_post", post)
    monkeypatch.setattr(licensing, "_asking", None)
    paths.save_settings({"licence_key": key()})
    assert licensing.count_computer(key()) is False
    page.reload()
    page.click(".modal.licence-choice button:has-text('Use the free version')")
    page.click(".viewer-note button:has-text('Move my key here')")
    page.wait_for_selector(".unlock-side .panel:first-child:has-text('Move your key here')")
    page.evaluate("apiRaw('/api/tags', {ids: []}).catch(() => 0)")
    dlg = page.locator(".modal.licence-needed")
    dlg.locator("text=already used on 2 computers").wait_for()
    assert not dlg.locator("input, a:has-text('Get a key')").count()
    dlg.locator("button:has-text('Email me a link')").click()
    dlg.locator(".uw-waiting:has-text('Replace')").wait_for()
    assert [b["email"] for p, b in asked if p == "/api/unlock/ask"] == ["ann@example.com"]
    assert not dlg.locator("text=already used on 2 computers").is_visible()
    # somebody else's key after all: the whole question, with a box for the email
    dlg.locator("button:has-text('Use a different key')").click()
    dlg.locator(".uw-buyer").wait_for()
    assert dlg.locator("a:has-text('Get a key')").count() and licensing.ask_status()["state"] == "none"
    assert not page.errors
