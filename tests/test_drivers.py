"""Seam tests for the player drivers tranche (3.4.0).

These pin the public interface of ytap.drivers / ytap.playback:
the PlayerDriver protocol, the PlaybackState / PlaybackOptions
dataclasses, the silent/windowless player commands, and the
playlist loop. They exercise behavior through those interfaces,
never through driver internals.
"""

import dataclasses
import unittest
from unittest.mock import MagicMock

from ytap import playback, win32
from ytap.catalogue import Track
from ytap.drivers import PlaybackState, PlayerDriver
from ytap.drivers import mpv as mpv_driver
from ytap.drivers import vlc as vlc_driver
from ytap.keyboard import Key
from ytap.playback import PlaybackOptions


class FakeDriver:
    """Minimal PlayerDriver adapter used to test the seam."""

    def __init__(self, states=None):
        self.calls = []
        self._states = list(states or [])

    def poll_state(self):
        self.calls.append("poll_state")
        if self._states:
            return self._states.pop(0)
        return PlaybackState(position=0.0, duration=None, paused=False, ended=True)

    def toggle_pause(self):
        self.calls.append("toggle_pause")

    def seek(self, seconds):
        self.calls.append(("seek", seconds))

    def volume(self, steps):
        self.calls.append(("volume", steps))

    def toggle_mute(self):
        self.calls.append("toggle_mute")

    def quit(self):
        self.calls.append("quit")

    def close(self):
        self.calls.append("close")


class PlaybackStateTests(unittest.TestCase):
    def test_playback_state_is_a_dataclass_with_named_fields(self):
        self.assertTrue(dataclasses.is_dataclass(PlaybackState))
        state = PlaybackState(position=12.0, duration=225.0, paused=True, ended=False)
        self.assertEqual(state.position, 12.0)
        self.assertEqual(state.duration, 225.0)
        self.assertTrue(state.paused)
        self.assertFalse(state.ended)

    def test_playback_state_equality_and_positional_compat(self):
        # Positional construction stays compatible with the old
        # _PlaybackState(position, duration, paused, ended) calls.
        self.assertEqual(
            PlaybackState(1.0, 2.0, False, True),
            PlaybackState(position=1.0, duration=2.0, paused=False, ended=True),
        )

    def test_playback_state_is_reexported_from_playback(self):
        self.assertIs(playback.PlaybackState, PlaybackState)


class PlaybackOptionsTests(unittest.TestCase):
    def test_defaults_mean_single_play_auto_player(self):
        options = PlaybackOptions()
        self.assertFalse(options.loop)
        self.assertIsNone(options.player)

    def test_options_are_immutable(self):
        options = PlaybackOptions(loop=True, player="vlc")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            setattr(options, "loop", False)  # noqa: B010 -- deliberate: ty rejects direct assignment to a frozen dataclass


class PlayerDriverProtocolTests(unittest.TestCase):
    def test_fake_driver_satisfies_protocol(self):
        self.assertIsInstance(FakeDriver(), PlayerDriver)

    def test_real_drivers_satisfy_protocol(self):
        for driver_class in (mpv_driver.MpvDriver, vlc_driver.VlcDriver):
            for method in (
                "poll_state",
                "toggle_pause",
                "seek",
                "volume",
                "toggle_mute",
                "quit",
                "close",
            ):
                self.assertTrue(
                    callable(getattr(driver_class, method, None)),
                    f"{driver_class.__name__}.{method} missing",
                )

    def test_dispatch_key_drives_any_protocol_driver(self):
        driver = FakeDriver()
        self.assertFalse(playback.dispatch_key(driver, Key.character(" ")))
        self.assertFalse(playback.dispatch_key(driver, Key.RIGHT))
        self.assertFalse(playback.dispatch_key(driver, Key.character("9")))
        self.assertFalse(playback.dispatch_key(driver, Key.character("m")))
        self.assertTrue(playback.dispatch_key(driver, Key.character("q")))
        self.assertEqual(
            driver.calls,
            ["toggle_pause", ("seek", 5), ("volume", -1), "toggle_mute", "quit"],
        )

    def test_run_playback_ui_ends_when_driver_reports_ended(self):
        driver = FakeDriver(
            states=[
                PlaybackState(position=1.0, duration=10.0, paused=False, ended=False),
                PlaybackState(position=10.0, duration=10.0, paused=False, ended=True),
            ]
        )
        playback.run_playback_ui(driver, read_key=lambda: None, console=MagicMock())
        self.assertIn("poll_state", driver.calls)


class SilentCommandTests(unittest.TestCase):
    def test_mpv_command_is_windowless_and_terminal_free(self):
        command = mpv_driver.build_mpv_command("/usr/bin/mpv", "/tmp/ipc.sock", "https://x")
        for flag in ("--terminal=no", "--no-video", "--force-window=no", "--no-audio-display"):
            self.assertIn(flag, command)
        self.assertIn("--input-ipc-server=/tmp/ipc.sock", command)
        self.assertEqual(command[-1], "https://x")

    def test_vlc_command_is_windowless_loopback_http(self):
        command = vlc_driver.build_vlc_command("/usr/bin/vlc", "https://x", 42123, "secret-pw")
        self.assertIn("dummy", command)
        self.assertIn("127.0.0.1", command)
        self.assertIn("42123", command)
        self.assertIn("secret-pw", command)
        self.assertIn("--no-video", command)
        self.assertIn("--play-and-exit", command)


class PlaylistLoopTests(unittest.TestCase):
    def test_loop_plays_each_track_once_without_loop(self):
        played = []
        result = playback.play_playlist_loop(
            [Track("id1", "One"), Track("id2", "Two")],
            PlaybackOptions(),
            play=lambda video_id, title, **kwargs: played.append(video_id) or True,
        )
        self.assertTrue(result)
        self.assertEqual(played, ["id1", "id2"])

    def test_loop_reports_failure_when_every_track_fails(self):
        result = playback.play_playlist_loop(
            [Track("id1", "One")],
            PlaybackOptions(loop=True),
            play=lambda video_id, title, **kwargs: False,
        )
        self.assertFalse(result)


class Win32Tests(unittest.TestCase):
    def test_overlapped_structure_is_defined_once(self):
        overlapped = win32.overlapped_type()
        self.assertIs(overlapped, win32.overlapped_type())
        field_names = [field[0] for field in overlapped._fields_]
        self.assertEqual(
            field_names,
            ["Internal", "InternalHigh", "Offset", "OffsetHigh", "hEvent"],
        )

    def test_no_window_kwargs_empty_off_windows(self):
        import os

        if os.name != "nt":
            self.assertEqual(win32.no_window_kwargs(), {})


if __name__ == "__main__":
    unittest.main()
