import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from ytap import __version__
from ytap.main import _select_from_results, main
from ytap.utils import InputTimeout, YtapApiError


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

    @patch("ytap.main.select_option", return_value="missing-id")
    def test_selection_with_unknown_id_selects_nothing(self, _select):
        # A selection whose ID is not in the results (stale fzf line,
        # duplicate titles) must not traceback: it selects nothing.
        self.assertEqual(
            _select_from_results([("video-id", "A song")], "Select a video: "),
            (None, None),
        )

    @patch("ytap.main.select_option", return_value="video-id")
    def test_selection_returns_matching_pair(self, _select):
        self.assertEqual(
            _select_from_results(
                [("other-id", "Other"), ("video-id", "A song")], "Select a video: "
            ),
            ("video-id", "A song"),
        )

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


class ExitStatusTests(unittest.TestCase):
    """Direct modes report handled failures with a non-zero status.

    Contract: 0 = success or deliberate no-op, 1 = handled
    operational failure, 130 = KeyboardInterrupt/EOFError,
    2 = argparse usage error (argparse raises SystemExit itself).
    """

    @patch("ytap.main.load_api_key", return_value=None)
    def test_missing_key_returns_1(self, _api_key):
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["--query", "a song"]), 1)
            self.assertEqual(main([]), 1)

    @patch("ytap.main.play_audio", return_value=True)
    @patch("ytap.main.search_youtube", return_value=[("video-id", "A song")])
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_query_success_returns_0(self, _api_key, _search, _play):
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["--query", "a song"]), 0)

    @patch("ytap.main.search_youtube", return_value=[])
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_query_no_results_returns_0(self, _api_key, _search):
        # Seam contract: [] means "no results", a successful search.
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--query", "nothing"]), 0)
        self.assertIn("No videos found for the query.", output.getvalue())

    @patch(
        "ytap.main.search_youtube",
        side_effect=YtapApiError("quota", "Quota exceeded", status=403),
    )
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_query_api_failure_returns_1(self, _api_key, _search):
        # Seam contract: failures raise YtapApiError; main prints
        # its sanitized str() exactly once.
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--query", "a song"]), 1)
        self.assertEqual(output.getvalue().count("Quota exceeded"), 1)

    @patch("ytap.main.play_audio", return_value=False)
    @patch("ytap.main.search_youtube", return_value=[("video-id", "A song")])
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_query_playback_failure_returns_1(self, _api_key, _search, _play):
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["--query", "a song"]), 1)

    @patch("ytap.main.play_playlist", return_value=True)
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_playlist_success_returns_0(self, _api_key, _play):
        self.assertEqual(main(["--playlist", "PL123"]), 0)

    @patch("ytap.main.play_playlist", return_value=False)
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_playlist_failure_returns_1(self, _api_key, _play):
        self.assertEqual(main(["--playlist", "PL123"]), 1)

    @patch(
        "ytap.main.play_playlist",
        side_effect=YtapApiError("client", "Playlist not found", status=404),
    )
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_playlist_api_failure_returns_1(self, _api_key, _play):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--playlist", "PL123"]), 1)
        self.assertIn("Playlist not found", output.getvalue())

    @patch("ytap.main.search_youtube", side_effect=KeyboardInterrupt)
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_keyboard_interrupt_returns_130(self, _api_key, _search):
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["--query", "a song"]), 130)

    @patch("ytap.main.search_youtube", side_effect=EOFError)
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_eof_returns_130(self, _api_key, _search):
        # EOF (Ctrl+D / closed stdin) is an interruption, like Ctrl+C.
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["--query", "a song"]), 130)

    @patch("ytap.main.save_api_key", return_value="keyring")
    @patch("ytap.main.getpass", return_value="secret-key")
    def test_configure_success_returns_0(self, _getpass, _save):
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["configure"]), 0)

    @patch("ytap.main.save_api_key", side_effect=ValueError("empty key"))
    @patch("ytap.main.getpass", return_value="")
    def test_configure_failure_returns_1(self, _getpass, _save):
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["configure"]), 1)

    @patch("ytap.main.show_menu", side_effect=["1", "4"])
    @patch("ytap.main.get_search_query", return_value="a song")
    @patch(
        "ytap.main.search_youtube",
        side_effect=YtapApiError("quota", "Quota exceeded", status=403),
    )
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_interactive_api_failure_returns_to_menu(self, _api_key, _search, _query, show_menu):
        # A handled failure inside the menu reports the error and
        # returns to the menu instead of killing the session.
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main([]), 0)
        self.assertEqual(show_menu.call_count, 2)
        self.assertIn("Quota exceeded", output.getvalue())

    @patch("ytap.main.show_menu", side_effect=["1", "4"])
    @patch("ytap.main.get_search_query", side_effect=["a song", ""])
    @patch("ytap.main.search_youtube", return_value=[("video-id", "A song")])
    @patch("ytap.main._select_from_results", return_value=("video-id", "A song"))
    @patch("ytap.main.play_audio", return_value=False)
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_interactive_playback_failure_returns_to_menu(
        self, _api_key, _play, _select, _search, _query, show_menu
    ):
        with redirect_stdout(StringIO()):
            self.assertEqual(main([]), 0)
        self.assertEqual(show_menu.call_count, 2)

    @patch("ytap.main.show_menu", side_effect=KeyboardInterrupt)
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_interactive_ctrl_c_returns_130(self, _api_key, _menu):
        with redirect_stdout(StringIO()):
            self.assertEqual(main([]), 130)

    @patch("ytap.main.show_menu", return_value="4")
    @patch("ytap.main.load_api_key", return_value="test-key")
    def test_interactive_exit_returns_0(self, _api_key, _menu):
        with redirect_stdout(StringIO()):
            self.assertEqual(main([]), 0)

    def test_module_execution_propagates_failure_status(self):
        # `python -m ytap` must exit with main()'s status: with no
        # API key configured the direct run fails with code 1.
        # The child environment must hide every key source, or the
        # test only passes on a machine without a key: the system
        # keyring is global (a developer's real key leaks into the
        # child), and XDG_CONFIG_HOME is ignored by platformdirs on
        # Windows, so the API_KEY file needs the YTAP_CONFIG_DIR
        # lever instead. The null keyring backend closes the first
        # leak, the empty config dir closes the second, on every
        # platform. timeout/stdin keep a future isolation failure
        # from playing a track or blocking the suite.
        env = dict(os.environ)
        env.pop("YTAP_API_KEY", None)
        env.pop("YTAP_PLAYER", None)
        env.pop("YTAP_VLC_PATH", None)
        env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
        with tempfile.TemporaryDirectory() as config_home:
            env["YTAP_CONFIG_DIR"] = config_home
            env["XDG_CONFIG_HOME"] = config_home
            result = subprocess.run(
                [sys.executable, "-m", "ytap", "--query", "a song"],
                capture_output=True,
                text=True,
                check=False,
                env=env,
                stdin=subprocess.DEVNULL,
                timeout=30,
            )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("No YouTube API key configured", result.stdout)


if __name__ == "__main__":
    unittest.main()
