# Changelog fragments

Don't edit `CHANGELOG.md` in a PR. Add one file here instead, so parallel PRs never conflict:

`changes/<slug>.<section>.md`, where `<slug>` is your branch name (lowercase, digits, `-`) and `<section>` is one of
`security`, `added`, `changed`, `deprecated`, `removed`, `fixed`. The file holds one or more `- ` bullets written
exactly as they should read in the changelog.

`python scripts/changelog.py check` validates the fragments (CI runs it through the unit tests).
`python scripts/changelog.py fold` moves them under `## [Unreleased]` and deletes them; the release bump PR runs it
(`.agents/skills/cut-release`).
