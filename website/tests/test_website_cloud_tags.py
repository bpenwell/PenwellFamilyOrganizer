"""Hand-Down Drive cloud (cloud_tags.py): photos are counted for a plan and given back when a try fails, every limit really stops it,
nothing about the family is logged, and nothing is sent without the project that keeps nothing."""
import base64
import io
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from kinshelf_web import ai_prompt, anthropic_api, cloud_tags, licence  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.bedrock import WORST, Bedrock, cost  # noqa: E402
from kinshelf_web.open_models import OpenModel  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402
from kinshelf_web.store import DynamoStore, FileStore  # noqa: E402

SIGNING = "44" * 32
ANN, KID = "ann@example.com", "kid@example.com"
SECRET = "Grandma Zelda"


class AI:
    """Stands in for Bedrock."""
    def __init__(self, spent=2000):
        self.spent, self.asked, self.fail, self.reply = spent, [], None, None

    def ask(self, ctx, images):
        self.asked.append((ctx, images))
        if self.fail:
            raise self.fail
        return self.reply or {"content": [{"type": "text", "text": json.dumps(ai_prompt.fake_answer(ctx, images))}]}, self.spent


def site(tier="personal", **settings):
    app = App(Settings(licence_key=SIGNING, payments="stripe", origin_secret="s3cret", **settings), payments=object(), mailer=object())
    app.cloud.ai = AI()
    app.cloud._speed_real, app.cloud._speed = app.cloud._speed, lambda key_id: None
    t = app._tier(tier)
    owner = app._new_user(ANN, "owner", tier=tier, invites_allowed=t["invites"], members=[])
    app.ann = app._issue(owner, t, "owner", order="ord_1")
    app.store.put_user(owner)
    return app


def call(app, key=None, n=2, path="/api/tag", method="POST", body=None, photos=None):
    if body is None:
        numbers = range(1, n + 1)
        body = {"context": {"event_id": 5, "mode": "event", "folder": SECRET, "start": "2005",
                            "photos": photos or [{"n": i, "path": f"{SECRET}/{i}.jpg"} for i in numbers]},
                "images": [{"n": i, "media_type": "image/jpeg", "data": "AAAA"} for i in numbers]}
    h = {"X-Origin-Secret": "s3cret", **({"Authorization": "Bearer " + key} if key else {})}
    status, _, out = app.handle(Request(method, path, {}, h, json.dumps(body).encode()))
    return status, json.loads(out)


def used(app, who=ANN):
    return app.store.counters("AIUSE#" + who, "TOTAL")


def test_photos_are_counted_for_the_plan():
    app = site()
    st, d = call(app, app.ann, path="/api/tag/left", body={})
    assert (st, d) == (200, {"open": True, "used": 0, "limit": 20000, "left": 20000})
    st, d = call(app, app.ann, n=12)
    assert st == 200 and (d["used"], d["left"]) == (12, 19988) and len(d["tags"]["photos"]) == 12
    assert used(app) == {"photos": 12, "micros": 2000}
    today = cloud_tags._day()
    assert app.store.counters("AICLOUD", today) == app.store.counters("AICLOUD", today[:7]) == {"photos": 12, "micros": 2000}


def test_a_family_shares_one_number(monkeypatch):
    app = site("family")
    kid = app._new_user(KID, "member", owner=ANN)
    key = app._issue(kid, app._tier("family"), "family", by=ANN)
    app.store.put_user(kid)
    assert call(app, app.ann, n=3)[1]["left"] == 39997
    assert call(app, key, n=4)[1]["left"] == 39993
    assert used(app)["photos"] == 7 and not used(app, KID)


def test_who_may_not():
    app = site()
    assert call(app)[0] == 401
    assert call(app, licence.make_key("55" * 32, {"id": "x", "tier": "personal", "email": ANN}))[0] == 401   # another site's key
    app._tier("personal")["ai_photos"] = 0
    assert call(app, app.ann)[0] == 403
    app._tier("personal")["ai_photos"] = 20000
    app.store.add_revoked(licence.read_key(app.public_key, app.ann)["id"])
    assert call(app, app.ann)[0] == 403 and not app.cloud.ai.asked


