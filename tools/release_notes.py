"""Print one version's section of CHANGELOG.md (used as the GitHub release text)."""
import sys

from familyphotos.changelog import parse

# GitHub reads the notes as UTF-8; Windows would otherwise print in its own code page and fail on symbols
sys.stdout.reconfigure(encoding="utf-8")
version = sys.argv[1]
for sec in parse(open("CHANGELOG.md", encoding="utf-8").read()):
    if sec["version"] == version:
        print(sec["summary"] + "\n\n" + sec["details"])
        break
else:
    print(f"Hand-Down Drive {version}")
