"""Google Sheets & Google Drive API client for MARJIN IG automation."""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

from scripts.common.config import (
    QUEUE_FB_HEADERS,
    QUEUE_FULL_HEADERS,
    QUEUE_TAB,
    THREADS_QUEUE_HEADERS,
    THREADS_QUEUE_TAB,
)

logger = logging.getLogger(__name__)

GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
)


def _col_index_to_letter(col_count: int) -> str:
    """Convert 1-based column count (e.g. 17 -> 'Q') to A1 column letter."""
    result = ""
    n = col_count
    while n > 0:
        n, remainder = divmod(n - 1, 26)
        result = chr(65 + remainder) + result
    return result


def load_service_account_info(raw_value: str) -> dict[str, Any]:
    """Parse Google Service Account JSON from raw string, file path, or base64."""
    value = (raw_value or "").strip()
    if not value:
        raise ValueError("GDRIVE_SERVICE_ACCOUNT_JSON is empty.")

    if value.startswith("{"):
        info = json.loads(value)
    else:
        candidate_path = Path(value)
        if candidate_path.is_file():
            info = json.loads(candidate_path.read_text(encoding="utf-8"))
        else:
            try:
                decoded = base64.b64decode(value, validate=True).decode("utf-8")
                info = json.loads(decoded)
            except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(
                    "GDRIVE_SERVICE_ACCOUNT_JSON must be valid JSON, base64 JSON, or an existing file path."
                ) from exc

    if not isinstance(info, dict) or "client_email" not in info or "private_key" not in info:
        raise ValueError("Service account JSON is missing required fields ('client_email', 'private_key').")

    return info


@dataclass
class QueueItem:
    """Represents a single row in the `ig_marjin_queue` Google Sheet tab."""

    row_number: int
    episode_id: str
    grid_col: str
    media_type: str
    book_title: str
    drive_folder_id: str
    files: str
    cover_file: str
    caption: str
    publish_at: str
    status: str
    ig_media_id: str
    error_log: str
    notes: str
    fb_post_id: str = ""
    fb_error_log: str = ""

    @property
    def file_list(self) -> list[str]:
        """Return individual filenames split by comma, ignoring blanks."""
        return [item.strip() for item in self.files.split(",") if item.strip()]


@dataclass
class ThreadsQueueItem:
    """Represents a single row in the `threads_marjin_queue` Google Sheet tab."""

    row_number: int
    post_id: str
    episode_ref: str
    media_type: str
    drive_file_ids: str
    text: str
    topic_tag: str
    self_reply_text: str
    publish_at: str
    status: str
    threads_post_id: str
    threads_reply_id: str
    published_at: str
    error_log: str

    @property
    def file_id_list(self) -> list[str]:
        """Return Google Drive file IDs split by comma, ignoring blanks."""
        return [fid.strip() for fid in self.drive_file_ids.split(",") if fid.strip()]


