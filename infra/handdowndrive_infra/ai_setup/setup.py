"""Gets Hand-Down Drive cloud's AI ready during a deploy: a Bedrock project that keeps nothing of what is sent through it, and the first
call to the model, which is what switches a model on for an AWS account.

Bedrock has two endpoints with projects of their own: bedrock-runtime (Claude and most others) and bedrock-mantle (Google's Gemma 4).
The model's name says which one is meant (`on_mantle`).

A project of our own, so the zero-retention setting never touches anything else in the account. It never fails the deploy, because the shop
is in the same stack: without a project the answer is an empty ProjectId, and then the website sends nothing (cloud_tags.py).
For Claude an hourly event tries the model again, because AWS can take from minutes to weeks to offer it to an account, and only this function may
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
MANTLE = "/v1/organization/projects"


def on_mantle(model):
    return model.startswith("google.")


class KeepsSomething(Exception):
    pass


def aws(method, host, path, body=None, headers=None):
    """One signed request to Bedrock -> its JSON."""
    import boto3
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    region = os.environ["AWS_REGION"]
    data = None if body is None else json.dumps(body).encode()
    mantle = host == "bedrock-mantle"
    req = AWSRequest(method=method, url=f"https://{host}.{region}.{'api.aws' if mantle else 'amazonaws.com'}{path}", data=data,
                     headers={"Content-Type": "application/json", **(headers or {})})
    SigV4Auth(boto3.Session().get_credentials(), "bedrock-mantle" if mantle else "bedrock", region).add_auth(req)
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


def find_or_make_on_mantle(call):
    """The same on bedrock-mantle, which answers like OpenAI's API."""
    found, after = None, ""
    while found is None:
        page = call("GET", "bedrock-mantle", MANTLE + "?limit=100" + ("&after=" + urllib.parse.quote(after, safe="") if after else ""))
        found = next((p["id"] for p in page.get("data") or [] if p.get("name") == NAME and p.get("status") != "archived"), None)
        after = page.get("last_id") if page.get("has_more") else ""
        if not after:
            break
    if not found:
        found = call("POST", "bedrock-mantle", MANTLE, {"name": NAME})["id"]
    for _ in range(2):
        got = call("GET", "bedrock-mantle", f"{MANTLE}/{found}")
        if (got.get("data_retention") or {}).get("mode") == "none":
            return found
        call("POST", "bedrock-mantle", f"{MANTLE}/{found}", {"data_retention": KEEP_NOTHING})
    raise KeepsSomething(f"the project doesn't say that it keeps nothing, only {sorted(got)} {got.get('data_retention')}")


def project_for(call, model):
    return find_or_make_on_mantle(call) if on_mantle(model) else find_or_make(call)


def first_call(call, project, model):
    """Says hello through the project. The first call ever can take AWS up to 15 minutes to allow; it goes on by itself."""
    if on_mantle(model):
        return call("POST", "bedrock-mantle", "/openai/v1/chat/completions", {
            "model": model, "max_tokens": 20, "messages": [{"role": "user", "content": "Say hello."}]}, {"OpenAI-Project": project})
    if "anthropic." not in model:
        return call("POST", "bedrock-runtime", f"/model/{urllib.parse.quote(model, safe='')}/converse", {
            "messages": [{"role": "user", "content": [{"text": "Say hello."}]}], "inferenceConfig": {"maxTokens": 20}},
            {"X-Amzn-Bedrock-ProjectIdentifier": project})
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
        first_call(call, project_for(call, model), model)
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
    # a project of the other endpoint is no use to this model
    same = on_mantle((event.get("OldResourceProperties") or {}).get("Model") or model) == on_mantle(model)
    try:
        project = project_for(call, model)
    except Exception as e:   # noqa: BLE001  the shop's deploy goes on; the one from before still works if there was one
        # not when Bedrock answered that it keeps something
        project = before if before.startswith("proj_") and not isinstance(e, KeepsSomething) and same else ""
        word = "no project: " + why(e)
    if project:
        for wait in (20, 40, 60, 0):   # AWS says up to 2 minutes, and that it can take 15
            try:
                first_call(call, project, model)
                word = "the model answers"
                break
            except Exception as e:   # noqa: BLE001
                word = "no answer yet: " + why(e)
                sleep(wait)
        if word != "the model answers" and not on_mantle(model):
            try:
                word += " | access: " + access(call, model)
            except Exception as e:   # noqa: BLE001
                word += " | access: " + why(e)
    print("AI SETUP:", word, flush=True)
    return {"PhysicalResourceId": project or (before if same else "") or "no-ai-project", "Data": {"ProjectId": project, "Says": says(word)}}
