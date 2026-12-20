# Contributing to Ytap

Thanks for wanting to contribute! Ytap is a terminal YouTube audio player for Linux and Windows.

## Setup

```bash
git clone https://github.com/Mathieux83/Ytap.git
cd Ytap
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1
uv sync
```

`uv sync` installs Ytap plus the dev tools (ruff, mypy, ty,
coverage) from the dependency groups in `pyproject.toml`.

## Linting and formatting

Ytap uses [Ruff](https://docs.astral.sh/ruff/) for linting and formatting:

```bash
# Check for lint issues
python -m ruff check ytap/ tests/

# Check formatting
python -m ruff format --check ytap/ tests/

# Auto-fix lint issues and apply formatting
python -m ruff check --fix ytap/ tests/
python -m ruff format ytap/ tests/
```

Type checking and coverage are gated as well (all configured in
`pyproject.toml`, zero errors expected):

```bash
# Both platforms explicitly: a bare `mypy` inherits the host platform
# and would miss win32-only type errors (e.g. socket.AF_UNIX).
uv run mypy --platform win32 ytap/
uv run mypy --platform linux ytap/
uv run ty check --python-platform win32 ytap/
uv run ty check --python-platform linux ytap/
uv run coverage run -m unittest discover -s tests
uv run coverage report
```

## Running tests

```bash
python -m unittest discover -s tests -v
```

## Submitting changes

1. Fork the repository and create a branch from `main`.
2. Make your changes.
3. Run `ruff check`, `ruff format --check`, `mypy`, `ty check`, the test suite, and the coverage gate (see above) — all must pass with zero errors.
4. Open a pull request describing what you changed and why.

## Releasing

Releases are triggered by pushing a tag matching `v*` (e.g. `v3.2.0`) whose
version equals the `version` in `pyproject.toml`. The Release workflow
(`.github/workflows/release.yml`) then:

1. Runs the full test suite through the reusable Tests workflow
   (lint plus the Ubuntu/Windows × Python 3.11–3.15 matrix).
2. Checks that the tag matches the package version.
3. Builds the wheel and sdist and publishes them to PyPI with
   [Trusted Publishing](https://docs.pypi.org/trusted-publishers/)
   (OIDC, `environment: pypi`) — no API token secret is involved or needed.
   The PyPI trusted publisher for this repository points at the
   `release.yml` workflow and the `pypi` environment.
