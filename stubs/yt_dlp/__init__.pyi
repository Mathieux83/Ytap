"""Minimal local stub for yt_dlp (no upstream stubs installed).

Only the surface ytap.catalogue uses is declared; everything else
stays untyped by design rather than pretending full coverage.
"""

from types import TracebackType
from typing import Any

from . import utils as utils

class YoutubeDL:
    def __init__(self, params: dict[str, Any] | None = ...) -> None: ...
    def __enter__(self) -> YoutubeDL: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...
    def extract_info(self, url: str, download: bool = ...) -> dict[str, Any] | None: ...
