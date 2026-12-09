# mendel-agent: notes for contributors

## Every new feature gets an upgrade note

When adding a user-visible feature, add an entry to `mendel/agent/UPGRADING.md`
(newest release first). Explain in plain language what's new for the researcher,
and list any setup steps the agent should walk them through after they upgrade.
`mendel init` installs this file into projects, and the agent uses it to explain
upgrades.
Bump the version in `pyproject.toml` and `mendel/__init__.py` with it:
`tests/test_datasets.py` checks that UPGRADING.md has a `## vX.Y.Z` section for
the current version.
