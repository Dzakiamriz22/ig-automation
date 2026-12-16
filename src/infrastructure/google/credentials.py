"""Google Service Account JSON loader supporting raw JSON, file path, or base64."""

from __future__ import annotations

import base64
import binascii
import json
from pathlib import Path
from typing import Any

GOOGLE_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
)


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
        raise ValueError(
            "Service account JSON is missing required fields ('client_email', 'private_key')."
        )

    return info
