"""Backward-compatible facade re-exporting Google Workspace domain models and client."""

from __future__ import annotations

from src.domain.models import QueueItem, ThreadsQueueItem
from src.infrastructure.google.credentials import GOOGLE_SCOPES, load_service_account_info
from src.infrastructure.google.sheets_client import col_index_to_letter as _col_index_to_letter
from src.infrastructure.google.workspace import GoogleWorkspaceClient

__all__ = [
    "GOOGLE_SCOPES",
    "GoogleWorkspaceClient",
    "QueueItem",
    "ThreadsQueueItem",
    "_col_index_to_letter",
    "load_service_account_info",
]
