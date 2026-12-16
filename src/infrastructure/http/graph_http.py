"""Reusable Graph API HTTP client with exponential backoff and error normalization."""

from __future__ import annotations

import logging
import random
import time
from typing import Any

import requests

from src.domain.exceptions import GraphAPIError

logger = logging.getLogger(__name__)

TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
TRANSIENT_META_ERROR_CODES = frozenset(
    {1, 2, 4, 17, 32, 613, 2207001, 2207032, 2207051}
)


def extract_insight_number(resp: dict[str, Any]) -> int | None:
    """Extract numeric value from either `values` list or `total_value` Graph insight response."""
    data = resp.get("data", [])
    if not isinstance(data, list) or not data:
        return None
    entry = data[0]
    total_obj = entry.get("total_value")
    if isinstance(total_obj, dict) and isinstance(total_obj.get("value"), (int, float)):
        return int(total_obj["value"])

    values = entry.get("values")
    if isinstance(values, list) and values:
        for item in reversed(values):
            val = item.get("value")
            if isinstance(val, (int, float)):
                return int(val)
    return None


class GraphHttpClient:
    """Base HTTP client providing exponential-backoff retries for Graph API endpoints."""

    service_label: str = "Graph API"
    error_cls: type[GraphAPIError] = GraphAPIError

    def __init__(self, *, base_url: str, max_retries: int = 4) -> None:
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self.session = requests.Session()

    def execute_request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: int = 60,
    ) -> dict[str, Any]:
        """Execute an HTTP call with structured Graph error parsing and transient retries."""
        for attempt in range(self.max_retries):
            try:
                resp = self.session.request(
                    method=method.upper(),
                    url=url,
                    headers=headers,
                    params=params,
                    data=data,
                    json=json_body,
                    timeout=timeout,
                )
            except requests.RequestException as exc:
                if attempt < self.max_retries - 1:
                    delay = (2 ** (attempt + 1)) + random.uniform(0.1, 0.8)
                    logger.warning(
                        "Network error calling %s %s %s (%s); retrying in %.1fs...",
                        self.service_label,
                        method,
                        url,
                        exc,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise self.error_cls(
                    f"Network error calling {self.service_label}: {exc}"
                ) from exc

            try:
                payload = resp.json() if resp.content else {}
            except ValueError:
                payload = {"raw_text": resp.text}

            if resp.ok and not (isinstance(payload, dict) and "error" in payload):
                return payload if isinstance(payload, dict) else {"data": payload}

            err_obj = payload.get("error", {}) if isinstance(payload, dict) else {}
            if not isinstance(err_obj, dict):
                err_obj = {}

            code = err_obj.get("code")
            subcode = err_obj.get("error_subcode")
            message = err_obj.get("message") or resp.text or f"HTTP {resp.status_code}"
            is_transient = bool(
                err_obj.get("is_transient")
                or resp.status_code in TRANSIENT_HTTP_STATUSES
                or code in TRANSIENT_META_ERROR_CODES
            )

            api_err = self.error_cls(
                message,
                status_code=resp.status_code,
                code=code,
                subcode=subcode,
                fbtrace_id=err_obj.get("fbtrace_id"),
                is_transient=is_transient,
                raw_error=err_obj,
            )

            if is_transient and attempt < self.max_retries - 1:
                delay = (2 ** (attempt + 1)) + random.uniform(0.2, 1.0)
                logger.warning(
                    "Transient %s error (%s); retrying in %.1fs...",
                    self.service_label,
                    api_err,
                    delay,
                )
                time.sleep(delay)
                continue

            raise api_err

        raise self.error_cls(f"Exhausted {self.service_label} retries unexpectedly.")
