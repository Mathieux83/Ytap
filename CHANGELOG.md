# Changelog

## [3.2.1] - 2026-12-15

### Changed

- README: `pip install ytap` is now the primary installation method
  (pipx and uv remain documented as alternatives). Documentation-only
  release so the PyPI project page shows the updated README; no code changes.

## [3.2.0] - 2026-12-15

### Added

- CLI arguments: `--query`, `--playlist`, `--player`, `--loop` for non-interactive use
- `_validate_video_id()`: YouTube video ID validation before calling yt-dlp
- `_read_text_line(timeout=...)`: optional timeout to avoid blocking forever
- Retry logic (3 attempts with backoff) on YouTube API requests (`search_youtube`, `play_playlist`)
- Ruff linting and formatting configuration
- GitHub Actions: lint job, multi-Python test matrix (3.11–3.13), PyPI publish on tags

### Fixed

- Tests no longer fail on Windows when mpv/VLC are installed on the dev machine
- `get_video_url` no longer calls yt-dlp with an invalid/truncated video ID
- `play_playlist` accepts a `loop` parameter (passed through to `play_audio`)

### Changed

- `play_playlist(playlist_id, loop=False)` — new `loop` parameter
- `get_video_url()` prints a clear error and returns `""` for invalid IDs instead of a confusing yt-dlp error

## [3.1.x] - Previous releases

See git history for earlier changes.
