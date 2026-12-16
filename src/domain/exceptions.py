"""Domain exception hierarchy for Meta & Threads Graph API clients."""

from __future__ import annotations

from typing import Any


class GraphAPIError(RuntimeError):
    """Base structured exception for Graph API failures (Meta / Facebook / Threads)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: int | None = None,
        subcode: int | None = None,
        fbtrace_id: str | None = None,
        is_transient: bool = False,
        raw_error: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.subcode = subcode
        self.fbtrace_id = fbtrace_id
        self.is_transient = is_transient
        self.raw_error = raw_error or {}

    def __str__(self) -> str:
        parts = [super().__str__()]
        if self.code is not None:
            parts.append(f"code={self.code}")
        if self.subcode is not None:
            parts.append(f"subcode={self.subcode}")
        if self.status_code is not None:
            parts.append(f"http={self.status_code}")
        return " | ".join(parts)


class MetaAPIError(GraphAPIError):
    """Structured exception raised on Instagram / Facebook Graph API failures."""


class ThreadsAPIError(GraphAPIError):
    """Structured exception raised on Official Threads Graph API failures."""
