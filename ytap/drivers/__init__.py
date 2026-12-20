"""Player drivers: the seam between Ytap's terminal UI and a player.

Both adapters (mpv over JSON IPC, VLC over HTTP) run silently —
no window, no player-owned terminal output — and expose the same
small interface, so the playback UI drives either one identically.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class PlaybackState:
    """One snapshot of a player's playback, as polled by the UI."""

    position: float | None
    duration: float | None
    paused: bool
    ended: bool


@runtime_checkable
class PlayerDriver(Protocol):
    """The control surface every silent player adapter provides.

    Invariants: implementations never open a window or write to
    the terminal; ``poll_state`` is cheap enough to call several
    times a second; ``quit`` asks the player to exit; ``close``
    releases the control channel and is safe after ``quit``.
    """

    def poll_state(self) -> PlaybackState:
        """Current position/duration/paused/ended snapshot."""
        ...

    def toggle_pause(self) -> None:
        """Pause when playing, resume when paused."""
        ...

    def seek(self, seconds: int) -> None:
        """Seek relative to the current position, in seconds."""
        ...

    def volume(self, steps: int) -> None:
        """Move the volume by *steps* UI steps (sign = direction)."""
        ...

    def toggle_mute(self) -> None:
        """Mute, or restore the pre-mute volume."""
        ...

    def quit(self) -> None:
        """Ask the player process to exit."""
        ...

    def close(self) -> None:
        """Release the control channel."""
        ...
