"""Terminal UI helpers and the 3.4.0 compatibility facade.

The catalogue moved to :mod:`ytap.catalogue`, keyboard input to
:mod:`ytap.keyboard`, and the player drivers plus playback
orchestration to :mod:`ytap.drivers` / :mod:`ytap.playback`. This
module keeps the menu/selection UI and re-exports the moved names
so existing imports (main, tests) keep working; new code should
import the real modules directly.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence

from rich.console import Console

from . import keyboard
from .catalogue import PLAYLIST_MAX_TRACKS, Track, fetch_playlist
from .drivers.mpv import MpvDriver as _MpvDriver
from .drivers.mpv import SocketTransport as _SocketTransport
from .drivers.mpv import WinPipeTransport as _WinPipeTransport
from .drivers.mpv import build_mpv_command as _build_mpv_command
from .drivers.mpv import get_mpv_candidates, get_mpv_path
from .drivers.mpv import mpv_ipc_path as _mpv_ipc_path
from .drivers.mpv import open_windows_pipe as _open_windows_pipe
from .drivers.vlc import VlcDriver as _VlcDriver
from .drivers.vlc import build_vlc_command as _build_vlc_command
from .drivers.vlc import free_tcp_port as _free_tcp_port
from .drivers.vlc import get_vlc_path
from .drivers.vlc import parse_vlc_status as _parse_vlc_status
from .keyboard import PROMPT_TIMEOUT_SECONDS, InputTimeout
from .playback import (
    SUPPORTED_PLAYERS,
    PlaybackOptions,
    play_audio,
    play_audio_with_mpv,
    play_audio_with_vlc,
    play_playlist_loop,
)
from .playback import PlaybackState as _PlaybackState
from .playback import dispatch_key as _dispatch_key
from .playback import drive_playback as _drive_playback
from .playback import format_time as _format_time
from .playback import player_order as _player_order
from .playback import player_registry as _player_registry
from .playback import run_playback_ui as _run_playback_ui
from .playback import stop_process as _stop_process
from .win32 import kernel32 as _kernel32
from .win32 import no_window_kwargs as _no_window_kwargs

__all__ = [
    "PLAYLIST_MAX_TRACKS",
    "PROMPT_TIMEOUT_SECONDS",
    "SUPPORTED_PLAYERS",
    "InputTimeout",
    "PlaybackOptions",
    "get_mpv_candidates",
    "get_mpv_path",
    "get_search_query",
    "get_vlc_path",
    "play_audio",
    "play_audio_with_mpv",
    "play_audio_with_vlc",
    "play_playlist",
    "play_playlist_loop",
    "select_option",
    "show_help",
    "show_menu",
    "_MpvDriver",
    "_PlaybackState",
    "_SocketTransport",
    "_VlcDriver",
    "_WinPipeTransport",
    "_build_mpv_command",
    "_build_vlc_command",
    "_dispatch_key",
    "_drive_playback",
    "_format_time",
    "_free_tcp_port",
    "_kernel32",
    "_mpv_ipc_path",
    "_no_window_kwargs",
    "_open_windows_pipe",
    "_parse_vlc_status",
    "_player_order",
    "_player_registry",
    "_run_playback_ui",
    "_stop_process",
]


NO_INPUT_MESSAGE = "\nNo input received for a while."
ENTER_NUMBER_MESSAGE = "Please enter a number."


def _selected_value(option: str) -> str:
    _, separator, identifier = option.rpartition(" (")
    if separator and identifier.endswith(")"):
        return identifier[:-1]
    return option


def select_option(options: str, prompt: str) -> str | None:
    fzf_path = shutil.which("fzf")
    if fzf_path:
        try:
            result = subprocess.run(
                [fzf_path, "--prompt", prompt],
                input=options,
                capture_output=True,
                text=True,
                check=False,
                timeout=PROMPT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            # Same idle guard as the numbered prompts: a timeout is
            # "no input", distinct from Esc/Ctrl+C (returncode 130),
            # so callers can tell an idle terminal from a user who
            # deliberately cancelled.
            raise InputTimeout from None
        if result.returncode == 130:
            # Ctrl+C inside fzf: quit Ytap, do not fall back to a menu.
            raise KeyboardInterrupt
        if result.returncode == 0 and result.stdout.strip():
            return _selected_value(result.stdout.strip())
        return None

    options_list = options.splitlines()
    for index, option in enumerate(options_list, 1):
        print(f"{index}. {option}")
    try:
        choice = int(
            keyboard.read_line(
                f"{prompt} (1-{len(options_list)}): ", timeout=PROMPT_TIMEOUT_SECONDS
            )
        )
    except InputTimeout:
        return None
    except ValueError:
        print(ENTER_NUMBER_MESSAGE)
        return None
    if 1 <= choice <= len(options_list):
        return _selected_value(options_list[choice - 1])
    print("Invalid choice.")
    return None


def play_playlist(
    playlist_id: str, loop: bool = False, confirm: bool = True, player: str | None = None
) -> bool:
    """Fetch and play a playlist; return True on a clean outcome.

    Raises YtapApiError (from catalogue.fetch_playlist) when no
    track could be fetched because of an API failure
    (missing/invalid key, quota, malformed first page...). Returns
    False when tracks played but fetching was partial (later page
    failed, pagination anomaly). Returns True when the playlist
    played fully, was empty, was truncated at the documented
    500-track cap, or the user declined/timed out.
    """
    fetched = fetch_playlist(playlist_id)
    if fetched.truncated:
        print(
            f"Warning: this playlist has more than {PLAYLIST_MAX_TRACKS} tracks; "
            f"only the first {PLAYLIST_MAX_TRACKS} will play."
        )

    videos = fetched.tracks
    if not videos:
        print("No videos found in the playlist.")
        return True

    _announce_playlist(playlist_id, videos)
    if confirm and not _confirm_playlist_playback():
        return True

    played = play_playlist_loop(
        videos,
        PlaybackOptions(loop=loop, player=player),
        play=play_audio,
    )
    if not played:
        # Every track failed: report it instead of looping a
        # playlist that cannot play at all.
        return False
    return not fetched.partial


def _announce_playlist(playlist_id: str, videos: Sequence[Track]) -> None:
    """Print the playlist header and its track titles."""
    print(f"Playlist: {playlist_id}")
    print("Videos in the playlist:")
    for track in videos:
        print(track.title)


def _confirm_playlist_playback() -> bool:
    """True when the user agrees to play; timeout counts as no."""
    try:
        answer = keyboard.read_line(
            "Do you want to play this playlist? (y/n): ",
            timeout=PROMPT_TIMEOUT_SECONDS,
        )
    except InputTimeout:
        return False
    return answer.strip().lower() == "y"


def show_menu() -> str | None:
    menu_options = {
        1: "🔍 Search for a video",
        2: "📂 Search for a playlist",
        3: "ℹ️ Help",
        4: "❌ Exit",
    }
    if shutil.which("fzf"):
        options = "\n".join(menu_options.values())
        try:
            selected_option = select_option(options, "Select an option: ")
        except InputTimeout:
            # Idle at the main menu: same clean quit as the numbered
            # path, instead of looping on "Invalid option".
            print(NO_INPUT_MESSAGE)
            raise KeyboardInterrupt from None
        for number, label in menu_options.items():
            if selected_option == str(number) or selected_option == label:
                return str(number)
        return selected_option

    print("\n=== YouTube Audio Player ===")
    for number, label in menu_options.items():
        print(f"{number}. {label}")
    try:
        choice = int(keyboard.read_line("Select an option (1-4): ", timeout=PROMPT_TIMEOUT_SECONDS))
    except InputTimeout:
        # Idle at the main menu: there is no "back" to fall back to,
        # so quit cleanly through the usual Ctrl+C path.
        print(NO_INPUT_MESSAGE)
        raise KeyboardInterrupt from None
    except ValueError:
        print(ENTER_NUMBER_MESSAGE)
        return None
    if 1 <= choice <= 4:
        return str(choice)
    print("Invalid choice. Please enter a number between 1 and 4.")
    return None


def show_help() -> None:
    console = Console()
    console.clear()
    console.print(
        """
