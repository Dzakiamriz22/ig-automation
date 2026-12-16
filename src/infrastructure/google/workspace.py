"""Composite GoogleWorkspaceClient facade delegating to GoogleSheetsClient & GoogleDriveClient."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build

from src.domain.models import QueueItem, ThreadsQueueItem
from src.infrastructure.google.credentials import GOOGLE_SCOPES, load_service_account_info
from src.infrastructure.google.drive_client import GoogleDriveClient
from src.infrastructure.google.sheets_client import GoogleSheetsClient


class GoogleWorkspaceClient:
    """Facade combining `GoogleSheetsClient` and `GoogleDriveClient` over shared credentials."""

    def __init__(self, service_account_raw: str, spreadsheet_id: str) -> None:
        self.spreadsheet_id = spreadsheet_id
        info = load_service_account_info(service_account_raw)
        self.service_account_email = str(info.get("client_email", ""))
        creds = service_account.Credentials.from_service_account_info(
            info,
            scopes=list(GOOGLE_SCOPES),
        )
        self.sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)
        self.drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        self.sheets_client = GoogleSheetsClient(self.sheets, spreadsheet_id)
        self.drive_client = GoogleDriveClient(self.drive)

    # ---- Sheets delegation ----
    def get_spreadsheet_metadata(self) -> dict[str, Any]:
        return self.sheets_client.get_spreadsheet_metadata()

    def ensure_tab_with_headers(self, tab_name: str, headers: list[str]) -> bool:
        return self.sheets_client.ensure_tab_with_headers(tab_name, headers)

    def read_queue_headers(self) -> list[str]:
        return self.sheets_client.read_queue_headers()

    def ensure_queue_fb_headers(self) -> bool:
        return self.sheets_client.ensure_queue_fb_headers()

    def read_queue(self) -> list[QueueItem]:
        return self.sheets_client.read_queue()

    def update_queue_row(
        self, row_number: int, status: str, ig_media_id: str, error_log: str
    ) -> None:
        self.sheets_client.update_queue_row(row_number, status, ig_media_id, error_log)

    def update_queue_fb_row(
        self, row_number: int, fb_post_id: str, fb_error_log: str
    ) -> None:
        self.sheets_client.update_queue_fb_row(row_number, fb_post_id, fb_error_log)

    def read_table_rows(
        self, tab_name: str, headers: list[str]
    ) -> list[tuple[int, dict[str, Any]]]:
        return self.sheets_client.read_table_rows(tab_name, headers)

    def upsert_table_row(
        self,
        tab_name: str,
        headers: list[str],
        key_column: str,
        row_data: dict[str, Any],
        existing_index: dict[str, int],
    ) -> str:
        return self.sheets_client.upsert_table_row(
            tab_name, headers, key_column, row_data, existing_index
        )

    def read_threads_queue(self) -> list[ThreadsQueueItem]:
        return self.sheets_client.read_threads_queue()

    def update_threads_queue_row(
        self,
        row_number: int,
        *,
        status: str,
        threads_post_id: str,
        threads_reply_id: str,
        published_at: str,
        error_log: str,
    ) -> None:
        self.sheets_client.update_threads_queue_row(
            row_number,
            status=status,
            threads_post_id=threads_post_id,
            threads_reply_id=threads_reply_id,
            published_at=published_at,
            error_log=error_log,
        )

    # ---- Drive delegation ----
    def get_drive_file_metadata(self, file_id: str) -> dict[str, Any]:
        return self.drive_client.get_file_metadata(file_id)

    def get_drive_folder_metadata(self, folder_id: str) -> dict[str, Any]:
        return self.drive_client.get_folder_metadata(folder_id)

    def find_drive_file(self, folder_id: str, filename: str) -> dict[str, Any]:
        return self.drive_client.find_file(folder_id, filename)

    def download_drive_file(self, file_id: str, destination_path: Path) -> Path:
        return self.drive_client.download_file(file_id, destination_path)
