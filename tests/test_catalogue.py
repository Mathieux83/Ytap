"""Contract tests for the catalogue seam (ytap.catalogue).

These pin the public interface extracted from ytap.utils in
3.4.0 tranche 1: immutable Track/PlaylistRef values instead of
bare (id, title) tuples, a PlaylistFetch result for bounded
pagination, and resolve_audio_url as the yt-dlp seam. Behavioural
coverage of retries, error mapping and pagination anomalies
lives in test_utils.py against the same seam.
"""

import dataclasses
import unittest
from unittest.mock import Mock, patch

from ytap import catalogue
from ytap.catalogue import PlaylistFetch, PlaylistRef, Track, YtapApiError


def _response(payload):
    response = Mock()
    response.json.return_value = payload
    return response


def _search_payload(id_key, identifier, title):
    return {"items": [{"id": {id_key: identifier}, "snippet": {"title": title}}]}


def _playlist_payload(video_id, title, next_token=None):
    payload = {"items": [{"snippet": {"title": title, "resourceId": {"videoId": video_id}}}]}
    if next_token is not None:
        payload["nextPageToken"] = next_token
    return payload


class TrackContractTests(unittest.TestCase):
    def test_track_is_immutable_and_compares_by_value(self):
        track = Track(video_id="dQw4w9WgXcQ", title="A song")
        self.assertEqual(track, Track("dQw4w9WgXcQ", "A song"))
        self.assertNotEqual(track, Track("dQw4w9WgXcQ", "Another"))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            setattr(track, "title", "Changed")  # noqa: B010 -- deliberate: ty rejects direct assignment to a frozen dataclass

    def test_playlist_ref_is_immutable_and_compares_by_value(self):
        ref = PlaylistRef(playlist_id="PL123", title="Mix")
        self.assertEqual(ref, PlaylistRef("PL123", "Mix"))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            setattr(ref, "playlist_id", "PL999")  # noqa: B010 -- deliberate: ty rejects direct assignment to a frozen dataclass


class SearchContractTests(unittest.TestCase):
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_videos_returns_tracks(self, _api_key, get):
        get.return_value = _response(_search_payload("videoId", "video-id", "Tom &amp; Jerry"))
        self.assertEqual(
            catalogue.search_videos("test"),
            [Track("video-id", "Tom & Jerry")],
        )
        # The API key travels in a header, never in the query string.
        self.assertNotIn("key", get.call_args.kwargs["params"])
        self.assertEqual(get.call_args.kwargs["headers"]["x-goog-api-key"], "test-key")
        self.assertEqual(get.call_args.kwargs["params"]["type"], "video")

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_playlists_returns_playlist_refs(self, _api_key, get):
        get.return_value = _response(_search_payload("playlistId", "PL123", "My mix"))
        self.assertEqual(
            catalogue.search_playlists("test"),
            [PlaylistRef("PL123", "My mix")],
        )
        self.assertEqual(get.call_args.kwargs["params"]["type"], "playlist")

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value=None)
    def test_search_without_key_raises_typed_error(self, _api_key, get):
        with self.assertRaises(YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(raised.exception.kind, "missing_key")
        get.assert_not_called()


class FetchPlaylistContractTests(unittest.TestCase):
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_fetch_playlist_follows_pages_to_completion(self, _api_key, get):
        get.side_effect = [
            _response(_playlist_payload("video-1", "One", next_token="tok2")),
            _response(_playlist_payload("video-2", "Two")),
        ]
        fetched = catalogue.fetch_playlist("PL123")
        self.assertEqual(
            fetched,
            PlaylistFetch(
                tracks=(Track("video-1", "One"), Track("video-2", "Two")),
                partial=False,
                truncated=False,
            ),
        )
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args_list[1].kwargs["params"]["pageToken"], "tok2")

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_fetch_playlist_reports_partial_on_repeated_token(self, _api_key, get):
        get.side_effect = [
            _response(_playlist_payload("video-1", "One", next_token="tok")),
            _response(_playlist_payload("video-2", "Two", next_token="tok")),
        ]
        fetched = catalogue.fetch_playlist("PL123")
        self.assertEqual(fetched.tracks, (Track("video-1", "One"), Track("video-2", "Two")))
        self.assertTrue(fetched.partial)
        self.assertFalse(fetched.truncated)

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value=None)
    def test_fetch_playlist_without_key_raises_typed_error(self, _api_key, get):
        with self.assertRaises(YtapApiError) as raised:
            catalogue.fetch_playlist("PL123")
        self.assertEqual(raised.exception.kind, "missing_key")
        get.assert_not_called()


class ResolveAudioUrlContractTests(unittest.TestCase):
    @patch("ytap.catalogue.yt_dlp.YoutubeDL")
    def test_resolve_audio_url_returns_stream_url(self, youtube_dl):
        downloader = youtube_dl.return_value.__enter__.return_value
        downloader.extract_info.return_value = {"url": "https://audio.example/stream"}
        self.assertEqual(
            catalogue.resolve_audio_url("dQw4w9WgXcQ"),
            "https://audio.example/stream",
        )

    @patch("ytap.catalogue.yt_dlp.YoutubeDL")
    def test_resolve_audio_url_rejects_invalid_id_without_calling_yt_dlp(self, youtube_dl):
        self.assertEqual(catalogue.resolve_audio_url("invalid"), "")
        youtube_dl.assert_not_called()


if __name__ == "__main__":
    unittest.main()
