"""Mail to the domain's own addresses, sent on to the owner's inbox."""
import sys
from email import message_from_bytes, policy
from io import BytesIO
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "handdowndrive_infra" / "mailbox"))
import forward  # noqa: E402
import turn_on  # noqa: E402

BODY = b"\r\nHello,\r\nFrom: this line is part of the text\r\n\r\n--b\r\n\xff\xfe bytes\r\n"
MAIL = (b"Return-Path: <ann@example.com>\r\nDKIM-Signature: v=1;\r\n b=abc\r\nX-SES-CONFIGURATION-SET: theirs\r\n"
        b"From: =?utf-8?q?Ann_=C3=89?=\r\n <ann@example.com>\r\nTo: ben@handdowndrive.com\r\n"
        b"Subject: My\r\n drive\r\nContent-Type: text/plain\r\n" + BODY)


def read(raw):
    return message_from_bytes(raw, policy=policy.default)


def test_a_mail_goes_on_from_our_address_and_answers_go_to_the_sender():
    out = forward.rewrite(MAIL, "ben@handdowndrive.com")
    m = read(out)
    assert m["From"].addresses[0].addr_spec == "ben@handdowndrive.com" and "Ann \u00c9" in m["From"].addresses[0].display_name
    assert m["Reply-To"].addresses[0].addr_spec == "ann@example.com"
    assert m["To"] == "ben@handdowndrive.com" and m["Subject"] == "My drive"
    for gone in ("DKIM-Signature", "Return-Path", "X-SES-CONFIGURATION-SET"):
        assert m[gone] is None
    assert out.endswith(BODY)
    assert forward.rewrite(out, "ben@handdowndrive.com") is None   # never round in circles


def test_odd_mail_still_goes_on():
    assert read(forward.rewrite(MAIL, "ben@x.com", spam=True))["Subject"] == "[Spam?] My drive"
    own = MAIL.replace(b"To: ben", b"Reply-To: other@example.com\r\nTo: ben")
    assert read(forward.rewrite(own, "ben@x.com")).get_all("Reply-To") == ["other@example.com"]
    for raw in (b"", b"Subject: only this", b"\r\nno headers", b"From: \r\n\r\nx", MAIL.replace(b"\r\n", b"\n"),
                b"From: \"a\r\n b\" <x@example.com>\r\n\r\nx", b"From: " + b"long name " * 30 + b"<x@example.com>\r\n\r\nx"):
        assert read(forward.rewrite(raw, "ben@x.com"))["From"].addresses[0].addr_spec == "ben@x.com"


class Mail:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def get_object(self, Bucket, Key):
        assert (Bucket, Key) == ("b", "m1")
        return {"Body": BytesIO(MAIL)}

    def send_email(self, **kw):
        if self.fail:
            raise RuntimeError("throttled")
        self.sent.append(kw)


def event(virus="PASS"):
    return {"Records": [{"ses": {"mail": {"messageId": "m1"}, "receipt": {
        "recipients": ["Ben@handdowndrive.com"], "spamVerdict": {"status": "PASS"}, "virusVerdict": {"status": virus}}}}]}


def test_the_handler_sends_to_the_owner_only_and_says_when_it_cant(monkeypatch, capsys):
    monkeypatch.setenv("BUCKET", "b")
    monkeypatch.setenv("FORWARD_TO", "owner@example.com")
    aws = Mail()
    forward.handler(event(), None, aws, aws)
    forward.handler(event("FAIL"), None, aws, aws)
    [sent] = aws.sent
    assert sent["Destination"] == {"ToAddresses": ["owner@example.com"]} and sent["FromEmailAddress"] == "ben@handdowndrive.com"
    with pytest.raises(RuntimeError):   # Lambda tries again
        forward.handler(event(), None, aws, Mail(fail=True))
    said = capsys.readouterr().out
    assert "wasn't sent" in said and "@" not in said   # the alarm's words, nobody's address


class Rules:
    def __init__(self, active=None):
        self.active = active

    def describe_active_receipt_rule_set(self):
        return {"Metadata": {"Name": self.active}} if self.active else {}

    def set_active_receipt_rule_set(self, RuleSetName=None):
        self.active = RuleSetName


def test_turning_on_never_takes_the_place_of_another_products_mail():
    def run(ses, kind="Create"):
        turn_on.handler({"RequestType": kind, "ResourceProperties": {"RuleSet": "ours"}}, None, ses)
        return ses.active
    assert run(Rules()) == "ours" and run(Rules("ours"), "Update") == "ours" and run(Rules("ours"), "Delete") is None
    assert run(Rules("theirs"), "Delete") == "theirs"
    theirs = Rules("theirs")
    with pytest.raises(RuntimeError):
        run(theirs)
    assert theirs.active == "theirs"


def test_the_stack_receives_mail_only_when_told_where_it_goes():
    pytest.importorskip("aws_cdk")
    from test_site_stack import OURS, make
    make(**OURS).resource_count_is("AWS::SES::ReceiptRule", 0)
    t = make(mailbox=["ben", "hello"], forwardTo="owner@example.com", alertEmail="alerts@example.com", **OURS)
    [rule] = t.find_resources("AWS::SES::ReceiptRule").values()
    rule = rule["Properties"]["Rule"]
    assert rule["Recipients"] == ["ben@handdowndrive.com", "hello@handdowndrive.com"] and rule["ScanEnabled"] is True
    assert [next(iter(a)) for a in rule["Actions"]] == ["S3Action", "LambdaAction"]   # kept before it's sent on
    [mx] = [r for r in t.find_resources("AWS::Route53::RecordSet").values()
            if r["Properties"]["Type"] == "MX" and r["Properties"]["Name"] == "handdowndrive.com."]
    assert mx["Properties"]["ResourceRecords"] == ["10 inbound-smtp.us-east-2.amazonaws.com"]
    assert any(d.startswith("MailOn") for d in mx["DependsOn"])   # nobody writes to a mailbox that isn't on yet
    assert {f["Properties"]["MetricTransformations"][0]["MetricName"]
            for f in t.find_resources("AWS::Logs::MetricFilter").values()} == {"Trouble"}
    assert not any("example" in name.lower() for name in t.to_json()["Resources"])
    with pytest.raises(ValueError):
        make(mailbox=["ben"], forwardTo="ben@handdowndrive.com", **OURS)
