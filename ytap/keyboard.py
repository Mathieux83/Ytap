"""Terminal keyboard input: one Key type, three platform adapters.

Callers only ever see :class:`Key` values from a :class:`KeyReader`
(or a line of text from :func:`read_line`). Raw encodings — msvcrt
scan codes, Windows virtual-key codes, POSIX CSI sequences — are
normalized here, at the seam, so playback and prompts share a single
key vocabulary and a single Ctrl+C semantic: Ctrl+C always raises
KeyboardInterrupt, and main() turns it into exit status 130.
"""

import os
import sys
import time
from dataclasses import dataclass
from enum import Enum, auto
from types import ModuleType
from typing import Any, ClassVar, Protocol

from .win32 import kernel32


class InputTimeout(Exception):
    """No key was pressed within a prompt's timeout window."""


# Generous idle limit for interactive prompts: long enough that a
# user reading or thinking is never cut off, short enough that a
# hung or non-interactive terminal cannot block Ytap forever.
PROMPT_TIMEOUT_SECONDS = 600


class KeyKind(Enum):
    """The kind of a normalized key press."""

    CHAR = auto()
    UP = auto()
    DOWN = auto()
    LEFT = auto()
    RIGHT = auto()
    ENTER = auto()
    ESCAPE = auto()
    BACKSPACE = auto()


@dataclass(frozen=True, slots=True)
class Key:
    """One normalized key press.

    Character keys (letters, digits, space, punctuation) carry their
    single character in ``char``; every other kind has ``char=None``
    and is normally referenced through the class constants
    (``Key.UP``, ``Key.ENTER``, ...). Ctrl+C is deliberately not a
    Key: adapters raise KeyboardInterrupt instead, so no caller can
    accidentally swallow it as an ordinary key.
    """

    kind: KeyKind
    char: str | None = None

    UP: ClassVar["Key"]
    DOWN: ClassVar["Key"]
    LEFT: ClassVar["Key"]
    RIGHT: ClassVar["Key"]
    ENTER: ClassVar["Key"]
    ESCAPE: ClassVar["Key"]
    BACKSPACE: ClassVar["Key"]

    def __post_init__(self) -> None:
        if self.kind is KeyKind.CHAR:
            if self.char is None or len(self.char) != 1:
                raise ValueError("a CHAR key needs exactly one character")
        elif self.char is not None:
            raise ValueError("only CHAR keys carry a character")

    @classmethod
    def character(cls, char: str) -> "Key":
        """Build the CHAR key for a single character."""
        return cls(KeyKind.CHAR, char)


Key.UP = Key(KeyKind.UP)
Key.DOWN = Key(KeyKind.DOWN)
Key.LEFT = Key(KeyKind.LEFT)
Key.RIGHT = Key(KeyKind.RIGHT)
Key.ENTER = Key(KeyKind.ENTER)
Key.ESCAPE = Key(KeyKind.ESCAPE)
Key.BACKSPACE = Key(KeyKind.BACKSPACE)


class KeyReader(Protocol):
    """Adapter seam: poll normalized keys from one terminal."""

    def read_key(self) -> Key | None:
        """Return the next key, or None when no key is pending.

        Raises KeyboardInterrupt on Ctrl+C.
        """
        ...

    def close(self) -> None:
        """Restore the terminal state saved at construction."""
        ...


# Single source of truth for the arrow keys: each direction's three
# raw encodings (msvcrt scan code, Windows virtual-key code, POSIX
# CSI sequence) sit on one row, and the per-adapter tables below are
# derived from it, so the adapters can never disagree on a direction.
_ARROW_ENCODINGS: tuple[tuple[Key, str, int, str], ...] = (
    (Key.UP, "H", 0x26, "[A"),
    (Key.DOWN, "P", 0x28, "[B"),
    (Key.LEFT, "K", 0x25, "[D"),
    (Key.RIGHT, "M", 0x27, "[C"),
)
_ARROW_BY_MSVCRT_CODE: dict[str, Key] = {code: key for key, code, _vk, _csi in _ARROW_ENCODINGS}
_ARROW_BY_VIRTUAL_KEY: dict[int, Key] = {vk: key for key, _code, vk, _csi in _ARROW_ENCODINGS}
_ARROW_BY_CSI: dict[str, Key] = {csi: key for key, _code, _vk, csi in _ARROW_ENCODINGS}

