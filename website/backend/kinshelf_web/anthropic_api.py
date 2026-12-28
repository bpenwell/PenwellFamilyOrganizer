"""The other way to the AI behind Hand-Down Drive cloud: straight to Anthropic, with a key of ours.

Used as soon as the SSM parameter <prefix>/anthropic-api-key holds one, instead of Amazon Bedrock (bedrock.py); take it away and Bedrock is asked
again. For an AWS account that Bedrock doesn't offer the model to. Anthropic may keep what it gets for up to 30 days, Bedrock keeps nothing:
the privacy page has to say the one that is used.
"""
import time

from . import ai_prompt
from .bedrock import MAX_TOKENS, TIMEOUT, WORST, _error, cost

MODEL = "claude-haiku-5-5"
LOOK_AGAIN = 60             # seconds until a copy of the function looks for a new or changed key


class Anthropic:
    def __init__(self, key, effort="low", post=ai_prompt.post_messages):
        self.key, self.effort, self.post = key, effort, post

    def ask(self, ctx, images):
        """(the Messages API answer, what it cost), like Bedrock.ask."""
        body = ai_prompt.build_request(ctx, images, model=MODEL, effort=self.effort, max_tokens=MAX_TOKENS)
        try:
            answer = self.post(self.key, body, timeout=TIMEOUT)
        except ai_prompt.AIError as e:
            if not e.status:   # cut off: it may have answered, and then it is on the bill
                raise _error("NoConnection", True, WORST) from e
            why = "NoCredit" if "out of credit" in str(e) else f"Anthropic{e.status}"
            if why in ("NoCredit", "Anthropic401", "Anthropic403"):
                print(f"AI TAGS STOPPED: Anthropic says {why} (infra/README.md, AI tags)", flush=True)   # sends the alarm email
            raise _error(why, e.retry, 0) from e
        return answer, cost(answer.get("usage"))   # Bedrock's prices, a tenth above Anthropic's own


class KeyInSSM:
    """The key, looked up again every minute, so saving one opens the service without a deploy."""
    def __init__(self, prefix, get=None, clock=time.monotonic):
        self.name, self.get, self.clock = f"{prefix}/anthropic-api-key", get or self._get, clock
        self.key, self.at = "", None

    @staticmethod
    def _get(name):
        import boto3
        found = boto3.client("ssm").get_parameters(Names=[name], WithDecryption=True).get("Parameters", [])
        return found[0]["Value"] if found else ""

    def __call__(self):
        if self.at is None or self.clock() - self.at > LOOK_AGAIN:
            self.at = self.clock()
            try:
                self.key = "".join(self.get(self.name).split())
            except Exception as e:   # noqa: BLE001  the one from before is still good
                print(f"cloud tagging: no look at the key ({type(e).__name__})", flush=True)
        return self.key if self.key.startswith("sk-ant-") else ""
