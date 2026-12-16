"""Backward-compatible facade re-exporting Official Threads Graph API client."""

from __future__ import annotations

from src.core.schemas import THREADS_INSIGHTS_METRICS
from src.domain.exceptions import ThreadsAPIError
from src.infrastructure.threads.threads_client import ThreadsGraphClient

__all__ = [
    "THREADS_INSIGHTS_METRICS",
    "ThreadsAPIError",
    "ThreadsGraphClient",
]