def test_the_photos_run_out_and_more_can_be_added():
    app = site()
    app._tier("personal")["ai_photos"] = 5
    assert call(app, app.ann, n=4)[1]["left"] == 1
    st, d = call(app, app.ann, n=2)
    assert st == 402 and "used up" in d["error"] and d["left"] == 1 and len(app.cloud.ai.asked) == 1
    app.store.count("AIUSE#" + ANN, "TOTAL", extra=10)
    assert call(app, app.ann, n=2)[1]["left"] == 9


def test_the_money_behind_the_photos():
    app = site()
    app.store.count("AIUSE#" + ANN, "TOTAL", micros=20000 * 250)   # $5, though photos are left
    st, d = call(app, app.ann)
    assert st == 402 and "reached its limit" in d["error"] and not app.cloud.ai.asked


@pytest.mark.parametrize("back, spent", [(0, 0), (1, 0)])
def test_the_day_and_the_month_have_a_limit(back, spent, capsys):
    app = site()
    day = cloud_tags._day()
    sk, cap = (day, 5) if not back else (day[:7], 25)
    app.store.count("AICLOUD", sk, micros=cap * 1_000_000)
    st, d = call(app, app.ann)
    assert st == 423 and "tomorrow" in d["error"] and not app.cloud.ai.asked and not used(app)
    assert "AI TAGS STOPPED" in capsys.readouterr().out   # the alarm in site_stack.py waits for these words


def test_too_fast():
    app = site()
    app.cloud._speed = app.cloud._speed_real
    got = [call(app, app.ann)[0] for _ in range(cloud_tags.A_MINUTE + 1)]
    if got[-1] == 200:   # a new minute began halfway
        got = [call(app, app.ann)[0] for _ in range(cloud_tags.A_MINUTE + 1)]
    assert got[0] == 200 and got[-1] == 429 and used(app)["photos"] < 2 * len(got) * 2


def test_off_for_everyone():
    app = site()
    app.store.put_counters("AICLOUD", "SWITCH", {"off": True})
    assert call(app, app.ann)[0] == 423
    assert call(app, app.ann, path="/api/tag/left", body={})[1]["open"] is False
    app.store.put_counters("AICLOUD", "SWITCH", {"off": False})
    assert call(app, app.ann)[0] == 200


def test_without_the_project_nothing_is_sent_or_made_up():
    app = site()
    app.cloud.ai = None
    assert call(app, app.ann)[0] == 423
    assert call(app, method="GET", path="/api/tag/check")[1] == {"open": False, "works": False, "asks": "", "model": "", "at": 0, "why": "NotSetUp"}


def test_a_failed_try_gives_the_photos_back_but_its_cost_counts(capsys):
    app = site()
    busy = ai_prompt.AIError("ThrottlingException", retry=True)
    busy.cost = 0
    app.cloud.ai.fail = busy
    assert call(app, app.ann)[0] == 429 and used(app) == {"photos": 0, "micros": 0}
    broken = ai_prompt.AIError("AccessDeniedException")
    broken.cost = 0
    app.cloud.ai.fail = broken
    assert call(app, app.ann)[0] == 503
    cut = ai_prompt.AIError("ReadTimeoutError", retry=True)
    cut.cost = WORST
    app.cloud.ai.fail = cut
    assert call(app, app.ann)[0] == 429 and used(app) == {"photos": 0, "micros": WORST}
    app.cloud.ai.fail = None
    app.cloud.ai.reply = {"stop_reason": "refusal", "content": [{"type": "text", "text": SECRET}]}
    st, d = call(app, app.ann)
    assert st == 422 and "declined" in d["error"] and used(app) == {"photos": 0, "micros": WORST + 2000}
    out = capsys.readouterr()
    assert "AccessDeniedException" in out.out and SECRET not in out.out + out.err   # never the family's data


def test_what_is_too_much():
    app = site()
    assert call(app, app.ann, n=13)[0] == 400
    big = [{"n": i, "path": "x" * 1000} for i in range(1, 200)]
    assert call(app, app.ann, photos=big)[0] == 413
    assert not app.cloud.ai.asked and not used(app)


def test_several_small_events_in_one_request():
    app = site()
    body = {"context": {"mode": "several", "events": [{"event_id": 7, "folder": "Lake"}, {"event_id": 9, "folder": "Farm"}],
                        "photos": [{"n": 1, "path": "Lake/a.jpg", "event_id": 7}, {"n": 2, "path": "Farm/b.jpg", "event_id": 9}]},
            "images": [{"n": n, "media_type": "image/jpeg", "data": "AAAA"} for n in (1, 2)]}
    st, d = call(app, app.ann, body=body)
    assert st == 200 and [e["event_id"] for e in d["tags"]["events"]] == [7, 9] and d["used"] == 2


