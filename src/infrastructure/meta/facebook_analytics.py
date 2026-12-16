"""Read-only Facebook Page Insights client reusing FacebookPageBaseClient."""

from __future__ import annotations

import logging
from typing import Any

from src.domain.exceptions import MetaAPIError
from src.infrastructure.http.graph_http import extract_insight_number
from src.infrastructure.meta.facebook_base import FacebookPageBaseClient

logger = logging.getLogger(__name__)


class FacebookAnalyticsClient(FacebookPageBaseClient):
    """Read-only Facebook Page post metrics client using dynamic Page Access Token."""

    service_label = "Facebook Analytics API"

    def get_post_details(
        self, fb_post_id: str, *, is_story: bool = False
    ) -> dict[str, Any]:
        """Fetch permalink, created_time, reactions, comments, and shares for a Page post."""
        _, _, page_token = self.resolve_page_credentials()
        headers = {"Authorization": f"Bearer {page_token}"}
        fields = (
            "permalink_url,created_time"
            if is_story
            else (
                "permalink_url,created_time,shares,"
                "reactions.summary(total_count).limit(0),"
                "comments.summary(total_count).limit(0)"
            )
        )
        try:
            raw = self.execute_request(
                "GET",
                f"{self.base_url}/{fb_post_id.lstrip('/')}",
                headers=headers,
                params={"fields": fields},
                timeout=60,
            )
        except MetaAPIError as exc:
            if exc.code != 100 or is_story:
                raise
            logger.debug(
                "Falling back to minimal FB post fields on %s (%s)", fb_post_id, exc
            )
            raw = self.execute_request(
                "GET",
                f"{self.base_url}/{fb_post_id.lstrip('/')}",
                headers=headers,
                params={"fields": "permalink_url,created_time"},
                timeout=60,
            )

        reactions_count = raw.get("reactions", {}).get("summary", {}).get("total_count")
        comments_count = raw.get("comments", {}).get("summary", {}).get("total_count")
        shares_count = raw.get("shares", {}).get("count")

        return {
            "permalink": raw.get("permalink_url", ""),
            "created_time": raw.get("created_time", ""),
            "reactions": reactions_count if isinstance(reactions_count, int) else None,
            "comments": comments_count if isinstance(comments_count, int) else None,
            "shares": shares_count if isinstance(shares_count, int) else None,
        }

    def get_post_insights(
        self, fb_post_id: str, *, media_type: str
    ) -> dict[str, int | None]:
        """Fetch Facebook Page post `reach` and `views` safely (`None` if unavailable)."""
        _, _, page_token = self.resolve_page_credentials()
        headers = {"Authorization": f"Bearer {page_token}"}
        result: dict[str, int | None] = {"reach": None, "views": None}

        try:
            reach_resp = self.execute_request(
                "GET",
                f"{self.base_url}/{fb_post_id.lstrip('/')}/insights",
                headers=headers,
                params={"metric": "post_impressions_unique"},
                timeout=60,
            )
            result["reach"] = extract_insight_number(reach_resp)
        except MetaAPIError as exc:
            logger.debug("FB reach unavailable on %s: %s", fb_post_id, exc)

        view_metrics = ["post_media_view"]
        if media_type == "REELS":
            view_metrics.append("post_video_views")

        for metric_name in view_metrics:
            try:
                views_resp = self.execute_request(
                    "GET",
                    f"{self.base_url}/{fb_post_id.lstrip('/')}/insights",
                    headers=headers,
                    params={"metric": metric_name},
                    timeout=60,
                )
                val = extract_insight_number(views_resp)
                if val is not None:
                    result["views"] = val
                    break
            except MetaAPIError as exc:
                logger.debug(
                    "FB metric '%s' unavailable on %s: %s", metric_name, fb_post_id, exc
                )

        return result
