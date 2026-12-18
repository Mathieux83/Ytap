# Changelog

## [Unreleased]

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

### Changed

- `--player` is threaded as an explicit parameter to the playback code
  instead of mutating the `YTAP_PLAYER` environment variable; the env var
  remains the fallback default when no flag is given. Supported players
  live in one place (`SUPPORTED_PLAYERS`)
- `--query` and `--playlist` are mutually exclusive: combining them is now
  an argparse error instead of `--query` silently winning
- CI: the Release workflow reuses the Tests workflow (`workflow_call`)
  instead of duplicating the lint and matrix test jobs

### Added

- Tests for the CLI dispatch (`--query`/`--playlist`/`--player`/`--loop`),
  API retry filtering, playlist loop/confirmation behaviour, and prompt
  timeouts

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
  (the prompts only started passing it in Unreleased above)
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
