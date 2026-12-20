"""Windows platform helpers shared by the keyboard and player drivers.

Single home for the kernel32 prototypes and the OVERLAPPED
structure: without explicit argtypes ctypes truncates 64-bit
HANDLEs, and the mpv named-pipe transport needs the same
OVERLAPPED layout for its reads and writes. Importing this module
is safe on POSIX; the Windows-only calls happen inside functions.
"""

from __future__ import annotations

import subprocess
import sys
from functools import lru_cache
from typing import TYPE_CHECKING, Any, TypedDict

if TYPE_CHECKING:
    import ctypes


def last_error() -> int:
    """ctypes.get_last_error() on Windows, 0 elsewhere."""
    import ctypes

    get_last_error = getattr(ctypes, "get_last_error", None)
    return int(get_last_error()) if get_last_error is not None else 0


@lru_cache(maxsize=1)
def overlapped_type() -> type[ctypes.Structure]:
    """The Win32 OVERLAPPED structure, defined once for all callers."""
    import ctypes
    from ctypes import wintypes

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.POINTER(ctypes.c_ulong)),
            ("InternalHigh", ctypes.POINTER(ctypes.c_ulong)),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    return OVERLAPPED


def kernel32() -> Any:
    """kernel32 with explicit prototypes.

    Without argtypes, ctypes passes Python ints as 32-bit C ints,
    which truncates 64-bit HANDLEs and makes ReadFile/WriteFile fail
    silently. Every handle-taking call needs its prototype declared.
    """
    import ctypes
    from ctypes import wintypes

    if sys.platform != "win32":  # pragma: no cover - Windows only
        raise OSError("kernel32 is only available on Windows")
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


if sys.platform == "win32":

    class NoWindowKwargs(TypedDict, total=False):
        """The Windows-only Popen kwargs no_window_kwargs may return.

        TypedDict (not dict[str, Any]) so type checkers keep the
        Popen[bytes] overload when the kwargs are unpacked. The
        platform split keeps subprocess.STARTUPINFO (Windows-only
        in typeshed) out of POSIX type checking.
        """

        creationflags: int
        startupinfo: subprocess.STARTUPINFO

else:

    class NoWindowKwargs(TypedDict, total=False):
        """POSIX view of NoWindowKwargs: always empty at runtime."""

        creationflags: int


def no_window_kwargs() -> NoWindowKwargs:
    """Popen kwargs keeping Windows players from opening any window."""
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        return {
            "creationflags": subprocess.CREATE_NO_WINDOW,
            "startupinfo": startupinfo,
        }
    return {}
