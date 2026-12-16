"""Segregated Protocol interfaces for Dependency Inversion (DIP / ISP)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from src.domain.models import QueueItem, StagedAsset, ThreadsQueueItem


@runtime_checkable
class GoogleWorkspaceProtocol(Protocol):
    """Contract for Google Sheets + Drive operations used by application services."""

    service_account_email: str

    def get_spreadsheet_metadata(self) -> dict[str, Any]: ...
    def ensure_tab_with_headers(self, tab_name: str, headers: list[str]) -> bool: ...
    def read_queue_headers(self) -> list[str]: ...
    def ensure_queue_fb_headers(self) -> bool: ...
    def read_queue(self) -> list[QueueItem]: ...
    def update_queue_row(
        self, row_number: int, status: str, ig_media_id: str, error_log: str
    ) -> None: ...
    def update_queue_fb_row(
        self, row_number: int, fb_post_id: str, fb_error_log: str
    ) -> None: ...
    def read_table_rows(
        self, tab_name: str, headers: list[str]
    ) -> list[tuple[int, dict[str, Any]]]: ...
    def upsert_table_row(
        self,
        tab_name: str,
        headers: list[str],
        key_column: str,
        row_data: dict[str, Any],
        existing_index: dict[str, int],
    ) -> str: ...
    def read_threads_queue(self) -> list[ThreadsQueueItem]: ...
    def update_threads_queue_row(
        self,
        row_number: int,
        *,
        status: str,
        threads_post_id: str,
        threads_reply_id: str,
        published_at: str,
        error_log: str,
    ) -> None: ...
    def get_drive_file_metadata(self, file_id: str) -> dict[str, Any]: ...
    def get_drive_folder_metadata(self, folder_id: str) -> dict[str, Any]: ...
    def find_drive_file(self, folder_id: str, filename: str) -> dict[str, Any]: ...
    def download_drive_file(self, file_id: str, destination_path: Path) -> Path: ...


@runtime_checkable
class AssetStagerProtocol(Protocol):
    """Contract for temporary HTTPS asset staging and cleanup."""

    def stage_file(self, local_path: Path, remote_path: str) -> StagedAsset: ...
    def cleanup_all(self) -> list[str]: ...
    def cleanup_orphan_files(
        self, *, max_age_hours: float = 2.0, current_utc: datetime | None = None
    ) -> tuple[int, list[str]]: ...


@runtime_checkable
class InstagramClientProtocol(Protocol):
    """Contract for Instagram Graph API publishing and insights."""

    def create_image_container(
        self,
        image_url: str,
        caption: str | None = None,
        is_carousel_item: bool = False,
    ) -> str: ...
    def create_carousel_container(self, children_ids: list[str], caption: str) -> str: ...
    def create_reels_container(
        self, video_url: str, cover_url: str, caption: str, share_to_feed: bool = True
    ) -> str: ...
    def create_story_container(self, image_url: str) -> str: ...
    def wait_for_container(
        self, creation_id: str, *, poll_interval: float = 5.0, timeout: float = 120.0
    ) -> str: ...
    def publish_container(self, creation_id: str) -> str: ...
    def get_account_info(self) -> dict[str, Any]: ...
    def get_token_permissions(self) -> list[dict[str, Any]]: ...
    def get_media_details(self, ig_media_id: str, *, is_story: bool = False) -> dict[str, Any]: ...
    def get_media_insights(
        self, ig_media_id: str, metrics: list[str]
    ) -> dict[str, int | float | None]: ...
    def get_account_daily_insights(
        self, *, since_ts: int, until_ts: int
    ) -> dict[str, int | None]: ...


@runtime_checkable
class FacebookPublisherProtocol(Protocol):
    """Contract for Facebook Page cross-posting."""

    def resolve_page_credentials(self) -> tuple[str, str, str]: ...
    def crosspost(
        self, media_type: str, staged_urls: dict[str, Any], caption: str
    ) -> str: ...


@runtime_checkable
class FacebookAnalyticsProtocol(Protocol):
    """Contract for Facebook Page read-only post insights."""

    def resolve_page_credentials(self) -> tuple[str, str, str]: ...
    def get_post_details(self, fb_post_id: str, *, is_story: bool = False) -> dict[str, Any]: ...
    def get_post_insights(self, fb_post_id: str, *, media_type: str) -> dict[str, int | None]: ...


@runtime_checkable
class ThreadsClientProtocol(Protocol):
    """Contract for Official Threads Graph API operations."""

    def create_text_container(
        self, text: str, *, topic_tag: str = "", reply_to_id: str = ""
    ) -> str: ...
    def create_image_container(
        self,
        image_url: str,
        *,
        text: str = "",
        topic_tag: str = "",
        is_carousel_item: bool = False,
    ) -> str: ...
    def create_carousel_container(
        self, children_ids: list[str], *, text: str = "", topic_tag: str = ""
    ) -> str: ...
    def wait_for_container(
        self, container_id: str, *, poll_interval: float = 5.0, max_attempts: int = 12
    ) -> str: ...
    def publish_container(self, creation_id: str) -> str: ...
    def get_profile(self) -> dict[str, Any]: ...
    def get_post_details(self, threads_post_id: str) -> dict[str, Any]: ...
    def get_post_insights(
        self, threads_post_id: str, metrics: list[str] | None = None
    ) -> dict[str, int | float | None]: ...
    def refresh_long_lived_token(self) -> dict[str, Any]: ...
