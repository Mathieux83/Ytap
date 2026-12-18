import base64
import html
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree

import requests
import yt_dlp
from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn

from .config import load_api_key

SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
PLAYLIST_URL = "https://www.googleapis.com/youtube/v3/playlistItems"

# Safety cap for playlist pagination: the API returns 50 tracks per
# page, and a runaway playlist must not page forever.
PLAYLIST_MAX_TRACKS = 500

# Players Ytap can drive silently from the terminal. Single source
# of truth: argparse choices and _player_order both read this.
SUPPORTED_PLAYERS = ("mpv", "vlc")

# YouTube video IDs are exactly 11 characters: letters, digits, hyphens, underscores.
YOUTUBE_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def _validate_video_id(video_id):
    """Return True if *video_id* looks like a valid YouTube video ID."""
    return bool(video_id) and YOUTUBE_VIDEO_ID_RE.match(video_id) is not None


def _api_get(url, params):
    """GET *url* with up to 3 attempts; return (response, error).

    Only failures that can plausibly succeed on a second try are
    retried: network errors (no HTTP status) and server errors
    (5xx), with 1s then 2s backoff. Client errors (4xx) fail fast.
    On success returns (response, None); after the final attempt
    returns (None, last_error) so the caller can report it.
    """
    last_error = None
    for attempt in range(3):
        try:
            response = requests.get(url, params=params, timeout=15)
            response.raise_for_status()
            return response, None
        except requests.exceptions.RequestException as error:
            last_error = error
            status = getattr(error.response, "status_code", None)
            retryable = status is None or status >= 500
            if retryable and attempt < 2:
                time.sleep(1 + attempt)
                continue
            break
    return None, last_error


def search_youtube(query, search_type="video", event_type=None):
    api_key = load_api_key()
    if not api_key:
        print("No YouTube API key configured. Run 'ytap configure' first.")
        return []

    params = {
        "part": "snippet",
        "q": query,
        "key": api_key,
        "maxResults": 20,
        "type": search_type,
    }
    if event_type:
        params["eventType"] = event_type

    response, error = _api_get(SEARCH_URL, params)
    if response is None:
        print(f"Error connecting to YouTube API: {error}")
        return []
    items = response.json().get("items", [])
    id_key = "playlistId" if search_type == "playlist" else f"{search_type}Id"
    return [
        (item["id"][id_key], html.unescape(item["snippet"]["title"]))
        for item in items
        if id_key in item.get("id", {})
    ]


def _read_line(prompt):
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


class InputTimeout(Exception):
    """No key was pressed within a prompt's timeout window."""


# Generous idle limit for interactive prompts: long enough that a
# user reading or thinking is never cut off, short enough that a
# hung or non-interactive terminal cannot block Ytap forever.
PROMPT_TIMEOUT_SECONDS = 600


def _read_text_line(prompt, timeout=None):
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
    read_key, close_keys = _make_key_reader()
    if read_key is None:
        return _read_line(prompt)
    sys.stdout.write(prompt)
    sys.stdout.flush()
    chars = []
    deadline = None
    if timeout is not None:
        deadline = time.monotonic() + timeout
    try:
        while True:
            if deadline is not None and time.monotonic() > deadline:
                raise InputTimeout
            key = read_key()
            if key is None:
                time.sleep(0.02)
                continue
            if key == "\x03":
                raise KeyboardInterrupt
            if key in ("\r", "\n"):
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "".join(chars)
            if key in ("\x08", "\x7f"):
                if chars:
                    chars.pop()
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue
            if len(key) == 1 and key.isprintable():
                chars.append(key)
                sys.stdout.write(key)
                sys.stdout.flush()
    finally:
        if close_keys is not None:
            close_keys()


def _selected_value(option):
    _, separator, identifier = option.rpartition(" (")
    if separator and identifier.endswith(")"):
        return identifier[:-1]
    return option


def select_option(options, prompt):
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
            _read_text_line(f"{prompt} (1-{len(options_list)}): ", timeout=PROMPT_TIMEOUT_SECONDS)
        )
    except InputTimeout:
        return None
    except ValueError:
        print("Please enter a number.")
        return None
    if 1 <= choice <= len(options_list):
        return _selected_value(options_list[choice - 1])
    print("Invalid choice.")
    return None


