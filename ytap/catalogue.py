"""The YouTube catalogue: search, playlists and audio resolution.

This module is the single seam between Ytap and YouTube. Callers
(the menu in ``ytap.main``, playback orchestration in
``ytap.utils``) see a small interface:

- ``search_videos`` / ``search_playlists`` return immutable
  ``Track`` / ``PlaylistRef`` values (never bare tuples) and raise
  ``YtapApiError`` on every API failure; an empty list means the
  API answered successfully with no results.
- ``fetch_playlist`` returns a ``PlaylistFetch``: the recovered
  tracks plus whether fetching stopped early (``partial``) or hit
  the documented track cap (``truncated``). Pagination is bounded
  (track cap, page cap, repeated-token and empty-page guards) and
  the warnings for those stops are printed here, as before.
- ``resolve_audio_url`` turns a video ID into a direct audio URL
  via yt-dlp; "" means failure and exactly one message was printed.

Everything else — the API client with its 429/5xx retries, error
sanitization (the API key travels in the ``x-goog-api-key``
header, never in a URL or a printed message), payload parsing —
is implementation behind that seam.
"""

import html
import re
import time
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal

import requests
import yt_dlp

from .config import load_api_key

__all__ = [
    "PLAYLIST_MAX_PAGES",
    "PLAYLIST_MAX_TRACKS",
    "RETRY_AFTER_MAX_SECONDS",
    "PlaylistFetch",
    "PlaylistRef",
    "Track",
    "YtapApiError",
    "fetch_playlist",
    "resolve_audio_url",
    "search_playlists",
    "search_videos",
]

SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
PLAYLIST_URL = "https://www.googleapis.com/youtube/v3/playlistItems"

# Safety cap for playlist pagination: the API returns 50 tracks per
# page, and a runaway playlist must not page forever.
PLAYLIST_MAX_TRACKS = 500

# Hard page bound on top of the track cap: pagination also stops
# on a repeated token or a page that makes no progress, so a
# misbehaving API cannot consume quota forever.
PLAYLIST_MAX_PAGES = 25

# YouTube video IDs are exactly 11 characters: letters, digits, hyphens, underscores.
YOUTUBE_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


@dataclass(frozen=True, slots=True)
class Track:
    """One playable YouTube video: its ID and display title."""

    video_id: str
    title: str


@dataclass(frozen=True, slots=True)
class PlaylistRef:
    """One YouTube playlist found by search: its ID and title."""

    playlist_id: str
    title: str


@dataclass(frozen=True, slots=True)
class PlaylistFetch:
    """The outcome of fetching a playlist's tracks.

    ``partial`` is True when fetching stopped early (a later page
    failed, a repeated token, an empty page, the page limit) but
    some tracks were recovered. ``truncated`` is True when the
    playlist holds more tracks than PLAYLIST_MAX_TRACKS.
    """

    tracks: tuple[Track, ...]
    partial: bool
    truncated: bool


def _validate_video_id(video_id: object) -> bool:
    """Return True if *video_id* looks like a valid YouTube video ID."""
    return (
        isinstance(video_id, str)
        and bool(video_id)
        and YOUTUBE_VIDEO_ID_RE.match(video_id) is not None
    )


ApiErrorKind = Literal[
    "missing_key",
    "invalid_key",
    "quota",
    "rate_limited",
    "server",
    "network",
    "client",
    "malformed",
]


class YtapApiError(Exception):
    """A handled YouTube API failure with a sanitized, actionable message.

    ``str(error)`` is safe to print: it is built from the HTTP
    status and Google's structured reason only, never from a raw
    exception string, request URL or API key.
    """

    def __init__(
        self,
        kind: ApiErrorKind,
        message: str,
        status: int | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.reason = reason


# Google error reasons are short camelCase identifiers; anything
# else is not trusted enough to echo back to the user.
_GOOGLE_REASON_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,39}$")
_URL_RE = re.compile(r"https?://\S+")
_KEY_PARAM_RE = re.compile(r"key=\S+", re.IGNORECASE)

# Longest delay a 429 Retry-After may impose between attempts.
RETRY_AFTER_MAX_SECONDS = 30


def _sanitize_google_message(message: object, api_key: str | None) -> str:
    """Return a print-safe version of Google's error message, or ''."""
    if not isinstance(message, str):
        return ""
    cleaned = _URL_RE.sub("", message)
    cleaned = _KEY_PARAM_RE.sub("", cleaned)
    if api_key:
        cleaned = cleaned.replace(api_key, "")
    cleaned = " ".join(cleaned.split())[:160].strip(" .")
    return cleaned


