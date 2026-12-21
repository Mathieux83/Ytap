import os
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from io import StringIO
from unittest.mock import Mock, mock_open, patch

import requests

from ytap import catalogue, keyboard, utils
from ytap.keyboard import Key


def _http_error(status):
    error = requests.exceptions.HTTPError(f"HTTP {status}")
    error.response = Mock(status_code=status)
    return error


def _google_error(status, reason=None, message=None, headers=None, text=None):
    """HTTPError whose response mirrors a Google API error payload."""
    error = requests.exceptions.HTTPError(text or f"HTTP {status}")
    response = Mock(status_code=status)
    response.headers = headers or {}
    detail = {}
    if reason is not None:
        detail["errors"] = [{"reason": reason, "message": message or ""}]
    if message is not None:
        detail["message"] = message
    response.json.return_value = {"error": detail} if detail else {}
    error.response = response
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
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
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
            catalogue.search_videos("test"),
            [catalogue.Track("video-id", 'Title with "quotes" and café')],
        )
        # The API key travels in a header, never in the query string,
        # so it cannot leak through a printed request URL.
        self.assertNotIn("key", get.call_args.kwargs["params"])
        self.assertEqual(get.call_args.kwargs["headers"]["x-goog-api-key"], "test-key")

    @patch("ytap.utils.subprocess.run")
    @patch("ytap.utils.shutil.which", return_value="/usr/bin/fzf")
    def test_fzf_receives_options_as_stdin_without_shell(self, _which, run):
        options = 'Title with "quotes" and café (video-id)'
        run.return_value = Mock(returncode=0, stdout=options + "\n")
        self.assertEqual(utils.select_option(options, "Choose: "), "video-id")
        self.assertEqual(run.call_args.kwargs["input"], options)
        self.assertNotIn("shell", run.call_args.kwargs)

    @patch("builtins.input", return_value="1")
    @patch("ytap.keyboard.make_key_reader", return_value=None)
    @patch("ytap.utils.shutil.which", return_value=None)
    def test_numeric_selection_is_fallback_when_fzf_missing(self, _which, _keys, _input):
        self.assertEqual(utils.select_option("Title (video-id)", "Choose:"), "video-id")

    @patch("ytap.utils.shutil.which", return_value=None)
    def test_optional_player_detection_when_programs_are_missing(self, _which):
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(utils.get_mpv_path())
            self.assertIsNone(utils.get_vlc_path())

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

    @patch("ytap.playback.get_vlc_path", return_value=None)
    @patch("ytap.playback.get_mpv_candidates", return_value=[])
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
        self.assertFalse(utils._dispatch_key(driver, Key.character(" ")))
        driver.toggle_pause.assert_called_once()
        self.assertFalse(utils._dispatch_key(driver, Key.RIGHT))
        driver.seek.assert_called_once_with(5)
        self.assertFalse(utils._dispatch_key(driver, Key.character("9")))
        driver.volume.assert_called_once_with(-1)
        self.assertTrue(utils._dispatch_key(driver, Key.character("q")))
        driver.quit.assert_called_once()
        self.assertFalse(utils._dispatch_key(driver, Key.character("x")))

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
        keys = iter([Key.character(" "), Key.character("q")])
        out = StringIO()
        console = Console(file=out, force_terminal=True, width=100)
        utils._run_playback_ui(driver, read_key=lambda: next(keys, None), console=console)
        self.assertEqual(driver.calls, ["pause", "quit"])
        self.assertIn("Space pause", out.getvalue())

    @patch("ytap.playback.run_playback_ui")
    @patch("ytap.playback.MpvDriver")
    @patch("ytap.playback.subprocess.Popen")
    @patch("ytap.playback.resolve_audio_url", return_value="https://audio.example/stream")
    @patch("ytap.drivers.mpv.shutil.which", return_value="/usr/bin/mpv")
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

    @patch("ytap.playback.run_playback_ui")
    @patch("ytap.playback.VlcDriver")
    @patch("ytap.playback.free_tcp_port", return_value=42123)
    @patch("ytap.playback.subprocess.Popen")
    @patch("ytap.playback.resolve_audio_url", return_value="https://audio.example/stream")
    @patch("ytap.playback.get_vlc_path", return_value="/usr/bin/vlc")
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
            patch("ytap.drivers.mpv.os.name", "nt"),
            patch("ytap.drivers.mpv.shutil.which", side_effect=paths.get),
        ):
            self.assertEqual(utils.get_mpv_path(), "C:/mpv/mpv.com")

    def test_windows_falls_back_to_sibling_mpv_com(self):
        with (
            patch("ytap.drivers.mpv.os.name", "nt"),
            patch(
                "ytap.drivers.mpv.shutil.which",
                side_effect=lambda cmd: "C:/mpv/mpv.exe" if cmd == "mpv" else None,
            ),
            patch("ytap.drivers.mpv.os.path.isfile", return_value=True),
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
            patch("ytap.drivers.mpv.os.name", "nt"),
            patch(
                "ytap.drivers.mpv.shutil.which",
                side_effect=lambda cmd: "C:/scoop/shims/mpv.exe" if cmd == "mpv" else None,
            ),
            patch(
                "ytap.drivers.mpv.os.path.isfile",
                side_effect=lambda path: path in existing,
            ),
            patch("builtins.open", mock_open(read_data=shim_contents)),
        ):
            self.assertEqual(
                utils.get_mpv_path(),
                os.path.join("C:/scoop/apps/mpv/current", "mpv.com"),
            )

    @patch("ytap.catalogue.yt_dlp.YoutubeDL")
    def test_video_url_uses_yt_dlp_python_api(self, youtube_dl):
        downloader = youtube_dl.return_value.__enter__.return_value
        downloader.extract_info.return_value = {"url": "https://audio.example/stream"}
        self.assertEqual(catalogue.resolve_audio_url("dQw4w9WgXcQ"), "https://audio.example/stream")
        downloader.extract_info.assert_called_once_with(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            download=False,
        )

    def test_validate_video_id_accepts_valid_ids(self):
        self.assertTrue(catalogue._validate_video_id("dQw4w9WgXcQ"))
        self.assertTrue(catalogue._validate_video_id("abcdefghijk"))
        self.assertTrue(catalogue._validate_video_id("ABCDEFGHIJK"))
        self.assertTrue(catalogue._validate_video_id("0123456789a"))
        self.assertTrue(catalogue._validate_video_id("a-b_c_d-e-f"))
        self.assertTrue(catalogue._validate_video_id("-----------"))

    def test_validate_video_id_rejects_invalid_ids(self):
        self.assertFalse(catalogue._validate_video_id(""))
        self.assertFalse(catalogue._validate_video_id(None))
        self.assertFalse(catalogue._validate_video_id("short"))
        self.assertFalse(catalogue._validate_video_id("toolongid1234"))
        self.assertFalse(catalogue._validate_video_id("video id"))
        self.assertFalse(catalogue._validate_video_id("video@id!"))
        self.assertFalse(catalogue._validate_video_id("video.id"))

    @patch("ytap.catalogue.yt_dlp.YoutubeDL")
    def test_get_video_url_rejects_invalid_id_without_calling_yt_dlp(self, youtube_dl):
        self.assertEqual(catalogue.resolve_audio_url("invalid"), "")
        self.assertEqual(catalogue.resolve_audio_url(""), "")
        youtube_dl.assert_not_called()

    @patch("ytap.playback.resolve_audio_url", return_value="https://audio.example/stream")
    @patch("ytap.playback.play_audio_with_vlc", return_value=True)
    @patch("ytap.playback.play_audio_with_mpv", return_value=True)
    @patch("ytap.playback.get_vlc_path", return_value="C:/VLC/vlc.exe")
    @patch("ytap.playback.get_mpv_path", return_value="C:/mpv/mpv.com")
    def test_windows_prefers_vlc_over_mpv(self, _mpv_path, _vlc_path, play_mpv, play_vlc, _url):
        # Empty env: a developer's YTAP_PLAYER must not force a player here.
        with patch("ytap.playback.os.name", "nt"), patch.dict("os.environ", {}, clear=True):
            self.assertTrue(utils.play_audio("video-id", "A song"))
        play_vlc.assert_called_once_with(
            "video-id", "A song", loop=False, video_url="https://audio.example/stream"
        )
        play_mpv.assert_not_called()

    @patch("ytap.playback.resolve_audio_url", return_value="https://audio.example/stream")
    @patch("ytap.playback.play_audio_with_vlc", return_value=True)
    @patch("ytap.playback.play_audio_with_mpv", return_value=True)
    @patch("ytap.playback.get_vlc_path", return_value=None)
    @patch("ytap.playback.get_mpv_path", return_value="C:/mpv/mpv.com")
    def test_windows_falls_back_to_mpv_without_vlc(
        self, _mpv_path, _vlc_path, play_mpv, play_vlc, _url
    ):
        # Empty env: a developer's YTAP_PLAYER must not force a player here.
        with patch("ytap.playback.os.name", "nt"), patch.dict("os.environ", {}, clear=True):
            self.assertTrue(utils.play_audio("video-id", "A song"))
        play_mpv.assert_called_once_with(
            "video-id", "A song", loop=False, video_url="https://audio.example/stream"
        )
        play_vlc.assert_not_called()

    @patch("ytap.playback.resolve_audio_url", return_value="https://audio.example/stream")
    @patch("ytap.playback.play_audio_with_vlc", return_value=True)
    @patch("ytap.playback.play_audio_with_mpv", return_value=True)
    @patch("ytap.playback.get_vlc_path", return_value="/usr/bin/vlc")
    @patch("ytap.playback.get_mpv_path", return_value="/usr/bin/mpv")
    def test_linux_prefers_mpv_over_vlc(self, _mpv_path, _vlc_path, play_mpv, play_vlc, _url):
        # Empty env: a developer's YTAP_PLAYER must not force a player here.
        with patch("ytap.playback.os.name", "posix"), patch.dict("os.environ", {}, clear=True):
            self.assertTrue(utils.play_audio("video-id", "A song"))
        play_mpv.assert_called_once_with(
            "video-id", "A song", loop=False, video_url="https://audio.example/stream"
        )
        play_vlc.assert_not_called()

    @patch("ytap.playback.resolve_audio_url", return_value="https://audio.example/stream")
    @patch("ytap.playback.play_audio_with_vlc", return_value=True)
    @patch("ytap.playback.play_audio_with_mpv", return_value=True)
    @patch("ytap.playback.get_vlc_path", return_value="/usr/bin/vlc")
    @patch("ytap.playback.get_mpv_path", return_value=None)
    def test_linux_falls_back_to_vlc_without_mpv(
        self, _mpv_path, _vlc_path, play_mpv, play_vlc, _url
    ):
        # Empty env: a developer's YTAP_PLAYER must not force a player here.
        with patch("ytap.playback.os.name", "posix"), patch.dict("os.environ", {}, clear=True):
            self.assertTrue(utils.play_audio("video-id", "A song"))
        play_vlc.assert_called_once_with(
            "video-id", "A song", loop=False, video_url="https://audio.example/stream"
        )
        play_mpv.assert_not_called()

    @patch("ytap.playback.run_playback_ui")
    @patch("ytap.playback.MpvDriver")
    @patch("ytap.playback.subprocess.Popen")
    @patch(
        "ytap.playback.get_mpv_candidates",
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

    @patch("ytap.playback.resolve_audio_url", return_value="https://audio.example/stream")
    @patch("ytap.playback.play_audio_with_vlc", return_value=True)
    @patch("ytap.playback.play_audio_with_mpv", return_value=False)
    @patch("ytap.playback.get_vlc_path", return_value="/usr/bin/vlc")
    @patch("ytap.playback.get_mpv_path", return_value="/usr/bin/mpv")
    def test_play_audio_falls_back_when_first_player_fails(
        self, _mpv_path, _vlc_path, play_mpv, play_vlc, _url
    ):
        # Empty env: a developer's YTAP_PLAYER must not force a player here.
        with patch("ytap.playback.os.name", "posix"), patch.dict("os.environ", {}, clear=True):
            self.assertTrue(utils.play_audio("video-id", "A song"))
        play_mpv.assert_called_once()
        play_vlc.assert_called_once()

    @patch("builtins.input", return_value="\x03")
    @patch("ytap.keyboard.make_key_reader", return_value=None)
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
    @patch("ytap.keyboard.make_key_reader", return_value=None)
    @patch("ytap.utils.shutil.which", return_value=None)
    def test_menu_accepts_number(self, _which, _keys, _input):
        with redirect_stdout(StringIO()):
            self.assertEqual(utils.show_menu(), "2")

    @patch("ytap.utils.shutil.which", return_value=None)
    def test_menu_reads_keys_directly(self, _which):
        keys = iter([Key.character("2"), Key.ENTER])
        reader = Mock(read_key=lambda: next(keys, None))
        with patch("ytap.keyboard.make_key_reader", return_value=reader):
            with redirect_stdout(StringIO()):
                self.assertEqual(utils.show_menu(), "2")

    @patch("ytap.utils.shutil.which", return_value=None)
    def test_menu_ctrl_c_key_quits(self, _which):
        # Ctrl+C is raised by the key adapter itself (unique
        # semantic), never delivered as an ordinary key.
        reader = Mock()
        reader.read_key.side_effect = KeyboardInterrupt
        with patch("ytap.keyboard.make_key_reader", return_value=reader):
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
        with self.assertRaises(keyboard.InputTimeout):
            utils.select_option("A song (video-id)", "Select a video: ")
        self.assertEqual(run.call_args.kwargs["timeout"], keyboard.PROMPT_TIMEOUT_SECONDS)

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

    @patch("ytap.playback.run_playback_ui", side_effect=KeyboardInterrupt)
    @patch("ytap.keyboard.make_key_reader", return_value=None)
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
            with patch("ytap.playback.os.name", "nt"):
                order = utils._player_order()
        self.assertEqual([name for name, _get, _play in order], ["mpv"])

    def test_ytap_player_env_forces_vlc(self):
        with patch.dict("os.environ", {"YTAP_PLAYER": "VLC"}):
            with patch("ytap.playback.os.name", "posix"):
                order = utils._player_order()
        self.assertEqual([name for name, _get, _play in order], ["vlc"])

    def test_ytap_player_env_invalid_value_is_ignored(self):
        with patch.dict("os.environ", {"YTAP_PLAYER": "foobar"}):
            with patch("ytap.playback.os.name", "nt"):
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
        choices = player_action.choices
        self.assertIsNotNone(choices)
        # assert narrows for ty; assertIsNotNone keeps the failure message.
        assert choices is not None
        self.assertEqual(tuple(choices), utils.SUPPORTED_PLAYERS)
        registry = utils._player_registry()
        self.assertEqual(set(registry), set(utils.SUPPORTED_PLAYERS))
        for name in utils.SUPPORTED_PLAYERS:
            get_path, play = registry[name]
            self.assertIs(get_path, getattr(utils, f"get_{name}_path"))
            self.assertIs(play, getattr(utils, f"play_audio_with_{name}"))
            with patch.dict("os.environ", {}, clear=True):
                order = utils._player_order(name)
            self.assertEqual([entry[0] for entry in order], [name])

    @patch("ytap.playback.get_vlc_path", return_value=None)
    @patch("ytap.playback.get_mpv_path", return_value=None)
    def test_play_audio_reports_when_no_player_installed(self, _mpv_path, _vlc_path):
        output = StringIO()
        with redirect_stdout(output):
            self.assertFalse(utils.play_audio("video-id", "A song"))
        self.assertIn("No supported player found", output.getvalue())

    @patch("builtins.input", return_value="y")
    @patch("ytap.keyboard.make_key_reader", return_value=None)
    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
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


class ApiSecurityTests(unittest.TestCase):
    SECRET = "SECRET-KEY-12345"

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value=SECRET)
    def test_invalid_key_error_never_leaks_key_or_url(self, _api_key, get, _sleep):
        leaky_text = (
            "400 Client Error for url: "
            f"https://www.googleapis.com/youtube/v3/search?key={self.SECRET}&q=x"
        )
        get.side_effect = _google_error(
            400,
            reason="keyInvalid",
            message="API key not valid. Please pass a valid API key.",
            text=leaky_text,
        )
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(catalogue.YtapApiError) as raised:
                catalogue.search_videos("test")
        shown = str(raised.exception) + stdout.getvalue() + stderr.getvalue()
        self.assertNotIn(self.SECRET, shown)
        self.assertNotIn("googleapis.com", shown)
        self.assertNotIn("key=", shown)
        self.assertEqual(raised.exception.kind, "invalid_key")
        self.assertIn("ytap configure", str(raised.exception))

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value=SECRET)
    def test_quota_error_is_distinct_and_sanitized(self, _api_key, get, _sleep):
        get.side_effect = _google_error(
            403,
            reason="quotaExceeded",
            message=(
                "The request cannot be completed because you have exceeded "
                f"your quota. key={self.SECRET}"
            ),
        )
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(raised.exception.kind, "quota")
        self.assertIn("quota", str(raised.exception).lower())
        self.assertNotIn(self.SECRET, str(raised.exception))
        self.assertNotIn("key=", str(raised.exception))

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value=SECRET)
    def test_network_error_message_is_generic_and_secret_free(self, _api_key, get, _sleep):
        get.side_effect = requests.exceptions.ConnectionError(
            f"HTTPSConnectionPool failed for key={self.SECRET}"
        )
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(get.call_count, 3)
        self.assertEqual(raised.exception.kind, "network")
        self.assertNotIn(self.SECRET, str(raised.exception))

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value=None)
    def test_missing_key_raises_typed_error(self, _api_key, get):
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(raised.exception.kind, "missing_key")
        get.assert_not_called()

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value=SECRET)
    def test_playlist_request_uses_header_not_query_key(self, _api_key, get):
        get.return_value = _playlist_response()
        with patch("ytap.utils.play_audio"):
            utils.play_playlist("playlist-id", confirm=False)
        self.assertNotIn("key", get.call_args.kwargs["params"])
        self.assertEqual(get.call_args.kwargs["headers"]["x-goog-api-key"], self.SECRET)


