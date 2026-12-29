"""The AI behind Hand-Down Drive cloud: Google's open model Gemma 4 on Amazon Bedrock, and others there that can look at photos
(docs/ai-tags.md, "Which AI"). Asked with the function's own AWS permission, through a Bedrock project of ours that keeps nothing
(infra/handdowndrive_infra/ai_setup). Claude on Bedrock is asked in bedrock.py.

Gemma is held to our JSON schema, which also makes it quicker and shorter (16 of 16 answers were good on December 29, 2026). The others have no
common way to promise that, so the schema goes along as text for all of them and the answer is read out of whatever comes back.
Most are asked with Converse on bedrock-runtime; Google's Gemma 4 is only on bedrock-mantle, which speaks OpenAI's Chat Completions.
"""
import base64
import json
import math
import os
import time
import urllib.error
import urllib.request

from . import ai_prompt
from .bedrock import BUSY, MAX_TOKENS, TIMEOUT, _error

# Bedrock's name -> dollars for a million tokens in and out (Ohio or the US profile, aws.amazon.com/bedrock/pricing, December 28, 2026)
PRICES = {
    "google.gemma-4-31b": (0.14, 0.40),
    "google.gemma-4-26b-a4b": (0.13, 0.40),
    "moonshotai.kimi-k2.5": (0.60, 3.00),
    "qwen.qwen3-vl-235b-a22b": (0.53, 2.66),
    "us.amazon.nova-2-lite-v1:0": (0.33, 2.75),
    "us.openai.gpt-6-luna": (0.11, 0.55),
    "us.anthropic.claude-haiku-4-5-20251001-v1:0": (1.10, 5.50),
}


def cost(model, tokens_in, tokens_out):
    """What one answer cost, in millionths of a dollar."""
    a, b = PRICES[model]
    return math.ceil(tokens_in * a + tokens_out * b)


MANTLE = "google."   # only on the bedrock-mantle endpoint
ONCE_MORE = 24   # seconds: an answer that came sooner and can't be read is asked for again, there is time for a second one


def _pieces(ctx, images):
    """(system, the pieces of the message): build_request's, with the schema as words at the end."""
    body = ai_prompt.build_request(ctx, images, model="", max_tokens=MAX_TOKENS)
    schema = body["output_config"]["format"]["schema"]
    ask = {"type": "text", "text": "Answer with one JSON object and nothing else, no code fence. It has to match this JSON schema:\n"
                                   + json.dumps(schema, separators=(",", ":"))}
    return body["system"], [*body["messages"][0]["content"], ask]


class OpenModel:
    def __init__(self, model, project="", region=None, send=None, client=None, strict=True, clock=time.monotonic):
        self.model, self.project, self.region = model, project, region or os.environ.get("AWS_REGION", "us-east-2")
        self.strict, self.clock = strict, clock        # strict: Bedrock is asked to hold the answer to our schema (Chat Completions only)
        self.worst = cost(model, 20_000, MAX_TOKENS)   # booked when we never hear what an answer cost
        self.send, self.client = send or self._send, client or self._client

    def ask(self, ctx, images):
        """(an answer in the shape of the Messages API, what it cost), like Bedrock.ask. A second try, not held to the schema, when the
        first can't be used."""
        began = self.clock()
        answer, spent = self.once(ctx, images)
        took = self.clock() - began
        if took > ONCE_MORE or fits(answer, ctx, images):
            return answer, spent
        try:
            answer, more = self.once(ctx, images, TIMEOUT - took, strict=False)
        except ai_prompt.AIError as e:
            e.cost += spent
            raise
        return answer, spent + more

    def once(self, ctx, images, timeout=TIMEOUT, strict=None):
        system, pieces = _pieces(ctx, images)
        if self.model.startswith(MANTLE):
            text, n_in, n_out, cut = self._chat(system, pieces, timeout, self.strict if strict is None else strict)
        else:
            text, n_in, n_out, cut = self._converse(system, pieces, timeout)
        return {"content": [{"type": "text", "text": text}], "stop_reason": "max_tokens" if cut else "end_turn",
                "usage": {"input_tokens": n_in, "output_tokens": n_out}}, cost(self.model, n_in, n_out)

    # ---- bedrock-runtime ----
    def _client(self, timeout):
        import boto3
        from botocore.config import Config
        c = boto3.client("bedrock-runtime", region_name=self.region, config=Config(
            read_timeout=timeout, connect_timeout=5, retries={"total_max_attempts": 1}))
        if self.project:
            c.meta.events.register("before-call.bedrock-runtime.Converse", lambda params, **_: params["headers"].update(
                {"X-Amzn-Bedrock-ProjectIdentifier": self.project}))
        return c

    def _converse(self, system, pieces, timeout):
        content = [{"text": p["text"]} if p["type"] == "text" else
                   {"image": {"format": p["source"]["media_type"].split("/")[1], "source": {"bytes": base64.b64decode(p["source"]["data"])}}}
                   for p in pieces]
        try:
            r = self.client(timeout).converse(modelId=self.model, system=[{"text": system}], messages=[{"role": "user", "content": content}],
                                              inferenceConfig={"maxTokens": MAX_TOKENS})
        except Exception as e:   # as in bedrock.py: an answer from Bedrock costs nothing, silence may have
            said = getattr(e, "response", None)
            if said:
                err = said.get("Error", {})
                raise _error(f"{err.get('Code')}: {err.get('Message')}", err.get("Code") in BUSY, 0) from e
            raise _error(type(e).__name__, True, self.worst) from e
        text = "".join(b.get("text", "") for b in r["output"]["message"]["content"])
        return text, r["usage"]["inputTokens"], r["usage"]["outputTokens"], r.get("stopReason") == "max_tokens"

    # ---- bedrock-mantle ----
    def _chat(self, system, pieces, timeout, strict):
        content = [p if p["type"] == "text" else
                   {"type": "image_url", "image_url": {"url": f"data:{p['source']['media_type']};base64,{p['source']['data']}"}} for p in pieces]
        body = {"model": self.model, "max_tokens": MAX_TOKENS, "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
        if strict:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "tags", "strict": True, "schema": json.loads(
                pieces[-1]["text"].split("\n", 1)[1])}}
        r = self.send(body, timeout)
        said = r["choices"][0]
        return said["message"].get("content") or "", r["usage"]["prompt_tokens"], r["usage"]["completion_tokens"], said.get("finish_reason") == "length"

    def _send(self, body, timeout):
        import boto3
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        url = f"https://bedrock-mantle.{self.region}.api.aws/openai/v1/chat/completions"
        data = json.dumps(body).encode()
        req = AWSRequest(method="POST", url=url, data=data, headers={
            "Content-Type": "application/json", **({"OpenAI-Project": self.project} if self.project else {})})
        SigV4Auth(boto3.Session().get_credentials(), "bedrock-mantle", self.region).add_auth(req)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=dict(req.headers), method="POST"), timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            no = _error(f"HTTP {e.code}: {' '.join(e.read(300).decode('utf-8', 'replace').split())}", e.code in (429, 500, 502, 503, 504), 0)
            no.status = 413 if e.code == 413 else 0   # too big to send together: the app skips these photos
            raise no from e
        except OSError as e:
            raise _error(type(e).__name__, True, self.worst) from e


def fits(answer, ctx, images):
    """Can it be read, and does it say something about a photo?"""
    try:
        return bool(ai_prompt.to_tag_file(ai_prompt.read_reply(answer), ctx)["photos"]) or not images
    except Exception:   # noqa: BLE001  whatever is wrong with it, a second answer may be right
        return False