def _parse_google_error(payload: object) -> tuple[str | None, str | None]:
    """Extract (reason, message) from a Google error payload, safely."""
    if not isinstance(payload, dict):
        return None, None
    detail = payload.get("error")
    if not isinstance(detail, dict):
        return None, None
    reason = None
    errors = detail.get("errors")
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        candidate = errors[0].get("reason")
        if isinstance(candidate, str) and _GOOGLE_REASON_RE.match(candidate):
            reason = candidate
    message = detail.get("message")
    return reason, message if isinstance(message, str) else None


def _status_error(status: int | None) -> tuple[ApiErrorKind, str]:
    """(kind, text) for a failure the Google *reason* did not classify."""
    if status is None:
        return "network", "Could not reach the YouTube API. Check your connection and try again."
    if status >= 500:
        return "server", "YouTube API server error. Try again later."
    if status == 400:
        return (
            "client",
            "YouTube API request failed. Check your API key with 'ytap configure' and try again.",
        )
    if status == 200:
        # A Google error object on a 200 response: the API answered,
        # so this is never a connection problem.
        return "client", "YouTube API returned an error. Try again later."
    return "client", "YouTube API request failed. Check the request and try again."


def _classify_api_error(status: int | None, reason: str | None) -> tuple[ApiErrorKind, str]:
    """(kind, text) for an HTTP *status* and Google *reason*."""
    if reason in ("keyInvalid", "keyExpired"):
        return (
            "invalid_key",
            "YouTube API rejected the API key. Check the key with 'ytap configure'.",
        )
    if reason in ("quotaExceeded", "dailyLimitExceeded"):
        return (
            "quota",
            "YouTube API quota exceeded. Wait for the quota to reset "
            "or check your Google Cloud quota.",
        )
    if reason in ("rateLimitExceeded", "userRateLimitExceeded") or status == 429:
        return "rate_limited", "YouTube API rate limit reached. Wait a moment and try again."
    if reason in ("backendError", "internalError"):
        return "server", "YouTube API server error. Try again later."
    if reason:
        # The API answered with a structured error we do not map:
        # it is not a connection problem.
        return "client", "YouTube API returned an error. Try again later."
    return _status_error(status)


def _api_error(
    status: int | None,
    reason: str | None,
    google_message: str | None,
    api_key: str | None,
) -> YtapApiError:
    """Build the YtapApiError for an HTTP *status* and Google *reason*."""
    kind, text = _classify_api_error(status, reason)
    if status is not None and status != 200:
        label = f"HTTP {status}, {reason}" if reason else f"HTTP {status}"
        text = f"{text} ({label})"
    cleaned = _sanitize_google_message(google_message, api_key)
    if cleaned:
        text = f"{text} Google says: {cleaned}."
    return YtapApiError(kind, text, status=status, reason=reason)


def _error_from_exception(
    error: requests.exceptions.RequestException, api_key: str | None
) -> YtapApiError:
    """Sanitized YtapApiError for a requests exception (never str(error))."""
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    if not isinstance(status, int):
        status = None
    reason = message = None
    if response is not None:
        try:
            reason, message = _parse_google_error(response.json())
        except (ValueError, TypeError, AttributeError):
            reason = message = None
    return _api_error(status, reason, message, api_key)


def _retry_after_seconds(error: requests.exceptions.RequestException, attempt: int) -> float:
    """Delay before the next attempt: bounded Retry-After, else 1s/2s.

    Retry-After may be a delay in seconds or an HTTP date; either
    form is clamped to RETRY_AFTER_MAX_SECONDS so a hostile or
    broken header cannot stall Ytap. Anything unparsable falls
    back to the usual 1s then 2s backoff.
    """
    headers = getattr(getattr(error, "response", None), "headers", None)
    raw = None
    if headers is not None:
        try:
            raw = headers.get("Retry-After") or headers.get("retry-after")
        except AttributeError:
            raw = None
    if isinstance(raw, str):
        raw = raw.strip()
        if raw.isdigit():
            return float(min(int(raw), RETRY_AFTER_MAX_SECONDS))
        try:
            when = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            when = None
        if when is not None:
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            delay = (when - datetime.now(UTC)).total_seconds()
            return max(0.0, min(delay, float(RETRY_AFTER_MAX_SECONDS)))
    return float(1 + attempt)


def _api_get(
    url: str, params: Mapping[str, str | int], api_key: str | None = None
) -> tuple[requests.Response | None, YtapApiError | None]:
    """GET *url* with up to 3 attempts; return (response, error).

    The API key travels in the ``x-goog-api-key`` header, never in
    the query string. Failures that can plausibly succeed on a
    second try are retried: network errors (no HTTP status),
    server errors (5xx) with 1s then 2s backoff, and 429 honoring
    a bounded Retry-After. Other client errors fail fast. On
    success returns (response, None); otherwise returns
    (None, YtapApiError) with a sanitized message.
    """
    headers = {"x-goog-api-key": api_key} if api_key else {}
    last_error: YtapApiError | None = None
    for attempt in range(3):
        try:
            response = requests.get(url, params=params, headers=headers, timeout=15)
            response.raise_for_status()
            return response, None
        except requests.exceptions.RequestException as error:
            last_error = _error_from_exception(error, api_key)
            status = last_error.status
            retryable = status is None or status >= 500 or status == 429
            if retryable and attempt < 2:
                # Retry-After is honored for 429 only; network and
                # 5xx retries keep the established 1s/2s backoff.
                delay = _retry_after_seconds(error, attempt) if status == 429 else 1 + attempt
                time.sleep(delay)
                continue
            break
    return None, last_error


