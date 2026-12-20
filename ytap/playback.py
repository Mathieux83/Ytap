"""Playback orchestration: player selection, terminal UI, playlist loop.

This module owns everything between "a track was chosen" and "the
player process exited": it picks a player (VLC first on Windows,
mpv first elsewhere, explicit ``--player``/``YTAP_PLAYER`` wins),
starts it silently through a :class:`~ytap.drivers.PlayerDriver`
adapter, renders the rich progress bar, forwards terminal keys,
and falls back to the next player in automatic mode when the
first one cannot be controlled. Ctrl+C stops the player and
propagates as KeyboardInterrupt so ``main()`` exits with 130.
"""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn

from .catalogue import Track, resolve_audio_url
from .drivers import PlaybackState, PlayerDriver
from .drivers.mpv import (
    MpvDriver,
    build_mpv_command,
    get_mpv_candidates,
    get_mpv_path,
    mpv_ipc_path,
)
from .drivers.vlc import (
    VlcDriver,
    build_vlc_command,
    free_tcp_port,
    get_vlc_path,
)
from .keyboard import Key, KeyKind, make_key_reader
from .win32 import no_window_kwargs

__all__ = [
    "PlaybackOptions",
    "PlaybackState",
    "PlayerDriver",
    "SUPPORTED_PLAYERS",
    "dispatch_key",
    "drive_playback",
    "format_time",
    "play_audio",
    "play_audio_with_mpv",
    "play_audio_with_vlc",
    "play_playlist_loop",
    "player_order",
    "player_registry",
    "run_playback_ui",
    "stop_process",
]

# Players Ytap can drive silently from the terminal. Single source
# of truth: argparse choices and player_order both read this.
SUPPORTED_PLAYERS = ("mpv", "vlc")

# A player launcher: (video_id, title, loop=, video_url=) -> played?
PlayFunction = Callable[..., bool]
# A player path getter: () -> path or None.
PathGetter = Callable[[], "str | None"]
# A keyboard seam: () -> (read_key, close) for interactive terminals.
KeyReaderFactory = Callable[[], tuple[Callable[[], Key | None] | None, Callable[[], None] | None]]


@dataclass(frozen=True)
class PlaybackOptions:
    """How a track or playlist should play: looping and player choice."""

    loop: bool = False
    player: str | None = None


def _default_key_reader_factory() -> tuple[
    Callable[[], Key | None] | None, Callable[[], None] | None
]:
    """Build the platform key reader, or (None, None) off-terminal."""
    reader = make_key_reader()
    if reader is None:
        return None, None
    return reader.read_key, reader.close


def _play_playlist_pass(
    videos: Sequence[Track], options: PlaybackOptions, play: PlayFunction
) -> bool:
    """Play every track once; True when at least one track played."""
    pass_played = False
    for track in videos:
        print(f"Now Playing: {track.title}")
        # play_audio reports a handled failure as False; any
        # other result means the track played.
        if play(track.video_id, track.title, loop=False, player=options.player) is not False:
            pass_played = True
    return pass_played


def play_playlist_loop(
    videos: Sequence[Track],
    options: PlaybackOptions,
    play: PlayFunction | None = None,
) -> bool:
    """Play *videos* in order, repeating while ``options.loop``.

    Returns False when a whole pass fails to play any track (the
    playlist cannot play at all), True otherwise.
    """
    play_track = play if play is not None else play_audio
    while True:
        if not _play_playlist_pass(videos, options, play_track):
            return False
        if not options.loop:
            return True


def format_time(seconds: float | None) -> str:
    if seconds is None:
        return "--:--"
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def dispatch_key(driver: PlayerDriver, key: Key) -> bool:
    """Forward one normalized Key to a player driver. True means quit."""
    if key.kind is KeyKind.RIGHT:
        driver.seek(5)
    elif key.kind is KeyKind.LEFT:
        driver.seek(-5)
    elif key.kind is KeyKind.UP:
        driver.seek(60)
    elif key.kind is KeyKind.DOWN:
        driver.seek(-60)
    elif key.char in (" ", "p"):
        driver.toggle_pause()
    elif key.char == "q":
        driver.quit()
        return True
    elif key.char == "0":
        driver.volume(1)
    elif key.char == "9":
        driver.volume(-1)
    elif key.char == "m":
        driver.toggle_mute()
    return False


