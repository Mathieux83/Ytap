# Changelog

## [3.4.0] - 2026-12-20

### Fixed

- The YouTube API key is now sent in the `x-goog-api-key` request header
  instead of the URL query string, and API error messages are sanitized:
  they report the HTTP status and, when safely parseable, Google's
  structured reason/message — never the API key, the full request URL, or
  a raw exception string
- API failures are distinct and actionable: invalid key, quota exceeded,
  rate limiting (429, retried with a bounded `Retry-After` delay), 5xx and
  network failures (existing retry policy preserved), and malformed JSON
  no longer collapse into one generic message; other 4xx responses fail fast
- Malformed or partial search/playlist responses no longer produce
  tracebacks: unusable items are skipped when safe, and a wholly unusable
  payload becomes a clean API error
- Playlist pagination now terminates deterministically: fetching stops on a
  repeated page token or a page that makes no progress, instead of
  potentially looping and consuming quota
- The 500-track playlist cap is no longer silent: when a playlist has more
  than 500 tracks, Ytap warns that only the first 500 will play
- Exit codes in direct (`--query`/`--playlist`) mode: handled operational
  failures (missing/invalid API key, API or quota errors, playback that
  cannot start) exit with code 1 instead of 0, and Ctrl+C (or end of
  input) exits with code 130. Success and deliberate no-ops still exit 0, and command-line
  argument errors still exit 2 (argparse). In the interactive menu, a
  handled failure prints its message and returns to the menu
- `save_api_key` now verifies the keyring read-back before removing a
  legacy plain-text file, matching the guarantee automatic migration
  already had: on a read-back mismatch the legacy file is preserved and
  keyring storage is not claimed
- If VLC starts but its HTTP control interface cannot be established,
  Ytap stops that VLC process and, when the player choice is automatic,
  falls back to mpv when available so playback stays controlled. A forced
  player (`--player vlc` or `YTAP_PLAYER=vlc`) is never silently replaced;
  if no controlled player can be established, Ytap reports the failure
  instead of playing without controls
- yt-dlp resolution is bounded (explicit socket timeout and bounded
  retries) and its failure is reported once, as a single clean Ytap error

### Added

- `YTAP_CONFIG_DIR` environment variable: when set (non-empty), Ytap
  uses that directory as its configuration directory — the folder
  holding the fallback `API_KEY` file — instead of the per-user
  directory located with `platformdirs`, for portable installations
  and separate profiles. It is read at startup and works on every
  platform (unlike `XDG_CONFIG_HOME`, which platformdirs ignores on
  Windows); unset or empty keeps the previous behaviour, and the
  system keyring location is not affected
- The four keyring migration tests are collected and run again (they were
  previously nested inside another test and never executed), plus
  regression coverage for the `save_api_key` read-back mismatch case.
  The module-execution test now runs hermetically on a machine with a
  real key (null keyring backend + `YTAP_CONFIG_DIR` in the child
  environment), and the player-selection tests no longer depend on a
  developer's `YTAP_PLAYER`

### Changed

- `ytap.__version__` is now derived from the installed package metadata, so
  `pyproject.toml` is the single source of truth for the version (the
  duplicated literal in `ytap/__init__.py` could lag behind a bump)
- Internal architecture: the former `utils.py` monolith is split into
  focused modules — `ytap.catalogue` (YouTube search/playlist API behind
  a typed `Track`), `ytap.keyboard` (unified `Key` input with one Ctrl+C
  semantics), `ytap.drivers` (mpv/VLC player adapters behind a
  `PlayerDriver` protocol), `ytap.playback` (playback orchestration) and
  `ytap.win32` (shared Windows ctypes prototypes). `ytap.utils` remains
  as the terminal-UI module and a compatibility facade re-exporting the
  moved names. No user-facing behaviour changes
- The package is fully type-annotated and ships a `py.typed` marker, so
  type checkers use Ytap's annotations when it is imported as a library.
  mypy and ty both report zero errors (platform-specific ctypes and
  yt-dlp boundaries are typed explicitly, with a minimal local yt-dlp
  stub), ruff now gates cyclomatic complexity (C901, max 10) and
  annotation coverage, and the test suite runs under a coverage gate
  (76% measured, `fail_under = 75`)
- Documentation aligned with the behaviour described above: this changelog and
  the Mintlify site now cover 3.3.0 and 3.3.1; storage (system keyring by
  default, plain-text file only as fallback), exit codes, the 500-track
  playlist cap, the VLC→mpv controlled-player fallback, the tested
  Python 3.11–3.15 range, and `install.sh` are documented consistently in
  the README, Mintlify, and CONTRIBUTING

## [3.3.1] - 2026-12-20

### Changed

- README screenshot links switched to absolute
  `raw.githubusercontent.com` URLs so the images render on the PyPI
  project page (commit `43b7688`)
- Version bumped to 3.3.1 for PyPI publication (commit `f895f6e`:
  `pyproject.toml`, `ytap/__init__.py`, `uv.lock`). Documentation and
  packaging fix only; no runtime behaviour changes

## [3.3.0] - 2026-12-20

### Added

- System keyring storage for the YouTube API key, through the new
  `keyring>=25.0` dependency (service `ytap`, username
  `youtube-api-key`): the operating system's credential store as selected
  by the `keyring` library — for example Windows Credential Manager on
  Windows and Secret Service on Linux
