"""The deploy step that gets Hand-Down Drive cloud's AI ready: a project that keeps nothing, and never a failed deploy."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "handdowndrive_infra" / "ai_setup"))
import setup as ai_setup  # noqa: E402

MODEL = "us.anthropic.claude-haiku-5-5"


class Bedrock:
    def __init__(self, projects=(), mode="none", stuck=False, down=False, silent=False):
        self.projects = {p["id"]: p for p in projects}
        self.mode, self.stuck, self.down, self.silent, self.calls = mode, stuck, down, silent, []

    def __call__(self, method, host, path, body=None, headers=None):
        self.calls.append((method, host, path, body, headers))
        if self.down:
            raise OSError("no route")
        if host == "bedrock-runtime":
            if self.silent:
                raise OSError("AccessDenied for arn:aws:sts::123456789012:assumed-role/x on arn:aws:bedrock:us-east-2:123456789012:project/proj_new")
            return {"content": []}
        if path.startswith("/foundation-model-availability/"):
            return {"modelId": "x", "agreementAvailability": {"status": "PENDING"}}
        if path.startswith("/projects?"):
            return {"projectSummaries": list(self.projects.values())}
        if path == "/projects":
            self.projects["proj_new"] = {"id": "proj_new", "name": body["name"], "status": "active", "dataRetention": body["dataRetention"]}
            return self.projects["proj_new"]
        p = self.projects[path.rsplit("/", 1)[1]]
        if method == "POST" and not self.stuck:
            p["dataRetention"] = body["dataRetention"]
        return p


def run(aws, kind="Create", before=None):
    ev = {"RequestType": kind, "ResourceProperties": {"Model": MODEL}, **({"PhysicalResourceId": before} if before else {})}
    return ai_setup.handler(ev, None, call=aws, sleep=lambda s: None)


def test_it_makes_a_project_that_keeps_nothing_and_says_hello_through_it():
    aws = Bedrock([{"id": "proj_other", "name": "something else", "status": "active"}])
    assert run(aws) == {"PhysicalResourceId": "proj_new", "Data": {"ProjectId": "proj_new", "Says": "the model answers"}}
    made = next(c for c in aws.calls if c[2] == "/projects")
    assert made[3]["dataRetention"] == {"mode": "none"}
    hello = aws.calls[-1]
    assert hello[1] == "bedrock-runtime" and hello[4] == {"X-Amzn-Bedrock-ProjectIdentifier": "proj_new"}


def test_it_uses_the_one_from_before_and_puts_its_setting_right():
    aws = Bedrock([{"id": "proj_a", "name": ai_setup.NAME, "status": "active", "dataRetention": {"mode": "inherit"}}])
    assert run(aws, "Update", "proj_a")["Data"]["ProjectId"] == "proj_a"
    assert aws.projects["proj_a"]["dataRetention"] == {"mode": "none"}


def test_without_a_setting_that_sticks_there_is_no_project():
    aws = Bedrock([{"id": "proj_a", "name": ai_setup.NAME, "status": "active", "dataRetention": {"mode": "default"}}], stuck=True)
    assert run(aws)["Data"]["ProjectId"] == "" and run(aws, "Update", "proj_a")["Data"]["ProjectId"] == ""


def test_trouble_never_fails_the_deploy():
    assert run(Bedrock(down=True)) == {"PhysicalResourceId": "no-ai-project", "Data": {"ProjectId": "", "Says": "no project: OSError: no route"}}
    assert run(Bedrock(down=True), "Update", "proj_a")["Data"]["ProjectId"] == "proj_a"   # what worked keeps working
    assert run(Bedrock(silent=True))["Data"]["ProjectId"] == "proj_new"                   # the model is allowed a little later
    assert run(Bedrock(down=True), "Delete", "proj_a") == {"PhysicalResourceId": "proj_a"}


def test_the_public_deploy_log_says_why_without_naming_the_account():
    said = run(Bedrock(silent=True))["Data"]["Says"]
    assert "AccessDenied" in said and "PENDING" in said and "assumed-role/x" in said
    assert "123456789012" not in said and "proj_new" not in said and "arn:" not in said


def test_every_hour_it_tries_the_model_again_and_never_breaks():
    again = {"TryAgain": MODEL}
    aws = Bedrock([{"id": "proj_a", "name": ai_setup.NAME, "status": "active", "dataRetention": {"mode": "none"}}], silent=True)
    assert "no answer yet" in ai_setup.handler(again, None, call=aws)
    aws.silent = False
    assert ai_setup.handler(again, None, call=aws) == "the model answers"
    assert aws.calls[-1][4] == {"X-Amzn-Bedrock-ProjectIdentifier": "proj_a"} and len(aws.projects) == 1
    assert "no answer yet" in ai_setup.handler(again, None, call=Bedrock(down=True))


# ---- Gemma, on the other endpoint ----
class Mantle:
    def __init__(self, projects=(), stuck=False, silent=False, down=False):
        self.projects, self.stuck, self.silent, self.down, self.calls = {p["id"]: p for p in projects}, stuck, silent, down, []

    def __call__(self, method, host, path, body=None, headers=None):
        self.calls.append((method, host, path, body, headers))
        assert host == "bedrock-mantle"
        if self.down:
            raise OSError("no route")
        if path == "/openai/v1/chat/completions":
            if self.silent:
                raise OSError("AccessDenied")
            return {"choices": []}
        if path.startswith(ai_setup.MANTLE + "?"):   # one a page
            ids = list(self.projects)
            i = ids.index(path.split("after=")[1]) + 1 if "after=" in path else 0
            return {"data": [self.projects[x] for x in ids[i:i + 1]], "has_more": i + 1 < len(ids), "last_id": ids[i] if ids else None}
        if path == ai_setup.MANTLE:
            self.projects["proj_new"] = {"id": "proj_new", "name": body["name"], "status": "active"}
            return self.projects["proj_new"]
        p = self.projects[path.rsplit("/", 1)[1]]
        if method == "POST" and not self.stuck:
            p["data_retention"] = body["data_retention"]
        return p


def gemma(aws, kind="Create", before=None, old=None):
    ev = {"RequestType": kind, "ResourceProperties": {"Model": "google.gemma-4-31b"}, "PhysicalResourceId": before,
          "OldResourceProperties": {"Model": old or "google.gemma-4-31b"}}
    return ai_setup.handler(ev, None, call=aws, sleep=lambda s: None)


def test_gemma_gets_a_project_that_keeps_nothing_too():
    aws = Mantle([{"id": "proj_a", "name": "x", "status": "active"}, {"id": "proj_b", "name": ai_setup.NAME, "status": "archived"}])
    assert gemma(aws, "Update", "proj_runtime", MODEL)["Data"] == {"ProjectId": "proj_new", "Says": "the model answers"}
    assert aws.projects["proj_new"]["data_retention"] == {"mode": "none"} and "data_retention" not in aws.projects["proj_a"]
    assert aws.calls[-1][4] == {"OpenAI-Project": "proj_new"}
    assert gemma(aws)["Data"]["ProjectId"] == "proj_new" and len(aws.projects) == 3   # found again


def test_gemma_is_never_asked_through_a_project_that_may_keep_something():
    stuck = gemma(Mantle(stuck=True), "Update", "proj_new")["Data"]
    assert stuck["ProjectId"] == "" and "keeps nothing" in stuck["Says"]
    assert gemma(Mantle(down=True), "Update", "proj_new")["Data"]["ProjectId"] == "proj_new"
    # the one from before was Claude's, on the other endpoint
    assert gemma(Mantle(down=True), "Update", "proj_runtime", MODEL) == {
        "PhysicalResourceId": "no-ai-project", "Data": {"ProjectId": "", "Says": "no project: OSError: no route"}}
    assert "no answer yet" in gemma(Mantle(silent=True))["Data"]["Says"]
