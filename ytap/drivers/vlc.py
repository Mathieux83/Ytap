"""VLC adapter: silent playback driven through VLC's HTTP interface.

VLC runs with the dummy main interface plus HTTP on loopback,
protected by a per-session random password; it allocates no
window and no console. The RC interface is unusable on Windows
(vlc.exe allocates its own console for it), which is why HTTP is
the control channel.
"""

from __future__ import annotations

import base64
import http.client
import os
import shutil
import socket
import subprocess
import time
import xml.etree.ElementTree

from . import PlaybackState


def get_vlc_path() -> str | None:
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


def free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def build_vlc_command(
    vlc_path: str, video_url: str, http_port: int, http_password: str, loop: bool = False
) -> list[str]:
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


def parse_vlc_status(xml_text: str) -> tuple[str | None, int | None, int | None, int | None]:
    """(state, time, length, volume) from VLC's status.xml."""
    root = xml.etree.ElementTree.fromstring(xml_text)

    def _int(tag: str) -> int | None:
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


class VlcDriver:
    """VLC HTTP interface client (loopback, password-protected)."""

    def __init__(
        self, process: subprocess.Popen[bytes], http_port: int, http_password: str
    ) -> None:
        self._process = process
        self._port = http_port
        self._auth = base64.b64encode(f":{http_password}".encode()).decode("ascii")
        self._position: int = 0
        self._duration: int | None = None
        self._paused: bool = False
        self._volume: int | None = None
        self._saved_volume: int | None = None
        self._wait_ready()

    def _request(self, path: str) -> str:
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

    def _wait_ready(self, timeout: float = 5.0) -> None:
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

    def _command(self, command: str) -> None:
        try:
            self._request(f"/requests/status.xml?command={command}")
        except (OSError, http.client.HTTPException):
            pass

    def poll_state(self) -> PlaybackState:
        if self._process.poll() is not None:
            return PlaybackState(self._position, self._duration, self._paused, True)
        try:
            state, position, duration, volume = parse_vlc_status(
                self._request("/requests/status.xml")
            )
        except (OSError, http.client.HTTPException, ValueError):
            return PlaybackState(self._position, self._duration, self._paused, False)
        if position is not None:
            self._position = position
        if duration:
            self._duration = duration
        if volume is not None:
            self._volume = volume
        self._paused = state == "paused"
        ended = state == "stopped" and self._process.poll() is not None
        return PlaybackState(self._position, self._duration, self._paused, ended)

    def toggle_pause(self) -> None:
        self._command("pl_pause")

    def seek(self, seconds: int) -> None:
        self._command(f"seek&val={seconds:+d}s")

    def volume(self, steps: int) -> None:
        self._command(f"volume&val={16 * steps:+d}")

    def toggle_mute(self) -> None:
        # The HTTP interface has no mute command: save/restore volume.
        if self._saved_volume is None:
            self._saved_volume = self._volume if self._volume else 256
            self._command("volume&val=0")
        else:
            self._command(f"volume&val={self._saved_volume}")
            self._saved_volume = None

    def quit(self) -> None:
        # pl_stop with --play-and-exit makes VLC exit by itself.
        self._command("pl_stop")

    def close(self) -> None:
        pass
