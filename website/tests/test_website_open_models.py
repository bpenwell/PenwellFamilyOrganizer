"""Other AI models on Bedrock (open_models.py, ai_compare.py): the same instructions go to all of them, and their answers are read the same way."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from kinshelf_web import ai_compare, ai_prompt  # noqa: E402
from kinshelf_web.open_models import PRICES, OpenModel  # noqa: E402

CTX = {"event_id": 1, "mode": "event", "folder": "A", "photos": [{"n": 1, "path": "A/1.jpg"}]}
IMAGES = [{"n": 1, "media_type": "image/jpeg", "data": "AAAA"}]
SAID = "Here it is:\n```json\n" + json.dumps(ai_prompt.fake_answer(CTX, IMAGES)) + "\n```"


def test_gemma_is_asked_on_mantle():
    sent = []

    def send(body):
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
