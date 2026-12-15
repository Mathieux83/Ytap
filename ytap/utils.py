import html
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import requests
import yt_dlp
from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn

from .config import load_api_key

SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
PLAYLIST_URL = "https://www.googleapis.com/youtube/v3/playlistItems"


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

    try:
        response = requests.get(SEARCH_URL, params=params, timeout=15)
        response.raise_for_status()
        items = response.json().get("items", [])
        id_key = "playlistId" if search_type == "playlist" else f"{search_type}Id"
        return [
            (item["id"][id_key], html.unescape(item["snippet"]["title"]))
            for item in items
            if id_key in item.get("id", {})
        ]
    except requests.exceptions.RequestException as error:
        print(f"Error connecting to YouTube API: {error}")
        return []


def _selected_value(option):
    _, separator, identifier = option.rpartition(" (")
    if separator and identifier.endswith(")"):
        return identifier[:-1]
    return option


def select_option(options, prompt):
    fzf_path = shutil.which("fzf")
    if fzf_path:
        result = subprocess.run(
            [fzf_path, "--prompt", prompt],
            input=options,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return _selected_value(result.stdout.strip())
        return None

    options_list = options.splitlines()
    for index, option in enumerate(options_list, 1):
        print(f"{index}. {option}")
    try:
        choice = int(input(f"{prompt} (1-{len(options_list)}): "))
    except ValueError:
        print("Please enter a number.")
        return None
    if 1 <= choice <= len(options_list):
        return _selected_value(options_list[choice - 1])
    print("Invalid choice.")
    return None


def get_video_url(video_id):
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
                        candidate = os.path.join(
                            os.path.dirname(target), "mpv.com"
                        )
                        if os.path.isfile(candidate):
                            return candidate
        except OSError:
            pass
    return None


def get_mpv_path():
    if os.name == "nt":
        # mpv.exe is a GUI-subsystem binary: launched from a terminal it
        # does not attach to the console, so the status line (playback
        # time, progress) never shows and keyboard controls are dead.
        # mpv.com is the console-subsystem launcher for the same player
        # and keeps terminal output and input working.
        console_mpv = shutil.which("mpv.com")
        if console_mpv:
            return console_mpv
        mpv_path = shutil.which("mpv")
        if mpv_path:
            return _console_mpv_next_to(mpv_path) or mpv_path
        return mpv_path
    return shutil.which("mpv")


def is_mpv_installed():
    return get_mpv_path() is not None


def get_vlc_path():
    configured_path = os.environ.get("YTAP_VLC_PATH")
    if configured_path:
        path = os.path.expandvars(os.path.expanduser(configured_path))
        if os.path.isfile(path) and (os.name == "nt" or os.access(path, os.X_OK)):
            return path
        return None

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


class _PosixKeyReader:
    def __init__(self):
        import termios
        import tty

        self._termios = termios
        self._fd = sys.stdin.fileno()
        self._saved = termios.tcgetattr(self._fd)
        tty.setcbreak(self._fd)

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
        self._termios.tcsetattr(
            self._fd, self._termios.TCSADRAIN, self._saved
        )


def _make_key_reader():
    """Return (read_key, close) for interactive terminals, else (None, None)."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None, None
    if os.name == "nt":
        return _read_key_windows, lambda: None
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
            description = (
                f"{_format_time(state.position)} / "
                f"{_format_time(state.duration)}"
            )
            if state.paused:
                description += " (paused)"
            progress.update(
                task,
                completed=state.position or 0,
                total=state.duration,
                description=description,
            )
            if read_key is not None:
                key = read_key()
                if key is not None and _dispatch_key(driver, key):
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
        _stop_process(process, driver)
        print("\nPlayback stopped.")
        return False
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


class _MpvDriver:
    """mpv JSON IPC client over a named pipe / unix socket."""

    def __init__(self, stream, process):
        self._stream = stream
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
                    stream = open(ipc_path, "r+b", buffering=0)
                else:
                    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    sock.connect(ipc_path)
                    stream = sock.makefile("rwb", buffering=0)
                return cls(stream, process)
            except OSError as error:
                last_error = error
                time.sleep(0.05)
        raise OSError(f"could not connect to mpv IPC: {last_error}")

    def _read_loop(self):
        try:
            for line in self._stream:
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
        payload = json.dumps(
            {"command": list(args), "request_id": request_id}
        ).encode("utf-8") + b"\n"
        try:
            self._stream.write(payload)
            self._stream.flush()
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
        response = self._command("get_property", name)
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
            self._stream.close()
        except OSError:
            pass


def play_audio_with_mpv(video_id, title, loop=False):
    mpv_path = get_mpv_path()
    if not mpv_path:
        print("mpv is not installed or is not available on PATH.")
        return False
    video_url = get_video_url(video_id)
    if not video_url:
        print(f"Failed to get an audio URL for {video_id} ({title}).")
        return False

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
        return False

    driver = None
    try:
        try:
            driver = _MpvDriver.connect(ipc_path, process)
        except OSError:
            driver = None
        return _drive_playback(process, driver, "mpv")
    finally:
        if os.name != "nt":
            try:
                os.unlink(ipc_path)
            except OSError:
                pass


# --- VLC driver (RC interface) --------------------------------------------


def _free_tcp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _build_vlc_command(vlc_path, video_url, rc_port, loop=False):
    # Dummy main interface + RC as an extra interface on a loopback
    # TCP port. Plain "-I rc" makes Windows vlc.exe allocate its own
    # console window and read keys from there, ignoring inherited
    # pipes; the dummy interface allocates nothing and the RC socket
    # behaves the same on every platform.
    command = [
        vlc_path,
        "-I",
        "dummy",
        "--extraintf",
        "rc",
        "--rc-host",
        f"127.0.0.1:{rc_port}",
        "--no-video",
        "--play-and-exit",
    ]
    if loop:
        command.append("--repeat")
    command.append(video_url)
    return command


def _parse_rc_int(line):
    """Integer of a VLC RC response line, or None.

    Responses arrive as a bare integer line (TCP) or prompt-prefixed
    ("> 30"); banner text and prompts are not integers.
    """
    text = re.sub(r"^[>\s]+", "", line.strip())
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    match = re.search(r"audio volume: (-?\d+)", text)
    return int(match.group(1)) if match else None


class _VlcDriver:
    """VLC RC interface client over a loopback TCP socket."""

    def __init__(self, process, rc_port):
        self._process = process
        self._lines = queue.Queue()
        self._duration = None
        self._position = 0
        self._paused = False
        self._saved_volume = None
        self._last_position = 0
        self._last_change = time.monotonic()
        self._stream = self._connect(rc_port)
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._wait_for_banner()

    def _connect(self, rc_port, timeout=5.0):
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                break
            try:
                sock = socket.create_connection(
                    ("127.0.0.1", rc_port), timeout=1
                )
                # create_connection leaves the socket in timeout mode;
                # the reader thread needs blocking reads.
                sock.settimeout(None)
                return sock.makefile("rwb", buffering=0)
            except OSError as error:
                last_error = error
                time.sleep(0.05)
        raise OSError(f"could not connect to VLC RC: {last_error}")

    def _read_loop(self):
        try:
            for line in self._stream:
                self._lines.put(line.decode("utf-8", "ignore").rstrip("\r\n"))
        except (OSError, ValueError):
            pass

    def _wait_for_banner(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                return
            try:
                line = self._lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if "Command Line Interface initialized" in line:
                return

    def _send(self, command):
        try:
            self._stream.write((command + "\n").encode("utf-8"))
            self._stream.flush()
        except (OSError, ValueError):
            pass

    def _query_int(self, command, timeout=0.4):
        self._send(command)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = self._lines.get(timeout=0.05)
            except queue.Empty:
                continue
            value = _parse_rc_int(line)
            if value is not None:
                return value
        return None

    def poll_state(self):
        if self._process.poll() is not None:
            return _PlaybackState(
                self._position, self._duration, self._paused, True
            )
        position = self._query_int("get_time")
        if position is not None:
            self._position = position
        if self._duration is None:
            duration = self._query_int("get_length")
            if duration:
                self._duration = duration
        # RC is_playing stays 1 while paused on some builds, so derive
        # the pause state from position movement instead: optimistic
        # toggle on key press, corrected if the position moves again
        # or stays frozen well past a buffering stall.
        now = time.monotonic()
        if self._position != self._last_position:
            if self._paused and self._position > self._last_position + 1:
                self._paused = False
            self._last_position = self._position
            self._last_change = now
        elif (
            not self._paused
            and self._position > 0
            and now - self._last_change > 2.5
            and not (self._duration and self._position >= self._duration)
        ):
            self._paused = True
        return _PlaybackState(
            self._position, self._duration, self._paused, False
        )

    def toggle_pause(self):
        self._send("pause")
        self._paused = not self._paused
        self._last_change = time.monotonic()

    def seek(self, seconds):
        self._send(f"seek {'+' if seconds >= 0 else ''}{seconds}")

    def volume(self, steps):
        self._send(f"{'volup' if steps > 0 else 'voldown'} {abs(steps)}")

    def toggle_mute(self):
        # The RC interface has no mute command: save/restore volume.
        if self._saved_volume is None:
            current = self._query_int("volume")
            self._saved_volume = current if current else 256
            self._send("volume 0")
        else:
            self._send(f"volume {self._saved_volume}")
            self._saved_volume = None

    def quit(self):
        # RC "quit" only closes the RC session over TCP; "shutdown"
        # exits VLC itself.
        self._send("shutdown")

    def close(self):
        try:
            self._stream.close()
        except (OSError, ValueError):
            pass


def _no_window_kwargs():
    """Popen kwargs keeping Windows players from opening a console."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def play_audio_with_vlc(video_id, title, loop=False):
    vlc_path = get_vlc_path()
    if not vlc_path:
        print("VLC is not installed or could not be found. Set YTAP_VLC_PATH if needed.")
        return False

    video_url = get_video_url(video_id)
    if not video_url:
        print(f"Failed to get an audio URL for {video_id} ({title}).")
        return False

    rc_port = _free_tcp_port()
    command = _build_vlc_command(vlc_path, video_url, rc_port, loop=loop)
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
        driver = _VlcDriver(process, rc_port)
    except OSError:
        driver = None
    return _drive_playback(process, driver, "VLC")


def _player_order():
    # Windows: mpv.exe is a GUI-subsystem binary that only attaches to
    # the console when launched through mpv.com; without that launcher
    # its terminal status line never shows and keyboard controls are
    # dead. VLC is the dependable default there, with mpv as fallback.
    # On other platforms mpv's terminal playback works as-is, so mpv
    # leads and VLC is the fallback when mpv is not installed.
    if os.name == "nt":
        return (
            ("vlc", get_vlc_path, play_audio_with_vlc),
            ("mpv", get_mpv_path, play_audio_with_mpv),
        )
    return (
        ("mpv", get_mpv_path, play_audio_with_mpv),
        ("vlc", get_vlc_path, play_audio_with_vlc),
    )


def play_audio(video_id, title, loop=False):
    for _name, get_path, play in _player_order():
        if get_path():
            return play(video_id, title, loop=loop)
    print("No supported player found. Install mpv or VLC to play audio.")
    return False


def play_playlist(playlist_id):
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
    try:
        response = requests.get(PLAYLIST_URL, params=params, timeout=15)
        response.raise_for_status()
        items = response.json().get("items", [])
    except requests.exceptions.RequestException as error:
        print(f"Error fetching playlist: {error}")
        return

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
    if input("Do you want to play this playlist? (y/n): ").strip().lower() != "y":
        return

    for video_id, title in videos:
        print(f"Now Playing: {title}")
        play_audio(video_id, title, loop=False)


def show_menu():
    menu_options = {
        1: "🔍 Search for a video",
        2: "📂 Search for a playlist",
        3: "ℹ️ Help",
        4: "❌ Exit",
    }
    if shutil.which("fzf"):
        options = "\n".join(menu_options.values())
        selected_option = select_option(options, "Select an option: ")
        for number, label in menu_options.items():
            if selected_option == str(number) or selected_option == label:
                return str(number)
        return selected_option

    print("\n=== YouTube Audio Player ===")
    for number, label in menu_options.items():
        print(f"{number}. {label}")
    try:
        choice = int(input("Select an option (1-4): "))
    except ValueError:
        print("Please enter a number.")
        return None
    if 1 <= choice <= 4:
        return str(choice)
    print("Invalid choice. Please enter a number between 1 and 4.")
    return None


def show_help():
    print(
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
"""
    )
    input("Press Enter to continue...")
    subprocess.run(["cls" if os.name == "nt" else "clear"], check=False)


def get_search_query():
    fzf_path = shutil.which("fzf")
    if fzf_path:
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
        )
        if result.stdout:
            return result.stdout.splitlines()[0].strip()
        return ""
    return input("Enter search query: ").strip()
