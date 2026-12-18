import os
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, mock_open, patch

import requests

from ytap import utils


def _http_error(status):
    error = requests.exceptions.HTTPError(f"HTTP {status}")
    error.response = Mock(status_code=status)
    return error


def _search_response():
    response = Mock()
    response.json.return_value = {
        "items": [{"id": {"videoId": "video-id"}, "snippet": {"title": "A song"}}]
    }
    return response


def _playlist_response():
    response = Mock()
    response.json.return_value = {
        "items": [{"snippet": {"title": "A song", "resourceId": {"videoId": "video-id"}}}]
    }
    return response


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
    @patch("ytap.utils._make_key_reader", return_value=(None, None))
    @patch("ytap.utils.shutil.which", return_value=None)
    def test_numeric_selection_is_fallback_when_fzf_missing(self, _which, _keys, _input):
        self.assertEqual(utils.select_option("Title (video-id)", "Choose:"), "video-id")

    @patch("ytap.utils.shutil.which", return_value=None)
    def test_optional_player_detection_when_programs_are_missing(self, _which):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(utils.is_mpv_installed())
            self.assertFalse(utils.is_vlc_installed())

    @patch("ytap.utils.shutil.which", return_value="/usr/bin/vlc")
    def test_invalid_vlc_env_path_falls_back_to_path_search(self, _which):
        # A stale YTAP_VLC_PATH must not silently disable VLC when a
        # working vlc is on PATH.
        with patch.dict("os.environ", {"YTAP_VLC_PATH": "/nonexistent/vlc"}):
            self.assertEqual(utils.get_vlc_path(), "/usr/bin/vlc")

    def test_valid_vlc_env_path_wins_over_path_search(self):
        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as fake_vlc:
            fake_path = fake_vlc.name
        os.chmod(fake_path, 0o755)
        try:
            with patch.dict("os.environ", {"YTAP_VLC_PATH": fake_path}):
                with patch("ytap.utils.shutil.which", return_value="/usr/bin/vlc"):
                    self.assertEqual(utils.get_vlc_path(), fake_path)
        finally:
            os.unlink(fake_path)

    @patch("ytap.utils.get_vlc_path", return_value=None)
    @patch("ytap.utils.get_mpv_candidates", return_value=[])
    @patch("ytap.utils.shutil.which", return_value=None)
    def test_playback_reports_missing_player(self, _which, _candidates, _vlc_path):
        output = StringIO()
        with redirect_stdout(output):
            self.assertFalse(utils.play_audio_with_mpv("video-id", "A song"))
            self.assertFalse(utils.play_audio_with_vlc("video-id", "A song"))
        self.assertIn("mpv is not installed", output.getvalue())
        self.assertIn("VLC is not installed", output.getvalue())

    def test_mpv_command_is_windowless_and_ipc_driven(self):
        # Ytap drives mpv through its JSON IPC and renders the
        # progress itself: mpv's own terminal output is unreliable on
        # Windows (mpv.exe does not attach to the console without
        # mpv.com), which left the playback time invisible and the
        # keyboard dead.
        command = utils._build_mpv_command(
            "/usr/bin/mpv", "/tmp/ytap.sock", "https://audio.example/stream"
        )
        self.assertIn("--no-video", command)
        self.assertIn("--force-window=no", command)
        self.assertIn("--no-audio-display", command)
        self.assertIn("--terminal=no", command)
        self.assertIn("--input-ipc-server=/tmp/ytap.sock", command)
        self.assertEqual(command[-1], "https://audio.example/stream")

    def test_vlc_command_uses_silent_http_interface(self):
        # VLC must stay silent too: dummy interface with HTTP control
        # on loopback. The RC interface is unusable on Windows:
        # vlc.exe allocates its own console window for it.
        command = utils._build_vlc_command(
            "/usr/bin/vlc", "https://audio.example/stream", 42123, "secret", loop=True
        )
        self.assertEqual(command[:3], ["/usr/bin/vlc", "-I", "dummy"])
        self.assertIn("--extraintf", command)
        self.assertIn("http", command)
        self.assertIn("--http-host", command)
        self.assertIn("127.0.0.1", command)
        self.assertIn("--http-port", command)
        self.assertIn("42123", command)
        self.assertIn("--http-password", command)
        self.assertIn("secret", command)
        self.assertIn("--no-video", command)
        self.assertIn("--play-and-exit", command)
        self.assertIn("--repeat", command)
        self.assertEqual(command[-1], "https://audio.example/stream")

    def test_format_time(self):
        self.assertEqual(utils._format_time(12.7), "00:12")
        self.assertEqual(utils._format_time(225), "03:45")
        self.assertEqual(utils._format_time(3725), "1:02:05")
        self.assertEqual(utils._format_time(None), "--:--")

    def test_vlc_status_parsing(self):
        xml_text = (
            "<root><state>paused</state><time>12</time>"
            "<length>225</length><volume>180</volume></root>"
        )
        self.assertEqual(utils._parse_vlc_status(xml_text), ("paused", 12, 225, 180))
        self.assertEqual(
            utils._parse_vlc_status("<root><state>playing</state></root>"),
            ("playing", None, None, None),
        )

    def test_dispatch_key_forwards_to_driver(self):
        driver = Mock()
        self.assertFalse(utils._dispatch_key(driver, " "))
        driver.toggle_pause.assert_called_once()
        self.assertFalse(utils._dispatch_key(driver, "RIGHT"))
        driver.seek.assert_called_once_with(5)
        self.assertFalse(utils._dispatch_key(driver, "9"))
        driver.volume.assert_called_once_with(-1)
        self.assertTrue(utils._dispatch_key(driver, "q"))
        driver.quit.assert_called_once()
        self.assertFalse(utils._dispatch_key(driver, "x"))

    def test_playback_ui_renders_and_forwards_keys(self):
        from rich.console import Console

        class FakeDriver:
            def __init__(self):
                self.calls = []
                self._ended = False

            def poll_state(self):
                return utils._PlaybackState(12.0, 225.0, False, self._ended)

            def toggle_pause(self):
                self.calls.append("pause")

            def quit(self):
                self.calls.append("quit")
                self._ended = True

            def seek(self, seconds):
                self.calls.append(("seek", seconds))

            def volume(self, steps):
                self.calls.append(("volume", steps))

            def toggle_mute(self):
                self.calls.append("mute")

            def close(self):
                pass

        driver = FakeDriver()
        keys = iter([" ", "q"])
        out = StringIO()
        console = Console(file=out, force_terminal=True, width=100)
        utils._run_playback_ui(driver, read_key=lambda: next(keys, None), console=console)
        self.assertEqual(driver.calls, ["pause", "quit"])
        self.assertIn("Space pause", out.getvalue())

    @patch("ytap.utils._run_playback_ui")
    @patch("ytap.utils._MpvDriver")
    @patch("ytap.utils.subprocess.Popen")
    @patch("ytap.utils.get_video_url", return_value="https://audio.example/stream")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/mpv")
    def test_mpv_playback_detaches_terminal_and_uses_ipc(
        self, _which, _url, popen, driver_cls, run_ui
    ):
        process = Mock(returncode=0)
        popen.return_value = process
        self.assertTrue(utils.play_audio_with_mpv("video-id", "A song"))
        # mpv must not compete for the console: Ytap reads the keys.
        self.assertEqual(popen.call_args.kwargs["stdin"], utils.subprocess.DEVNULL)
        self.assertEqual(popen.call_args.kwargs["stdout"], utils.subprocess.DEVNULL)
        self.assertEqual(popen.call_args.kwargs["stderr"], utils.subprocess.DEVNULL)
        driver_cls.connect.assert_called_once()
        run_ui.assert_called_once()

    @patch("ytap.utils._run_playback_ui")
    @patch("ytap.utils._VlcDriver")
    @patch("ytap.utils._free_tcp_port", return_value=42123)
    @patch("ytap.utils.subprocess.Popen")
    @patch("ytap.utils.get_video_url", return_value="https://audio.example/stream")
    @patch("ytap.utils.get_vlc_path", return_value="/usr/bin/vlc")
    def test_vlc_playback_uses_http_control(
        self, _vlc_path, _url, popen, _port, driver_cls, run_ui
    ):
        process = Mock(returncode=0)
        popen.return_value = process
        self.assertTrue(utils.play_audio_with_vlc("video-id", "A song"))
        # VLC gets no console at all: control goes through the HTTP
        # interface, so Windows cannot spawn a VLC console window.
        self.assertEqual(popen.call_args.kwargs["stdin"], utils.subprocess.DEVNULL)
        self.assertEqual(popen.call_args.kwargs["stdout"], utils.subprocess.DEVNULL)
        self.assertEqual(popen.call_args.kwargs["stderr"], utils.subprocess.DEVNULL)
        driver_cls.assert_called_once()
        self.assertEqual(driver_cls.call_args.args[0], process)
        self.assertEqual(driver_cls.call_args.args[1], 42123)
        run_ui.assert_called_once()

    def test_windows_prefers_console_mpv_com_over_gui_mpv_exe(self):
        # mpv.exe (GUI subsystem) never attaches to the console: no
        # status line, dead keyboard controls. mpv.com must win.
        paths = {"mpv.com": "C:/mpv/mpv.com", "mpv": "C:/mpv/mpv.exe"}
        with (
            patch("ytap.utils.os.name", "nt"),
            patch("ytap.utils.shutil.which", side_effect=paths.get),
        ):
            self.assertEqual(utils.get_mpv_path(), "C:/mpv/mpv.com")

    def test_windows_falls_back_to_sibling_mpv_com(self):
        with (
            patch("ytap.utils.os.name", "nt"),
            patch(
                "ytap.utils.shutil.which",
                side_effect=lambda cmd: "C:/mpv/mpv.exe" if cmd == "mpv" else None,
            ),
            patch("ytap.utils.os.path.isfile", return_value=True),
        ):
            self.assertEqual(utils.get_mpv_path(), os.path.join("C:/mpv", "mpv.com"))

    def test_windows_resolves_mpv_com_behind_scoop_shim(self):
        # Scoop puts a mpv.exe launcher in its shims folder; the real
        # mpv.com is next to the binary named in the .shim file.
        shim_contents = 'path = "C:/scoop/apps/mpv/current/mpv.exe"\n'
        # Mirror the exact path strings the code builds (splitext for
        # the .shim file, join/dirname for the sibling) so the test
        # holds on Windows path semantics too.
        existing = {
            os.path.splitext("C:/scoop/shims/mpv.exe")[0] + ".shim",
            os.path.join(
                os.path.dirname("C:/scoop/apps/mpv/current/mpv.exe"),
                "mpv.com",
            ),
        }
        with (
            patch("ytap.utils.os.name", "nt"),
            patch(
                "ytap.utils.shutil.which",
                side_effect=lambda cmd: "C:/scoop/shims/mpv.exe" if cmd == "mpv" else None,
            ),
            patch(
                "ytap.utils.os.path.isfile",
                side_effect=lambda path: path in existing,
            ),
            patch("builtins.open", mock_open(read_data=shim_contents)),
        ):
            self.assertEqual(
                utils.get_mpv_path(),
                os.path.join("C:/scoop/apps/mpv/current", "mpv.com"),
            )

    @patch("ytap.utils.yt_dlp.YoutubeDL")
    def test_video_url_uses_yt_dlp_python_api(self, youtube_dl):
        downloader = youtube_dl.return_value.__enter__.return_value
        downloader.extract_info.return_value = {"url": "https://audio.example/stream"}
        self.assertEqual(utils.get_video_url("dQw4w9WgXcQ"), "https://audio.example/stream")
        downloader.extract_info.assert_called_once_with(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            download=False,
        )

    def test_validate_video_id_accepts_valid_ids(self):
        self.assertTrue(utils._validate_video_id("dQw4w9WgXcQ"))
        self.assertTrue(utils._validate_video_id("abcdefghijk"))
        self.assertTrue(utils._validate_video_id("ABCDEFGHIJK"))
        self.assertTrue(utils._validate_video_id("0123456789a"))
        self.assertTrue(utils._validate_video_id("a-b_c_d-e-f"))
        self.assertTrue(utils._validate_video_id("-----------"))

    def test_validate_video_id_rejects_invalid_ids(self):
        self.assertFalse(utils._validate_video_id(""))
        self.assertFalse(utils._validate_video_id(None))
        self.assertFalse(utils._validate_video_id("short"))
        self.assertFalse(utils._validate_video_id("toolongid1234"))
        self.assertFalse(utils._validate_video_id("video id"))
        self.assertFalse(utils._validate_video_id("video@id!"))
        self.assertFalse(utils._validate_video_id("video.id"))

    @patch("ytap.utils.yt_dlp.YoutubeDL")
    def test_get_video_url_rejects_invalid_id_without_calling_yt_dlp(self, youtube_dl):
        self.assertEqual(utils.get_video_url("invalid"), "")
        self.assertEqual(utils.get_video_url(""), "")
        youtube_dl.assert_not_called()

    @patch("ytap.utils.get_video_url", return_value="https://audio.example/stream")
    @patch("ytap.utils.play_audio_with_vlc", return_value=True)
    @patch("ytap.utils.play_audio_with_mpv", return_value=True)
    @patch("ytap.utils.get_vlc_path", return_value="C:/VLC/vlc.exe")
    @patch("ytap.utils.get_mpv_path", return_value="C:/mpv/mpv.com")
    def test_windows_prefers_vlc_over_mpv(self, _mpv_path, _vlc_path, play_mpv, play_vlc, _url):
        with patch("ytap.utils.os.name", "nt"):
            self.assertTrue(utils.play_audio("video-id", "A song"))
        play_vlc.assert_called_once_with(
            "video-id", "A song", loop=False, video_url="https://audio.example/stream"
        )
        play_mpv.assert_not_called()

    @patch("ytap.utils.get_video_url", return_value="https://audio.example/stream")
    @patch("ytap.utils.play_audio_with_vlc", return_value=True)
    @patch("ytap.utils.play_audio_with_mpv", return_value=True)
    @patch("ytap.utils.get_vlc_path", return_value=None)
    @patch("ytap.utils.get_mpv_path", return_value="C:/mpv/mpv.com")
    def test_windows_falls_back_to_mpv_without_vlc(
        self, _mpv_path, _vlc_path, play_mpv, play_vlc, _url
    ):
        with patch("ytap.utils.os.name", "nt"):
            self.assertTrue(utils.play_audio("video-id", "A song"))
        play_mpv.assert_called_once_with(
            "video-id", "A song", loop=False, video_url="https://audio.example/stream"
        )
        play_vlc.assert_not_called()

    @patch("ytap.utils.get_video_url", return_value="https://audio.example/stream")
    @patch("ytap.utils.play_audio_with_vlc", return_value=True)
    @patch("ytap.utils.play_audio_with_mpv", return_value=True)
    @patch("ytap.utils.get_vlc_path", return_value="/usr/bin/vlc")
    @patch("ytap.utils.get_mpv_path", return_value="/usr/bin/mpv")
    def test_linux_prefers_mpv_over_vlc(self, _mpv_path, _vlc_path, play_mpv, play_vlc, _url):
        with patch("ytap.utils.os.name", "posix"):
            self.assertTrue(utils.play_audio("video-id", "A song"))
        play_mpv.assert_called_once_with(
            "video-id", "A song", loop=False, video_url="https://audio.example/stream"
        )
        play_vlc.assert_not_called()

    @patch("ytap.utils.get_video_url", return_value="https://audio.example/stream")
    @patch("ytap.utils.play_audio_with_vlc", return_value=True)
    @patch("ytap.utils.play_audio_with_mpv", return_value=True)
    @patch("ytap.utils.get_vlc_path", return_value="/usr/bin/vlc")
    @patch("ytap.utils.get_mpv_path", return_value=None)
    def test_linux_falls_back_to_vlc_without_mpv(
        self, _mpv_path, _vlc_path, play_mpv, play_vlc, _url
    ):
        with patch("ytap.utils.os.name", "posix"):
            self.assertTrue(utils.play_audio("video-id", "A song"))
        play_vlc.assert_called_once_with(
            "video-id", "A song", loop=False, video_url="https://audio.example/stream"
        )
        play_mpv.assert_not_called()

    @patch("ytap.utils._run_playback_ui")
    @patch("ytap.utils._MpvDriver")
    @patch("ytap.utils.subprocess.Popen")
    @patch(
        "ytap.utils.get_mpv_candidates",
        return_value=["C:/bundled/mpv.exe", "C:/mpv/mpv.exe"],
    )
    def test_mpv_tries_next_candidate_when_ipc_is_dead(
        self, _candidates, popen, driver_cls, run_ui
    ):
        # A bundled mpv that accepts the pipe but never answers IPC
        # must not hang playback: stop it and try the next binary.
        processes = [Mock(returncode=0), Mock(returncode=0)]
        popen.side_effect = processes
        driver_cls.connect.side_effect = [
            OSError("mpv IPC did not answer the handshake"),
            Mock(),
        ]
        self.assertTrue(
            utils.play_audio_with_mpv(
                "video-id", "A song", video_url="https://audio.example/stream"
            )
        )
        self.assertEqual(popen.call_count, 2)
        processes[0].wait.assert_called()
        run_ui.assert_called_once()

    @patch("ytap.utils.get_video_url", return_value="https://audio.example/stream")
    @patch("ytap.utils.play_audio_with_vlc", return_value=True)
    @patch("ytap.utils.play_audio_with_mpv", return_value=False)
    @patch("ytap.utils.get_vlc_path", return_value="/usr/bin/vlc")
    @patch("ytap.utils.get_mpv_path", return_value="/usr/bin/mpv")
    def test_play_audio_falls_back_when_first_player_fails(
        self, _mpv_path, _vlc_path, play_mpv, play_vlc, _url
    ):
        with patch("ytap.utils.os.name", "posix"):
            self.assertTrue(utils.play_audio("video-id", "A song"))
        play_mpv.assert_called_once()
        play_vlc.assert_called_once()

    @patch("builtins.input", return_value="\x03")
    @patch("ytap.utils._make_key_reader", return_value=(None, None))
    @patch("ytap.utils.shutil.which", return_value=None)
    def test_ctrl_c_char_at_menu_quits(self, _which, _keys, _input):
        # ConPTY terminals can deliver Ctrl+C as a raw ETX char at an
        # input() prompt instead of raising KeyboardInterrupt.
        # stdout is redirected: the menu prints emoji, which the
        # Windows CI console encoding (cp1252) cannot encode.
        with redirect_stdout(StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                utils.show_menu()

    @patch("builtins.input", return_value="2")
    @patch("ytap.utils._make_key_reader", return_value=(None, None))
    @patch("ytap.utils.shutil.which", return_value=None)
    def test_menu_accepts_number(self, _which, _keys, _input):
        with redirect_stdout(StringIO()):
            self.assertEqual(utils.show_menu(), "2")

    @patch("ytap.utils.shutil.which", return_value=None)
    def test_menu_reads_keys_directly(self, _which):
        keys = iter(["2", "\r"])
        with patch(
            "ytap.utils._make_key_reader",
            return_value=(lambda: next(keys, None), lambda: None),
        ):
            with redirect_stdout(StringIO()):
                self.assertEqual(utils.show_menu(), "2")

    @patch("ytap.utils.shutil.which", return_value=None)
    def test_menu_ctrl_c_key_quits(self, _which):
        keys = iter(["\x03"])
        with patch(
            "ytap.utils._make_key_reader",
            return_value=(lambda: next(keys, None), lambda: None),
        ):
            with redirect_stdout(StringIO()):
                with self.assertRaises(KeyboardInterrupt):
                    utils.show_menu()

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/fzf")
    def test_fzf_ctrl_c_quits(self, _which, run):
        run.return_value = Mock(returncode=130, stdout="")
        with self.assertRaises(KeyboardInterrupt):
            utils.select_option("A song (video-id)", "Select a video: ")

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/fzf")
    def test_fzf_timeout_is_no_input_not_cancel(self, _which, run):
        # An idle fzf must hit the same 600s guard as the numbered
        # prompts, and surface as InputTimeout — distinct from
        # Esc/Ctrl+C (returncode 130) so callers can tell an idle
        # terminal from a deliberate cancel.
        run.side_effect = utils.subprocess.TimeoutExpired(cmd="fzf", timeout=600)
        with self.assertRaises(utils.InputTimeout):
            utils.select_option("A song (video-id)", "Select a video: ")
        self.assertEqual(run.call_args.kwargs["timeout"], utils.PROMPT_TIMEOUT_SECONDS)

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/fzf")
    def test_fzf_menu_timeout_quits_cleanly(self, _which, run):
        run.side_effect = utils.subprocess.TimeoutExpired(cmd="fzf", timeout=600)
        with redirect_stdout(StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                utils.show_menu()

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/fzf")
    def test_fzf_search_query_timeout_is_no_input(self, _which, run):
        run.side_effect = utils.subprocess.TimeoutExpired(cmd="fzf", timeout=600)
        self.assertEqual(utils.get_search_query(), "")

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/fzf")
    def test_fzf_search_query_ctrl_c_quits(self, _which, run):
        # --print-query makes fzf print the typed query even when the
        # user aborts with Ctrl+C (returncode 130): the abort must
        # quit Ytap, not launch a search for the half-typed query.
        run.return_value = Mock(returncode=130, stdout="lofi\n")
        with self.assertRaises(KeyboardInterrupt):
            utils.get_search_query()

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/fzf")
    def test_fzf_search_query_error_is_no_input(self, _which, run):
        # Returncode 2 is an fzf error: no query, no search. (Returncode
        # 1 is the normal "Enter pressed, no match" path and still
        # returns the query — see test_fzf_query_is_passed_without_a_shell.)
        run.return_value = Mock(returncode=2, stdout="")
        self.assertEqual(utils.get_search_query(), "")

    def test_win_key_from_record(self):
        self.assertEqual(utils._win_key_from_record(0x25, "", True), "LEFT")
        self.assertEqual(utils._win_key_from_record(0x27, "", True), "RIGHT")
        self.assertEqual(utils._win_key_from_record(0x26, "", True), "UP")
        self.assertEqual(utils._win_key_from_record(0x28, "", True), "DOWN")
        self.assertEqual(utils._win_key_from_record(0x51, "q", True), "q")
        self.assertEqual(utils._win_key_from_record(0x20, " ", True), " ")
        self.assertEqual(utils._win_key_from_record(0x20, "", True), " ")
        self.assertIsNone(utils._win_key_from_record(0x51, "q", False))
        self.assertIsNone(utils._win_key_from_record(0x10, "", True))

    def test_mpv_driver_roundtrips_over_transport(self):
        import json as json_module
        import queue as queue_module

        class FakeTransport:
            def __init__(self):
                self.written = []
                self.lines = queue_module.Queue()

            def write(self, data):
                self.written.append(data)
                request = json_module.loads(data)
                if request["command"][0] == "get_property":
                    values = {
                        "playback-time": 12.0,
                        "duration": 225.0,
                        "pause": True,
                    }
                    self.lines.put(
                        json_module.dumps({
                            "error": "success",
                            "data": values[request["command"][1]],
                            "request_id": request["request_id"],
                        }).encode()
                        + b"\n"
                    )

            def readline(self):
                return self.lines.get(timeout=2)

            def close(self):
                pass

        transport = FakeTransport()
        process = Mock()
        process.poll.return_value = None
        driver = utils._MpvDriver(transport, process)
        state = driver.poll_state()
        self.assertEqual(state.position, 12.0)
        self.assertEqual(state.duration, 225.0)
        self.assertTrue(state.paused)
        driver.toggle_pause()
        last = json_module.loads(transport.written[-1])
        self.assertEqual(last["command"], ["cycle", "pause"])
        driver.close()

    @patch("ytap.utils._run_playback_ui", side_effect=KeyboardInterrupt)
    @patch("ytap.utils._make_key_reader", return_value=(None, None))
    def test_ctrl_c_during_playback_quits_ytap(self, _keys, _ui):
        process = Mock(returncode=0)
        driver = Mock()
        with self.assertRaises(KeyboardInterrupt):
            utils._drive_playback(process, driver, "mpv")
        driver.quit.assert_called()
        driver.close.assert_called_once()

    @patch("builtins.input", return_value="")
    @patch("ytap.utils.Console")
    def test_help_exit_clears_screen(self, console_cls, _input):
        utils.show_help()
        console = console_cls.return_value
        self.assertEqual(console.clear.call_count, 2)
        printed = console.print.call_args.args[0]
        self.assertIn("Ctrl+C", printed)

    def test_ytap_player_env_forces_mpv(self):
        with patch.dict("os.environ", {"YTAP_PLAYER": "mpv"}):
            with patch("ytap.utils.os.name", "nt"):
                order = utils._player_order()
        self.assertEqual([name for name, _get, _play in order], ["mpv"])

    def test_ytap_player_env_forces_vlc(self):
        with patch.dict("os.environ", {"YTAP_PLAYER": "VLC"}):
            with patch("ytap.utils.os.name", "posix"):
                order = utils._player_order()
        self.assertEqual([name for name, _get, _play in order], ["vlc"])

    def test_ytap_player_env_invalid_value_is_ignored(self):
        with patch.dict("os.environ", {"YTAP_PLAYER": "foobar"}):
            with patch("ytap.utils.os.name", "nt"):
                order = utils._player_order()
        self.assertEqual([name for name, _get, _play in order], ["vlc", "mpv"])

    def test_explicit_player_overrides_env(self):
        with patch.dict("os.environ", {"YTAP_PLAYER": "mpv"}):
            order = utils._player_order("vlc")
        self.assertEqual([name for name, _get, _play in order], ["vlc"])

    def test_explicit_player_is_case_insensitive(self):
        with patch.dict("os.environ", {}, clear=True):
            order = utils._player_order("MPV")
        self.assertEqual([name for name, _get, _play in order], ["mpv"])

    def test_supported_players_is_the_single_source_of_truth(self):
        # The property, not the literal value: argparse --player
        # choices and the playback registry both derive from
        # SUPPORTED_PLAYERS, so adding a player to the constant is
        # enough to wire it everywhere (and the import-time check
        # in utils fails loudly if the registry disagrees).
        from ytap.main import _build_parser

        player_action = next(
            action for action in _build_parser()._actions if action.dest == "player"
        )
        self.assertEqual(tuple(player_action.choices), utils.SUPPORTED_PLAYERS)
        registry = utils._player_registry()
        self.assertEqual(set(registry), set(utils.SUPPORTED_PLAYERS))
        for name in utils.SUPPORTED_PLAYERS:
            get_path, play = registry[name]
            self.assertIs(get_path, getattr(utils, f"get_{name}_path"))
            self.assertIs(play, getattr(utils, f"play_audio_with_{name}"))
            with patch.dict("os.environ", {}, clear=True):
                order = utils._player_order(name)
            self.assertEqual([entry[0] for entry in order], [name])

    @patch("ytap.utils.get_vlc_path", return_value=None)
    @patch("ytap.utils.get_mpv_path", return_value=None)
    def test_play_audio_reports_when_no_player_installed(self, _mpv_path, _vlc_path):
        output = StringIO()
        with redirect_stdout(output):
            self.assertFalse(utils.play_audio("video-id", "A song"))
        self.assertIn("No supported player found", output.getvalue())

    @patch("builtins.input", return_value="y")
    @patch("ytap.utils._make_key_reader", return_value=(None, None))
    @patch("ytap.utils.play_audio")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_passes_video_id_and_title_to_player(self, _api_key, get, play, _keys, _input):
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
        play.assert_called_once_with("video-id", "A song", loop=False, player=None)

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/fzf")
    def test_fzf_query_is_passed_without_a_shell(self, _which, run):
        run.return_value = Mock(returncode=1, stdout="A query\n")
        self.assertEqual(utils.get_search_query(), "A query")
        self.assertEqual(run.call_args.args[0][0], "/usr/bin/fzf")
        self.assertEqual(run.call_args.kwargs["input"], "")
        self.assertNotIn("shell", run.call_args.kwargs)


class ApiRetryTests(unittest.TestCase):
    @patch("ytap.utils.time.sleep")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_search_retries_server_error_then_succeeds(self, _api_key, get, sleep):
        get.side_effect = [_http_error(503), _search_response()]
        self.assertEqual(utils.search_youtube("test"), [("video-id", "A song")])
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once_with(1)

    @patch("ytap.utils.time.sleep")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_search_prints_error_after_final_failure(self, _api_key, get, sleep):
        get.side_effect = [_http_error(500), _http_error(500), _http_error(500)]
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(utils.search_youtube("test"), [])
        self.assertEqual(get.call_count, 3)
        self.assertIn("Error connecting to YouTube API", output.getvalue())

    @patch("ytap.utils.time.sleep")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_search_does_not_retry_client_error(self, _api_key, get, sleep):
        get.side_effect = _http_error(404)
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(utils.search_youtube("test"), [])
        self.assertEqual(get.call_count, 1)
        sleep.assert_not_called()
        self.assertIn("Error connecting to YouTube API", output.getvalue())

    @patch("ytap.utils.time.sleep")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_search_retries_network_error(self, _api_key, get, sleep):
        get.side_effect = [
            requests.exceptions.ConnectionError("boom"),
            _search_response(),
        ]
        self.assertEqual(utils.search_youtube("test"), [("video-id", "A song")])
        self.assertEqual(get.call_count, 2)

    @patch("ytap.utils.time.sleep")
    @patch("ytap.utils.play_audio")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_does_not_retry_client_error(self, _api_key, get, play, sleep):
        get.side_effect = _http_error(404)
        output = StringIO()
        with redirect_stdout(output):
            utils.play_playlist("playlist-id")
        self.assertEqual(get.call_count, 1)
        sleep.assert_not_called()
        play.assert_not_called()
        self.assertIn("Error fetching playlist", output.getvalue())

    @patch("ytap.utils.time.sleep")
    @patch("ytap.utils.play_audio")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_prints_error_after_final_failure(self, _api_key, get, play, sleep):
        get.side_effect = [_http_error(500), _http_error(500), _http_error(500)]
        output = StringIO()
        with redirect_stdout(output):
            utils.play_playlist("playlist-id")
        self.assertEqual(get.call_count, 3)
        play.assert_not_called()
        self.assertIn("Error fetching playlist", output.getvalue())


class PlaylistBehaviourTests(unittest.TestCase):
    def _two_track_response(self):
        response = Mock()
        response.json.return_value = {
            "items": [
                {"snippet": {"title": "One", "resourceId": {"videoId": "video-1"}}},
                {"snippet": {"title": "Two", "resourceId": {"videoId": "video-2"}}},
            ]
        }
        return response

    @patch("ytap.utils._read_text_line")
    @patch("ytap.utils.play_audio")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_without_confirm_never_prompts(self, _api_key, get, play, read):
        get.return_value = self._two_track_response()
        utils.play_playlist("playlist-id", confirm=False, player="vlc")
        read.assert_not_called()
        self.assertEqual(
            play.call_args_list,
            [
                unittest.mock.call("video-1", "One", loop=False, player="vlc"),
                unittest.mock.call("video-2", "Two", loop=False, player="vlc"),
            ],
        )

    @patch("ytap.utils._read_text_line", return_value="n")
    @patch("ytap.utils.play_audio")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_confirm_declined_plays_nothing(self, _api_key, get, play, _read):
        get.return_value = self._two_track_response()
        utils.play_playlist("playlist-id")
        play.assert_not_called()

    @patch("ytap.utils._read_text_line", side_effect=utils.InputTimeout)
    @patch("ytap.utils.play_audio")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_confirm_timeout_plays_nothing(self, _api_key, get, play, _read):
        get.return_value = self._two_track_response()
        utils.play_playlist("playlist-id")
        play.assert_not_called()

    def _page_response(self, video_ids, next_token=None):
        response = Mock()
        payload = {
            "items": [
                {"snippet": {"title": f"Song {video_id}", "resourceId": {"videoId": video_id}}}
                for video_id in video_ids
            ]
        }
        if next_token is not None:
            payload["nextPageToken"] = next_token
        response.json.return_value = payload
        return response

    @patch("ytap.utils.play_audio")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_follows_next_page_token(self, _api_key, get, play):
        # Playlists longer than one API page (50 tracks) must not be
        # silently truncated: follow nextPageToken to the end.
        get.side_effect = [
            self._page_response(["video-1", "video-2"], next_token="tok-2"),
            self._page_response(["video-3"]),
        ]
        utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args_list[1].kwargs["params"]["pageToken"], "tok-2")
        self.assertEqual(
            play.call_args_list,
            [
                unittest.mock.call("video-1", "Song video-1", loop=False, player=None),
                unittest.mock.call("video-2", "Song video-2", loop=False, player=None),
                unittest.mock.call("video-3", "Song video-3", loop=False, player=None),
            ],
        )

    @patch("ytap.utils.play_audio")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_pagination_stops_at_safety_cap(self, _api_key, get, play):
        # A playlist that keeps offering pages is fetched up to the
        # safety cap, not forever.
        page = [f"video-{index}" for index in range(50)]
        get.side_effect = [
            self._page_response(page, next_token=f"tok-{index}") for index in range(20)
        ]
        utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(play.call_count, utils.PLAYLIST_MAX_TRACKS)
        self.assertEqual(get.call_count, utils.PLAYLIST_MAX_TRACKS // 50)

    @patch("ytap.utils.time.sleep")
    @patch("ytap.utils.play_audio")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_later_page_failure_plays_fetched_tracks(self, _api_key, get, play, _sleep):
        # If a later page fails after retries, the tracks already
        # fetched still play, and the error is reported.
        get.side_effect = [
            self._page_response(["video-1", "video-2"], next_token="tok-2"),
            _http_error(404),
        ]
        output = StringIO()
        with redirect_stdout(output):
            utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(play.call_count, 2)
        self.assertIn("Error fetching the rest of the playlist", output.getvalue())

    @patch("ytap.utils.play_audio")
    @patch("ytap.utils.requests.get")
    @patch("ytap.utils.load_api_key", return_value="test-key")
    def test_playlist_loop_replays_whole_playlist(self, _api_key, get, play):
        get.return_value = self._two_track_response()
        play.side_effect = [None, None, KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt):
            utils.play_playlist("playlist-id", loop=True, confirm=False)
        self.assertEqual(play.call_count, 3)
        self.assertEqual(
            play.call_args_list[2],
            unittest.mock.call("video-1", "One", loop=False, player=None),
        )


class PromptTimeoutTests(unittest.TestCase):
    @patch("ytap.utils._make_key_reader", return_value=(lambda: None, lambda: None))
    def test_read_text_line_raises_input_timeout(self, _keys):
        with self.assertRaises(utils.InputTimeout):
            utils._read_text_line("Prompt: ", timeout=0.05)

    @patch("ytap.utils.shutil.which", return_value=None)
    @patch("ytap.utils._read_text_line", side_effect=utils.InputTimeout)
    def test_search_query_timeout_is_no_input(self, _read, _which):
        self.assertEqual(utils.get_search_query(), "")

    @patch("ytap.utils.shutil.which", return_value=None)
    @patch("ytap.utils._read_text_line", side_effect=utils.InputTimeout)
    def test_selection_timeout_selects_nothing(self, _read, _which):
        self.assertIsNone(utils.select_option("Title (video-id)", "Choose:"))

    @patch("ytap.utils.shutil.which", return_value=None)
    @patch("ytap.utils._read_text_line", side_effect=utils.InputTimeout)
    def test_menu_timeout_quits_cleanly(self, _read, _which):
        # stdout is redirected: the menu prints emoji, which the
        # Windows CI console encoding (cp1252) cannot encode.
        with redirect_stdout(StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                utils.show_menu()


if __name__ == "__main__":
    unittest.main()
