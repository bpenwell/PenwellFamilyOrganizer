"""Gets Hand-Down Drive cloud's AI ready during a deploy: a Bedrock project that keeps nothing of what is sent through it, and the first
call to the model, which is what switches a model on for an AWS account.

A project of our own, so the zero-retention setting never touches anything else in the account. It never fails the deploy, because the shop
is in the same stack: without a project the answer is an empty ProjectId, and then the website sends nothing (cloud_tags.py).
An hourly event tries the model again, because AWS can take from minutes to weeks to offer it to an account, and only this function may
sign up for it. The website notices by itself (its self check tries again every minute somebody looks).
AWS is asked by address and not through boto3's own functions, because the boto3 in Lambda can be older than projects are.
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

NAME = "hand-down-drive-cloud"
KEEP_NOTHING = {"mode": "none"}


class KeepsSomething(Exception):
    pass


def aws(method, host, path, body=None, headers=None):
    """One signed request to Bedrock -> its JSON."""
    import boto3
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    region = os.environ["AWS_REGION"]
    data = None if body is None else json.dumps(body).encode()
    req = AWSRequest(method=method, url=f"https://{host}.{region}.amazonaws.com{path}", data=data,
                     headers={"Content-Type": "application/json", **(headers or {})})
    SigV4Auth(boto3.Session().get_credentials(), "bedrock", region).add_auth(req)
    with urllib.request.urlopen(urllib.request.Request(req.url, data=data, headers=dict(req.headers), method=method), timeout=50) as r:
        return json.loads(r.read() or b"{}")


def find_or_make(call):
    """Our project's id, once Bedrock itself says that it keeps nothing."""
    found, token = None, ""
    while found is None:
        page = call("GET", "bedrock", "/projects?maxResults=100" + ("&nextToken=" + urllib.parse.quote(token, safe="") if token else ""))
        found = next((p["id"] for p in page.get("projectSummaries") or [] if p.get("name") == NAME and p.get("status") != "archived"), None)
        token = page.get("nextToken")
        if not token:
            break
    if not found:
        found = call("POST", "bedrock", "/projects", {"name": NAME, "dataRetention": KEEP_NOTHING})["id"]
    for _ in range(2):
        if (call("GET", "bedrock", "/projects/" + found).get("dataRetention") or {}).get("mode") == "none":
            return found
        call("POST", "bedrock", "/projects/" + found, {"dataRetention": KEEP_NOTHING})
    raise KeepsSomething("the project doesn't say that it keeps nothing")


def first_call(call, project, model):
    """Says hello through the project. The first call ever can take AWS up to 15 minutes to allow; it goes on by itself."""
    call("POST", "bedrock-runtime", f"/model/{urllib.parse.quote(model, safe='')}/invoke", {
        "anthropic_version": "bedrock-2023-05-31", "max_tokens": 200, "output_config": {"effort": "low"},
        "messages": [{"role": "user", "content": "Say hello."}]}, {"X-Amzn-Bedrock-ProjectIdentifier": project})


def why(e):
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code} {e.headers.get('x-amzn-ErrorType', '')} {e.read(2000).decode('utf-8', 'replace')}"
    return f"{type(e).__name__}: {e}"


def says(text):
    """AWS's own words for the deploy's log, which is public: without the account, the project or a request's id."""
    text = re.sub(r"arn:aws[^\s\"',]*?:([\w-]+/)", r"\1", text)
    text = re.sub(r"\bproj_\w+", "proj_…", text)
    return re.sub(r"\d{12}|[0-9a-f]{8}-[0-9a-f-]{27}", "…", " ".join(text.split()))[:900]


def access(call, model):
    """Where AWS stands with switching the model on (agreementAvailability and the others), for the log."""
    got = call("GET", "bedrock", "/foundation-model-availability/" + urllib.parse.quote(model.removeprefix("us."), safe=""))
    return json.dumps({k: v for k, v in got.items() if k != "modelId"})


def try_again(model, call):
    try:
        first_call(call, find_or_make(call), model)
        word = "the model answers"
    except Exception as e:   # noqa: BLE001
        word = "no answer yet: " + why(e)
    print("AI SETUP:", word, flush=True)
    return says(word)


def handler(event, context, call=aws, sleep=time.sleep):
    if event.get("TryAgain"):   # the hourly one
        return try_again(event["TryAgain"], call)
    before = event.get("PhysicalResourceId") or ""
    if event["RequestType"] == "Delete":   # an empty project costs nothing, and archiving one is for good
        return {"PhysicalResourceId": before}
    model = event["ResourceProperties"]["Model"]
    try:
        project = find_or_make(call)
    except Exception as e:   # noqa: BLE001  the shop's deploy goes on; the one from before still works if there was one
        print("AI SETUP: no project:", why(e), flush=True)
        # not when Bedrock answered that it keeps something
        project = before if before.startswith("proj_") and not isinstance(e, KeepsSomething) else ""
    word = "no project"
    if project:
        for wait in (20, 40, 60, 0):   # AWS says up to 2 minutes, and that it can take 15
            try:
                first_call(call, project, model)
                word = "the model answers"
                break
            except Exception as e:   # noqa: BLE001
                word = "no answer yet: " + why(e)
                sleep(wait)
        if word != "the model answers":
            try:
                word += " | access: " + access(call, model)
            except Exception as e:   # noqa: BLE001
                word += " | access: " + why(e)
        print("AI SETUP:", word, flush=True)
    return {"PhysicalResourceId": project or before or "no-ai-project", "Data": {"ProjectId": project, "Says": says(word)}}