- Automatic migration of the legacy plain-text `API_KEY` file to the
  system keyring when the saved key is next loaded: the legacy file is
  removed only after Ytap reads back the same key from the keyring, and
  is kept if migration fails. Migration is skipped while `YTAP_API_KEY`
  is set, and an existing keyring key is never overwritten from the
  legacy file
- `ytap configure` now reports where the key was saved (system keyring,
  or a warning when it fell back to the plain-text file)

### Changed

- API key lookup order is now `YTAP_API_KEY` environment variable, then
  the system keyring, then the legacy plain-text file. The environment
  key takes precedence and is never copied into the keyring or the file
- `save_api_key` stores the key in the system keyring when a usable
  backend is available and removes any older plain-text copy; when no
  usable keyring backend is available (for example a headless or locked
  keyring), it falls back to the plain-text `API_KEY` file in the
  per-user configuration directory (`platformdirs`), with owner-only
  permissions (`600`) on Linux
- README rewritten to explain keyring storage, the plain-text fallback,
  and the automatic migration (PR #13, merge `f4c7ec4`)

## [3.2.3] - 2026-12-18

### Changed

- Python support extended to 3.11–3.15 (verified on 3.14 and 3.15): classifiers added and CI matrix extended on Ubuntu and Windows

## [3.2.2] - 2026-12-18

### Fixed

- `search_youtube` reports YouTube API errors again: the error message sat
  after an unconditional `break` in the retry loop and was never printed, so
  failures looked like "No videos found"
- `play_playlist` no longer retries 4xx client errors (aligned with
  `search_youtube`: network errors and 5xx only, 3 attempts, 1s/2s backoff)
  and no longer crashes after three failed attempts
- `--playlist` is truly non-interactive: the CLI path skips the y/n
  confirmation prompt, as the README promises ("Play a playlist immediately")
- Interactive prompts pass a generous idle timeout (600s) to
  `_read_text_line`: a timeout is treated as no input (back to the menu,
  playlist not started), and an idle main menu quits cleanly instead of
  blocking forever
- The fzf prompts get the same 600s idle guard: an idle fzf at the main
  menu quits cleanly (it previously looped on "Invalid option" or
  blocked forever), while Esc/Ctrl+C in fzf keeps its current meaning
- Ctrl+C in the fzf search prompt quits the application, like everywhere
  else
- An invalid `YTAP_VLC_PATH` no longer disables VLC detection: Ytap falls
  back to searching `PATH` and the standard Windows installation folders
- Playlists longer than 50 tracks now play in full: playlist items are
  fetched with pagination instead of a single 50-item page

### Changed

- `--player` is threaded as an explicit parameter to the playback code
  instead of mutating the `YTAP_PLAYER` environment variable; the env var
  remains the fallback default when no flag is given. Supported players
  live in one place (`SUPPORTED_PLAYERS`)
- `--query` and `--playlist` are mutually exclusive: combining them is now
  an argparse error instead of `--query` silently winning
- CI: the Release workflow reuses the Tests workflow (`workflow_call`)
  instead of duplicating the lint and matrix test jobs
- CONTRIBUTING "Releasing" section rewritten to describe the actual
  Trusted Publishing (OIDC) setup instead of a `PYPI_TOKEN` secret
- README Development section aligned with CONTRIBUTING (dev extras, ruff
  checks, tests before PR); user docs now spell out `--version`, exit
  codes, the 20-result search limit, playlist IDs vs URLs, and the
  `q`/Esc/Ctrl+C behaviours in direct CLI mode
- `uv.lock` regenerated for 3.2.2; the Python 3.14 classifier was dropped
  (the CI matrix covers 3.11–3.13)

### Added

- Tests for the CLI dispatch (`--query`/`--playlist`/`--player`/`--loop`),
  API retry filtering, playlist loop/confirmation behaviour, and prompt
  timeouts
- Mintlify documentation site (https://star-lore.mintlify.app):
  introduction, usage, and changelog pages built from the README

## [3.2.1] - 2026-12-15

### Changed

- README: `pip install ytap` is now the primary installation method
  (pipx and uv remain documented as alternatives). Documentation-only
  release so the PyPI project page shows the updated README; no code changes.

## [3.2.0] - 2026-12-15

### Added

- CLI arguments: `--query`, `--playlist`, `--player`, `--loop` for non-interactive use
- `_validate_video_id()`: YouTube video ID validation before calling yt-dlp
- `_read_text_line(timeout=...)`: optional timeout parameter for prompt reads
  (the prompts only started passing it in 3.2.2)
- Retry logic (3 attempts with backoff) on YouTube API requests
  (`search_youtube`, `play_playlist`); search retries skip 4xx client errors
- Ruff linting and formatting configuration
- GitHub Actions: lint job, multi-Python test matrix (3.11–3.13), PyPI publish on tags

### Fixed

- Tests no longer fail on Windows when mpv/VLC are installed on the dev machine
- `get_video_url` no longer calls yt-dlp with an invalid/truncated video ID
- `play_playlist` accepts a `loop` parameter that replays the whole playlist
  (each track still plays once per pass)

### Changed

- `play_playlist(playlist_id, loop=False)` — new `loop` parameter
- `get_video_url()` prints a clear error and returns `""` for invalid IDs instead of a confusing yt-dlp error

### Removed

- The standalone `ytap-diagnostic.py` script (it lived at the repository
  root and was never part of the installed package)

## [3.1.x] - Previous releases

See git history for earlier changes.
