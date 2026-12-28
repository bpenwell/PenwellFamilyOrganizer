"""infra/deploy.py: settings, legal fill-ins and secrets, with a pretend AWS (no account needed)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deploy  # noqa: E402


def test_settings_round_trip(tmp_path):
    cdk_json = tmp_path / "cdk.json"
    cdk_json.write_text(json.dumps({"app": "x", "context": {"ssmPrefix": "/handdowndrive/", "domainName": ""}}))
    deploy.save_context({"domainName": "k.example"}, cdk_json)
    ctx = deploy.load_context(cdk_json)
    assert ctx["domainName"] == "k.example" and json.loads(cdk_json.read_text())["app"] == "x"
    assert deploy.prefix_of(ctx) == "/handdowndrive"


def test_fill_legal(tmp_path):
    for page in deploy.LEGAL_PAGES:
        (tmp_path / page).write_text('<p><span class="fill">[Business legal name]</span> '
                                     '<span class="fill">[support email]</span></p>')
    assert deploy.legal_blanks(tmp_path) == ["Business legal name", "support email"]
    changed = deploy.fill_legal({"Business legal name": "Acme LLC", "support email": "help@k.example"}, tmp_path)
    assert sorted(changed) == sorted(deploy.LEGAL_PAGES)
    assert (tmp_path / "terms.html").read_text() == '<p>Acme LLC <a href="mailto:help@k.example">help@k.example</a></p>'
    assert deploy.legal_blanks(tmp_path) == []


def test_real_legal_pages_have_only_known_blanks():
    assert set(deploy.legal_blanks()) <= {"Business legal name", "State", "support email"}


class FakeSSM:
    def __init__(self, have):
        self.have, self.put = dict(have), {}

    def get_parameters(self, Names, WithDecryption):
        return {"Parameters": [{"Name": n, "Value": self.have[n]} for n in Names if n in self.have]}

    def put_parameter(self, Name, Value, Type, Overwrite):
        assert Type == "SecureString"
        self.have[Name] = self.put[Name] = Value


class FakeSession:
    def __init__(self, ssm):
        self.ssm = ssm

    def client(self, name):
        return self.ssm


def test_missing_secrets_are_made_and_shown_once(monkeypatch, capsys):
    ssm = FakeSSM({"/handdowndrive/stripe-secret-key": "rk_test_x"})
    saved = deploy.ensure_secrets(FakeSession(ssm), "/handdowndrive")
    assert saved == ["session-key", "licence-signing-key", "stripe-webhook-secret"]
    assert len(ssm.put["/handdowndrive/session-key"]) == 64
    assert ssm.put["/handdowndrive/licence-signing-key"] in capsys.readouterr().out
    assert ssm.put["/handdowndrive/stripe-webhook-secret"] == deploy.PLACEHOLDER_WEBHOOK
    assert deploy.ensure_secrets(FakeSession(ssm), "/handdowndrive") == []   # safe to run again


def test_stripe_wiring_replaces_an_endpoint_whose_secret_is_unknown():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "website" / "tests"))
    from test_website_stripe_setup import FakeStripe
    s, url = FakeStripe(), "https://k.example/api/stripe/webhook"
    first = deploy.wire_stripe(s, url)
    again = deploy.wire_stripe(s, url)          # Stripe won't show the first secret again: a new endpoint
    assert first.startswith("whsec_") and again.startswith("whsec_") and first != again
    assert len(s.hooks) == 1 and set(s.products) == {"kinshelf_personal", "kinshelf_family", "handdown_drive_2tb"}


def test_ai_tags_off_on_and_more_photos():
    from kinshelf_web.store import MemoryStore
    store = MemoryStore()
    store.put_user({"email": "ann@example.com", "role": "owner"})
    deploy.ai_do(store, "off")
    assert "OFF" in deploy.ai_words(store)[0]
    deploy.ai_do(store, "on")
    store.count("AICLOUD", deploy.time.strftime("%Y-%m-%d", deploy.time.gmtime()), photos=1200, micros=340_000)
    words = deploy.ai_words(store, {"works": False, "why": "AccessDeniedException"})
    assert words[0].endswith("on") and "AccessDeniedException" in words[1] and words[2] == "Today: 1,200 photos, $0.34"
    deploy.ai_do(store, "add", " Ann@example.com ", 5000)
    assert store.counters("AIUSE#ann@example.com", "TOTAL") == {"extra": 5000}
    with pytest.raises(SystemExit):
        deploy.ai_do(store, "add", "nobody@example.com", 5000)


def test_key_mode():
    assert [deploy.key_mode(k) for k in ("rk_test_a", "sk_test_a", "rk_live_a", "sk_live_a", "pk_live_a", "")] == [
        "test", "test", "live", "live", "", ""]


def _run_stripe(monkeypatch, stored, setup_key, typed, tried=None):
    import stripe_setup
    ssm, wired = FakeSSM({"/handdowndrive/stripe-secret-key": stored}), []
    monkeypatch.setattr(deploy, "aws_session", lambda: FakeSession(ssm))
    monkeypatch.setattr(deploy, "stack_outputs", lambda s: {"StripeWebhookUrl": "https://k.example/api/stripe/webhook"})
    monkeypatch.setattr(deploy, "load_context", lambda: {})
    monkeypatch.setattr(deploy, "wire_stripe", lambda http, url: wired.append(url) or "whsec_new")
    monkeypatch.setattr(stripe_setup, "ask_secret_key", lambda: setup_key)
    monkeypatch.setattr(stripe_setup, "ensure_products", lambda http: [])
    monkeypatch.setattr(deploy, "try_checkouts", tried or (lambda key, site, ctx: None))
    monkeypatch.setattr(deploy.getpass, "getpass", lambda prompt: typed.pop(0))
    try:
        deploy.cmd_stripe(None)
    except SystemExit:
        pass
    return ssm.have, wired


def test_a_live_key_is_swapped_when_stripe_is_set_up_in_test_mode(monkeypatch):
    have, wired = _run_stripe(monkeypatch, "rk_live_old", "sk_test_a", ["sk_test_a"])
    assert have["/handdowndrive/stripe-secret-key"] == "sk_test_a" and wired
    assert have["/handdowndrive/stripe-webhook-secret"] == "whsec_new"


def test_mixed_modes_change_nothing(monkeypatch):
    have, wired = _run_stripe(monkeypatch, "rk_live_old", "sk_test_a", ["rk_live_again"])
    assert have == {"/handdowndrive/stripe-secret-key": "rk_live_old"} and not wired


def test_matching_modes_ask_for_no_second_key(monkeypatch):
    have, wired = _run_stripe(monkeypatch, "rk_test_site", "sk_test_a", [])
    assert have["/handdowndrive/stripe-secret-key"] == "rk_test_site" and wired


def test_the_sites_key_is_tried_before_it_is_saved(monkeypatch):
    tried = []

    def refuse(key, site, ctx):
        tried.append((key, site))
        deploy.die("Stripe said no")
    have, wired = _run_stripe(monkeypatch, "rk_test_old", "sk_live_a", ["rk_live_new"], tried=refuse)
    assert tried == [("rk_live_new", "https://k.example")]
    assert have == {"/handdowndrive/stripe-secret-key": "rk_test_old"} and not wired


def test_every_payment_page_is_opened_and_closed_unpaid(capsys):
    from kinshelf_web.payments import PaymentError
    calls = []

    def stripe(method, path, params=None, idempotency_key=None):
        calls.append((path, params))
        return {"id": f"cs_{len(calls)}", "url": "https://checkout.stripe.com/x"}
    deploy.try_checkouts("rk_live_x", "https://k.example", {"stripeAutomaticTax": True}, http=stripe)
    opened = [(p["metadata"]["tier"], p["metadata"]["drive"]) for path, p in calls if path == "/checkout/sessions"]
    assert opened == [("personal", ""), ("family", ""), ("personal", "drive-2tb"), ("family", "drive-2tb")]
    assert sum(path.endswith("/expire") for path, _ in calls) == len(opened)
    assert calls[0][1]["automatic_tax"] == {"enabled": True}

    def refuse(*a, **k):
        raise PaymentError("The provided key does not have the required permissions")
    with pytest.raises(SystemExit):
        deploy.try_checkouts("rk_live_x", "https://k.example", {}, http=refuse)
    assert "required permissions" in capsys.readouterr().out


def test_an_anthropic_key_is_checked_and_kept_as_a_secret():
    class SSM:
        def put_parameter(self, **kw):
            self.put = kw
    ssm = SSM()
    deploy.save_ai_key(ssm, "/handdowndrive", " sk-ant-abc ")
    assert ssm.put["Name"] == "/handdowndrive/anthropic-api-key" and ssm.put["Value"] == "sk-ant-abc" and ssm.put["Type"] == "SecureString"
    with pytest.raises(SystemExit):
        deploy.save_ai_key(ssm, "/handdowndrive", "nope")