class GoogleWorkspaceClient:
    """Wrapper around Google Sheets API v4 and Google Drive API v3."""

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

    def get_spreadsheet_metadata(self) -> dict[str, Any]:
        """Fetch spreadsheet title and existing sheet/tab names."""
        resp = (
            self.sheets.spreadsheets()
            .get(
                spreadsheetId=self.spreadsheet_id,
                fields="properties.title,sheets.properties(sheetId,title)",
            )
            .execute()
        )
        title = resp.get("properties", {}).get("title", "")
        tabs = [
            sheet.get("properties", {}).get("title", "")
            for sheet in resp.get("sheets", [])
        ]
        return {"title": title, "tabs": tabs}

    def ensure_tab_with_headers(self, tab_name: str, headers: list[str]) -> bool:
        """Create tab if missing and ensure row 1 contains expected headers.

        Returns True if a new sheet tab was created, False if it already existed.
        """
        meta = self.get_spreadsheet_metadata()
        created = False
        if tab_name not in meta["tabs"]:
            logger.info("Creating missing Google Sheet tab '%s'...", tab_name)
            (
                self.sheets.spreadsheets()
                .batchUpdate(
                    spreadsheetId=self.spreadsheet_id,
                    body={"requests": [{"addSheet": {"properties": {"title": tab_name}}}]},
                )
                .execute()
            )
            created = True

        last_col = _col_index_to_letter(len(headers))
        header_range = f"'{tab_name}'!A1:{last_col}1"
        existing = (
            self.sheets.spreadsheets()
            .values()
            .get(spreadsheetId=self.spreadsheet_id, range=header_range)
            .execute()
            .get("values", [])
        )
        existing_row = [str(cell).strip() for cell in existing[0]] if existing else []
        if existing_row != headers:
            if existing_row:
                logger.warning(
                    "Updating header row on '%s' to match expected schema (%d columns).",
                    tab_name,
                    len(headers),
                )
            (
                self.sheets.spreadsheets()
                .values()
                .update(
                    spreadsheetId=self.spreadsheet_id,
                    range=header_range,
                    valueInputOption="RAW",
                    body={"values": [headers]},
                )
                .execute()
            )
        return created

    def read_queue_headers(self) -> list[str]:
        """Read header row A1:O1 from `ig_marjin_queue`."""
        resp = (
            self.sheets.spreadsheets()
            .values()
            .get(spreadsheetId=self.spreadsheet_id, range=f"'{QUEUE_TAB}'!A1:O1")
            .execute()
        )
        values = resp.get("values", [])
        if not values:
            return []
        return [str(cell).strip() for cell in values[0]]

    def ensure_queue_fb_headers(self) -> bool:
        """Ensure columns N (`fb_post_id`) and O (`fb_error_log`) exist on `ig_marjin_queue`.

        Expands sheet column count if < 15 and writes `N1:O1` if missing.
        Returns True if headers were written, False if already present.
        """
        meta = (
            self.sheets.spreadsheets()
            .get(
                spreadsheetId=self.spreadsheet_id,
                fields="sheets.properties(sheetId,title,gridProperties.columnCount)",
            )
            .execute()
        )
        queue_props = None
        for sheet in meta.get("sheets", []):
            props = sheet.get("properties", {})
            if props.get("title") == QUEUE_TAB:
                queue_props = props
                break

        if queue_props is not None:
            col_count = int(queue_props.get("gridProperties", {}).get("columnCount", 0))
            if col_count < len(QUEUE_FULL_HEADERS):
                add_cols = len(QUEUE_FULL_HEADERS) - col_count
                logger.info(
                    "Expanding '%s' grid by %d column(s) for Facebook crosspost tracking...",
                    QUEUE_TAB,
                    add_cols,
                )
                (
                    self.sheets.spreadsheets()
                    .batchUpdate(
                        spreadsheetId=self.spreadsheet_id,
                        body={
                            "requests": [
                                {
                                    "appendDimension": {
                                        "sheetId": queue_props["sheetId"],
                                        "dimension": "COLUMNS",
                                        "length": add_cols,
                                    }
                                }
                            ]
                        },
                    )
                    .execute()
                )

        resp = (
            self.sheets.spreadsheets()
            .values()
            .get(spreadsheetId=self.spreadsheet_id, range=f"'{QUEUE_TAB}'!N1:O1")
            .execute()
        )
        values = resp.get("values", [])
        existing_fb_headers = [str(cell).strip() for cell in values[0]] if values else []
        if existing_fb_headers == QUEUE_FB_HEADERS:
            return False

        logger.info(
            "Adding Facebook crosspost columns N:O (%s) to '%s'...",
            QUEUE_FB_HEADERS,
            QUEUE_TAB,
        )
        (
            self.sheets.spreadsheets()
            .values()
            .update(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{QUEUE_TAB}'!N1:O1",
                valueInputOption="RAW",
                body={"values": [QUEUE_FB_HEADERS]},
            )
            .execute()
        )
        return True

    def read_queue(self) -> list[QueueItem]:
        """Read all non-empty rows from `ig_marjin_queue!A2:O`."""
        resp = (
            self.sheets.spreadsheets()
            .values()
            .get(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{QUEUE_TAB}'!A2:O",
                valueRenderOption="UNFORMATTED_VALUE",
            )
            .execute()
        )
        rows = resp.get("values", [])
        items: list[QueueItem] = []
        expected_len = len(QUEUE_FULL_HEADERS)

        for idx, raw_row in enumerate(rows, start=2):
            padded = [str(cell).strip() if cell is not None else "" for cell in raw_row]
            if len(padded) < expected_len:
                padded.extend([""] * (expected_len - len(padded)))
            if not any(padded):
                continue
            items.append(
                QueueItem(
                    row_number=idx,
                    episode_id=padded[0],
                    grid_col=padded[1],
                    media_type=padded[2].upper(),
                    book_title=padded[3],
                    drive_folder_id=padded[4],
                    files=padded[5],
                    cover_file=padded[6],
                    caption=padded[7],
                    publish_at=padded[8],
                    status=padded[9].upper(),
                    ig_media_id=padded[10],
                    error_log=padded[11],
                    notes=padded[12],
                    fb_post_id=padded[13],
                    fb_error_log=padded[14],
                )
            )
        return items

    def update_queue_row(
        self,
        row_number: int,
        status: str,
        ig_media_id: str,
        error_log: str,
    ) -> None:
        """Update columns J (status), K (ig_media_id), L (error_log) for a queue row."""
        truncated_error = (error_log or "")[:2000]
        target_range = f"'{QUEUE_TAB}'!J{row_number}:L{row_number}"
        (
            self.sheets.spreadsheets()
            .values()
            .update(
                spreadsheetId=self.spreadsheet_id,
                range=target_range,
                valueInputOption="RAW",
                body={"values": [[status, str(ig_media_id or ""), truncated_error]]},
            )
            .execute()
        )

    def update_queue_fb_row(
        self,
        row_number: int,
        fb_post_id: str,
        fb_error_log: str,
    ) -> None:
        """Update columns N (`fb_post_id`) and O (`fb_error_log`) for a queue row."""
        truncated_error = (fb_error_log or "")[:2000]
        target_range = f"'{QUEUE_TAB}'!N{row_number}:O{row_number}"
        (
            self.sheets.spreadsheets()
            .values()
            .update(
                spreadsheetId=self.spreadsheet_id,
                range=target_range,
                valueInputOption="RAW",
                body={"values": [[str(fb_post_id or ""), truncated_error]]},
            )
            .execute()
        )

    def read_table_rows(
        self,
        tab_name: str,
        headers: list[str],
    ) -> list[tuple[int, dict[str, Any]]]:
        """Read all rows from A2:<last_col> of a structured tab."""
        last_col = _col_index_to_letter(len(headers))
        resp = (
            self.sheets.spreadsheets()
            .values()
            .get(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{tab_name}'!A2:{last_col}",
                valueRenderOption="UNFORMATTED_VALUE",
            )
            .execute()
        )
        rows = resp.get("values", [])
        results: list[tuple[int, dict[str, Any]]] = []
        for idx, raw_row in enumerate(rows, start=2):
            padded = list(raw_row) + [""] * max(0, len(headers) - len(raw_row))
            if not any(cell != "" and cell is not None for cell in padded):
                continue
            row_dict = {
                header: ("" if padded[col_i] is None else padded[col_i])
                for col_i, header in enumerate(headers)
            }
            results.append((idx, row_dict))
        return results

    def upsert_table_row(
        self,
        tab_name: str,
        headers: list[str],
        key_column: str,
        row_data: dict[str, Any],
        existing_index: dict[str, int],
    ) -> str:
        """Update an existing row by key_column or append a new row.

        Returns 'updated' or 'inserted'.
        """
        key_val = str(row_data.get(key_column, "")).strip()
        if not key_val:
            raise ValueError(f"Cannot upsert into '{tab_name}': empty key '{key_column}'.")

        last_col = _col_index_to_letter(len(headers))
        ordered_values = [
            "" if row_data.get(col) is None else row_data.get(col)
            for col in headers
        ]

        if key_val in existing_index:
            row_number = existing_index[key_val]
            target_range = f"'{tab_name}'!A{row_number}:{last_col}{row_number}"
            (
                self.sheets.spreadsheets()
                .values()
                .update(
                    spreadsheetId=self.spreadsheet_id,
                    range=target_range,
                    valueInputOption="RAW",
                    body={"values": [ordered_values]},
                )
                .execute()
            )
            return "updated"

        append_resp = (
            self.sheets.spreadsheets()
            .values()
            .append(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{tab_name}'!A:{last_col}",
                valueInputOption="RAW",
                insertDataOption="INSERT_ROWS",
                body={"values": [ordered_values]},
            )
            .execute()
        )
        updated_range = append_resp.get("updates", {}).get("updatedRange", "")
        if "!" in updated_range and ":" in updated_range:
            # Parse e.g. "'ig_marjin_analytics'!A5:Q5" -> row 5
            tail = updated_range.split("!")[-1].split(":")[0]
            digits = "".join(ch for ch in tail if ch.isdigit())
            if digits:
                existing_index[key_val] = int(digits)
        return "inserted"

    def read_threads_queue(self) -> list[ThreadsQueueItem]:
        """Read all non-empty rows from `threads_marjin_queue!A2:M`."""
        resp = (
            self.sheets.spreadsheets()
            .values()
            .get(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{THREADS_QUEUE_TAB}'!A2:M",
                valueRenderOption="UNFORMATTED_VALUE",
            )
            .execute()
        )
        rows = resp.get("values", [])
        items: list[ThreadsQueueItem] = []
        expected_len = len(THREADS_QUEUE_HEADERS)

        for idx, raw_row in enumerate(rows, start=2):
            padded = [str(cell).strip() if cell is not None else "" for cell in raw_row]
            if len(padded) < expected_len:
                padded.extend([""] * (expected_len - len(padded)))
            if not any(padded):
                continue
            items.append(
                ThreadsQueueItem(
                    row_number=idx,
                    post_id=padded[0],
                    episode_ref=padded[1],
                    media_type=padded[2].upper(),
                    drive_file_ids=padded[3],
                    text=padded[4],
                    topic_tag=padded[5],
                    self_reply_text=padded[6],
                    publish_at=padded[7],
                    status=padded[8].upper(),
                    threads_post_id=padded[9],
                    threads_reply_id=padded[10],
                    published_at=padded[11],
                    error_log=padded[12],
                )
            )
        return items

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
        """Update columns I:M (`status` through `error_log`) for a Threads queue row."""
        truncated_error = (error_log or "")[:2000]
        target_range = f"'{THREADS_QUEUE_TAB}'!I{row_number}:M{row_number}"
        (
            self.sheets.spreadsheets()
            .values()
            .update(
                spreadsheetId=self.spreadsheet_id,
                range=target_range,
                valueInputOption="RAW",
                body={
                    "values": [
                        [
                            status,
                            str(threads_post_id or ""),
                            str(threads_reply_id or ""),
                            str(published_at or ""),
                            truncated_error,
                        ]
                    ]
                },
            )
            .execute()
        )

    def get_drive_file_metadata(self, file_id: str) -> dict[str, Any]:
        """Fetch Drive file metadata by file ID."""
        return (
            self.drive.files()
            .get(
                fileId=file_id.strip(),
                fields="id,name,mimeType,size",
                supportsAllDrives=True,
            )
            .execute()
        )

    def get_drive_folder_metadata(self, folder_id: str) -> dict[str, Any]:
        """Verify access to a Google Drive folder and return its metadata."""
        return (
            self.drive.files()
            .get(
                fileId=folder_id,
                fields="id,name,mimeType",
                supportsAllDrives=True,
            )
            .execute()
        )

    def find_drive_file(self, folder_id: str, filename: str) -> dict[str, Any]:
        """Find a non-trashed file by exact name inside a Google Drive folder."""
        clean_name = filename.strip()
        escaped_name = clean_name.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"'{folder_id}' in parents "
            f"and name = '{escaped_name}' "
            f"and trashed = false"
        )
        resp = (
            self.drive.files()
            .list(
                q=query,
                fields="files(id,name,mimeType,size,modifiedTime)",
                orderBy="modifiedTime desc",
                pageSize=5,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        files = resp.get("files", [])
        if not files:
            raise FileNotFoundError(
                f"File '{clean_name}' not found in Google Drive folder '{folder_id}'."
            )
        if len(files) > 1:
            logger.warning(
                "Multiple files named '%s' found in folder '%s'; using most recently modified (%s).",
                clean_name,
                folder_id,
                files[0].get("id"),
            )
        return files[0]

    def download_drive_file(self, file_id: str, destination_path: Path) -> Path:
        """Download a Google Drive file to `destination_path` with transient retry."""
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        last_exc: Exception | None = None

        for attempt in range(3):
            try:
                request = self.drive.files().get_media(fileId=file_id, supportsAllDrives=True)
                with io.FileIO(str(destination_path), "wb") as fh:
                    downloader = MediaIoBaseDownload(fh, request, chunksize=1024 * 1024 * 4)
                    done = False
                    while not done:
                        _, done = downloader.next_chunk()
                return destination_path
            except HttpError as exc:
                last_exc = exc
                status = getattr(exc.resp, "status", None)
                if status in {429, 500, 502, 503, 504} and attempt < 2:
                    delay = 2 ** (attempt + 1)
                    logger.warning(
                        "Transient Drive download error (HTTP %s) for %s; retrying in %ss...",
                        status,
                        file_id,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise

        assert last_exc is not None
        raise last_exc