def _drain_keys(driver: PlayerDriver, read_key: Callable[[], Key | None]) -> bool:
    """Forward every pending key to *driver*; True when quit was pressed."""
    while True:
        key = read_key()
        if key is None:
            return False
        if dispatch_key(driver, key):
            return True


def run_playback_ui(
    driver: PlayerDriver,
    read_key: Callable[[], Key | None] | None = None,
    console: Console | None = None,
) -> None:
    """Render the rich progress bar and forward keys until playback ends."""
    console = console if console is not None else Console()
    console.print(
        "Space pause · q stop · ←/→ seek 5s · ↑/↓ seek 60s · 9/0 volume · m mute",
        style="dim",
    )
    with Progress(
        TextColumn("{task.description}"),
        BarColumn(bar_width=None),
        TextColumn("{task.percentage:>3.0f}%"),
        console=console,
        refresh_per_second=4,
        transient=True,
    ) as progress:
        task = progress.add_task("00:00 / --:--", total=None)
        while True:
            state = driver.poll_state()
            if state.ended:
                break
            description = f"{format_time(state.position)} / {format_time(state.duration)}"
            if state.paused:
                description += " (paused)"
            progress.update(
                task,
                completed=state.position or 0,
                total=state.duration,
                description=description,
            )
            if read_key is not None and _drain_keys(driver, read_key):
                break
            time.sleep(0.1)


def stop_process(process: subprocess.Popen[bytes], driver: PlayerDriver | None = None) -> None:
    if driver is not None:
        try:
            driver.quit()
        except Exception:
            pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def drive_playback(
    process: subprocess.Popen[bytes],
    driver: PlayerDriver | None,
    player_name: str,
    key_reader_factory: KeyReaderFactory | None = None,
) -> bool:
    """Run the UI loop for a started player; True on clean playback."""
    if driver is None:
        # No control channel: never claim controlled playback.
        # Stop the player and report failure so the caller can
        # fall back to another player.
        print(f"{player_name} playback control could not be established.")
        stop_process(process)
        return False
    factory = key_reader_factory if key_reader_factory is not None else _default_key_reader_factory
    read_key, close_keys = factory()
    try:
        run_playback_ui(driver, read_key=read_key)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            stop_process(process, driver)
    except KeyboardInterrupt:
        # Ctrl+C quits Ytap entirely (q is the back-to-menu key):
        # stop the player, then let main() handle the exit.
        stop_process(process, driver)
        raise
    finally:
        driver.close()
        if close_keys is not None:
            close_keys()
    if process.returncode not in (0, None):
        print(f"{player_name} exited with code {process.returncode}.")
        return False
    return True


# --- mpv driver (JSON IPC) ------------------------------------------------


def play_audio_with_mpv(
    video_id: str, title: str, loop: bool = False, video_url: str | None = None
) -> bool:
    candidates = get_mpv_candidates()
    if not candidates:
        print("mpv is not installed or is not available on PATH.")
        return False
    if video_url is None:
        video_url = resolve_audio_url(video_id)
    if not video_url:
        # resolve_audio_url already reported the failure (one message).
        return False

    for mpv_path in candidates:
        ipc_path = mpv_ipc_path()
        command = build_mpv_command(mpv_path, ipc_path, video_url, loop=loop)
        try:
            process: subprocess.Popen[bytes] = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **no_window_kwargs(),
            )
        except OSError as error:
            print(f"An error occurred while starting mpv: {error}")
            continue

        try:
            try:
                driver = MpvDriver.connect(ipc_path, process)
            except KeyboardInterrupt:
                stop_process(process)
                raise
            except OSError:
                # This mpv binary never answered IPC (some bundled
                # builds do not): stop it and try the next candidate.
                stop_process(process)
                continue
            return drive_playback(process, driver, "mpv")
        finally:
            if os.name != "nt":
                try:
                    os.unlink(ipc_path)
                except OSError:
                    pass
    print("mpv did not answer its IPC interface; cannot control playback.")
    return False