class ApiRetryTests(unittest.TestCase):
    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_retries_server_error_then_succeeds(self, _api_key, get, sleep):
        get.side_effect = [_http_error(503), _search_response()]
        self.assertEqual(catalogue.search_videos("test"), [catalogue.Track("video-id", "A song")])
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once_with(1)

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_prints_error_after_final_failure(self, _api_key, get, sleep):
        get.side_effect = [_http_error(500), _http_error(500), _http_error(500)]
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(get.call_count, 3)
        self.assertEqual(raised.exception.kind, "server")
        self.assertIn("HTTP 500", str(raised.exception))

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_does_not_retry_client_error(self, _api_key, get, sleep):
        get.side_effect = _http_error(404)
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(get.call_count, 1)
        sleep.assert_not_called()
        self.assertEqual(raised.exception.kind, "client")
        self.assertIn("HTTP 404", str(raised.exception))

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_retries_429_honoring_retry_after_seconds(self, _api_key, get, sleep):
        get.side_effect = [
            _google_error(429, headers={"Retry-After": "2"}),
            _search_response(),
        ]
        self.assertEqual(catalogue.search_videos("test"), [catalogue.Track("video-id", "A song")])
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once_with(2)

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_retry_after_is_capped(self, _api_key, get, sleep):
        get.side_effect = [
            _google_error(429, headers={"Retry-After": "3600"}),
            _search_response(),
        ]
        self.assertEqual(catalogue.search_videos("test"), [catalogue.Track("video-id", "A song")])
        sleep.assert_called_once_with(catalogue.RETRY_AFTER_MAX_SECONDS)

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_retry_after_http_date_is_honored(self, _api_key, get, sleep):
        when = datetime.now(UTC) + timedelta(seconds=5)
        get.side_effect = [
            _google_error(429, headers={"Retry-After": format_datetime(when)}),
            _search_response(),
        ]
        self.assertEqual(catalogue.search_videos("test"), [catalogue.Track("video-id", "A song")])
        (delay,), _kwargs = sleep.call_args
        self.assertGreater(delay, 0)
        self.assertLessEqual(delay, 5)

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_invalid_retry_after_falls_back_to_backoff(self, _api_key, get, sleep):
        get.side_effect = [
            _google_error(429, headers={"Retry-After": "soon"}),
            _search_response(),
        ]
        self.assertEqual(catalogue.search_videos("test"), [catalogue.Track("video-id", "A song")])
        sleep.assert_called_once_with(1)

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_429_after_final_attempt_raises_rate_limited(self, _api_key, get, sleep):
        get.side_effect = [_google_error(429)] * 3
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(get.call_count, 3)
        self.assertEqual(raised.exception.kind, "rate_limited")

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_retries_network_error(self, _api_key, get, sleep):
        get.side_effect = [
            requests.exceptions.ConnectionError("boom"),
            _search_response(),
        ]
        self.assertEqual(catalogue.search_videos("test"), [catalogue.Track("video-id", "A song")])
        self.assertEqual(get.call_count, 2)

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_does_not_retry_client_error(self, _api_key, get, play, sleep):
        get.side_effect = _http_error(404)
        with self.assertRaises(catalogue.YtapApiError) as raised:
            utils.play_playlist("playlist-id")
        self.assertEqual(get.call_count, 1)
        sleep.assert_not_called()
        play.assert_not_called()
        self.assertEqual(raised.exception.kind, "client")

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_prints_error_after_final_failure(self, _api_key, get, play, sleep):
        get.side_effect = [_http_error(500), _http_error(500), _http_error(500)]
        with self.assertRaises(catalogue.YtapApiError) as raised:
            utils.play_playlist("playlist-id")
        self.assertEqual(get.call_count, 3)
        play.assert_not_called()
        self.assertEqual(raised.exception.kind, "server")


