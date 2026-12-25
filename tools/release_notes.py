"""Print one version's GitHub release text: its section of CHANGELOG.md and the last lines for people new to the app."""
import sys

from familyphotos.changelog import DOWNLOAD_FOOTER, parse

# GitHub reads the notes as UTF-8; Windows would otherwise print in its own code page and fail on symbols
sys.stdout.reconfigure(encoding="utf-8")
version = sys.argv[1]
for sec in parse(open("CHANGELOG.md", encoding="utf-8").read()):
    if sec["version"] == version:
        print(sec["summary"] + "\n\n" + sec["details"])
        break
else:
    print(f"Hand-Down Drive {version}")
print("\n" + "\n\n".join(DOWNLOAD_FOOTER))
