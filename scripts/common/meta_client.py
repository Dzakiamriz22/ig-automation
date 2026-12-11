"""Meta Graph API (Instagram API with Facebook Login) client."""

from __future__ import annotations

import logging
import random
import time
from typing import Any

import requests

from scripts.common.config import DEFAULT_META_API_VERSION

logger = logging.getLogger(__name__)

TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
TRANSIENT_META_ERROR_CODES = frozenset(
    {1, 2, 4, 17, 32, 613, 2207001, 2207032, 2207051}
)


class MetaAPIError(RuntimeError):
    """Structured exception raised on Meta Graph API failures."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: int | None = None,
        subcode: int | None = None,
        fbtrace_id: str | None = None,
        is_transient: bool = False,
        raw_error: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.subcode = subcode
        self.fbtrace_id = fbtrace_id
        self.is_transient = is_transient
        self.raw_error = raw_error or {}

    def __str__(self) -> str:
        parts = [super().__str__()]
        if self.code is not None:
            parts.append(f"code={self.code}")
        if self.subcode is not None:
            parts.append(f"subcode={self.subcode}")
        if self.status_code is not None:
            parts.append(f"http={self.status_code}")
        return " | ".join(parts)


class MetaGraphClient:
    """HTTP client for Meta Graph API with exponential backoff and container polling."""

    def __init__(
        self,
        ig_user_id: str,
        access_token: str,
        api_version: str = DEFAULT_META_API_VERSION,
        max_retries: int = 4,
    ) -> None:
        self.ig_user_id = ig_user_id
        self.api_version = api_version
        self.base_url = f"https://graph.facebook.com/{api_version}"
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {access_token}"})

    def request(
        self,
        method: str,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        timeout: int = 60,
    ) -> dict[str, Any]:
        """Execute a Graph API call with retry backoff for transient failures."""
        clean_endpoint = endpoint.lstrip("/")
        url = f"{self.base_url}/{clean_endpoint}"

        for attempt in range(self.max_retries):
            try:
                resp = self.session.request(
                    method=method.upper(),
                    url=url,
                    params=params,
                    data=data,
                    timeout=timeout,
                )
            except requests.RequestException as exc:
                if attempt < self.max_retries - 1:
                    delay = (2 ** (attempt + 1)) + random.uniform(0.1, 0.8)
                    logger.warning(
                        "Network error calling Meta %s %s (%s); retrying in %.1fs...",
                        method,
                        clean_endpoint,
                        exc,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise MetaAPIError(f"Network error calling Meta API: {exc}") from exc

            try:
                payload = resp.json() if resp.content else {}
            except ValueError:
                payload = {"raw_text": resp.text}

            if resp.ok and "error" not in payload:
                return payload

            err_obj = payload.get("error", {}) if isinstance(payload, dict) else {}
            code = err_obj.get("code")
            subcode = err_obj.get("error_subcode")
            message = err_obj.get("message") or resp.text or f"HTTP {resp.status_code}"
            is_transient = bool(
                err_obj.get("is_transient")
                or resp.status_code in TRANSIENT_HTTP_STATUSES
                or code in TRANSIENT_META_ERROR_CODES
            )

            api_err = MetaAPIError(
                message,
                status_code=resp.status_code,
                code=code,
                subcode=subcode,
                fbtrace_id=err_obj.get("fbtrace_id"),
                is_transient=is_transient,
                raw_error=err_obj if isinstance(err_obj, dict) else {},
            )

            if is_transient and attempt < self.max_retries - 1:
                delay = (2 ** (attempt + 1)) + random.uniform(0.2, 1.0)
                logger.warning(
                    "Transient Meta API error (%s); retrying in %.1fs...",
                    api_err,
                    delay,
                )
                time.sleep(delay)
                continue

            raise api_err

        raise MetaAPIError("Exhausted Meta API retries unexpectedly.")

    # ------------------------------------------------------------------
    # Publishing Helpers
    # ------------------------------------------------------------------
    def create_image_container(
        self,
        image_url: str,
        caption: str | None = None,
        is_carousel_item: bool = False,
    ) -> str:
        """Create an IMAGE or carousel-child container and return its creation_id."""
        data: dict[str, Any] = {"image_url": image_url}
        if is_carousel_item:
            data["is_carousel_item"] = "true"
        elif caption:
            data["caption"] = caption

        resp = self.request("POST", f"{self.ig_user_id}/media", data=data)
        return str(resp["id"])

    def create_carousel_container(self, children_ids: list[str], caption: str) -> str:
        """Create a CAROUSEL parent container from finished child container IDs."""
        data: dict[str, Any] = {
            "media_type": "CAROUSEL",
            "children": ",".join(children_ids),
        }
        if caption:
            data["caption"] = caption
        resp = self.request("POST", f"{self.ig_user_id}/media", data=data)
        return str(resp["id"])

    def create_reels_container(
        self,
        video_url: str,
        cover_url: str,
        caption: str,
        share_to_feed: bool = True,
    ) -> str:
        """Create a REELS container with mandatory 4:5 cover_url."""
        data: dict[str, Any] = {
            "media_type": "REELS",
            "video_url": video_url,
            "cover_url": cover_url,
            "share_to_feed": "true" if share_to_feed else "false",
        }
        if caption:
            data["caption"] = caption
        resp = self.request("POST", f"{self.ig_user_id}/media", data=data)
        return str(resp["id"])

    def create_story_container(self, image_url: str) -> str:
        """Create a STORIES container for an image Story."""
        data: dict[str, Any] = {
            "media_type": "STORIES",
            "image_url": image_url,
        }
        resp = self.request("POST", f"{self.ig_user_id}/media", data=data)
        return str(resp["id"])

    def get_container_status(self, creation_id: str) -> tuple[str, str]:
        """Check container processing status (`status_code`, `status`)."""
        resp = self.request(
            "GET",
            creation_id,
            params={"fields": "status_code,status"},
        )
        return str(resp.get("status_code", "")), str(resp.get("status", ""))

    def wait_for_container(
        self,
        creation_id: str,
        *,
        poll_interval: float = 5.0,
        timeout: float = 120.0,
    ) -> str:
        """Poll container status until FINISHED (or PUBLISHED) or raise on ERROR/timeout."""
        deadline = time.monotonic() + timeout
        last_code = ""
        last_status = ""

        while True:
            status_code, status_msg = self.get_container_status(creation_id)
            last_code = status_code.upper()
            last_status = status_msg
            logger.debug(
                "Container %s status_code=%s status=%s",
                creation_id,
                last_code,
                last_status,
            )

            if last_code in {"FINISHED", "PUBLISHED"}:
                return last_code
            if last_code in {"ERROR", "EXPIRED"}:
                raise MetaAPIError(
                    f"Container {creation_id} failed with status_code={last_code}: {last_status}"
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out waiting for container {creation_id} after {timeout:.0f}s "
                    f"(last status_code={last_code})."
                )
            time.sleep(min(poll_interval, remaining))

    def publish_container(self, creation_id: str) -> str:
        """Publish a finished media container and return the published `ig_media_id`."""
        resp = self.request(
            "POST",
            f"{self.ig_user_id}/media_publish",
            data={"creation_id": creation_id},
        )
        return str(resp["id"])

    # ------------------------------------------------------------------
    # Insights & Diagnostic Helpers
    # ------------------------------------------------------------------
    def get_account_info(self) -> dict[str, Any]:
        """Fetch Instagram account profile counters (`followers_count`, `media_count`)."""
        return self.request(
            "GET",
            self.ig_user_id,
            params={"fields": "id,username,followers_count,media_count"},
        )

    def get_token_permissions(self) -> list[dict[str, Any]]:
        """Inspect granted permissions for the active Meta access token."""
        resp = self.request("GET", "me/permissions")
        data = resp.get("data", [])
        return data if isinstance(data, list) else []

    def get_media_details(self, ig_media_id: str, *, is_story: bool = False) -> dict[str, Any]:
        """Fetch media fields (`like_count`, `comments_count`, `permalink`, `timestamp`)."""
        fields = "permalink,timestamp" if is_story else "like_count,comments_count,permalink,timestamp"
        return self.request("GET", ig_media_id, params={"fields": fields})

    def get_media_insights(
        self,
        ig_media_id: str,
        metrics: list[str],
    ) -> dict[str, int | float | None]:
        """Query `/{ig_media_id}/insights` and map metrics cleanly.

        Returns `None` for any metric missing or returned empty by Meta (never coerces
        unavailable values to 0).
        """
        if not metrics:
            return {}
        resp = self.request(
            "GET",
            f"{ig_media_id}/insights",
            params={"metric": ",".join(metrics)},
        )
        parsed: dict[str, int | float | None] = {m: None for m in metrics}
        for entry in resp.get("data", []):
            name = entry.get("name")
            values = entry.get("values", [])
            if name in parsed and isinstance(values, list) and values:
                val = values[0].get("value")
                if isinstance(val, (int, float)):
                    parsed[name] = val
        return parsed

    def get_account_daily_insights(
        self,
        *,
        since_ts: int,
        until_ts: int,
    ) -> dict[str, int | None]:
        """Fetch account-level daily `reach` and `views` safely.

        Handles accounts with <100 followers or unavailable metrics gracefully by
        returning `None` instead of crashing.
        """
        results: dict[str, int | None] = {
            "daily_reach": None,
            "daily_views": None,
            "profile_views": None,
        }

        queries: list[tuple[str, dict[str, Any]]] = [
            (
                "daily_reach",
                {
                    "metric": "reach",
                    "period": "day",
                    "since": since_ts,
                    "until": until_ts,
                },
            ),
            (
                "daily_views",
                {
                    "metric": "views",
                    "period": "day",
                    "metric_type": "total_value",
                    "since": since_ts,
                    "until": until_ts,
                },
            ),
            (
                "profile_views",
                {
                    "metric": "profile_views",
                    "period": "day",
                    "metric_type": "total_value",
                    "since": since_ts,
                    "until": until_ts,
                },
            ),
        ]

        for target_key, params in queries:
            try:
                resp = self.request("GET", f"{self.ig_user_id}/insights", params=params)
                results[target_key] = _extract_insight_number(resp)
            except MetaAPIError as exc:
                logger.info(
                    "Account insight '%s' unavailable (code=%s, http=%s): %s",
                    params["metric"],
                    exc.code,
                    exc.status_code,
                    exc,
                )

        return results


def _extract_insight_number(resp: dict[str, Any]) -> int | None:
    """Extract numeric value from either `values` list or `total_value` Meta insight response."""
    data = resp.get("data", [])
    if not isinstance(data, list) or not data:
        return None
    entry = data[0]
    total_obj = entry.get("total_value")
    if isinstance(total_obj, dict) and isinstance(total_obj.get("value"), (int, float)):
        return int(total_obj["value"])

    values = entry.get("values")
    if isinstance(values, list) and values:
        # Take the most recent non-empty numeric entry
        for item in reversed(values):
            val = item.get("value")
            if isinstance(val, (int, float)):
                return int(val)
    return None
