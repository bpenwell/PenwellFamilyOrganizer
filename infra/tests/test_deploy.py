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
    assert len(s.hooks) == 1 and set(s.products) == {"kinshelf_personal", "kinshelf_family", "handdown_drive_2tb", "handdown_drive_5tb"}


def test_cloud_tagging_key_goes_to_ssm():
    ssm = FakeSSM({})
    deploy.save_ai_key(FakeSession(ssm), "/handdowndrive", " sk-ant-abc123 ")
    assert ssm.put == {"/handdowndrive/anthropic-api-key": "sk-ant-abc123"}
    with pytest.raises(SystemExit):
        deploy.save_ai_key(FakeSession(ssm), "/handdowndrive", "nope")
