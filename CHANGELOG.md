# Changelog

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
