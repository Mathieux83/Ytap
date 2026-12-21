# Ytap

YouTube terminal audio player. Compatibility: Windows and Linux,
Python 3.11-3.15. Silent playback (mpv IPC, VLC HTTP), everything
in the terminal. `pip install ytap` first, bare `ytap` command.
Verify: `uv run ruff check ytap/ tests/`,
`uv run ruff format --check ytap/ tests/`,
`uv run mypy --platform win32 ytap/`,
`uv run mypy --platform linux ytap/`,
`uv run ty check --python-platform win32 ytap/`,
`uv run ty check --python-platform linux ytap/`,
`uv run python -m unittest discover -s tests` (213 tests; pytest
is not a dev dependency — `uv run --with pytest pytest -q` also
passes). Releases only from `v*` tags.

## Agent skills

### Issue tracker

Issues and specs live as GitHub issues in this repo. See
`Docs/agents/issue-tracker.md`.

### Triage labels

Canonical names, unchanged. See `Docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` plus `Docs/adr/` at the root.
See `Docs/agents/domain.md`.
