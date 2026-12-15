import os
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from ytap import utils


class UtilsTests(unittest.TestCase):
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_search_uses_mock_api_response(self, _api_key, get):
        get.return_value.json.return_value = {
            "items": [
                {
                    "id": {"videoId": "video-id"},
                    "snippet": {"title": 'Title with "quotes" and café'},
                }
            ]
        }
        self.assertEqual(
            utils.search_youtube("test"),
            [("video-id", 'Title with "quotes" and café')],
        )
        self.assertEqual(get.call_args.kwargs["params"]["key"], "test-key")

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/fzf")
    def test_fzf_receives_options_as_stdin_without_shell(self, _which, run):
        options = 'Title with "quotes" and café (video-id)'
        run.return_value = Mock(returncode=0, stdout=options + "\n")
        self.assertEqual(utils.select_option(options, "Choose: "), "video-id")
        self.assertEqual(run.call_args.kwargs["input"], options)
        self.assertNotIn("shell", run.call_args.kwargs)

    @patch("builtins.input", return_value="1")
    @patch("ytap.utils.shutil.which", return_value=None)
    def test_numeric_selection_is_fallback_when_fzf_missing(self, _which, _input):
        self.assertEqual(utils.select_option("Title (video-id)", "Choose:"), "video-id")

    @patch("ytap.utils.shutil.which", return_value=None)
    def test_optional_player_detection_when_programs_are_missing(self, _which):
        self.assertFalse(utils.is_mpv_installed())
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(utils.is_vlc_installed())

    @patch("ytap.utils.get_vlc_path", return_value=None)
    @patch("ytap.utils.shutil.which", return_value=None)
    def test_playback_reports_missing_player(self, _which, _vlc_path):
        output = StringIO()
        with redirect_stdout(output):
            self.assertFalse(utils.play_audio_with_mpv("video-id", "A song"))
            self.assertFalse(utils.play_audio_with_vlc("video-id", "A song"))
        self.assertIn("mpv is not installed", output.getvalue())
        self.assertIn("VLC is not installed", output.getvalue())

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.get_video_url", return_value="https://audio.example/stream")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/mpv")
    def test_mpv_playback_stays_windowless(self, _which, _url, run):
        run.return_value = Mock(returncode=0)
        self.assertTrue(utils.play_audio_with_mpv("video-id", "A song"))
        command = run.call_args.args[0]
        self.assertIn("--no-video", command)
        self.assertIn("--force-window=no", command)
        self.assertIn("--no-audio-display", command)
        self.assertIn("--term-osd=force", command)
        self.assertTrue(
            any(arg.startswith("--term-status-msg=A:") for arg in command)
        )
        # mpv's Windows pseudo-gui mode sets terminal=no (no status line
        # with playback time); cplayer mode + terminal=yes keep the
        # terminal status line visible like on the main branch.
        self.assertIn("--player-operation-mode=cplayer", command)
        self.assertIn("--terminal=yes", command)
        self.assertTrue(
            any(arg.startswith("--term-playing-msg=") for arg in command)
        )
        # The terminal must stay inherited so mpv can print its status.
        self.assertNotIn("capture_output", run.call_args.kwargs)
        self.assertNotIn("stdout", run.call_args.kwargs)
        self.assertNotIn("stderr", run.call_args.kwargs)

    def test_windows_prefers_console_mpv_com_over_gui_mpv_exe(self):
        # mpv.exe (GUI subsystem) never attaches to the console: no
        # status line, dead keyboard controls. mpv.com must win.
        paths = {"mpv.com": "C:/mpv/mpv.com", "mpv": "C:/mpv/mpv.exe"}
        with patch("ytap.utils.os.name", "nt"), patch(
            "ytap.utils.shutil.which", side_effect=paths.get
        ):
            self.assertEqual(utils.get_mpv_path(), "C:/mpv/mpv.com")

    def test_windows_falls_back_to_sibling_mpv_com(self):
        with patch("ytap.utils.os.name", "nt"), patch(
            "ytap.utils.shutil.which",
            side_effect=lambda cmd: "C:/mpv/mpv.exe" if cmd == "mpv" else None,
        ), patch("ytap.utils.os.path.isfile", return_value=True):
            self.assertEqual(
                utils.get_mpv_path(), os.path.join("C:/mpv", "mpv.com")
            )

    @patch("ytap.utils.yt_dlp.YoutubeDL")
    def test_video_url_uses_yt_dlp_python_api(self, youtube_dl):
        downloader = youtube_dl.return_value.__enter__.return_value
        downloader.extract_info.return_value = {"url": "https://audio.example/stream"}
        self.assertEqual(utils.get_video_url("video-id"), "https://audio.example/stream")
        downloader.extract_info.assert_called_once_with(
            "https://www.youtube.com/watch?v=video-id",
            download=False,
        )

    @patch("builtins.input", return_value="y")
    @patch("ytap.utils.is_mpv_installed", return_value=True)
    @patch("ytap.utils.play_audio_with_mpv")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_passes_video_id_and_title_to_player(
        self, _api_key, get, play, _is_mpv, _input
    ):
        get.return_value.json.return_value = {
            "items": [
                {
                    "snippet": {
                        "title": "A song",
                        "resourceId": {"videoId": "video-id"},
                    }
                }
            ]
        }
        utils.play_playlist("playlist-id")
        play.assert_called_once_with("video-id", "A song", loop=False)

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/fzf")
    def test_fzf_query_is_passed_without_a_shell(self, _which, run):
        run.return_value = Mock(returncode=1, stdout="A query\n")
        self.assertEqual(utils.get_search_query(), "A query")
        self.assertEqual(run.call_args.args[0][0], "/usr/bin/fzf")
        self.assertEqual(run.call_args.kwargs["input"], "")
        self.assertNotIn("shell", run.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()
