"""Official Threads Graph API (`v1.0`) client."""

from __future__ import annotations

import logging
import random
import time
from typing import Any

import requests

from scripts.common.config import (
    DEFAULT_THREADS_API_BASE,
    DEFAULT_THREADS_REFRESH_URL,
)
from scripts.common.meta_client import (
    TRANSIENT_HTTP_STATUSES,
    TRANSIENT_META_ERROR_CODES,
    _extract_insight_number,
)

logger = logging.getLogger(__name__)

THREADS_INSIGHTS_METRICS = ["views", "likes", "replies", "reposts", "quotes"]


class ThreadsAPIError(RuntimeError):
    """Structured exception raised on Threads Graph API failures."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: int | None = None,
        subcode: int | None = None,
        is_transient: bool = False,
        raw_error: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.subcode = subcode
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


class ThreadsGraphClient:
    """HTTP client for Official Threads API (`graph.threads.net/v1.0`)."""

    def __init__(
        self,
        threads_user_id: str,
        access_token: str,
        *,
        api_base: str = DEFAULT_THREADS_API_BASE,
        max_retries: int = 4,
    ) -> None:
        self.threads_user_id = threads_user_id.strip()
        self.access_token = access_token.strip()
        self.base_url = api_base.strip().rstrip("/") or DEFAULT_THREADS_API_BASE
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {self.access_token}"})

    def request(
        self,
        method: str,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        full_url: str | None = None,
        use_auth_header: bool = True,
        timeout: int = 60,
    ) -> dict[str, Any]:
        """Execute a Threads Graph API call with exponential backoff on transient errors."""
        url = full_url or f"{self.base_url}/{endpoint.lstrip('/')}"
        headers = None if use_auth_header else {"Authorization": ""}

        for attempt in range(self.max_retries):
            try:
                resp = self.session.request(
                    method=method.upper(),
                    url=url,
                    params=params,
                    data=data,
                    headers=headers,
                    timeout=timeout,
                )
            except requests.RequestException as exc:
                if attempt < self.max_retries - 1:
                    delay = (2 ** (attempt + 1)) + random.uniform(0.1, 0.8)
                    logger.warning(
                        "Network error calling Threads %s %s (%s); retrying in %.1fs...",
                        method,
                        endpoint or url,
                        exc,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise ThreadsAPIError(f"Network error calling Threads API: {exc}") from exc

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
            api_err = ThreadsAPIError(
                message,
                status_code=resp.status_code,
                code=code,
                subcode=subcode,
                is_transient=is_transient,
                raw_error=err_obj,
            )

            if is_transient and attempt < self.max_retries - 1:
                delay = (2 ** (attempt + 1)) + random.uniform(0.2, 1.0)
                logger.warning(
                    "Transient Threads API error (%s); retrying in %.1fs...",
                    api_err,
                    delay,
                )
                time.sleep(delay)
                continue

            raise api_err

        raise ThreadsAPIError("Exhausted Threads API retries unexpectedly.")

    # ------------------------------------------------------------------
    # Publishing Helpers
    # ------------------------------------------------------------------
    def create_text_container(
        self,
        text: str,
        *,
        topic_tag: str = "",
        reply_to_id: str = "",
    ) -> str:
        """Create a Threads TEXT container (top-level post or self-reply)."""
        data: dict[str, Any] = {
            "media_type": "TEXT",
            "text": text,
        }
        if topic_tag.strip():
            data["topic_tag"] = topic_tag.strip()
        if reply_to_id.strip():
            data["reply_to_id"] = reply_to_id.strip()

        resp = self.request("POST", f"{self.threads_user_id}/threads", data=data)
        return str(resp["id"])

    def create_image_container(
        self,
        image_url: str,
        *,
        text: str = "",
        topic_tag: str = "",
        is_carousel_item: bool = False,
    ) -> str:
        """Create a Threads IMAGE container (standalone or carousel item)."""
        data: dict[str, Any] = {
            "media_type": "IMAGE",
            "image_url": image_url,
        }
        if is_carousel_item:
            data["is_carousel_item"] = "true"
        else:
            if text:
                data["text"] = text
            if topic_tag.strip():
                data["topic_tag"] = topic_tag.strip()

        resp = self.request("POST", f"{self.threads_user_id}/threads", data=data)
        return str(resp["id"])

    def create_carousel_container(
        self,
        children_ids: list[str],
        *,
        text: str = "",
        topic_tag: str = "",
    ) -> str:
        """Create a Threads CAROUSEL parent container from finished item containers."""
        data: dict[str, Any] = {
            "media_type": "CAROUSEL",
            "children": ",".join(children_ids),
        }
        if text:
            data["text"] = text
        if topic_tag.strip():
            data["topic_tag"] = topic_tag.strip()

        resp = self.request("POST", f"{self.threads_user_id}/threads", data=data)
        return str(resp["id"])

    def get_container_status(self, container_id: str) -> tuple[str, str]:
        """Check container processing status (`status`, `error_message`)."""
        resp = self.request(
            "GET",
            container_id,
            params={"fields": "status,error_message"},
        )
        return str(resp.get("status", "")), str(resp.get("error_message", ""))

    def wait_for_container(
        self,
        container_id: str,
        *,
        poll_interval: float = 5.0,
        max_attempts: int = 12,
    ) -> str:
        """Poll `GET /{container_id}?fields=status,error_message` up to `max_attempts`."""
        last_status = ""
        last_error = ""

        for attempt in range(1, max_attempts + 1):
            status_str, error_msg = self.get_container_status(container_id)
            last_status = status_str.upper()
            last_error = error_msg
            logger.debug(
                "Threads container %s attempt %d/%d status=%s error=%s",
                container_id,
                attempt,
                max_attempts,
                last_status,
                last_error,
            )

            if last_status in {"FINISHED", "PUBLISHED"}:
                return last_status
            if last_status in {"ERROR", "EXPIRED"}:
                raise ThreadsAPIError(
                    f"Threads container {container_id} failed ({last_status}): {last_error}"
                )

            if attempt < max_attempts:
                time.sleep(poll_interval)

        raise TimeoutError(
            f"Timed out polling Threads container {container_id} after {max_attempts} attempts "
            f"(last status={last_status})."
        )

    def publish_container(self, creation_id: str) -> str:
        """Publish a finished Threads container and return `threads_post_id`."""
        resp = self.request(
            "POST",
            f"{self.threads_user_id}/threads_publish",
            data={"creation_id": creation_id},
        )
        return str(resp["id"])

    # ------------------------------------------------------------------
    # Profile, Insights & Token Refresh Helpers
    # ------------------------------------------------------------------
    def get_profile(self) -> dict[str, Any]:
        """Fetch basic Threads user profile (`id`, `username`, `name`)."""
        return self.request(
            "GET",
            self.threads_user_id,
            params={"fields": "id,username,name"},
        )

    def get_post_details(self, threads_post_id: str) -> dict[str, Any]:
        """Fetch permalink, timestamp, media_type, text, and optional topic_tag."""
        try:
            return self.request(
                "GET",
                threads_post_id,
                params={"fields": "id,permalink,timestamp,media_type,text,topic_tag"},
            )
        except ThreadsAPIError as exc:
            if exc.code != 100:
                raise
            return self.request(
                "GET",
                threads_post_id,
                params={"fields": "id,permalink,timestamp,media_type,text"},
            )

    def get_post_insights(
        self,
        threads_post_id: str,
        metrics: list[str] | None = None,
    ) -> dict[str, int | float | None]:
        """Fetch Threads post insights (`views`, `likes`, `replies`, `reposts`, `quotes`)."""
        target_metrics = metrics or list(THREADS_INSIGHTS_METRICS)
        parsed: dict[str, int | float | None] = {m: None for m in target_metrics}

        try:
            resp = self.request(
                "GET",
                f"{threads_post_id}/insights",
                params={"metric": ",".join(target_metrics)},
            )
            self._populate_parsed_insights(resp, parsed)
            return parsed
        except ThreadsAPIError as exc:
            if exc.code != 100:
                raise
            logger.warning(
                "Batch Threads insights metric unsupported on %s (%s); querying individually...",
                threads_post_id,
                exc,
            )

        for metric_name in target_metrics:
            try:
                single_resp = self.request(
                    "GET",
                    f"{threads_post_id}/insights",
                    params={"metric": metric_name},
                )
                self._populate_parsed_insights(single_resp, parsed)
            except ThreadsAPIError as exc:
                logger.debug(
                    "Threads metric '%s' unavailable on %s: %s",
                    metric_name,
                    threads_post_id,
                    exc,
                )
        return parsed

    @staticmethod
    def _populate_parsed_insights(
        resp: dict[str, Any],
        target: dict[str, int | float | None],
    ) -> None:
        for entry in resp.get("data", []):
            name = entry.get("name")
            if name not in target:
                continue
            val = _extract_insight_number({"data": [entry]})
            if val is not None:
                target[name] = val

    def refresh_long_lived_token(
        self,
        *,
        refresh_url: str = DEFAULT_THREADS_REFRESH_URL,
    ) -> dict[str, Any]:
        """Refresh the 60-day long-lived Threads access token."""
        return self.request(
            "GET",
            "",
            full_url=refresh_url,
            use_auth_header=False,
            params={
                "grant_type": "th_refresh_token",
                "access_token": self.access_token,
            },
        )