def test_the_self_check_asks_once_in_a_while():
    app = site()
    assert call(app, method="GET", path="/api/tag/check")[1]["works"] is True
    assert call(app, method="GET", path="/api/tag/check")[1]["works"] is True and len(app.cloud.ai.asked) == 1
    assert base64.b64decode(cloud_tags.PICTURE).startswith(b"\xff\xd8")
    app.store.put_counters("AICLOUD", "CHECK", {"at": 0})
    app.store._once.clear()
    app.cloud.ai.fail = ai_prompt.AIError("AccessDeniedException")
    app.cloud.ai.fail.cost = 0
    d = call(app, method="GET", path="/api/tag/check")[1]
    assert d["works"] is False and d["why"] == "AccessDeniedException"


# ---- Bedrock itself ----
def test_what_goes_to_bedrock():
    class Client:
        def invoke_model(self, **kw):
            self.kw = kw
            return {"body": io.BytesIO(json.dumps({"usage": {"input_tokens": 6000, "output_tokens": 2500}, "content": []}).encode())}
    c = Client()
    answer, spent = Bedrock("us.anthropic.claude-haiku-5-5", "proj_1", client=c).ask(
        cloud_tags.CHECK, [{"n": 1, "media_type": "image/jpeg", "data": "AAAA"}])
    body = json.loads(c.kw["body"])
    assert c.kw["modelId"] == "us.anthropic.claude-haiku-5-5" and body["anthropic_version"] and "model" not in body and "fallbacks" not in body
    assert body["output_config"]["effort"] == "low" and body["max_tokens"] == 6000 and body["system"] == ai_prompt.SYSTEM
    assert spent == 660 + 1375   # about a fifth of a cent
    assert cost({"input_tokens": 200_000}) == 110_000


def test_when_bedrock_says_no():
    class No(Exception):
        def __init__(self, code):
            self.response = {"Error": {"Code": code}}

    class Client:
        def invoke_model(self, **kw):
            raise self.no
    c = Client()
    for no, retry, spent in ((No("AccessDeniedException"), False, 0), (No("ThrottlingException"), True, 0), (TimeoutError(), True, WORST)):
        c.no = no
        with pytest.raises(ai_prompt.AIError) as e:
            Bedrock("m", "proj_1", client=c).ask(cloud_tags.CHECK, [])
        assert (e.value.retry, e.value.cost) == (retry, spent)


def test_the_project_goes_along_for_real(monkeypatch):
    """Through the real boto3, up to the wire: the header is there and signed."""
    boto3 = pytest.importorskip("boto3")
    for k, v in (("AWS_ACCESS_KEY_ID", "a"), ("AWS_SECRET_ACCESS_KEY", "b"), ("AWS_DEFAULT_REGION", "us-east-2")):
        monkeypatch.setenv(k, v)
    assert boto3
    b, sent = Bedrock("us.anthropic.claude-haiku-5-5", "proj_1"), []

    def stop(request, **kw):
        sent.append(request)
        raise OSError("not in a test")
    b.client.meta.events.register("before-send.bedrock-runtime.InvokeModel", stop)
    with pytest.raises(ai_prompt.AIError) as e:
        b.ask(cloud_tags.CHECK, [])
    assert e.value.cost == WORST and e.value.retry
    h = {k.lower(): v.decode() if isinstance(v, bytes) else v for k, v in sent[0].headers.items()}
    assert h["x-amzn-bedrock-projectidentifier"] == "proj_1" and "projectidentifier" in h["authorization"].lower()


