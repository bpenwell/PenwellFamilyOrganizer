"""Other AI models on Bedrock (open_models.py, ai_compare.py): the same instructions go to all of them, and their answers are read the same way."""
import io
import json
import sys
from pathlib import Path
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from kinshelf_web import ai_compare, ai_prompt  # noqa: E402
from kinshelf_web.bedrock import _error  # noqa: E402
from kinshelf_web.open_models import PRICES, OpenModel, fits  # noqa: E402

CTX = {"event_id": 1, "mode": "event", "folder": "A", "photos": [{"n": 1, "path": "A/1.jpg"}]}
IMAGES = [{"n": 1, "media_type": "image/jpeg", "data": "AAAA"}]
SAID = "Here it is:\n```json\n" + json.dumps(ai_prompt.fake_answer(CTX, IMAGES)) + "\n```"


def test_gemma_is_asked_on_mantle():
    sent = []

    def send(body, timeout):
        sent.append(body)
        return {"choices": [{"message": {"content": SAID}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5000, "completion_tokens": 1000}}
    answer, spent = OpenModel("google.gemma-4-31b", send=send).ask(CTX, IMAGES)
    system, user = sent[0]["messages"]
    assert system["content"] == ai_prompt.SYSTEM and "JSON schema" in user["content"][-1]["text"] and "fallbacks" not in sent[0]
    assert any(p.get("image_url", {}).get("url") == "data:image/jpeg;base64,AAAA" for p in user["content"])
    assert spent == 700 + 400 and ai_prompt.to_tag_file(ai_prompt.read_reply(answer), CTX)["photos"]


@pytest.mark.parametrize("model", [m for m in PRICES if not m.startswith("google.")])
def test_the_others_are_asked_with_converse(model):
    class Client:
        def __call__(self, timeout):
            return self

        def converse(self, **kw):
            self.kw = kw
            return {"output": {"message": {"content": [{"reasoningContent": {}}, {"text": SAID}]}}, "stopReason": "end_turn",
                    "usage": {"inputTokens": 5000, "outputTokens": 1000}}
    c = Client()
    answer, spent = OpenModel(model, region="us-east-2", client=c).ask(CTX, IMAGES)
    assert c.kw["modelId"] == model and c.kw["system"] == [{"text": ai_prompt.SYSTEM}] and spent > 0
    assert any(p.get("image", {}).get("source") == {"bytes": b"\0\0\0"} for p in c.kw["messages"][0]["content"])
    assert ai_prompt.read_reply(answer)["photos"]


def test_the_comparison_says_what_each_one_saw_and_never_breaks_a_deploy():
    def ask(ctx, images):
        return {"content": [{"type": "text", "text": json.dumps(ai_prompt.fake_answer(ctx, images))}],
                "usage": {"input_tokens": 9, "output_tokens": 8}}, 1500
    said = ai_compare.compare("m", ask=ask, photo=lambda n: "AAAA")
    assert "9 in, 8 out, $0.0015" in said and "| 12: " in said and len(said) <= ai_compare.ROOM

    def no(ctx, images):
        raise ai_prompt.AIError("AccessDeniedException: arn:aws:sts::123456789012:assumed-role/x is not allowed")
    said = ai_compare.compare("m", ask=no, photo=lambda n: "AAAA")
    assert said.startswith("NO ANSWER") and "123456789012" not in said
    assert "NOT READABLE" in ai_compare.compare("m", photo=lambda n: "AAAA", ask=lambda c, i: (
        {"content": [{"type": "text", "text": "a lovely day"}], "usage": {"input_tokens": 1, "output_tokens": 1}}, 1))


def reply(text, finish="stop"):
    return {"choices": [{"message": {"content": text}, "finish_reason": finish}], "usage": {"prompt_tokens": 5000, "completion_tokens": 1000}}


def test_an_answer_nobody_can_read_is_asked_for_once_more_when_there_is_time():
    for took, texts, asked, good in ((10, ["a lovely day", SAID], 2, True), (30, ["a lovely day", SAID], 1, False), (10, ["no", "no"], 2, False)):
        left, waits, schema, clock = list(texts), [], [], iter([0, took])
        m = OpenModel("google.gemma-4-31b", send=lambda body, timeout: waits.append(timeout) or schema.append("response_format" in body) or reply(left.pop(0)), clock=lambda: next(clock))
        answer, spent = m.ask(CTX, IMAGES)
        assert schema == [True, False][:asked]   # the second one is free to write as it likes
        assert len(waits) == asked and spent == 1100 * asked and fits(answer, CTX, IMAGES) is good and sum(waits[1:]) + took * (asked - 1) <= 52


def test_an_answer_with_words_of_its_own_is_no_answer():
    odd = {"content": [{"type": "text", "text": '{"pictures": [{"labels": ["beach"]}]}'}]}
    assert not fits(odd, CTX, IMAGES) and fits(odd, CTX, [])


def test_when_the_second_try_fails_the_first_one_is_still_paid_for():
    def send(body, timeout, n=[]):
        n.append(1)
        if len(n) == 1:
            return reply("no")
        raise _error("HTTP 429: busy", True, 0)
    with pytest.raises(ai_prompt.AIError) as e:
        OpenModel("google.gemma-4-31b", send=send, clock=lambda: 0).ask(CTX, IMAGES)
    assert e.value.cost == 1100 and e.value.retry


@pytest.mark.parametrize("no, status, retry, free", [
    (HTTPError("u", 403, "", {}, io.BytesIO(b"no")), 0, False, True), (HTTPError("u", 429, "", {}, io.BytesIO(b"slow")), 0, True, True),
    (HTTPError("u", 413, "", {}, io.BytesIO(b"big")), 413, False, True), (TimeoutError(), 0, True, False)])
def test_through_the_wire_with_our_project(monkeypatch, no, status, retry, free):
    pytest.importorskip("boto3")
    for k, v in (("AWS_ACCESS_KEY_ID", "a"), ("AWS_SECRET_ACCESS_KEY", "b"), ("AWS_DEFAULT_REGION", "us-east-2")):
        monkeypatch.setenv(k, v)
    sent = []

    def urlopen(req, timeout):
        sent.append(req)
        raise no
    monkeypatch.setattr("kinshelf_web.open_models.urllib.request.urlopen", urlopen)
    m = OpenModel("google.gemma-4-31b", "proj_1", region="us-east-2")
    with pytest.raises(ai_prompt.AIError) as e:
        m.ask(CTX, IMAGES)
    h = {k.lower(): v for k, v in sent[0].headers.items()}
    assert sent[0].full_url == "https://bedrock-mantle.us-east-2.api.aws/openai/v1/chat/completions"
    assert h["openai-project"] == "proj_1" and "openai-project" in h["authorization"] and "/bedrock-mantle/aws4_request" in h["authorization"]
    assert (e.value.status, e.value.retry, e.value.cost) == (status, retry, 0 if free else m.worst)


def test_taking_a_comparison_out_asks_nobody():
    event = {"RequestType": "Delete", "PhysicalResourceId": "x", "ResourceProperties": {"Model": "m", "Times": "4"}}
    assert ai_compare.handler(event, None) == {"PhysicalResourceId": "x"}


def test_asking_many_times_says_how_many_were_good():
    def ask(ctx, images):
        return {"content": [{"type": "text", "text": json.dumps(ai_prompt.fake_answer(ctx, images))}], "usage": {"input_tokens": 9, "output_tokens": 8}}, 1
    said = ai_compare.steady("google.gemma-4-31b", 3, ask=ask, photo=lambda n: "AAAA")
    assert said.count("3 of 3 good") == 3 and "several" in said and "12 events" in said
