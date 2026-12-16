"""Google Drive API v3 asset lookup and chunked download client."""

from __future__ import annotations

import io
import logging
import time
from pathlib import Path
from typing import Any

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

logger = logging.getLogger(__name__)


class GoogleDriveClient:
    """Focused adapter around Google Drive API v3 for asset inspection and download."""

    def __init__(self, drive_service: Any, *, max_retries: int = 3) -> None:
        self._drive = drive_service
        self.max_retries = max_retries

    def get_file_metadata(self, file_id: str) -> dict[str, Any]:
        """Fetch Drive file metadata by file ID."""
        return (
            self._drive.files()
            .get(
                fileId=file_id.strip(),
                fields="id,name,mimeType,size",
                supportsAllDrives=True,
            )
            .execute()
        )

    def get_folder_metadata(self, folder_id: str) -> dict[str, Any]:
        """Verify access to a Google Drive folder and return its metadata."""
        return (
            self._drive.files()
            .get(
                fileId=folder_id,
                fields="id,name,mimeType",
                supportsAllDrives=True,
            )
            .execute()
        )

    def find_file(self, folder_id: str, filename: str) -> dict[str, Any]:
        """Find a non-trashed file by exact name inside a Google Drive folder."""
        clean_name = filename.strip()
        escaped_name = clean_name.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"'{folder_id}' in parents "
            f"and name = '{escaped_name}' "
            f"and trashed = false"
        )
        resp = (
            self._drive.files()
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

    def download_file(self, file_id: str, destination_path: Path) -> Path:
        """Download a Google Drive file to `destination_path` with transient retry."""
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        last_exc: Exception | None = None

        for attempt in range(self.max_retries):
            try:
                request = self._drive.files().get_media(
                    fileId=file_id, supportsAllDrives=True
                )
                with io.FileIO(str(destination_path), "wb") as fh:
                    downloader = MediaIoBaseDownload(
                        fh, request, chunksize=1024 * 1024 * 4
                    )
                    done = False
                    while not done:
                        _, done = downloader.next_chunk()
                return destination_path
            except HttpError as exc:
                last_exc = exc
                status = getattr(exc.resp, "status", None)
                if status in {429, 500, 502, 503, 504} and attempt < self.max_retries - 1:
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
