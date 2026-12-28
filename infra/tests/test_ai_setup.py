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
    return ai_setup.handler(ev, None, call=aws, sleep=lambda s: None, limits=lambda: {"Haiku 5.5": 0.0})


def test_it_makes_a_project_that_keeps_nothing_and_says_hello_through_it():
    aws = Bedrock([{"id": "proj_other", "name": "something else", "status": "active"}])
    assert run(aws) == {"PhysicalResourceId": "proj_new", "Data": {"ProjectId": "proj_new", "Says": "the model answers", "Others": "not looked at"}}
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
    assert run(Bedrock(down=True)) == {"PhysicalResourceId": "no-ai-project", "Data": {"ProjectId": "", "Says": "no project", "Others": "not looked at"}}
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


def test_when_the_model_stays_silent_it_says_what_the_account_can_use():
    class Some(Bedrock):
        def __call__(self, method, host, path, body=None, headers=None):
            if host == "bedrock-runtime" and "nova" in path:
                return {}
            return super().__call__(method, host, path, body, headers)
    others = run(Some(silent=True))["Data"]["Others"]
    assert "nova-2-lite-v1:0: answers" in others and "haiku-4-5-20251001-v1:0: OSError" in others and '"Haiku 5.5": 0.0' in others
    assert "123456789012" not in others and "proj_" not in others.replace("proj_…", "")
