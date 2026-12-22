# Release notes waiting for the next release

A pull request that changes the app adds one new file here and leaves `CHANGELOG.md` and `__version__` alone,
so pull requests never conflict over the version number. Name the file after the change, such as
`viewer-zoom.md`:

```
patch

What changed, in 3–4 plain sentences, most important first. The family reads this in What's new,
so use everyday words.

- A smaller detail.
- Another one.
```

The first line is `patch` (a fix or small improvement), `minor` (a new feature) or `major`. The summary and at
least one `-` detail are required; `python -m pytest -q tests/test_next_release.py` checks the file.

When `main` is pushed, the "Build and release" workflow runs `tools/next_release.py`: it picks the next version,
moves every waiting file into one new section of `CHANGELOG.md`, commits that to `main`, then builds and publishes
that commit. A merge with nothing waiting here is tested and built but publishes nothing: a version is published once.
Main builds run one at a time. If several pull requests merge during a build, they share the next
release, and the runs in between show as cancelled.