YouTube Audio Player Help:

Search for a video or playlist on YouTube and play its audio.
fzf is optional; without it, use the numbered terminal menus.

Playback is silent and fully terminal-based (mpv or VLC):
  Space / p    Pause or resume
  q            Stop and back to the menu
  Left/Right   Seek -5s / +5s
  Down/Up      Seek -60s / +60s
  9 / 0        Volume down / up
  m            Mute
  Ctrl+C       Quit Ytap
"""
    )
    try:
        keyboard.read_line("Press Enter to continue...", timeout=PROMPT_TIMEOUT_SECONDS)
    except InputTimeout:
        pass
    console.clear()


def get_search_query() -> str:
    fzf_path = shutil.which("fzf")
    if fzf_path:
        try:
            result = subprocess.run(
                [
                    fzf_path,
                    "--print-query",
                    "--prompt",
                    "Enter search query: ",
                    "--header",
                    "YouTube Audio Player",
                ],
                input="",
                capture_output=True,
                text=True,
                check=False,
                timeout=PROMPT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return ""
        if result.returncode == 130:
            # Ctrl+C (or Esc) inside fzf: quit Ytap. --print-query
            # still prints the typed query on abort, so without this
            # check the abort would launch a search instead.
            raise KeyboardInterrupt
        if result.returncode in (0, 1) and result.stdout:
            # 0 = match selected, 1 = Enter pressed with no match:
            # either way the first printed line is the typed query.
            return result.stdout.splitlines()[0].strip()
        return ""
    try:
        return keyboard.read_line("Enter search query: ", timeout=PROMPT_TIMEOUT_SECONDS).strip()
    except InputTimeout:
        return ""
