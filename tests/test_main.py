import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from ytap import __version__
from ytap.main import _select_from_results, main
from ytap.utils import InputTimeout


class MainModuleTests(unittest.TestCase):
    def test_module_execution_prints_version(self):
        result = subprocess.run(
            [sys.executable, "-m", "ytap", "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"ytap {__version__}")


class CliDispatchTests(unittest.TestCase):
    @patch("ytap.main.play_audio")
    @patch("ytap.main.search_youtube", return_value=[("video-id", "A song")])
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_query_plays_first_result_with_player_and_loop(self, _api_key, search, play):
        output = StringIO()
        with redirect_stdout(output):
            main(["--query", "a song", "--player", "vlc", "--loop"])
        search.assert_called_once_with("a song", search_type="video")
        play.assert_called_once_with("video-id", "A song", loop=True, player="vlc")
        self.assertIn("Now Playing: A song", output.getvalue())

    @patch("ytap.main.search_youtube", return_value=[])
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_query_without_results_reports_and_exits(self, _api_key, _search):
        output = StringIO()
        with redirect_stdout(output):
            main(["--query", "nothing"])
        self.assertIn("No videos found for the query.", output.getvalue())

    @patch("ytap.main.play_playlist")
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_playlist_dispatch_is_non_interactive(self, _api_key, play_playlist):
        main(["--playlist", "PL123", "--loop", "--player", "mpv"])
        play_playlist.assert_called_once_with("PL123", loop=True, confirm=False, player="mpv")

    @patch("ytap.main._run_player")
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_no_flags_runs_interactive_player(self, _api_key, run_player):
        main(["--loop"])
        run_player.assert_called_once_with(loop=True, player=None)

    @patch("ytap.main.search_youtube", return_value=[("video-id", "A song")])
    @patch("ytap.main.play_audio")
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_player_flag_does_not_mutate_environment(self, _api_key, _play, _search):
        with patch.dict(os.environ, {}, clear=True):
            main(["--query", "a song", "--player", "vlc"])
            self.assertNotIn("YTAP_PLAYER", os.environ)

    def test_query_and_playlist_are_mutually_exclusive(self):
        with self.assertRaises(SystemExit) as raised:
            main(["--query", "a song", "--playlist", "PL123"])
        self.assertEqual(raised.exception.code, 2)

    @patch("ytap.main.select_option", side_effect=InputTimeout)
    def test_selection_timeout_selects_nothing(self, _select):
        # Idle fzf selection: no selection, back to the menu — the
        # timeout must not escape as an exception or a bogus choice.
        self.assertEqual(
            _select_from_results([("video-id", "A song")], "Select a video: "),
            (None, None),
        )

    @patch("ytap.main.load_api_key", return_value=None)
    def test_missing_api_key_blocks_playback(self, _api_key):
        output = StringIO()
        with redirect_stdout(output):
            main(["--query", "a song"])
        self.assertIn("No YouTube API key configured", output.getvalue())


if __name__ == "__main__":
    unittest.main()
