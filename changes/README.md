# Release notes waiting for the next release

A pull request that changes the app adds one new file here and leaves `CHANGELOG.md` and `__version__` alone,
so pull requests never conflict over the version number. Name the file after the change, such as
`pet-names.md`:

```
minor

You can now name your dogs and cats, and search for their photos by name.

- Open People, then Pets, and press "Look for pets".
- Your photos are never uploaded.
```

The first line is `patch` (a fix or small improvement), `minor` (a new feature) or `major`.

## How to write one

People read this in What's new, right before or after an update. They give it ten seconds and want to know one thing:
**what is different for me?**

1. **Open with one short sentence** (two at most, about 25 words together). A new feature starts with "You can now". A repair starts with "Fixed:"
   and names what the person saw go wrong. Often that sentence is the whole note.
2. **Then up to about 3 points**, 25 words each at most: where to find it, what to press, and anything about the safety of their photos.
   No points is fine.
3. **Leave out how it works**, why it was built that way, rare cases and what the old version did in detail. That goes in the pull request.
4. **Use the words from [docs/wording.md](../docs/wording.md)**, and the names of buttons as they are on the page.
5. **Something that can lose a photo, cost money or send something away always goes in**, even in a short note.

| Too much | Better |
|---|---|
| The Activity window no longer stays empty when the app is busy. It says what the app is working on straight away, and keeps asking until the full list is there. One slow or failed answer used to leave it blank until you closed it and opened it again. | Fixed: the Activity window could stay empty while the app was busy. |
| Importing from another drive can bring your documents too. Tick "Include documents" before you press Import, and PDF, Word and similar files come along into a folder of their own. | You can now bring your documents along when you import from another drive. |

A change nobody using the app would notice still needs a file to be released. Say what they get from it, in one sentence:
"Looking for new photos is faster on big drives."

`python -m pytest -q tests/test_next_release.py` gives tips, as warnings, on length, shape and common technical
words. They are advice and never fail a pull request: only a missing `patch`/`minor` line, a missing opening sentence or a version
heading does. Read the note out loud once before you merge.

## What happens with it

When `main` is pushed, the "Build and release" workflow runs `tools/next_release.py`: it picks the next version,
moves every waiting file into one new section of `CHANGELOG.md`, commits that to `main`, then builds and publishes
that commit. The app's What's new and the release page on GitHub both show that section. A merge with nothing waiting here is
tested and built but publishes nothing: a version is published once.
Main builds run one at a time. If several pull requests merge during a build, they share the next
release, and the runs in between show as cancelled.
