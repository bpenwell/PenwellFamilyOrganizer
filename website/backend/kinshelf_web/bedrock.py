"""Claude Haiku on Amazon Bedrock for Hand-Down Drive cloud, called with the function's own AWS permission (no key). Asked when `aiModel` in
infra/cdk.json names it; at the moment that is Gemma 4 (open_models.py), because Bedrock doesn't offer Claude Haiku 5.5 to our account.

Every request goes through a Bedrock project of ours that keeps nothing: neither the previews nor the answers
(infra/handdowndrive_infra/ai_setup makes the project and checks that; without one nothing is sent). boto3 comes with Lambda.
"""
import json
import math

from . import ai_prompt
from .ai_prompt import AIError

VERSION = "bedrock-2023-05-31"
MAX_TOKENS = 6000        # 12 photos with 8 tags each, their events and a little thinking
TIMEOUT = 52             # CloudFront gives up on us after 60 seconds
# millionths of a dollar for a token: Haiku 5.5 kept in the US is $0.11 and $0.55 per million, five times that over 100,000 tokens
IN, OUT, LONG = 0.11, 0.55, 100_000
BUSY = {"ThrottlingException", "TooManyRequestsException", "ServiceUnavailableException", "InternalServerException",
        "ModelTimeoutException", "ModelNotReadyException", "ServiceQuotaExceededException"}


def cost(usage):
    """What one answer cost, in millionths of a dollar."""
    used = {k: int((usage or {}).get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
    n, out = sum(used.values()), int((usage or {}).get("output_tokens") or 0)
    return math.ceil((n * IN + out * OUT) * (5 if n > LONG else 1))


WORST = cost({"input_tokens": 20_000, "output_tokens": MAX_TOKENS})   # booked when we never hear what an answer cost


class Bedrock:
    def __init__(self, model, project, effort="low", client=None):
        self.model, self.project, self.effort = model, project, effort
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import boto3
            from botocore.config import Config
            c = boto3.client("bedrock-runtime", config=Config(read_timeout=TIMEOUT, connect_timeout=5, retries={"total_max_attempts": 1}))
            # as a header, because the boto3 in Lambda may be older than its projectIdentifier parameter
            c.meta.events.register("before-call.bedrock-runtime.InvokeModel", self._through_project)
            self._client = c
        return self._client

    def _through_project(self, params, **_):
        params["headers"]["X-Amzn-Bedrock-ProjectIdentifier"] = self.project

    def ask(self, ctx, images):
        """(the Messages API answer, what it cost). Raises AIError; its `cost` is what the failed try may have cost."""
        body = ai_prompt.build_request(ctx, images, model="claude-haiku-5-5", effort=self.effort, max_tokens=MAX_TOKENS)
        body.pop("model")
        body["anthropic_version"] = VERSION
        try:
            r = self.client.invoke_model(modelId=self.model, contentType="application/json", accept="application/json",
                                         body=json.dumps(body).encode())
            answer = json.loads(r["body"].read())
        except Exception as e:   # no botocore import, so this runs without it too (tests, dev_server.py)
            said = getattr(e, "response", None)
            if said:             # a ClientError: Bedrock said no, and that costs nothing
                code = said.get("Error", {}).get("Code") or "ClientError"
                raise _error(code, code in BUSY, 0) from e
            raise _error(type(e).__name__, True, WORST) from e   # cut off: it may have answered, and then it is on the bill
        return answer, cost(answer.get("usage"))


def _error(why, retry, spent):
    e = AIError(why, retry=retry)
    e.cost = spent
    return e
