"""mpv adapter: silent playback driven through mpv's JSON IPC.

mpv runs with no terminal and no window (``--terminal=no``,
``--force-window=no``); Ytap owns the progress UI and the keys.
The IPC channel is a unix socket on POSIX and a named pipe on
Windows. Discovery prefers the console launcher ``mpv.com`` on
Windows and tries every distinct mpv binary on PATH, because not
all of them answer IPC.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Any, Protocol

from .. import win32
from . import PlaybackState


class Transport(Protocol):
    """Byte channel carrying mpv IPC lines (socket or named pipe)."""

    def write(self, data: bytes) -> None: ...

    def readline(self) -> bytes | None: ...

    def close(self) -> None: ...


def _console_mpv_next_to(mpv_path: str) -> str | None:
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


def get_mpv_candidates() -> list[str]:
    """Every distinct mpv binary worth trying, best first.

    Windows machines can carry several mpv installs on PATH (an
    official build, one bundled with another app, a Scoop shim) and
    not all of them answer IPC. Playback tries each candidate until
    one's IPC handshake succeeds.
    """
    candidates = []
    seen = set()

    def add(path: str | None) -> None:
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


def get_mpv_path() -> str | None:
    candidates = get_mpv_candidates()
    return candidates[0] if candidates else None


def mpv_ipc_path() -> str:
    token = f"ytap-mpv-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    if os.name == "nt":
        return rf"\\.\pipe\{token}"
    return os.path.join(tempfile.gettempdir(), f"{token}.sock")


def build_mpv_command(
    mpv_path: str, ipc_path: str, video_url: str, loop: bool = False
) -> list[str]:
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


class SocketTransport:
    """mpv IPC over a unix socket (POSIX)."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._reader = sock.makefile("rb")

    def write(self, data: bytes) -> None:
        self._sock.sendall(data)

    def readline(self) -> bytes | None:
        line = self._reader.readline()
        return line if line else None

    def close(self) -> None:
        for closable in (self._reader, self._sock):
            try:
                closable.close()
            except OSError:
                pass


class WinPipeTransport:
    """mpv IPC over a Windows named pipe.

    mpv creates its pipe in message mode; a plain open() gets a
    byte-mode handle whose reads fail, so the pipe is opened with
    CreateFile and switched to PIPE_READMODE_MESSAGE explicitly.
    """

    def __init__(self, handle: Any, kernel32: Any) -> None:
        self._handle = handle
        self._kernel32 = kernel32
        self._buffer = b""

    def write(self, data: bytes) -> None:
        import ctypes
        from ctypes import wintypes

        # Overlapped write with a timeout: a synchronous WriteFile to
        # a pipe whose server stopped reading blocks forever and
        # freezes the whole UI. Bound it and fail instead.
        event = self._kernel32.CreateEventW(None, True, False, None)
        if not event:
            raise OSError("CreateEvent for mpv pipe write failed")

        try:
            overlapped = win32.overlapped_type()()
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
                error = win32.last_error()
                if error != 997:  # ERROR_IO_PENDING
                    raise OSError(f"WriteFile to mpv pipe failed: {error}")
                wait = self._kernel32.WaitForSingleObject(event, 1000)
                if wait != 0:  # WAIT_OBJECT_0
                    self._kernel32.CancelIoEx(self._handle, ctypes.byref(overlapped))
                    raise OSError("WriteFile to mpv pipe timed out")
        finally:
            self._kernel32.CloseHandle(event)

    def readline(self) -> bytes | None:
        import ctypes
        from ctypes import wintypes

        while b"\n" not in self._buffer:
            buffer = ctypes.create_string_buffer(65536)
            read = wintypes.DWORD(0)
            event = self._kernel32.CreateEventW(None, True, False, None)
            if not event:
                return self._buffer or None

            try:
                overlapped = win32.overlapped_type()()
                overlapped.hEvent = event
                ok = self._kernel32.ReadFile(
                    self._handle,
                    buffer,
                    65536,
                    ctypes.byref(read),
                    ctypes.byref(overlapped),
                )
                if not ok:
                    error = win32.last_error()
                    if error == 997:  # ERROR_IO_PENDING
                        self._kernel32.WaitForSingleObject(event, 0xFFFFFFFF)
                        if (
                            not self._kernel32.GetOverlappedResult(
                                self._handle,
                                ctypes.byref(overlapped),
                                ctypes.byref(read),
                                False,
                            )
                            and win32.last_error() != 234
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

    def close(self) -> None:
        self._kernel32.CloseHandle(self._handle)


def open_windows_pipe(ipc_path: str) -> WinPipeTransport:
    import ctypes
    from ctypes import wintypes

    kernel32 = win32.kernel32()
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
        raise OSError(f"CreateFile on mpv pipe failed: {win32.last_error()}")
    mode = wintypes.DWORD(0x00000002)  # PIPE_READMODE_MESSAGE
    kernel32.SetNamedPipeHandleState(handle, ctypes.byref(mode), None, None)
    return WinPipeTransport(handle, kernel32)


class MpvDriver:
    """mpv JSON IPC client over a named pipe / unix socket."""

    def __init__(self, transport: Transport, process: subprocess.Popen[bytes]) -> None:
        self._transport = transport
        self._process = process
        self._next_id = 0
        self._responses: dict[int, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.ended = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    @classmethod
    def connect(
        cls, ipc_path: str, process: subprocess.Popen[bytes], timeout: float = 5.0
    ) -> MpvDriver:
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            try:
                transport: Transport
                # sys.platform (not os.name): mypy narrows sys.platform
                # per --platform, so the AF_UNIX branch below is pruned
                # under win32 where typeshed has no socket.AF_UNIX.
                if sys.platform == "win32":
                    transport = open_windows_pipe(ipc_path)
                else:
                    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    sock.connect(ipc_path)
                    transport = SocketTransport(sock)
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

    def _read_loop(self) -> None:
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

    def _command(self, *args: object, timeout: float = 1.0) -> dict[str, Any] | None:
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

    def _get_property(self, name: str) -> Any:
        # Short timeout: a lost response must not stall the UI loop
        # (and with it the keyboard) for a full second per property.
        response = self._command("get_property", name, timeout=0.3)
        if response and response.get("error") == "success":
            return response.get("data")
        return None

    def poll_state(self) -> PlaybackState:
        ended = self.ended or self._process.poll() is not None
        return PlaybackState(
            self._get_property("playback-time"),
            self._get_property("duration"),
            bool(self._get_property("pause")),
            ended,
        )

    def toggle_pause(self) -> None:
        self._command("cycle", "pause")

    def seek(self, seconds: int) -> None:
        self._command("seek", seconds, "relative")

    def volume(self, steps: int) -> None:
        self._command("add", "volume", 2 * steps)

    def toggle_mute(self) -> None:
        self._command("cycle", "mute")

    def quit(self) -> None:
        self._command("quit", timeout=0.5)

    def close(self) -> None:
        try:
            self._transport.close()
        except OSError:
            pass