def get_video_url(video_id):
    if not _validate_video_id(video_id):
        print(f"Invalid YouTube video ID: {video_id!r}")
        return ""
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    options = {
        "format": "bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(video_url, download=False)
        return info.get("url", "") if info else ""
    except yt_dlp.utils.DownloadError as error:
        print(f"Failed to retrieve audio URL for {video_id}: {error}")
        return ""


def _console_mpv_next_to(mpv_path):
    sibling = os.path.join(os.path.dirname(mpv_path), "mpv.com")
    if os.path.isfile(sibling):
        return sibling
    # Scoop shims: the mpv.exe on PATH is a launcher in the shims
    # folder, and its .shim file names the real binary. mpv.com sits
    # next to that real binary, not next to the shim.
    shim_path = os.path.splitext(mpv_path)[0] + ".shim"
    if os.path.isfile(shim_path):
        try:
            with open(shim_path, encoding="utf-8", errors="ignore") as shim:
                for line in shim:
                    key, separator, value = line.partition("=")
                    if separator and key.strip() == "path":
                        target = value.strip().strip('"')
                        candidate = os.path.join(os.path.dirname(target), "mpv.com")
                        if os.path.isfile(candidate):
                            return candidate
        except OSError:
            pass
    return None


def get_mpv_candidates():
    """Every distinct mpv binary worth trying, best first.

    Windows machines can carry several mpv installs on PATH (an
    official build, one bundled with another app, a Scoop shim) and
    not all of them answer IPC. Playback tries each candidate until
    one's IPC handshake succeeds.
    """
    candidates = []
    seen = set()

    def add(path):
        if path:
            key = os.path.normcase(os.path.abspath(path))
            if key not in seen:
                seen.add(key)
                candidates.append(path)

    if os.name == "nt":
        # mpv.com is the console-subsystem launcher for mpv.exe and
        # stays the preferred binary when present.
        add(shutil.which("mpv.com"))
        mpv_path = shutil.which("mpv")
        if mpv_path:
            add(_console_mpv_next_to(mpv_path) or mpv_path)
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            if not directory:
                continue
            for name in ("mpv.com", "mpv.exe"):
                candidate = os.path.join(directory, name)
                if os.path.isfile(candidate):
                    add(_console_mpv_next_to(candidate) or candidate)
    else:
        add(shutil.which("mpv"))
    return candidates


def get_mpv_path():
    candidates = get_mpv_candidates()
    return candidates[0] if candidates else None


def is_mpv_installed():
    return get_mpv_path() is not None


def get_vlc_path():
    configured_path = os.environ.get("YTAP_VLC_PATH")
    if configured_path:
        path = os.path.expandvars(os.path.expanduser(configured_path))
        if os.path.isfile(path) and (os.name == "nt" or os.access(path, os.X_OK)):
            return path
        # A stale YTAP_VLC_PATH must not silently disable VLC:
        # fall through to the normal PATH / Program Files search.

    vlc_path = shutil.which("vlc")
    if vlc_path:
        return vlc_path

    if os.name == "nt":
        for variable in ("ProgramFiles", "ProgramFiles(x86)"):
            program_files = os.environ.get(variable)
            if program_files:
                candidate = os.path.join(program_files, "VideoLAN", "VLC", "vlc.exe")
                if os.path.isfile(candidate):
                    return candidate
    return None


def is_vlc_installed():
    return get_vlc_path() is not None


# --- Terminal playback ---------------------------------------------------
# Both players run silently (no window, no player-owned terminal output)
# and Ytap renders the progress itself with rich (the same module
# anime-sama-cli-api uses) and reads the keys itself. mpv is driven
# through its JSON IPC, VLC through its RC interface. This keeps the
# playback UI identical in every terminal: mpv.exe on Windows does not
# attach to the console without mpv.com (status line invisible, keys
# dead), and VLC's GUI window is not a terminal UI.


def _format_time(seconds):
    if seconds is None:
        return "--:--"
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _read_key_windows():
    import msvcrt

    if not msvcrt.kbhit():
        return None
    key = msvcrt.getwch()
    if key in ("\x00", "\xe0"):
        code = msvcrt.getwch()
        return {"H": "UP", "P": "DOWN", "K": "LEFT", "M": "RIGHT"}.get(code)
    if key == "\x03":
        raise KeyboardInterrupt
    return key


def _win_key_from_record(virtual_key, char, key_down):
    """Normalize one Windows KEY_EVENT_RECORD to a Ytap key, or None."""
    if not key_down:
        return None
    arrows = {0x25: "LEFT", 0x26: "UP", 0x27: "RIGHT", 0x28: "DOWN"}
    if virtual_key in arrows:
        return arrows[virtual_key]
    if char:
        return char
    if virtual_key == 0x20:  # VK_SPACE
        return " "
    return None


class _WinKeyReader:
    """Keyboard reader via ReadConsoleInputW.

    msvcrt.kbhit() misses keystrokes in some ConPTY terminals
    (VS Code integrated terminal), leaving playback keys dead while
    the progress bar works. Reading console input records directly
    is reliable there and gives arrow keys via virtual-key codes.
    """

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._kernel32 = _kernel32()
        self._handle = self._kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        if self._handle is None or self._handle == wintypes.HANDLE(-1).value:
            raise OSError("no console input handle")
        mode = wintypes.DWORD(0)
        if not self._kernel32.GetConsoleMode(self._handle, ctypes.byref(mode)):
            raise OSError("stdin is not a console")
        self._saved_mode = mode.value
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

        self._record_type = INPUT_RECORD

    def read(self):
        ctypes = self._ctypes
        wintypes = self._wintypes
        available = wintypes.DWORD(0)
        if (
            not self._kernel32.GetNumberOfConsoleInputEvents(self._handle, ctypes.byref(available))
            or available.value == 0
        ):
            return None
        record = self._record_type()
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

    def close(self):
        self._kernel32.SetConsoleMode(self._handle, self._saved_mode)


class _PosixKeyReader:
    def __init__(self):
        import termios
        import tty

        self._termios = termios
        self._fd = sys.stdin.fileno()
        self._saved = termios.tcgetattr(self._fd)
        # TCSADRAIN, not the default TCSAFLUSH: flushing would drop
        # keys already typed for the next prompt (fast typing, paste).
        tty.setcbreak(self._fd, self._termios.TCSADRAIN)

    def read(self):
        import select

        ready, _, _ = select.select([sys.stdin], [], [], 0)
        if not ready:
            return None
        key = os.read(self._fd, 1).decode("utf-8", "ignore")
        if key == "\x03":
            raise KeyboardInterrupt
        if key == "\x1b":
            ready, _, _ = select.select([sys.stdin], [], [], 0.05)
            if ready:
                sequence = os.read(self._fd, 2).decode("utf-8", "ignore")
                return {
                    "[A": "UP",
                    "[B": "DOWN",
                    "[C": "RIGHT",
                    "[D": "LEFT",
                }.get(sequence)
            return None
        return key

    def close(self):
        self._termios.tcsetattr(self._fd, self._termios.TCSADRAIN, self._saved)


def _make_key_reader():
    """Return (read_key, close) for interactive terminals, else (None, None)."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None, None
    if os.name == "nt":
        try:
            reader = _WinKeyReader()
        except Exception:
            return _read_key_windows, lambda: None
        return reader.read, reader.close
    try:
        reader = _PosixKeyReader()
    except Exception:
        return None, None
    return reader.read, reader.close


def _dispatch_key(driver, key):
    """Forward one normalized key to a player driver. True means quit."""
    if key in (" ", "p"):
        driver.toggle_pause()
    elif key == "q":
        driver.quit()
        return True
    elif key == "RIGHT":
        driver.seek(5)
    elif key == "LEFT":
        driver.seek(-5)
    elif key == "UP":
        driver.seek(60)
    elif key == "DOWN":
        driver.seek(-60)
    elif key == "0":
        driver.volume(1)
    elif key == "9":
        driver.volume(-1)
    elif key == "m":
        driver.toggle_mute()
    return False


class _PlaybackState:
    def __init__(self, position, duration, paused, ended):
        self.position = position
        self.duration = duration
        self.paused = paused
        self.ended = ended


def _run_playback_ui(driver, read_key=None, console=None):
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
            description = f"{_format_time(state.position)} / {_format_time(state.duration)}"
            if state.paused:
                description += " (paused)"
            progress.update(
                task,
                completed=state.position or 0,
                total=state.duration,
                description=description,
            )
            if read_key is not None:
                quit_requested = False
                while True:
                    key = read_key()
                    if key is None:
                        break
                    if _dispatch_key(driver, key):
                        quit_requested = True
                        break
                if quit_requested:
                    break
            time.sleep(0.1)


def _stop_process(process, driver=None):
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


def _drive_playback(process, driver, player_name):
    """Run the UI loop for a started player; True on clean playback."""
    read_key, close_keys = _make_key_reader()
    try:
        if driver is None:
            # Control channel unavailable: playback still works,
            # Ctrl+C stops it.
            process.wait()
        else:
            _run_playback_ui(driver, read_key=read_key)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _stop_process(process, driver)
    except KeyboardInterrupt:
        # Ctrl+C quits Ytap entirely (q is the back-to-menu key):
        # stop the player, then let main() handle the exit.
        _stop_process(process, driver)
        raise
    finally:
        if driver is not None:
            driver.close()
        if close_keys is not None:
            close_keys()
    if process.returncode not in (0, None):
        print(f"{player_name} exited with code {process.returncode}.")
        return False
    return True


# --- mpv driver (JSON IPC) ------------------------------------------------


def _mpv_ipc_path():
    token = f"ytap-mpv-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    if os.name == "nt":
        return rf"\\.\pipe\{token}"
    return os.path.join(tempfile.gettempdir(), f"{token}.sock")


def _build_mpv_command(mpv_path, ipc_path, video_url, loop=False):
    command = [
        mpv_path,
        "--terminal=no",
        "--no-video",
        "--force-window=no",
        "--no-audio-display",
        "--cache=yes",
        "--cache-secs=3",
        f"--input-ipc-server={ipc_path}",
    ]
    if loop:
        command.append("--loop=inf")
    command.append(video_url)
    return command


class _SocketTransport:
    """mpv IPC over a unix socket (POSIX)."""

    def __init__(self, sock):
        self._sock = sock
        self._reader = sock.makefile("rb")

    def write(self, data):
        self._sock.sendall(data)

    def readline(self):
        line = self._reader.readline()
        return line if line else None

    def close(self):
        for closable in (self._reader, self._sock):
            try:
                closable.close()
            except OSError:
                pass


class _WinPipeTransport:
    """mpv IPC over a Windows named pipe.

    mpv creates its pipe in message mode; a plain open() gets a
    byte-mode handle whose reads fail, so the pipe is opened with
    CreateFile and switched to PIPE_READMODE_MESSAGE explicitly.
    """

    def __init__(self, handle, kernel32):
        self._handle = handle
        self._kernel32 = kernel32
        self._buffer = b""

    def write(self, data):
        import ctypes
        from ctypes import wintypes

        # Overlapped write with a timeout: a synchronous WriteFile to
        # a pipe whose server stopped reading blocks forever and
        # freezes the whole UI. Bound it and fail instead.
        event = self._kernel32.CreateEventW(None, True, False, None)
        if not event:
            raise OSError("CreateEvent for mpv pipe write failed")

        class OVERLAPPED(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.POINTER(ctypes.c_ulong)),
                ("InternalHigh", ctypes.POINTER(ctypes.c_ulong)),
                ("Offset", wintypes.DWORD),
                ("OffsetHigh", wintypes.DWORD),
                ("hEvent", wintypes.HANDLE),
            ]

        try:
            overlapped = OVERLAPPED()
            overlapped.hEvent = event
            written = wintypes.DWORD(0)
            ok = self._kernel32.WriteFile(
                self._handle,
                data,
                len(data),
                ctypes.byref(written),
                ctypes.byref(overlapped),
            )
            if not ok:
                error = ctypes.get_last_error()
                if error != 997:  # ERROR_IO_PENDING
                    raise OSError(f"WriteFile to mpv pipe failed: {error}")
                wait = self._kernel32.WaitForSingleObject(event, 1000)
                if wait != 0:  # WAIT_OBJECT_0
                    self._kernel32.CancelIoEx(self._handle, ctypes.byref(overlapped))
                    raise OSError("WriteFile to mpv pipe timed out")
        finally:
            self._kernel32.CloseHandle(event)

    def readline(self):
        import ctypes
        from ctypes import wintypes

        while b"\n" not in self._buffer:
            buffer = ctypes.create_string_buffer(65536)
            read = wintypes.DWORD(0)
            event = self._kernel32.CreateEventW(None, True, False, None)
            if not event:
                return self._buffer or None

            class OVERLAPPED(ctypes.Structure):
                _fields_ = [
                    ("Internal", ctypes.POINTER(ctypes.c_ulong)),
                    ("InternalHigh", ctypes.POINTER(ctypes.c_ulong)),
                    ("Offset", wintypes.DWORD),
                    ("OffsetHigh", wintypes.DWORD),
                    ("hEvent", wintypes.HANDLE),
                ]

            try:
                overlapped = OVERLAPPED()
                overlapped.hEvent = event
                ok = self._kernel32.ReadFile(
                    self._handle,
                    buffer,
                    65536,
                    ctypes.byref(read),
                    ctypes.byref(overlapped),
                )
                if not ok:
                    error = ctypes.get_last_error()
                    if error == 997:  # ERROR_IO_PENDING
                        self._kernel32.WaitForSingleObject(event, 0xFFFFFFFF)
                        if (
                            not self._kernel32.GetOverlappedResult(
                                self._handle,
                                ctypes.byref(overlapped),
                                ctypes.byref(read),
                                False,
                            )
                            and ctypes.get_last_error() != 234
                        ):
                            # ERROR_MORE_DATA (234): message larger
                            # than the buffer; bytes read are valid.
                            return self._buffer or None
                    elif error != 234:
                        return self._buffer or None
            finally:
                self._kernel32.CloseHandle(event)
            if read.value == 0:
                return self._buffer or None
            self._buffer += buffer.raw[: read.value]
        line, self._buffer = self._buffer.split(b"\n", 1)
        return line + b"\n"

    def close(self):
        self._kernel32.CloseHandle(self._handle)


def _kernel32():
    """kernel32 with explicit prototypes.

    Without argtypes, ctypes passes Python ints as 32-bit C ints,
    which truncates 64-bit HANDLEs and makes ReadFile/WriteFile fail
    silently. Every handle-taking call needs its prototype declared.
    """
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    dword_pointer = ctypes.POINTER(wintypes.DWORD)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        dword_pointer,
        wintypes.LPVOID,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.WriteFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCVOID,
        wintypes.DWORD,
        dword_pointer,
        wintypes.LPVOID,
    ]
    kernel32.WriteFile.restype = wintypes.BOOL
    kernel32.SetNamedPipeHandleState.argtypes = [
        wintypes.HANDLE,
        dword_pointer,
        dword_pointer,
        dword_pointer,
    ]
    kernel32.SetNamedPipeHandleState.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, dword_pointer]
    kernel32.GetConsoleMode.restype = wintypes.BOOL
    kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetConsoleMode.restype = wintypes.BOOL
    kernel32.GetNumberOfConsoleInputEvents.argtypes = [
        wintypes.HANDLE,
        dword_pointer,
    ]
    kernel32.GetNumberOfConsoleInputEvents.restype = wintypes.BOOL
    kernel32.ReadConsoleInputW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        dword_pointer,
    ]
    kernel32.ReadConsoleInputW.restype = wintypes.BOOL
    kernel32.CreateEventW.argtypes = [
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    kernel32.CancelIoEx.restype = wintypes.BOOL
    kernel32.GetOverlappedResult.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        dword_pointer,
        wintypes.BOOL,
    ]
    kernel32.GetOverlappedResult.restype = wintypes.BOOL
    return kernel32


def _open_windows_pipe(ipc_path):
    import ctypes
    from ctypes import wintypes

    kernel32 = _kernel32()
    handle = kernel32.CreateFileW(
        ipc_path,
        0x80000000 | 0x40000000,  # GENERIC_READ | GENERIC_WRITE
        0,
        None,
        3,  # OPEN_EXISTING
        0x40000000,  # FILE_FLAG_OVERLAPPED (bounded writes)
        None,
    )
    if handle is None or handle == wintypes.HANDLE(-1).value:
        raise OSError(f"CreateFile on mpv pipe failed: {ctypes.get_last_error()}")
    mode = wintypes.DWORD(0x00000002)  # PIPE_READMODE_MESSAGE
    kernel32.SetNamedPipeHandleState(handle, ctypes.byref(mode), None, None)
    return _WinPipeTransport(handle, kernel32)


class _MpvDriver:
    """mpv JSON IPC client over a named pipe / unix socket."""

    def __init__(self, transport, process):
        self._transport = transport
        self._process = process
        self._next_id = 0
        self._responses = {}
        self._lock = threading.Lock()
        self.ended = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    @classmethod
    def connect(cls, ipc_path, process, timeout=5.0):
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            try:
                if os.name == "nt":
                    transport = _open_windows_pipe(ipc_path)
                else:
                    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    sock.connect(ipc_path)
                    transport = _SocketTransport(sock)
                driver = cls(transport, process)
                # Handshake: some mpv builds accept the pipe but never
                # answer IPC. Fail fast so the caller can try another
                # mpv binary or fall back to VLC instead of hanging.
                response = driver._command("get_property", "mpv-version", timeout=2.0)
                if not response or response.get("error") != "success":
                    driver.close()
                    raise OSError("mpv IPC did not answer the handshake")
                return driver
            except OSError as error:
                last_error = error
                time.sleep(0.05)
        raise OSError(f"could not connect to mpv IPC: {last_error}")

    def _read_loop(self):
        try:
            while True:
                line = self._transport.readline()
                if line is None:
                    break
                try:
                    message = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if message.get("event") == "end-file":
                    self.ended = True
                request_id = message.get("request_id")
                if request_id is not None:
                    with self._lock:
                        self._responses[request_id] = message
        except (OSError, ValueError):
            pass

    def _command(self, *args, timeout=1.0):
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
        payload = (
            json.dumps({"command": list(args), "request_id": request_id}).encode("utf-8") + b"\n"
        )
        try:
            self._transport.write(payload)
        except OSError:
            return None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                response = self._responses.pop(request_id, None)
            if response is not None:
                return response
            time.sleep(0.01)
        return None

    def _get_property(self, name):
        # Short timeout: a lost response must not stall the UI loop
        # (and with it the keyboard) for a full second per property.
        response = self._command("get_property", name, timeout=0.3)
        if response and response.get("error") == "success":
            return response.get("data")
        return None

    def poll_state(self):
        ended = self.ended or self._process.poll() is not None
        return _PlaybackState(
            self._get_property("playback-time"),
            self._get_property("duration"),
            bool(self._get_property("pause")),
            ended,
        )

    def toggle_pause(self):
        self._command("cycle", "pause")

    def seek(self, seconds):
        self._command("seek", seconds, "relative")

    def volume(self, steps):
        self._command("add", "volume", 2 * steps)

    def toggle_mute(self):
        self._command("cycle", "mute")

    def quit(self):
        self._command("quit", timeout=0.5)

    def close(self):
        try:
            self._transport.close()
        except OSError:
            pass


def play_audio_with_mpv(video_id, title, loop=False, video_url=None):
    candidates = get_mpv_candidates()
    if not candidates:
        print("mpv is not installed or is not available on PATH.")
        return False
    if video_url is None:
        video_url = get_video_url(video_id)
    if not video_url:
        print(f"Failed to get an audio URL for {video_id} ({title}).")
        return False

    for mpv_path in candidates:
        ipc_path = _mpv_ipc_path()
        command = _build_mpv_command(mpv_path, ipc_path, video_url, loop=loop)
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **_no_window_kwargs(),
            )
        except OSError as error:
            print(f"An error occurred while starting mpv: {error}")
            continue

        try:
            try:
                driver = _MpvDriver.connect(ipc_path, process)
            except OSError:
                # This mpv binary never answered IPC (some bundled
                # builds do not): stop it and try the next candidate.
                _stop_process(process)
                continue
            return _drive_playback(process, driver, "mpv")
        finally:
            if os.name != "nt":
                try:
                    os.unlink(ipc_path)
                except OSError:
                    pass
    print("mpv did not answer its IPC interface; cannot control playback.")
    return False


# --- VLC driver (HTTP interface) ------------------------------------------


def _free_tcp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _build_vlc_command(vlc_path, video_url, http_port, http_password, loop=False):
    # Dummy main interface + HTTP as an extra interface on loopback.
    # The RC interface is unusable on Windows: vlc.exe allocates its
    # own console window for it (even in TCP mode) and ignores
    # inherited pipes. The HTTP interface allocates nothing, so VLC
    # stays completely silent and windowless.
    command = [
        vlc_path,
        "-I",
        "dummy",
        "--extraintf",
        "http",
        "--http-host",
        "127.0.0.1",
        "--http-port",
        str(http_port),
        "--http-password",
        http_password,
        "--no-video",
        "--play-and-exit",
    ]
    if loop:
        command.append("--repeat")
    command.append(video_url)
    return command


def _parse_vlc_status(xml_text):
    """(state, time, length, volume) from VLC's status.xml."""
    root = xml.etree.ElementTree.fromstring(xml_text)

    def _int(tag):
        element = root.find(tag)
        if element is None or not element.text:
            return None
        try:
            return int(element.text)
        except ValueError:
            return None

    state_element = root.find("state")
    state = state_element.text if state_element is not None else None
    return state, _int("time"), _int("length"), _int("volume")


class _VlcDriver:
    """VLC HTTP interface client (loopback, password-protected)."""

    def __init__(self, process, http_port, http_password):
        self._process = process
        self._port = http_port
        self._auth = base64.b64encode(f":{http_password}".encode()).decode("ascii")
        self._position = 0
        self._duration = None
        self._paused = False
        self._volume = None
        self._saved_volume = None
        self._wait_ready()

    def _request(self, path):
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=1)
        try:
            connection.request("GET", path, headers={"Authorization": f"Basic {self._auth}"})
            response = connection.getresponse()
            body = response.read()
            if response.status != 200:
                raise OSError(f"VLC HTTP status {response.status}")
            return body.decode("utf-8", "ignore")
        finally:
            connection.close()

    def _wait_ready(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                break
            try:
                self._request("/requests/status.xml")
                return
            except (OSError, http.client.HTTPException) as error:
                last_error = error
                time.sleep(0.05)
        raise OSError(f"could not connect to VLC HTTP: {last_error}")

    def _command(self, command):
        try:
            self._request(f"/requests/status.xml?command={command}")
        except (OSError, http.client.HTTPException):
            pass

    def poll_state(self):
        if self._process.poll() is not None:
            return _PlaybackState(self._position, self._duration, self._paused, True)
        try:
            state, position, duration, volume = _parse_vlc_status(
                self._request("/requests/status.xml")
            )
        except (OSError, http.client.HTTPException, ValueError):
            return _PlaybackState(self._position, self._duration, self._paused, False)
        if position is not None:
            self._position = position
        if duration:
            self._duration = duration
        if volume is not None:
            self._volume = volume
        self._paused = state == "paused"
        ended = state == "stopped" and self._process.poll() is not None
        return _PlaybackState(self._position, self._duration, self._paused, ended)

    def toggle_pause(self):
        self._command("pl_pause")

    def seek(self, seconds):
        self._command(f"seek&val={seconds:+d}s")

    def volume(self, steps):
        self._command(f"volume&val={16 * steps:+d}")

    def toggle_mute(self):
        # The HTTP interface has no mute command: save/restore volume.
        if self._saved_volume is None:
            self._saved_volume = self._volume if self._volume else 256
            self._command("volume&val=0")
        else:
            self._command(f"volume&val={self._saved_volume}")
            self._saved_volume = None

    def quit(self):
        # pl_stop with --play-and-exit makes VLC exit by itself.
        self._command("pl_stop")

    def close(self):
        pass


def _no_window_kwargs():
    """Popen kwargs keeping Windows players from opening any window."""
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        return {
            "creationflags": subprocess.CREATE_NO_WINDOW,
            "startupinfo": startupinfo,
        }
    return {}


def play_audio_with_vlc(video_id, title, loop=False, video_url=None):
    vlc_path = get_vlc_path()
    if not vlc_path:
        print("VLC is not installed or could not be found. Set YTAP_VLC_PATH if needed.")
        return False

    if video_url is None:
        video_url = get_video_url(video_id)
    if not video_url:
        print(f"Failed to get an audio URL for {video_id} ({title}).")
        return False

    http_port = _free_tcp_port()
    http_password = uuid.uuid4().hex
    command = _build_vlc_command(vlc_path, video_url, http_port, http_password, loop=loop)
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **_no_window_kwargs(),
        )
    except OSError as error:
        print(f"An error occurred while starting VLC: {error}")
        return False

    try:
        driver = _VlcDriver(process, http_port, http_password)
    except OSError:
        driver = None
    return _drive_playback(process, driver, "VLC")


