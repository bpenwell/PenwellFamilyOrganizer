"""Other AI models on Amazon Bedrock that can look at photos, asked the same thing as Claude (bedrock.py): docs/ai-tags.md, "Which AI".

They have no common way to promise an answer in our JSON, so the schema goes along as text and the answer is read out of whatever comes back.
Most are asked with Converse on bedrock-runtime; Google's Gemma 4 is only on bedrock-mantle, which speaks OpenAI's Chat Completions.
"""
import base64
import json
import math
import os
import urllib.error
import urllib.request

from . import ai_prompt
from .bedrock import BUSY, MAX_TOKENS, TIMEOUT, WORST, _error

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


def _pieces(ctx, images):
    """(system, the pieces of the message): build_request's, with the schema as words at the end."""
    body = ai_prompt.build_request(ctx, images, model="", max_tokens=MAX_TOKENS)
    schema = body["output_config"]["format"]["schema"]
    ask = {"type": "text", "text": "Answer with one JSON object and nothing else, no code fence. It has to match this JSON schema:\n"
                                   + json.dumps(schema, separators=(",", ":"))}
    return body["system"], [*body["messages"][0]["content"], ask]


class OpenModel:
    def __init__(self, model, region=None, send=None, client=None, timeout=TIMEOUT):
        self.model, self.region = model, region or os.environ.get("AWS_REGION", "us-east-2")
        self.send, self._client, self.timeout = send or self._send, client, timeout

    def ask(self, ctx, images):
        """(an answer in the shape of the Messages API, what it cost), like Bedrock.ask."""
        system, pieces = _pieces(ctx, images)
        text, n_in, n_out, cut = (self._chat if self.model.startswith("google.") else self._converse)(system, pieces)
        return {"content": [{"type": "text", "text": text}], "stop_reason": "max_tokens" if cut else "end_turn",
                "usage": {"input_tokens": n_in, "output_tokens": n_out}}, cost(self.model, n_in, n_out)

    # ---- bedrock-runtime ----
    def _converse(self, system, pieces):
        if self._client is None:
            import boto3
            from botocore.config import Config
            self._client = boto3.client("bedrock-runtime", region_name=self.region, config=Config(
                read_timeout=self.timeout, connect_timeout=5, retries={"total_max_attempts": 1}))
        content = [{"text": p["text"]} if p["type"] == "text" else
                   {"image": {"format": p["source"]["media_type"].split("/")[1], "source": {"bytes": base64.b64decode(p["source"]["data"])}}}
                   for p in pieces]
        try:
            r = self._client.converse(modelId=self.model, system=[{"text": system}], messages=[{"role": "user", "content": content}],
                                      inferenceConfig={"maxTokens": MAX_TOKENS})
        except Exception as e:   # as in bedrock.py: an answer from Bedrock costs nothing, silence may have
            said = getattr(e, "response", None)
            if said:
                err = said.get("Error", {})
                raise _error(f"{err.get('Code')}: {err.get('Message')}", err.get("Code") in BUSY, 0) from e
            raise _error(type(e).__name__, True, WORST) from e
        text = "".join(b.get("text", "") for b in r["output"]["message"]["content"])
        return text, r["usage"]["inputTokens"], r["usage"]["outputTokens"], r.get("stopReason") == "max_tokens"

    # ---- bedrock-mantle ----
    def _chat(self, system, pieces):
        content = [p if p["type"] == "text" else
                   {"type": "image_url", "image_url": {"url": f"data:{p['source']['media_type']};base64,{p['source']['data']}"}} for p in pieces]
        r = self.send({"model": self.model, "max_tokens": MAX_TOKENS,
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]})
        said = r["choices"][0]
        return said["message"].get("content") or "", r["usage"]["prompt_tokens"], r["usage"]["completion_tokens"], said.get("finish_reason") == "length"

    def _send(self, body):
        import boto3
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        url = f"https://bedrock-mantle.{self.region}.api.aws/openai/v1/chat/completions"
        data = json.dumps(body).encode()
        req = AWSRequest(method="POST", url=url, data=data, headers={"Content-Type": "application/json"})
        SigV4Auth(boto3.Session().get_credentials(), "bedrock-mantle", self.region).add_auth(req)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=dict(req.headers), method="POST"), timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise _error(f"HTTP {e.code}: {e.read(500).decode('utf-8', 'replace')}", e.code in (429, 500, 502, 503, 504), 0) from e
        except OSError as e:
            raise _error(type(e).__name__, True, WORST) from e
