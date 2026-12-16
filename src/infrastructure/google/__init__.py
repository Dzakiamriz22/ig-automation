"""Google Workspace adapters (Service Account loader, Sheets client, Drive client, facade)."""

from src.infrastructure.google.credentials import GOOGLE_SCOPES, load_service_account_info
from src.infrastructure.google.drive_client import GoogleDriveClient
from src.infrastructure.google.sheets_client import GoogleSheetsClient
from src.infrastructure.google.workspace import GoogleWorkspaceClient

__all__ = [
    "GOOGLE_SCOPES",
    "GoogleDriveClient",
    "GoogleSheetsClient",
    "GoogleWorkspaceClient",
    "load_service_account_info",
]
