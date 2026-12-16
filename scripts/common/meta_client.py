"""Backward-compatible facade re-exporting Meta Graph API client and error helpers."""

from __future__ import annotations

from src.domain.exceptions import MetaAPIError
from src.infrastructure.http.graph_http import (
    TRANSIENT_HTTP_STATUSES,
    TRANSIENT_META_ERROR_CODES,
    extract_insight_number as _extract_insight_number,
)
from src.infrastructure.meta.instagram_client import MetaGraphClient

__all__ = [
    "MetaAPIError",
    "MetaGraphClient",
    "TRANSIENT_HTTP_STATUSES",
    "TRANSIENT_META_ERROR_CODES",
    "_extract_insight_number",
]