# --- VLC driver (HTTP interface) ------------------------------------------


def play_audio_with_vlc(
    video_id: str, title: str, loop: bool = False, video_url: str | None = None
) -> bool:
    vlc_path = get_vlc_path()
    if not vlc_path:
        print("VLC is not installed or could not be found. Set YTAP_VLC_PATH if needed.")
        return False

    if video_url is None:
        video_url = resolve_audio_url(video_id)
    if not video_url:
        # resolve_audio_url already reported the failure (one message).
        return False

    http_port = free_tcp_port()
    http_password = uuid.uuid4().hex
    command = build_vlc_command(vlc_path, video_url, http_port, http_password, loop=loop)
    try:
        process: subprocess.Popen[bytes] = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **no_window_kwargs(),
        )
    except OSError as error:
        print(f"An error occurred while starting VLC: {error}")
        return False

    try:
        driver = VlcDriver(process, http_port, http_password)
    except KeyboardInterrupt:
        stop_process(process)
        raise
    except OSError:
        # VLC started but its HTTP control channel never answered:
        # stop it and report failure so play_audio can fall back to
        # mpv in automatic mode. Playing on without a driver would
        # silently drop the terminal controls.
        print("VLC playback control could not be established.")
        stop_process(process)
        return False
    return drive_playback(process, driver, "VLC")


def player_registry() -> dict[str, tuple[PathGetter, PlayFunction]]:
    """Player registry: name -> (path getter, play function).

    Keyed by SUPPORTED_PLAYERS, the single source of truth argparse
    also reads. Built per call so the entries always resolve to the
    module's current functions.
    """
    return {
        "mpv": (get_mpv_path, play_audio_with_mpv),
        "vlc": (get_vlc_path, play_audio_with_vlc),
    }


# Adding a player to SUPPORTED_PLAYERS without a registry entry (or
# the reverse) fails loudly at import instead of silently falling
# back to the default order.
if set(player_registry()) != set(SUPPORTED_PLAYERS):
    raise RuntimeError(
        "SUPPORTED_PLAYERS and the player registry disagree: "
        f"{sorted(SUPPORTED_PLAYERS)} vs {sorted(player_registry())}"
    )


def player_order(
    player: str | None = None,
) -> tuple[tuple[str, PathGetter, PlayFunction], ...]:
    registry = player_registry()
    # An explicit player (the --player flag) forces one player;
    # YTAP_PLAYER=mpv|vlc is the fallback default when no flag was
    # given (useful to test the other player's path, or to pin a
    # preference).
    forced = (player or os.environ.get("YTAP_PLAYER", "")).strip().lower()
    names: tuple[str, ...]
    if forced in registry:
        names = (forced,)
    elif os.name == "nt":
        # Default order: VLC first on Windows, mpv first elsewhere,
        # each falling back to the other when it is not installed.
        # Both players run silently under Ytap's terminal UI (mpv
        # via IPC, VLC via HTTP), so the order is a preference, not
        # a workaround.
        names = tuple(reversed(SUPPORTED_PLAYERS))
    else:
        names = SUPPORTED_PLAYERS
    return tuple((name, *registry[name]) for name in names)


def play_audio(video_id: str, title: str, loop: bool = False, player: str | None = None) -> bool:
    players = [(name, play) for name, get_path, play in player_order(player) if get_path()]
    if not players:
        print("No supported player found. Install mpv or VLC to play audio.")
        return False
    video_url = resolve_audio_url(video_id)
    if not video_url:
        # resolve_audio_url already reported the failure (one message).
        return False
    for _name, play in players:
        if play(video_id, title, loop=loop, video_url=video_url):
            return True
    return False
