"""The check that runs after every deploy and every few hours."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import health_check  # noqa: E402

GOOD = {"/": "<title>Hand-Down Drive</title>", "/api/tiers": json.dumps({"tiers": [{"id": "x"}]}),
        "/api/licences/public-key": json.dumps({"public_key": "ab" * 32})}


def run(pages, tries=2):
    waits = []

    def get(url):
        page = pages[url.removeprefix("https://k.example")]
        if isinstance(page, Exception):
            raise page
        return page
    return health_check.main(["https://k.example/", "--tries", str(tries)], get=get, sleep=waits.append), waits


def test_a_good_site_passes_at_once():
    assert run(GOOD) == (0, [])


def test_every_page_has_to_answer(capsys):
    for path, bad in (("/", OSError("HTTP Error 503")), ("/", "<h1>Parked</h1>"), ("/api/tiers", "<html>oops"),
                      ("/api/tiers", "[]"), ("/api/licences/public-key", '{"public_key": ""}')):
        code, waits = run({**GOOD, path: bad})
        assert code == 1 and len(waits) == 1, path
        assert f"::error::https://k.example{path}" in capsys.readouterr().out


def test_the_workflows_fail_when_it_does():
    flows = HERE.parent / ".github" / "workflows"
    for name in ("website.yml", "site-health.yml"):
        text = (flows / name).read_text("utf-8")
        step = text[text.index("health_check.py"):]
        assert "|| true" not in step.splitlines()[0] and "shell: bash" in step   # pipefail: tee can't hide it