_VK_SPACE = 0x20


def _key_from_char(char: str) -> Key | None:
    """Normalize one raw character to a Key, or None to ignore it.

    Ctrl+C (ETX) raises KeyboardInterrupt: the one Ctrl+C semantic
    every adapter and fallback shares.
    """
    if char == "\x03":
        raise KeyboardInterrupt
    if char in ("\r", "\n"):
        return Key.ENTER
    if char in ("\x08", "\x7f"):
        return Key.BACKSPACE
    if char == "\x1b":
        return Key.ESCAPE
    if len(char) == 1:
        return Key.character(char)
    return None


def _win_key_from_record(virtual_key: int, char: str, key_down: bool) -> Key | None:
    """Normalize one Windows KEY_EVENT_RECORD to a Key, or None."""
    if not key_down:
        return None
    arrow = _ARROW_BY_VIRTUAL_KEY.get(virtual_key)
    if arrow is not None:
        return arrow
    if char:
        return _key_from_char(char)
    if virtual_key == _VK_SPACE:
        return Key.character(" ")
    return None


class _MsvcrtKeyReader:
    """Fallback Windows adapter over msvcrt (module injected)."""

    def __init__(self, msvcrt_module: ModuleType) -> None:
        self._msvcrt = msvcrt_module

    def read_key(self) -> Key | None:
        if not self._msvcrt.kbhit():
            return None
        key = self._msvcrt.getwch()
        if key in ("\x00", "\xe0"):
            return _ARROW_BY_MSVCRT_CODE.get(self._msvcrt.getwch())
        return _key_from_char(key)

    def close(self) -> None:
        pass


def _console_kernel32() -> Any:
    """kernel32 with the console-input prototypes declared.

    The prototypes live in :mod:`ytap.win32`, shared with the mpv
    pipe transport, so every handle-taking call is declared once.
    """
    return kernel32()


class _WinKeyReader:
    """Keyboard reader via ReadConsoleInputW.

    msvcrt.kbhit() misses keystrokes in some ConPTY terminals
    (VS Code integrated terminal), leaving playback keys dead while
    the progress bar works. Reading console input records directly
    is reliable there and gives arrow keys via virtual-key codes.
    """

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._kernel32: Any = _console_kernel32()
        self._handle: Any = self._kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        if self._handle is None or self._handle == wintypes.HANDLE(-1).value:
            raise OSError("no console input handle")
        mode = wintypes.DWORD(0)
        if not self._kernel32.GetConsoleMode(self._handle, ctypes.byref(mode)):
            raise OSError("stdin is not a console")
        self._saved_mode: int = mode.value
        # Char-by-char input without echo; keep ENABLE_PROCESSED_INPUT
        # so Ctrl+C still raises KeyboardInterrupt.
        new_mode = mode.value & ~0x0002 & ~0x0004  # LINE_INPUT, ECHO_INPUT
        self._kernel32.SetConsoleMode(self._handle, new_mode)

        class KEY_EVENT_RECORD(ctypes.Structure):
            _fields_ = [
                ("bKeyDown", wintypes.BOOL),
                ("wRepeatCount", wintypes.WORD),
                ("wVirtualKeyCode", wintypes.WORD),
                ("wVirtualScanCode", wintypes.WORD),
                ("uChar", wintypes.WCHAR),
                ("dwControlKeyState", wintypes.DWORD),
            ]

        class INPUT_RECORD(ctypes.Structure):
            _fields_ = [
                ("EventType", wintypes.WORD),
                ("KeyEvent", KEY_EVENT_RECORD),
            ]

        self._record_type: type[ctypes.Structure] = INPUT_RECORD

    def read_key(self) -> Key | None:
        ctypes = self._ctypes
        wintypes = self._wintypes
        available = wintypes.DWORD(0)
        if (
            not self._kernel32.GetNumberOfConsoleInputEvents(self._handle, ctypes.byref(available))
            or available.value == 0
        ):
            return None
        record: Any = self._record_type()
        read = wintypes.DWORD(0)
        if (
            not self._kernel32.ReadConsoleInputW(
                self._handle, ctypes.byref(record), 1, ctypes.byref(read)
            )
            or read.value == 0
        ):
            return None
        if record.EventType != 0x0001:  # KEY_EVENT
            return None
        key_event = record.KeyEvent
        return _win_key_from_record(
            key_event.wVirtualKeyCode,
            key_event.uChar,
            bool(key_event.bKeyDown),
        )

    def close(self) -> None:
        self._kernel32.SetConsoleMode(self._handle, self._saved_mode)


