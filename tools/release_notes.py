"""Print one version's section of CHANGELOG.md (used as the GitHub release text)."""
import sys

from familyphotos.changelog import parse

version = sys.argv[1]
for sec in parse(open("CHANGELOG.md", encoding="utf-8").read()):
    if sec["version"] == version:
        print(sec["summary"] + "\n\n" + sec["details"])
        break
else:
    print(f"Family Photos {version}")