# ---- counting in both stores ----
def test_two_at_the_same_moment_never_pass_the_limit(tmp_path):
    s = FileStore(tmp_path / "store.json")
    got = []
    ts = [threading.Thread(target=lambda: got.append(s.reserve("AIUSE#a", "TOTAL", "photos", 4, 10, "micros", 5))) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(x for x in got if x) == [4, 8] and FileStore(tmp_path / "store.json").counters("AIUSE#a", "TOTAL") == {"photos": 8}


def test_the_words_dynamodb_gets():
    botocore = pytest.importorskip("botocore.exceptions")

    class Table:
        def update_item(self, **kw):
            self.kw = kw
            if kw.get("ConditionExpression") and kw["ExpressionAttributeValues"][":room"] < 5:
                raise botocore.ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
            return {"Attributes": {"photos": 7}}
    s = DynamoStore.__new__(DynamoStore)
    s.table = Table()
    assert s.count("AIUSE#a", "TOTAL", photos=2, micros=5) == {"photos": 7}
    assert s.table.kw["UpdateExpression"] == "ADD #photos :photos, #micros :micros"
    s.count("AIUSE#k", "MIN#1", expires=99, n=1)
    assert s.table.kw["UpdateExpression"] == "SET #expires = :expires ADD #n :n"
    assert s.reserve("AIUSE#a", "TOTAL", "photos", 2, 10, "micros", 5) == 7
    assert s.reserve("AIUSE#a", "TOTAL", "photos", 6, 10, "micros", 5) is None
    assert s.reserve("AIUSE#a", "TOTAL", "photos", 12, 10, "micros", 5) is None



# ---- straight to Anthropic ----
def test_one_setting_says_who_is_asked():
    def who(**kw):
        app = site()
        app.s.__dict__.update(kw)
        return cloud_tags.CloudTags(app).ai
    assert isinstance(who(ai_project="proj_1"), OpenModel) and who(ai_project="proj_1").project == "proj_1"
    assert isinstance(who(ai_project="proj_1", ai_model="us.anthropic.claude-haiku-5-5"), Bedrock)
    assert who(ai_project="") is None and who(ai_model="claude-haiku-5-5") is None   # without a project or a key nothing is sent


def test_a_key_for_anthropic_is_found_without_a_deploy(capsys, monkeypatch):
    kept, now = {}, [0]
    app = site()
    app.s.ai_model, app.s.ssm_prefix = "claude-haiku-5-5", "/p"
    app.cloud = cloud_tags.CloudTags(app)
    app.cloud._key = anthropic_api.KeyInSSM("/p", get=lambda name: kept.get(name, ""), clock=lambda: now[0])
    assert app.cloud.ai is None
    kept["/p/anthropic-api-key"] = " sk-ant-1\n"
    now[0] = 30
    assert app.cloud.ai is None                    # not asked for on every request
    now[0] = 61
    assert app.cloud.ai.key == "sk-ant-1"
    monkeypatch.setattr(anthropic_api.Anthropic, "ask", lambda self, ctx, images: AI().ask(ctx, images))
    said = app.cloud.check(None)
    assert said["asks"] == "anthropic" and said["model"] == "claude-haiku-5-5"
    app.cloud._key.get = lambda name: 1 / 0        # a look that fails keeps the one from before
    now[0] = 130
    assert app.cloud.ai.key == "sk-ant-1" and "sk-ant" not in capsys.readouterr().out


def test_what_goes_to_anthropic():
    sent = []

    def post(key, body, timeout):
        sent.append((key, body, timeout))
        return {"usage": {"input_tokens": 6000, "output_tokens": 2500}, "content": []}
    _, spent = anthropic_api.Anthropic("sk-ant-1", post=post).ask(cloud_tags.CHECK, [{"n": 1, "media_type": "image/jpeg", "data": "AAAA"}])
    key, body, timeout = sent[0]
    assert key == "sk-ant-1" and timeout < 60 and spent == 660 + 1375
    assert body["model"] == "claude-haiku-5-5" and body["system"] == ai_prompt.SYSTEM and body["output_config"]["effort"] == "low"


@pytest.mark.parametrize("no, why, retry, spent, alarm", [
    (ai_prompt.AIError("x", 429, retry=True), "Anthropic429", True, 0, False),
    (ai_prompt.AIError("x", 401), "Anthropic401", False, 0, True),
    (ai_prompt.AIError(ai_prompt._http_message(400, "your credit balance is too low"), 400), "NoCredit", False, 0, True),
    (ai_prompt.AIError("x", 0, retry=True), "NoConnection", True, WORST, False)])
def test_when_anthropic_says_no(no, why, retry, spent, alarm, capsys):
    def post(*a, **kw):
        raise no
    app = site()
    app.cloud.ai = anthropic_api.Anthropic("sk-ant-1", post=post)
    status, _ = call(app, app.ann)
    assert status == (429 if retry else 503) and used(app).get("photos") == 0 and used(app).get("micros", 0) == spent
    out = capsys.readouterr().out
    assert why in out and ("AI TAGS STOPPED" in out) is alarm and SECRET not in out and "sk-ant" not in out