def _missing_key_error() -> YtapApiError:
    return YtapApiError(
        "missing_key",
        "No YouTube API key configured. Run 'ytap configure' first.",
    )


def _malformed_error(detail: str = "unexpected response") -> YtapApiError:
    return YtapApiError(
        "malformed",
        f"YouTube API returned an {detail}. Try again later.",
    )


def _json_payload(response: requests.Response, api_key: str | None) -> dict[str, Any]:
    """Return the response JSON dict, or raise a clean YtapApiError.

    Invalid JSON, a non-dict payload, or a Google error object on a
    200 response all become typed API errors instead of tracebacks.
    """
    try:
        payload = response.json()
    except (ValueError, TypeError, AttributeError):
        raise _malformed_error() from None
    if not isinstance(payload, dict):
        raise _malformed_error()
    if isinstance(payload.get("error"), dict):
        reason, message = _parse_google_error(payload)
        raise _api_error(200, reason, message, api_key)
    return payload


def _payload_items(payload: Mapping[str, Any]) -> list[Any]:
    """Return the payload's items list, or raise a malformed error."""
    items = payload.get("items", [])
    if not isinstance(items, list):
        raise _malformed_error()
    return items


def _clean_title(snippet: object) -> str | None:
    """Unescaped snippet title, or None when missing/not a string."""
    if not isinstance(snippet, dict):
        return None
    title = snippet.get("title")
    if not isinstance(title, str):
        return None
    return html.unescape(title)


def _iter_search_entries(items: Iterable[Any], id_key: str) -> Iterator[tuple[str, str]]:
    """(id, title) entries from search items; malformed items skipped."""
    for item in items:
        if not isinstance(item, dict):
            continue
        identifier = item.get("id")
        if not isinstance(identifier, dict):
            continue
        value = identifier.get(id_key)
        title = _clean_title(item.get("snippet"))
        if isinstance(value, str) and value and title is not None:
            yield value, title


def _playlist_tracks(items: Iterable[Any]) -> list[Track]:
    """Tracks from playlist items; bad items skipped."""
    tracks = []
    for item in items:
        if not isinstance(item, dict):
            continue
        snippet = item.get("snippet")
        title = _clean_title(snippet)
        if title is None or not isinstance(snippet, dict):
            continue
        resource = snippet.get("resourceId")
        if not isinstance(resource, dict):
            continue
        video_id = resource.get("videoId")
        if isinstance(video_id, str) and video_id:
            tracks.append(Track(video_id=video_id, title=title))
    return tracks


def _search(query: str, search_type: str, event_type: str | None) -> list[tuple[str, str]]:
    """Run one search request; return raw (id, title) entries.

    Raises YtapApiError on every API failure (missing/invalid key,
    quota, rate limit, server, network, malformed payload); an
    empty list means the API answered with no results.
    """
    api_key = load_api_key()
    if not api_key:
        raise _missing_key_error()

    params: dict[str, str | int] = {
        "part": "snippet",
        "q": query,
        "maxResults": 20,
        "type": search_type,
    }
    if event_type:
        params["eventType"] = event_type

    response, error = _api_get(SEARCH_URL, params, api_key)
    if response is None:
        raise error if error is not None else _malformed_error()
    items = _payload_items(_json_payload(response, api_key))
    id_key = "playlistId" if search_type == "playlist" else f"{search_type}Id"
    return list(_iter_search_entries(items, id_key))


def search_videos(query: str, *, event_type: str | None = None) -> list[Track]:
    """Search YouTube videos; return Tracks or raise YtapApiError."""
    return [
        Track(video_id=video_id, title=title)
        for video_id, title in _search(query, "video", event_type)
    ]


def search_playlists(query: str) -> list[PlaylistRef]:
    """Search YouTube playlists; return refs or raise YtapApiError."""
    return [
        PlaylistRef(playlist_id=playlist_id, title=title)
        for playlist_id, title in _search(query, "playlist", None)
    ]