class MalformedResponseTests(unittest.TestCase):
    def _response(self, payload=None, json_error=None):
        response = Mock()
        if json_error is not None:
            response.json.side_effect = json_error
        else:
            response.json.return_value = payload
        return response

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_invalid_json_is_clean_api_error(self, _api_key, get):
        get.return_value = self._response(json_error=ValueError("not json"))
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(raised.exception.kind, "malformed")

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_non_dict_payload_is_clean_api_error(self, _api_key, get):
        get.return_value = self._response(payload=["not", "a", "dict"])
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(raised.exception.kind, "malformed")

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_non_list_items_is_clean_api_error(self, _api_key, get):
        get.return_value = self._response(payload={"items": {"videoId": "x"}})
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(raised.exception.kind, "malformed")

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_error_payload_on_200_is_typed_error(self, _api_key, get):
        get.return_value = self._response(
            payload={"error": {"errors": [{"reason": "quotaExceeded"}], "message": "quota"}}
        )
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(raised.exception.kind, "quota")

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_backend_error_payload_on_200_is_server_error(self, _api_key, get):
        get.return_value = self._response(
            payload={"error": {"errors": [{"reason": "backendError"}], "message": "boom"}}
        )
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertEqual(raised.exception.kind, "server")
        self.assertNotIn("Check your connection", str(raised.exception))

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_unmapped_reason_on_200_is_not_network_error(self, _api_key, get):
        get.return_value = self._response(
            payload={"error": {"errors": [{"reason": "someNewReason"}], "message": "odd"}}
        )
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertNotEqual(raised.exception.kind, "network")
        self.assertNotIn("Check your connection", str(raised.exception))

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_error_payload_without_reason_on_200_is_not_network(self, _api_key, get):
        get.return_value = self._response(payload={"error": {"message": "boom"}})
        with self.assertRaises(catalogue.YtapApiError) as raised:
            catalogue.search_videos("test")
        self.assertNotEqual(raised.exception.kind, "network")
        self.assertNotIn("Check your connection", str(raised.exception))

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_skips_malformed_items(self, _api_key, get):
        get.return_value = self._response(
            payload={
                "items": [
                    {"id": {"videoId": "good"}, "snippet": {"title": "Good"}},
                    {"snippet": {"title": "No id"}},
                    {"id": "not-a-dict", "snippet": {"title": "Bad id"}},
                    {"id": {"videoId": "no-snippet"}},
                    {"id": {"videoId": "bad-title"}, "snippet": {"title": 42}},
                    {"id": {"videoId": ""}, "snippet": {"title": "Empty id"}},
                    {"id": {"videoId": 7}, "snippet": {"title": "Numeric id"}},
                    "not-a-dict",
                    None,
                ]
            }
        )
        self.assertEqual(catalogue.search_videos("test"), [catalogue.Track("good", "Good")])

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_search_empty_items_is_genuine_no_results(self, _api_key, get):
        get.return_value = self._response(payload={"items": []})
        self.assertEqual(catalogue.search_videos("test"), [])

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_invalid_json_first_page_raises(self, _api_key, get, play):
        get.return_value = self._response(json_error=ValueError("not json"))
        with self.assertRaises(catalogue.YtapApiError) as raised:
            utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(raised.exception.kind, "malformed")
        play.assert_not_called()

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_non_list_items_raises(self, _api_key, get, play):
        get.return_value = self._response(payload={"items": "nope"})
        with self.assertRaises(catalogue.YtapApiError) as raised:
            utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(raised.exception.kind, "malformed")
        play.assert_not_called()

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_skips_malformed_items(self, _api_key, get, play):
        get.return_value = self._response(
            payload={
                "items": [
                    {"snippet": {"title": "Good", "resourceId": {"videoId": "good"}}},
                    {"snippet": {"title": "No resource"}},
                    {"snippet": {"title": 42, "resourceId": {"videoId": "bad-title"}}},
                    {"snippet": {"resourceId": {"videoId": "no-title"}}},
                    {"snippet": {"title": "Bad resource", "resourceId": "x"}},
                    {"snippet": "not-a-dict"},
                    None,
                ]
            }
        )
        utils.play_playlist("playlist-id", confirm=False)
        play.assert_called_once_with("good", "Good", loop=False, player=None)

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_later_page_malformed_plays_fetched(self, _api_key, get, play):
        good_page = self._response(
            payload={
                "items": [{"snippet": {"title": "One", "resourceId": {"videoId": "v1"}}}],
                "nextPageToken": "tok-2",
            }
        )
        get.side_effect = [good_page, self._response(json_error=ValueError("bad"))]
        output = StringIO()
        with redirect_stdout(output):
            utils.play_playlist("playlist-id", confirm=False)
        play.assert_called_once_with("v1", "One", loop=False, player=None)
        self.assertIn("Error fetching the rest of the playlist", output.getvalue())

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_empty_is_no_videos_not_error(self, _api_key, get, play):
        get.return_value = self._response(payload={"items": []})
        output = StringIO()
        with redirect_stdout(output):
            utils.play_playlist("playlist-id", confirm=False)
        play.assert_not_called()
        self.assertIn("No videos found in the playlist.", output.getvalue())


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

    @patch("ytap.keyboard.read_line")
    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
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

    @patch("ytap.keyboard.read_line", return_value="n")
    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_confirm_declined_plays_nothing(self, _api_key, get, play, _read):
        get.return_value = self._two_track_response()
        utils.play_playlist("playlist-id")
        play.assert_not_called()

    @patch("ytap.keyboard.read_line", side_effect=keyboard.InputTimeout)
    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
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
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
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
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_pagination_stops_at_safety_cap(self, _api_key, get, play):
        # A playlist that keeps offering pages is fetched up to the
        # safety cap, not forever, and truncation is never silent.
        page = [f"video-{index}" for index in range(50)]
        get.side_effect = [
            self._page_response(page, next_token=f"tok-{index}") for index in range(20)
        ]
        output = StringIO()
        with redirect_stdout(output):
            result = utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(play.call_count, catalogue.PLAYLIST_MAX_TRACKS)
        self.assertEqual(get.call_count, catalogue.PLAYLIST_MAX_TRACKS // 50)
        self.assertIn("only the first 500", output.getvalue())
        self.assertTrue(result)

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_repeated_token_stops_pagination(self, _api_key, get, play):
        get.side_effect = [
            self._page_response(["video-1"], next_token="tok-loop"),
            self._page_response(["video-2"], next_token="tok-loop"),
            self._page_response(["video-3"], next_token="tok-loop"),
        ]
        output = StringIO()
        with redirect_stdout(output):
            result = utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(play.call_count, 2)
        self.assertIn("pagination stopped", output.getvalue())
        self.assertFalse(result)

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_empty_page_with_token_stops(self, _api_key, get, play):
        get.side_effect = [
            self._page_response(["video-1"], next_token="tok-2"),
            self._page_response([], next_token="tok-3"),
            self._page_response(["video-2"]),
        ]
        output = StringIO()
        with redirect_stdout(output):
            result = utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(play.call_count, 1)
        self.assertIn("pagination stopped", output.getvalue())
        self.assertFalse(result)

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_empty_first_page_with_token_is_api_error(self, _api_key, get, play):
        get.side_effect = [self._page_response([], next_token="tok-2")] * 5
        with self.assertRaises(catalogue.YtapApiError) as raised:
            utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(raised.exception.kind, "malformed")
        play.assert_not_called()

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_page_bound_stops_endless_tokens(self, _api_key, get, play):
        counter = {"page": 0}

        def endless(*_args, **_kwargs):
            counter["page"] += 1
            return self._page_response(
                [f"video-{counter['page']}"], next_token=f"tok-{counter['page']}"
            )

        get.side_effect = endless
        output = StringIO()
        with redirect_stdout(output):
            result = utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(get.call_count, catalogue.PLAYLIST_MAX_PAGES)
        self.assertEqual(play.call_count, catalogue.PLAYLIST_MAX_PAGES)
        self.assertIn("pagination stopped", output.getvalue())
        self.assertFalse(result)

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_non_string_token_ends_pagination(self, _api_key, get, play):
        get.return_value = self._page_response(["video-1"], next_token=42)
        result = utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(play.call_count, 1)
        self.assertTrue(result)

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_success_returns_true(self, _api_key, get, play):
        get.return_value = self._two_track_response()
        self.assertTrue(utils.play_playlist("playlist-id", confirm=False))

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_playlist_later_page_failure_plays_fetched_tracks(self, _api_key, get, play, _sleep):
        # If a later page fails after retries, the tracks already
        # fetched still play, and the error is reported.
        get.side_effect = [
            self._page_response(["video-1", "video-2"], next_token="tok-2"),
            _http_error(404),
        ]
        output = StringIO()
        with redirect_stdout(output):
            result = utils.play_playlist("playlist-id", confirm=False)
        self.assertEqual(play.call_count, 2)
        self.assertIn("Error fetching the rest of the playlist", output.getvalue())
        self.assertFalse(result)

    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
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
    @patch(
        "ytap.keyboard.make_key_reader",
        return_value=Mock(read_key=lambda: None),
    )
    def test_read_line_raises_input_timeout(self, _keys):
        with redirect_stdout(StringIO()):
            with self.assertRaises(keyboard.InputTimeout):
                keyboard.read_line("Prompt: ", timeout=0.05)

    @patch("ytap.utils.shutil.which", return_value=None)
    @patch("ytap.keyboard.read_line", side_effect=keyboard.InputTimeout)
    def test_search_query_timeout_is_no_input(self, _read, _which):
        self.assertEqual(utils.get_search_query(), "")

    @patch("ytap.utils.shutil.which", return_value=None)
    @patch("ytap.keyboard.read_line", side_effect=keyboard.InputTimeout)
    def test_selection_timeout_selects_nothing(self, _read, _which):
        self.assertIsNone(utils.select_option("Title (video-id)", "Choose:"))

    @patch("ytap.utils.shutil.which", return_value=None)
    @patch("ytap.keyboard.read_line", side_effect=keyboard.InputTimeout)
    def test_menu_timeout_quits_cleanly(self, _read, _which):
        # stdout is redirected: the menu prints emoji, which the
        # Windows CI console encoding (cp1252) cannot encode.
        with redirect_stdout(StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                utils.show_menu()


class PlaylistStatusTests(unittest.TestCase):
    """play_playlist reports success/failure so main() can map it
    to an exit status: True = played or deliberate no-op (declined
    confirm, idle confirm), False = handled operational failure.
    """

    def _two_track_response(self):
        response = Mock()
        response.json.return_value = {
            "items": [
                {"snippet": {"title": "One", "resourceId": {"videoId": "video-1"}}},
                {"snippet": {"title": "Two", "resourceId": {"videoId": "video-2"}}},
            ]
        }
        return response

    @patch("ytap.catalogue.load_api_key", return_value="")
    def test_no_key_raises_missing_key(self, _api_key):
        with self.assertRaises(catalogue.YtapApiError) as raised:
            utils.play_playlist("playlist-id")
        self.assertEqual(raised.exception.kind, "missing_key")

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_api_failure_raises_when_no_track_recoverable(self, _api_key, get, _sleep):
        get.side_effect = _http_error(404)
        with self.assertRaises(catalogue.YtapApiError) as raised:
            utils.play_playlist("playlist-id")
        self.assertEqual(raised.exception.status, 404)
        self.assertEqual(raised.exception.kind, "client")
        self.assertIn("HTTP 404", str(raised.exception))

    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_empty_playlist_returns_true(self, _api_key, get):
        get.return_value.json.return_value = {"items": []}
        with redirect_stdout(StringIO()):
            self.assertTrue(utils.play_playlist("playlist-id"))

    @patch("ytap.keyboard.read_line", return_value="n")
    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_declined_confirm_returns_true(self, _api_key, get, _play, _read):
        get.return_value = self._two_track_response()
        self.assertTrue(utils.play_playlist("playlist-id"))

    @patch("ytap.keyboard.read_line", side_effect=keyboard.InputTimeout)
    @patch("ytap.utils.play_audio")
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_confirm_timeout_returns_true(self, _api_key, get, _play, _read):
        get.return_value = self._two_track_response()
        self.assertTrue(utils.play_playlist("playlist-id"))

    @patch("ytap.utils.play_audio", return_value=True)
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_played_playlist_returns_true(self, _api_key, get, _play):
        get.return_value = self._two_track_response()
        self.assertTrue(utils.play_playlist("playlist-id", confirm=False))

    @patch("ytap.utils.play_audio", return_value=False)
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_all_tracks_failing_returns_false(self, _api_key, get, _play):
        get.return_value = self._two_track_response()
        with redirect_stdout(StringIO()):
            self.assertFalse(utils.play_playlist("playlist-id", confirm=False))

    @patch("ytap.utils.play_audio", return_value=False)
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_loop_stops_when_a_whole_pass_fails(self, _api_key, get, play):
        # Looping a playlist whose every track fails instantly must
        # report failure instead of spinning forever.
        get.return_value = self._two_track_response()
        with redirect_stdout(StringIO()):
            self.assertFalse(utils.play_playlist("playlist-id", loop=True, confirm=False))
        self.assertEqual(play.call_count, 2)

    @patch("ytap.catalogue.time.sleep")
    @patch("ytap.utils.play_audio", return_value=True)
    @patch("ytap.catalogue.requests.get")
    @patch("ytap.catalogue.load_api_key", return_value="test-key")
    def test_later_page_failure_returns_false_after_playing(self, _api_key, get, play, _sleep):
        page = Mock()
        page.json.return_value = {
            "items": [{"snippet": {"title": "One", "resourceId": {"videoId": "video-1"}}}],
            "nextPageToken": "tok-2",
        }
        get.side_effect = [page, _http_error(404)]
        with redirect_stdout(StringIO()):
            self.assertFalse(utils.play_playlist("playlist-id", confirm=False))
        play.assert_called_once()


class VlcFallbackTests(unittest.TestCase):
    """A VLC whose HTTP driver cannot be established must not play
    uncontrolled: the process is stopped and play_audio falls back
    to mpv in automatic mode, but never when VLC was forced.
    """

    @patch("ytap.playback.run_playback_ui")
    @patch("ytap.playback.VlcDriver", side_effect=OSError("no HTTP"))
    @patch("ytap.playback.free_tcp_port", return_value=42123)
    @patch("ytap.playback.subprocess.Popen")
    @patch("ytap.playback.get_vlc_path", return_value="/usr/bin/vlc")
    def test_vlc_driver_failure_stops_process_and_fails(
        self, _vlc_path, popen, _port, _driver, run_ui
    ):
        process = Mock(returncode=0)
        popen.return_value = process
        output = StringIO()
        with redirect_stdout(output):
            self.assertFalse(
                utils.play_audio_with_vlc(
                    "video-id", "A song", video_url="https://audio.example/stream"
                )
            )
        process.wait.assert_called()
        run_ui.assert_not_called()
        self.assertIn("VLC", output.getvalue())

    @patch("ytap.playback.VlcDriver", side_effect=KeyboardInterrupt)
    @patch("ytap.playback.free_tcp_port", return_value=42123)
    @patch("ytap.playback.subprocess.Popen")
    @patch("ytap.playback.get_vlc_path", return_value="/usr/bin/vlc")
    def test_ctrl_c_during_vlc_driver_start_stops_process(self, _vlc_path, popen, _port, _driver):
        process = Mock(returncode=0)
        popen.return_value = process
        with self.assertRaises(KeyboardInterrupt):
            utils.play_audio_with_vlc(
                "video-id", "A song", video_url="https://audio.example/stream"
            )
        process.wait.assert_called()

    @patch("ytap.playback.run_playback_ui")
    def test_drive_playback_without_driver_never_plays(self, run_ui):
        process = Mock(returncode=0)
        with redirect_stdout(StringIO()):
            self.assertFalse(utils._drive_playback(process, None, "VLC"))
        process.wait.assert_called()
        run_ui.assert_not_called()

    @patch("ytap.playback.play_audio_with_mpv", return_value=True)
    @patch("ytap.utils._no_window_kwargs", return_value={})
    @patch("ytap.playback.VlcDriver", side_effect=OSError("no HTTP"))
    @patch("ytap.playback.free_tcp_port", return_value=42123)
    @patch("ytap.playback.subprocess.Popen")
    @patch("ytap.playback.resolve_audio_url", return_value="https://audio.example/stream")
    @patch("ytap.playback.get_vlc_path", return_value="C:/VLC/vlc.exe")
    @patch("ytap.playback.get_mpv_path", return_value="C:/mpv/mpv.com")
    def test_automatic_mode_falls_back_to_mpv_after_vlc_driver_failure(
        self, _mpv_path, _vlc_path, _url, popen, _port, _driver, _kwargs, play_mpv
    ):
        process = Mock(returncode=0)
        popen.return_value = process
        with patch.dict("os.environ", {}, clear=True):
            with patch("ytap.playback.os.name", "nt"):
                with redirect_stdout(StringIO()):
                    self.assertTrue(utils.play_audio("video-id", "A song"))
        process.wait.assert_called()
        play_mpv.assert_called_once_with(
            "video-id", "A song", loop=False, video_url="https://audio.example/stream"
        )

    @patch("ytap.playback.play_audio_with_mpv", return_value=True)
    @patch("ytap.playback.VlcDriver", side_effect=OSError("no HTTP"))
    @patch("ytap.playback.free_tcp_port", return_value=42123)
    @patch("ytap.playback.subprocess.Popen")
    @patch("ytap.playback.resolve_audio_url", return_value="https://audio.example/stream")
    @patch("ytap.playback.get_vlc_path", return_value="C:/VLC/vlc.exe")
    @patch("ytap.playback.get_mpv_path", return_value="C:/mpv/mpv.com")
    def test_forced_vlc_does_not_fall_back_to_mpv(
        self, _mpv_path, _vlc_path, _url, popen, _port, _driver, play_mpv
    ):
        popen.return_value = Mock(returncode=0)
        with patch.dict("os.environ", {}, clear=True):
            with redirect_stdout(StringIO()):
                self.assertFalse(utils.play_audio("video-id", "A song", player="vlc"))
        play_mpv.assert_not_called()

    @patch("ytap.playback.play_audio_with_mpv", return_value=True)
    @patch("ytap.utils._no_window_kwargs", return_value={})
    @patch("ytap.playback.VlcDriver", side_effect=OSError("no HTTP"))
    @patch("ytap.playback.free_tcp_port", return_value=42123)
    @patch("ytap.playback.subprocess.Popen")
    @patch("ytap.playback.resolve_audio_url", return_value="https://audio.example/stream")
    @patch("ytap.playback.get_vlc_path", return_value="C:/VLC/vlc.exe")
    @patch("ytap.playback.get_mpv_path", return_value="C:/mpv/mpv.com")
    def test_env_forced_vlc_does_not_fall_back_to_mpv(
        self, _mpv_path, _vlc_path, _url, popen, _port, _driver, _kwargs, play_mpv
    ):
        popen.return_value = Mock(returncode=0)
        with patch.dict("os.environ", {"YTAP_PLAYER": "vlc"}):
            with patch("ytap.playback.os.name", "nt"):
                with redirect_stdout(StringIO()):
                    self.assertFalse(utils.play_audio("video-id", "A song"))
        play_mpv.assert_not_called()


class YtDlpBoundsTests(unittest.TestCase):
    """yt-dlp resolution is bounded and reports failure exactly once."""

    @patch("ytap.catalogue.yt_dlp.YoutubeDL")
    def test_options_bound_network_work_and_suppress_yt_dlp_output(self, youtube_dl):
        downloader = youtube_dl.return_value.__enter__.return_value
        downloader.extract_info.return_value = {"url": "https://audio.example/stream"}
        self.assertEqual(catalogue.resolve_audio_url("dQw4w9WgXcQ"), "https://audio.example/stream")
        options = youtube_dl.call_args.args[0]
        self.assertIsInstance(options["socket_timeout"], (int, float))
        self.assertGreater(options["socket_timeout"], 0)
        self.assertGreaterEqual(options["retries"], 0)
        self.assertLessEqual(options["retries"], 5)
        self.assertGreaterEqual(options["fragment_retries"], 0)
        self.assertLessEqual(options["fragment_retries"], 5)
        self.assertTrue(options["quiet"])
        self.assertTrue(options["no_warnings"])
        # yt-dlp's own error printing is silenced through its
        # logger so Ytap's single message is the only one shown.
        logger = options["logger"]
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            logger.error("ERROR: boom")
            logger.warning("WARNING: boom")
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")

    @patch("ytap.catalogue.yt_dlp.YoutubeDL")
    def test_download_error_reports_one_clean_message(self, youtube_dl):
        downloader = youtube_dl.return_value.__enter__.return_value
        downloader.extract_info.side_effect = catalogue.yt_dlp.utils.YoutubeDLError(
            "ERROR: [youtube] dQw4w9WgXcQ: Video unavailable"
        )
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(catalogue.resolve_audio_url("dQw4w9WgXcQ"), "")
        text = output.getvalue()
        self.assertEqual(text.count("Failed to retrieve audio URL"), 1)
        self.assertIn("Video unavailable", text)
        self.assertNotIn("ERROR:", text)

    @patch("ytap.catalogue.yt_dlp.YoutubeDL")
    def test_missing_stream_url_reports_one_message(self, youtube_dl):
        downloader = youtube_dl.return_value.__enter__.return_value
        downloader.extract_info.return_value = {}
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(catalogue.resolve_audio_url("dQw4w9WgXcQ"), "")
        self.assertEqual(output.getvalue().count("Failed to retrieve audio URL"), 1)

    @patch("ytap.catalogue.yt_dlp.YoutubeDL")
    @patch("ytap.playback.get_mpv_path", return_value="/usr/bin/mpv")
    @patch("ytap.playback.get_vlc_path", return_value="/usr/bin/vlc")
    def test_play_audio_reports_resolution_failure_once(self, _vlc, _mpv, youtube_dl):
        downloader = youtube_dl.return_value.__enter__.return_value
        downloader.extract_info.side_effect = catalogue.yt_dlp.utils.YoutubeDLError(
            "ERROR: [youtube] dQw4w9WgXcQ: Video unavailable"
        )
        output = StringIO()
        with redirect_stdout(output):
            self.assertFalse(utils.play_audio("dQw4w9WgXcQ", "A song"))
        text = output.getvalue()
        # One Ytap message total: no duplicate generic line from
        # the caller on top of get_video_url's report.
        self.assertEqual(text.count("Failed to"), 1)
        self.assertNotIn("ERROR:", text)


if __name__ == "__main__":
    unittest.main()