class _HasFileno(Protocol):
    def fileno(self) -> int: ...


class _PosixKeyReader:
    """POSIX adapter: termios cbreak mode plus select polling."""

    def __init__(self, stdin: _HasFileno | None = None) -> None:
        if sys.platform == "win32":
            raise OSError("the POSIX key reader is unavailable on Windows")
        import termios
        import tty

        self._termios: ModuleType = termios
        self._fd: int = (stdin if stdin is not None else sys.stdin).fileno()
        self._saved: list[Any] = termios.tcgetattr(self._fd)
        # TCSADRAIN, not the default TCSAFLUSH: flushing would drop
        # keys already typed for the next prompt (fast typing, paste).
        tty.setcbreak(self._fd, termios.TCSADRAIN)

    def read_key(self) -> Key | None:
        import select

        ready, _, _ = select.select([self._fd], [], [], 0)
        if not ready:
            return None
        char = os.read(self._fd, 1).decode("utf-8", "ignore")
        if char == "\x1b":
            ready, _, _ = select.select([self._fd], [], [], 0.05)
            if not ready:
                # A bare Escape: previously indistinguishable from
                # "no key"; callers ignore ESCAPE exactly as they
                # ignored that None, so behavior is preserved.
                return Key.ESCAPE
            sequence = os.read(self._fd, 2).decode("utf-8", "ignore")
            return _ARROW_BY_CSI.get(sequence)
        return _key_from_char(char)

    def close(self) -> None:
        self._termios.tcsetattr(self._fd, self._termios.TCSADRAIN, self._saved)


def make_key_reader() -> KeyReader | None:
    """Return the platform key reader for interactive terminals.

    None when stdin/stdout are not terminals, or when no adapter can
    be constructed; callers then fall back to line-based input.
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    if sys.platform == "win32":
        try:
            return _WinKeyReader()
        except Exception:
            import msvcrt

            return _MsvcrtKeyReader(msvcrt)
    try:
        return _PosixKeyReader()
    except Exception:
        return None


def _fallback_read_line(prompt: str) -> str:
    """input() that also honors Ctrl+C delivered as a raw \\x03 char.

    In ConPTY terminals (VS Code), Ctrl+C at an input() prompt can
    arrive as a literal ETX character instead of raising
    KeyboardInterrupt, which used to fall through to "Invalid option"
    instead of quitting.
    """
    raw = input(prompt)
    if "\x03" in raw:
        raise KeyboardInterrupt
    return raw


def read_line(prompt: str, timeout: float | None = None) -> str:
    """Read one line of text key by key when a console reader exists.

    input() cannot be trusted for Ctrl+C in ConPTY terminals: the
    console may complete the read with an empty line instead of
    raising KeyboardInterrupt, so Ctrl+C at the menu looked like an
    invalid choice. Reading keys directly (the same reader playback
    uses) makes Ctrl+C raise KeyboardInterrupt reliably, and Enter,
    Backspace and echo are handled here.

    If *timeout* (in seconds) is given and no key is pressed within
    that window, InputTimeout is raised so the caller can treat it
    as "no input" instead of blocking forever in a non-interactive
    or hung terminal. The timeout only applies on the key-reader
    path; the input() fallback cannot be timed out.
    """
    reader = make_key_reader()
    if reader is None:
        return _fallback_read_line(prompt)
    sys.stdout.write(prompt)
    sys.stdout.flush()
    chars: list[str] = []
    deadline = None
    if timeout is not None:
        deadline = time.monotonic() + timeout
    try:
        while True:
            if deadline is not None and time.monotonic() > deadline:
                raise InputTimeout
            key = reader.read_key()
            if key is None:
                time.sleep(0.02)
                continue
            if key.kind is KeyKind.ENTER:
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "".join(chars)
            if key.kind is KeyKind.BACKSPACE:
                if chars:
                    chars.pop()
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue
            if key.char is not None and key.char.isprintable():
                chars.append(key.char)
                sys.stdout.write(key.char)
                sys.stdout.flush()
    finally:
        reader.close()