def _fetch_page_items(
    params: dict[str, str | int], api_key: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One playlist page: (items, payload); raises YtapApiError on failure."""
    response, error = _api_get(PLAYLIST_URL, params, api_key)
    if response is None:
        raise error if error is not None else _malformed_error()
    payload = _json_payload(response, api_key)
    return _payload_items(payload), payload


def _pagination_anomaly(
    page_token: str, seen_tokens: set[str], items_grew: bool, pages: int
) -> str | None:
    """Why pagination must stop early, or None to continue."""
    if page_token in seen_tokens:
        return "repeated page token"
    if not items_grew:
        return "empty page"
    if pages >= PLAYLIST_MAX_PAGES:
        return f"page limit of {PLAYLIST_MAX_PAGES}"
    return None


def _fetch_playlist_items(playlist_id: str, api_key: str) -> tuple[list[Any], bool, bool]:
    """Fetch playlist items page by page; return (items, partial, truncated).

    Raises YtapApiError when no item could be fetched because of an
    API failure. ``partial`` is True when fetching stopped early
    (later page failed, repeated token, empty page, page limit) but
    some items were recovered. ``truncated`` is True when the
    playlist has more tracks than PLAYLIST_MAX_TRACKS.
    """
    params: dict[str, str | int] = {
        "part": "snippet",
        "playlistId": playlist_id,
        "maxResults": 50,
    }
    items: list[Any] = []
    seen_tokens: set[str] = set()
    pages = 0
    while True:
        pages += 1
        try:
            page_items, payload = _fetch_page_items(params, api_key)
        except YtapApiError as error:
            if not items:
                raise
            # A later page failed after retries: report it, but
            # still play the tracks already fetched.
            print(f"Error fetching the rest of the playlist: {error}")
            return items, True, False
        before = len(items)
        items.extend(page_items)
        page_token = payload.get("nextPageToken")
        if not isinstance(page_token, str) or not page_token:
            page_token = None
        if len(items) >= PLAYLIST_MAX_TRACKS:
            truncated = page_token is not None or len(items) > PLAYLIST_MAX_TRACKS
            return items, False, truncated
        if page_token is None:
            return items, False, False
        anomaly = _pagination_anomaly(page_token, seen_tokens, len(items) > before, pages)
        if anomaly is not None:
            print(
                "Warning: YouTube API pagination stopped early "
                f"({anomaly}); playing the tracks fetched so far."
            )
            return items, True, False
        seen_tokens.add(page_token)
        params["pageToken"] = page_token


def fetch_playlist(playlist_id: str) -> PlaylistFetch:
    """Fetch a playlist's tracks, bounded and capped.

    Raises YtapApiError when no track could be recovered because
    of an API failure (missing/invalid key, quota, malformed first
    page, pagination that made no progress). Otherwise returns
    the recovered tracks — at most PLAYLIST_MAX_TRACKS, applied to
    the raw items exactly as the pre-extraction code did — with
    ``partial``/``truncated`` reporting how fetching ended.
    """
    api_key = load_api_key()
    if not api_key:
        raise _missing_key_error()

    items, partial, truncated = _fetch_playlist_items(playlist_id, api_key)
    tracks = _playlist_tracks(items[:PLAYLIST_MAX_TRACKS])
    if partial and not tracks:
        raise _malformed_error("response whose pagination did not progress")
    return PlaylistFetch(tracks=tuple(tracks), partial=partial, truncated=truncated)


class _SilentYtDlpLogger:
    """yt-dlp logger that prints nothing.

    yt-dlp reports extraction errors itself even with quiet=True;
    routing them through this logger keeps Ytap's single failure
    message the only one the user sees.
    """

    def debug(self, message: str) -> None:
        pass

    def info(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        pass

    def error(self, message: str) -> None:
        pass


def resolve_audio_url(video_id: str) -> str:
    """Resolve *video_id* to a direct audio URL; "" on failure.

    Network work is bounded (explicit socket timeout, bounded
    retries) and every failure prints exactly one Ytap message
    here, so callers must not print a second one for an empty
    return value.
    """
    if not _validate_video_id(video_id):
        print(f"Invalid YouTube video ID: {video_id!r}")
        return ""
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    options = {
        "format": "bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 15,
        "retries": 3,
        "fragment_retries": 3,
        "logger": _SilentYtDlpLogger(),
    }
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(video_url, download=False)
    except yt_dlp.utils.YoutubeDLError as error:
        detail = str(error).strip().splitlines()[0] if str(error).strip() else ""
        detail = detail.removeprefix("ERROR:").strip()
        # yt-dlp messages can embed stream URLs; never echo them.
        detail = _URL_RE.sub("", detail)
        detail = " ".join(detail.split())[:160].strip(" .")
        suffix = f": {detail}" if detail else ""
        print(f"Failed to retrieve audio URL for {video_id}{suffix}")
        return ""
    url = info.get("url", "") if info else ""
    if not isinstance(url, str) or not url:
        print(f"Failed to retrieve audio URL for {video_id}: no audio stream found.")
        return ""
    return url