def _player_registry():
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
if set(_player_registry()) != set(SUPPORTED_PLAYERS):
    raise RuntimeError(
        "SUPPORTED_PLAYERS and the player registry disagree: "
        f"{sorted(SUPPORTED_PLAYERS)} vs {sorted(_player_registry())}"
    )


def _player_order(player=None):
    registry = _player_registry()
    # An explicit player (the --player flag) forces one player;
    # YTAP_PLAYER=mpv|vlc is the fallback default when no flag was
    # given (useful to test the other player's path, or to pin a
    # preference).
    forced = (player or os.environ.get("YTAP_PLAYER", "")).strip().lower()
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


def play_audio(video_id, title, loop=False, player=None):
    players = [(name, play) for name, get_path, play in _player_order(player) if get_path()]
    if not players:
        print("No supported player found. Install mpv or VLC to play audio.")
        return False
    video_url = get_video_url(video_id)
    if not video_url:
        print(f"Failed to get an audio URL for {video_id} ({title}).")
        return False
    for _name, play in players:
        if play(video_id, title, loop=loop, video_url=video_url):
            return True
    return False


def play_playlist(playlist_id, loop=False, confirm=True, player=None):
    api_key = load_api_key()
    if not api_key:
        print("No YouTube API key configured. Run 'ytap configure' first.")
        return

    params = {
        "part": "snippet",
        "playlistId": playlist_id,
        "key": api_key,
        "maxResults": 50,
    }
    items = []
    while True:
        response, error = _api_get(PLAYLIST_URL, params)
        if response is None:
            if not items:
                print(f"Error fetching playlist: {error}")
                return
            # A later page failed after retries: report it, but
            # still play the tracks already fetched.
            print(f"Error fetching the rest of the playlist: {error}")
            break
        payload = response.json()
        items.extend(payload.get("items", []))
        page_token = payload.get("nextPageToken")
        if not page_token or len(items) >= PLAYLIST_MAX_TRACKS:
            break
        params["pageToken"] = page_token
    items = items[:PLAYLIST_MAX_TRACKS]

    videos = [
        (
            item["snippet"]["resourceId"]["videoId"],
            html.unescape(item["snippet"]["title"]),
        )
        for item in items
        if item.get("snippet", {}).get("resourceId", {}).get("videoId")
    ]
    if not videos:
        print("No videos found in the playlist.")
        return

    print(f"Playlist: {playlist_id}")
    print("Videos in the playlist:")
    for _, title in videos:
        print(title)
    if confirm:
        try:
            answer = _read_text_line(
                "Do you want to play this playlist? (y/n): ",
                timeout=PROMPT_TIMEOUT_SECONDS,
            )
        except InputTimeout:
            return
        if answer.strip().lower() != "y":
            return

    while True:
        for video_id, title in videos:
            print(f"Now Playing: {title}")
            play_audio(video_id, title, loop=False, player=player)
        if not loop:
            break


def show_menu():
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
            print("\nNo input received for a while.")
            raise KeyboardInterrupt from None
        for number, label in menu_options.items():
            if selected_option == str(number) or selected_option == label:
                return str(number)
        return selected_option

    print("\n=== YouTube Audio Player ===")
    for number, label in menu_options.items():
        print(f"{number}. {label}")
    try:
        choice = int(_read_text_line("Select an option (1-4): ", timeout=PROMPT_TIMEOUT_SECONDS))
    except InputTimeout:
        # Idle at the main menu: there is no "back" to fall back to,
        # so quit cleanly through the usual Ctrl+C path.
        print("\nNo input received for a while.")
        raise KeyboardInterrupt from None
    except ValueError:
        print("Please enter a number.")
        return None
    if 1 <= choice <= 4:
        return str(choice)
    print("Invalid choice. Please enter a number between 1 and 4.")
    return None


def show_help():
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
        _read_text_line("Press Enter to continue...", timeout=PROMPT_TIMEOUT_SECONDS)
    except InputTimeout:
        pass
    console.clear()


def get_search_query():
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
        return _read_text_line("Enter search query: ", timeout=PROMPT_TIMEOUT_SECONDS).strip()
    except InputTimeout:
        return ""
