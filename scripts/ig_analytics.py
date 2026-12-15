"""Automated Instagram Insights collector & content evaluator for MARJIN (@marjin.baca)."""

from __future__ import annotations

import argparse
import logging
import random
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common.config import (
    ACCOUNT_DAILY_HEADERS,
    ACCOUNT_DAILY_TAB,
    ANALYTICS_HEADERS,
    ANALYTICS_TAB,
    DEFAULT_META_API_VERSION,
    FB_ANALYTICS_HEADERS,
    FB_ANALYTICS_TAB,
    FEED_MEDIA_TYPES,
    WEEKLY_SUMMARY_HEADERS,
    WEEKLY_SUMMARY_TAB,
    WIB,
    format_wib_iso,
    load_settings,
    now_utc,
    now_wib,
    parse_iso_datetime,
    setup_logging,
)
from scripts.common.cross_platform import sync_cross_platform_summary
from scripts.common.google_client import GoogleWorkspaceClient, QueueItem
from scripts.common.meta_client import (
    TRANSIENT_HTTP_STATUSES,
    TRANSIENT_META_ERROR_CODES,
    MetaAPIError,
    MetaGraphClient,
    _extract_insight_number,
)

logger = logging.getLogger("ig_analytics")

IMAGE_CAROUSEL_METRICS = [
    "views",
    "reach",
    "saved",
    "shares",
    "total_interactions",
]

REELS_METRICS = [
    "views",
    "reach",
    "saved",
    "shares",
    "total_interactions",
    "ig_reels_avg_watch_time",
]

STORY_METRICS = [
    "views",
    "reach",
    "replies",
    "shares",
    "navigation",
]


def _to_number(value: Any) -> int | float | None:
    """Convert non-empty numeric Sheet/API values to int or float, preserving blanks as None."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        text = str(value).strip()
        if not text:
            return None
        return float(text) if "." in text else int(text)
    except ValueError:
        return None


def merge_metric_value(new_val: Any, existing_val: Any) -> int | float | str:
    """Prefer new non-null metric; otherwise keep existing non-empty value (never overwrite with 0)."""
    parsed_new = _to_number(new_val)
    if parsed_new is not None:
        return parsed_new
    parsed_existing = _to_number(existing_val)
    if parsed_existing is not None:
        return parsed_existing
    return ""


def calculate_rates(
    reach: int | float | None,
    likes: int | float | None,
    comments: int | float | None,
    saved: int | float | None,
    shares: int | float | None,
) -> tuple[float | None, float | None, float | None]:
    """Compute `(save_rate_pct, share_rate_pct, er_by_reach_pct)` safely against zero/None."""
    reach_num = _to_number(reach)
    if reach_num is None or reach_num <= 0:
        return None, None, None

    saved_num = _to_number(saved)
    shares_num = _to_number(shares)
    likes_num = _to_number(likes)
    comments_num = _to_number(comments)

    save_rate = round((saved_num / reach_num) * 100, 2) if saved_num is not None else None
    share_rate = round((shares_num / reach_num) * 100, 2) if shares_num is not None else None

    interaction_parts = [
        val for val in (likes_num, comments_num, saved_num, shares_num) if val is not None
    ]
    if interaction_parts:
        er_by_reach = round((sum(interaction_parts) / reach_num) * 100, 2)
    else:
        er_by_reach = None

    return save_rate, share_rate, er_by_reach


def classify_evaluation_note(
    reach: int | float | None,
    save_rate_pct: float | None,
    share_rate_pct: float | None,
    er_by_reach_pct: float | None,
    age_hours: float,
    *,
    low_views_waiting: bool = False,
) -> str:
    """Classify content performance for book/education niche evaluation."""
    if low_views_waiting:
        return "LOW_VIEWS_WAITING"

    reach_num = _to_number(reach)
    if age_hours < 24 or reach_num is None or reach_num < 100:
        return "COLLECTING_DATA"

    if (save_rate_pct is not None and save_rate_pct >= 5.0) or (
        share_rate_pct is not None and share_rate_pct >= 2.0
    ):
        return "TOP_PERFORMER"

    if er_by_reach_pct is not None and er_by_reach_pct >= 4.0:
        return "SOLID"

    if reach_num > 100 and er_by_reach_pct is not None and er_by_reach_pct < 2.0:
        return "NEEDS_HOOK_IMPROVEMENT"

    return "AVERAGE"


def compute_follower_delta(
    current_followers: int | None,
    existing_daily_rows: dict[str, dict[str, Any]],
    today_wib: str,
) -> int | str:
    """Compute follower delta vs the most recent earlier date_wib snapshot."""
    if current_followers is None:
        return ""
    prior_dates = sorted(d for d in existing_daily_rows if d < today_wib)
    for prev_date in reversed(prior_dates):
        prev_followers = _to_number(existing_daily_rows[prev_date].get("followers_count"))
        if prev_followers is not None:
            return int(current_followers - int(prev_followers))
    return ""


def _fetch_reels_insights_with_fallback(
    meta_client: MetaGraphClient,
    ig_media_id: str,
) -> dict[str, int | float | None]:
    """Fetch Reels insights, gracefully falling back if optional metrics return Error 100."""
    try:
        return meta_client.get_media_insights(ig_media_id, REELS_METRICS)
    except MetaAPIError as exc:
        if exc.code != 100:
            raise
        logger.warning(
            "Reels insights metric unsupported on %s (%s); retrying core metrics...",
            ig_media_id,
            exc,
        )
    try:
        return meta_client.get_media_insights(ig_media_id, IMAGE_CAROUSEL_METRICS)
    except MetaAPIError as exc:
        if exc.code != 100:
            raise
        logger.warning(
            "Fallback Reels metric unsupported on %s (%s); retrying minimal metrics...",
            ig_media_id,
            exc,
        )
        return meta_client.get_media_insights(
            ig_media_id, ["views", "reach", "saved", "shares"]
        )


def _resolve_published_datetime(
    item: QueueItem,
    existing_row: dict[str, Any],
    api_timestamp: str | None,
    fallback_now: datetime,
) -> datetime:
    """Determine best available published datetime from API, existing analytics, or queue."""
    for candidate in (
        api_timestamp,
        str(existing_row.get("published_at", "")).strip(),
        item.publish_at,
    ):
        if candidate:
            try:
                return parse_iso_datetime(candidate)
            except ValueError:
                continue
    return fallback_now


class FacebookAnalyticsClient:
    """Read-only Facebook Page Insights client using dynamic Page Access Token."""

    def __init__(
        self,
        meta_access_token: str,
        *,
        fb_page_id: str = "",
        api_version: str = DEFAULT_META_API_VERSION,
        max_retries: int = 4,
    ) -> None:
        self.meta_access_token = meta_access_token
        self.fb_page_id = fb_page_id.strip()
        self.api_version = api_version
        self.base_url = f"https://graph.facebook.com/{api_version}"
        self.max_retries = max_retries
        self.session = requests.Session()
        self._cached_page: tuple[str, str, str] | None = None

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        token: str,
        params: dict[str, Any] | None = None,
        timeout: int = 60,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        headers = {"Authorization": f"Bearer {token}"}

        for attempt in range(self.max_retries):
            try:
                resp = self.session.request(
                    method=method.upper(),
                    url=url,
                    headers=headers,
                    params=params,
                    timeout=timeout,
                )
            except requests.RequestException as exc:
                if attempt < self.max_retries - 1:
                    delay = (2 ** (attempt + 1)) + random.uniform(0.1, 0.8)
                    logger.warning(
                        "Network error calling FB analytics %s (%s); retrying in %.1fs...",
                        endpoint,
                        exc,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise MetaAPIError(f"Network error calling FB analytics: {exc}") from exc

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
            api_err = MetaAPIError(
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
                logger.warning("Transient FB analytics error (%s); retrying in %.1fs...", api_err, delay)
                time.sleep(delay)
                continue
            raise api_err

        raise MetaAPIError("Exhausted Facebook analytics retries unexpectedly.")

    def resolve_page_credentials(self) -> tuple[str, str, str]:
        """Resolve `(page_id, page_name, page_access_token)` dynamically from `/me/accounts`."""
        if self._cached_page is not None:
            return self._cached_page

        resp = self._request(
            "GET",
            "me/accounts",
            token=self.meta_access_token,
            params={"fields": "id,name,access_token"},
        )
        pages = resp.get("data", [])
        if not isinstance(pages, list) or not pages:
            raise MetaAPIError("No Facebook Pages returned by /me/accounts.")

        chosen: dict[str, Any] | None = None
        if self.fb_page_id:
            for page in pages:
                if str(page.get("id", "")).strip() == self.fb_page_id:
                    chosen = page
                    break
            if chosen is None:
                raise MetaAPIError(f"FB_PAGE_ID '{self.fb_page_id}' not found in /me/accounts.")
        else:
            for page in pages:
                if str(page.get("name", "")).strip().lower() == "marjin":
                    chosen = page
                    break
            if chosen is None:
                chosen = pages[0]

        page_id = str(chosen.get("id", "")).strip()
        page_name = str(chosen.get("name", "")).strip()
        page_token = str(chosen.get("access_token", "")).strip()
        if not page_id or not page_token:
            raise MetaAPIError("Resolved Facebook Page has empty id or access_token.")

        self._cached_page = (page_id, page_name, page_token)
        return self._cached_page

    def get_post_details(self, fb_post_id: str, *, is_story: bool = False) -> dict[str, Any]:
        """Fetch permalink, created_time, reactions, comments, and shares for a Page post."""
        _, _, page_token = self.resolve_page_credentials()
        fields = (
            "permalink_url,created_time"
            if is_story
            else "permalink_url,created_time,shares,reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0)"
        )
        try:
            raw = self._request("GET", fb_post_id, token=page_token, params={"fields": fields})
        except MetaAPIError as exc:
            if exc.code != 100 or is_story:
                raise
            logger.debug("Falling back to minimal FB post fields on %s (%s)", fb_post_id, exc)
            raw = self._request(
                "GET",
                fb_post_id,
                token=page_token,
                params={"fields": "permalink_url,created_time"},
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

    def get_post_insights(self, fb_post_id: str, *, media_type: str) -> dict[str, int | None]:
        """Fetch Facebook Page post `reach` and `views` safely (None if unavailable)."""
        _, _, page_token = self.resolve_page_credentials()
        result: dict[str, int | None] = {"reach": None, "views": None}

        try:
            reach_resp = self._request(
                "GET",
                f"{fb_post_id}/insights",
                token=page_token,
                params={"metric": "post_impressions_unique"},
            )
            result["reach"] = _extract_insight_number(reach_resp)
        except MetaAPIError as exc:
            logger.debug("FB reach unavailable on %s: %s", fb_post_id, exc)

        view_metrics = ["post_media_view"]
        if media_type == "REELS":
            view_metrics.append("post_video_views")

        for metric_name in view_metrics:
            try:
                views_resp = self._request(
                    "GET",
                    f"{fb_post_id}/insights",
                    token=page_token,
                    params={"metric": metric_name},
                )
                val = _extract_insight_number(views_resp)
                if val is not None:
                    result["views"] = val
                    break
            except MetaAPIError as exc:
                logger.debug("FB metric '%s' unavailable on %s: %s", metric_name, fb_post_id, exc)

        return result


def _mean_or_blank(values: list[float]) -> float | str:
    """Return rounded mean for a non-empty numeric list, or empty string."""
    if not values:
        return ""
    return round(sum(values) / len(values), 2)


def classify_weekly_recommendation(
    avg_reach: float | None,
    avg_save_rate: float | None,
    avg_share_rate: float | None,
    avg_er: float | None,
) -> str:
    """Produce a concise strategic label for weekly AI producer planning."""
    if avg_reach is None or avg_reach < 100:
        return "COLLECTING_DATA"
    if avg_save_rate is not None and avg_save_rate >= 5.0:
        return "DOUBLE_DOWN_SAVE_HOOK"
    if avg_share_rate is not None and avg_share_rate >= 2.0:
        return "STRONG_SHAREABILITY"
    if avg_er is not None and avg_er >= 4.0:
        return "SOLID_MAINTAIN"
    if avg_er is not None and avg_er < 2.0:
        return "ITERATE_HOOK_AND_COVER"
    return "TEST_NEW_ANGLE"


def build_weekly_summary_rows(
    ig_rows: list[dict[str, Any]],
    fb_rows: list[dict[str, Any]],
    synced_at_str: str,
) -> list[dict[str, Any]]:
    """Aggregate IG + FB performance by WIB ISO week across OVERALL, BOOK, and FORMAT."""
    fb_reach_by_episode: dict[str, float] = defaultdict(float)
    for fb in fb_rows:
        ep = str(fb.get("episode_id", "")).strip()
        reach_num = _to_number(fb.get("reach"))
        if ep and reach_num is not None:
            fb_reach_by_episode[ep] += float(reach_num)

    buckets: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)

    for row in ig_rows:
        pub_raw = str(row.get("published_at", "")).strip()
        if not pub_raw:
            continue
        try:
            pub_wib = parse_iso_datetime(pub_raw).astimezone(WIB)
        except ValueError:
            continue

        iso_year, iso_week, _ = pub_wib.isocalendar()
        week_wib = f"{iso_year}-W{iso_week:02d}"

        buckets[(week_wib, "OVERALL", "ALL")].append(row)

        book = str(row.get("book_title", "")).strip()
        if book:
            buckets[(week_wib, "BOOK", book)].append(row)

        mtype = str(row.get("media_type", "")).strip().upper()
        if mtype:
            buckets[(week_wib, "FORMAT", mtype)].append(row)

    summary_rows: list[dict[str, Any]] = []
    for (week_wib, dimension, label) in sorted(buckets.keys()):
        group = buckets[(week_wib, dimension, label)]
        reaches = [float(v) for v in (_to_number(r.get("reach")) for r in group) if v is not None]
        views = [float(v) for v in (_to_number(r.get("views")) for r in group) if v is not None]
        save_rates = [float(v) for v in (_to_number(r.get("save_rate_pct")) for r in group) if v is not None]
        share_rates = [float(v) for v in (_to_number(r.get("share_rate_pct")) for r in group) if v is not None]
        er_rates = [float(v) for v in (_to_number(r.get("er_by_reach_pct")) for r in group) if v is not None]

        top_count = sum(
            1 for r in group if str(r.get("evaluation_note", "")).strip() == "TOP_PERFORMER"
        )
        fb_total = sum(
            fb_reach_by_episode.get(str(r.get("episode_id", "")).strip(), 0.0)
            for r in group
        )
        fb_has_data = any(
            str(r.get("episode_id", "")).strip() in fb_reach_by_episode for r in group
        )

        avg_reach_val = _mean_or_blank(reaches)
        avg_save_val = _mean_or_blank(save_rates)
        avg_share_val = _mean_or_blank(share_rates)
        avg_er_val = _mean_or_blank(er_rates)

        recommendation = classify_weekly_recommendation(
            avg_reach_val if isinstance(avg_reach_val, float) else None,
            avg_save_val if isinstance(avg_save_val, float) else None,
            avg_share_val if isinstance(avg_share_val, float) else None,
            avg_er_val if isinstance(avg_er_val, float) else None,
        )

        summary_rows.append(
            {
                "summary_key": f"{week_wib}|{dimension}|{label}",
                "week_wib": week_wib,
                "dimension": dimension,
                "label": label,
                "post_count": len(group),
                "avg_ig_reach": avg_reach_val,
                "avg_ig_views": _mean_or_blank(views),
                "avg_save_rate_pct": avg_save_val,
                "avg_share_rate_pct": avg_share_val,
                "avg_er_by_reach_pct": avg_er_val,
                "top_performer_count": top_count,
                "fb_total_reach": round(fb_total, 2) if fb_has_data else "",
                "ai_recommendation": recommendation,
                "last_synced_at": synced_at_str,
            }
        )

    return summary_rows


@dataclass
class AnalyticsSummary:
    """Summary counters for an analytics sync run."""

    media_synced: int = 0
    stories_expired_preserved: int = 0
    stories_low_views: int = 0
    feed_outside_window_skipped: int = 0
    media_errors: int = 0
    account_snapshot_synced: bool = False
    fb_media_synced: int = 0
    fb_errors: int = 0
    weekly_rows_synced: int = 0
    cross_platform_rows_synced: int = 0


def run_analytics(
    *,
    dry_run: bool = False,
    feed_window_days: int = 30,
    google_client: GoogleWorkspaceClient | None = None,
    meta_client: MetaGraphClient | None = None,
    fb_analytics_client: FacebookAnalyticsClient | None = None,
    enable_fb_analytics: bool | None = None,
    current_utc: datetime | None = None,
) -> AnalyticsSummary:
    """Sync IG insights, FB Page insights, daily account stats, and weekly summary."""
    settings = None
    if google_client is None or meta_client is None:
        settings = load_settings(require_meta=True, require_google=True, require_staging=False)

    if enable_fb_analytics is not None:
        fb_enabled = enable_fb_analytics
    elif settings is not None:
        fb_enabled = settings.enable_fb_crosspost
    else:
        fb_enabled = fb_analytics_client is not None

    if google_client is None:
        assert settings is not None
        google_client = GoogleWorkspaceClient(
            settings.gdrive_service_account_json,
            settings.spreadsheet_id,
        )
    if meta_client is None:
        assert settings is not None
        meta_client = MetaGraphClient(
            ig_user_id=settings.ig_user_id,
            access_token=settings.meta_access_token,
            api_version=settings.meta_api_version,
        )
    if fb_enabled and fb_analytics_client is None:
        assert settings is not None
        fb_analytics_client = FacebookAnalyticsClient(
            meta_access_token=settings.meta_access_token,
            fb_page_id=settings.fb_page_id,
            api_version=settings.meta_api_version,
        )

    summary = AnalyticsSummary()
    now = current_utc or now_utc()
    synced_at_str = format_wib_iso(now.astimezone(WIB))

    # 1. Ensure destination analytics tabs exist
    existing_tabs = set(google_client.get_spreadsheet_metadata().get("tabs", []))
    existing_tabs_before_run = set(existing_tabs)
    analytics_tab_existed = ANALYTICS_TAB in existing_tabs
    account_daily_existed = ACCOUNT_DAILY_TAB in existing_tabs
    fb_tab_existed = FB_ANALYTICS_TAB in existing_tabs
    weekly_tab_existed = WEEKLY_SUMMARY_TAB in existing_tabs

    required_tabs: list[tuple[str, list[str]]] = [
        (ANALYTICS_TAB, ANALYTICS_HEADERS),
        (ACCOUNT_DAILY_TAB, ACCOUNT_DAILY_HEADERS),
        (WEEKLY_SUMMARY_TAB, WEEKLY_SUMMARY_HEADERS),
    ]
    if fb_enabled:
        required_tabs.append((FB_ANALYTICS_TAB, FB_ANALYTICS_HEADERS))

    if not dry_run:
        for tab_name, headers in required_tabs:
            google_client.ensure_tab_with_headers(tab_name, headers)
            existing_tabs.add(tab_name)
    else:
        for tab_name, _ in required_tabs:
            if tab_name not in existing_tabs:
                logger.info("[DRY-RUN] Tab '%s' does not exist yet (would be created).", tab_name)

    # 2. Read published queue items & existing analytics rows
    queue_items = google_client.read_queue()
    published_items = [
        item
        for item in queue_items
        if item.status == "PUBLISHED" and item.ig_media_id.strip()
    ]

    analytics_rows: dict[str, dict[str, Any]] = {}
    analytics_row_index: dict[str, int] = {}
    if analytics_tab_existed:
        for row_num, row_dict in google_client.read_table_rows(
            ANALYTICS_TAB, ANALYTICS_HEADERS
        ):
            media_id = str(row_dict.get("ig_media_id", "")).strip()
            if media_id:
                analytics_rows[media_id] = row_dict
                analytics_row_index[media_id] = row_num

    # 3. Sync each published media item
    for item in published_items:
        media_id = item.ig_media_id.strip()
        existing = analytics_rows.get(media_id, {})

        # Pre-check age from existing/queue timestamp before hitting Story insights
        prelim_dt = _resolve_published_datetime(item, existing, None, now)
        prelim_age_hours = max(0.0, (now - prelim_dt).total_seconds() / 3600.0)

        if item.media_type == "STORY":
            if prelim_age_hours >= 24.0:
                if media_id in analytics_rows:
                    logger.info(
                        "Preserving expired Story '%s' (ig_media_id=%s, age=%.1fh >= 24h).",
                        item.episode_id,
                        media_id,
                        prelim_age_hours,
                    )
                    summary.stories_expired_preserved += 1
                    continue

                # Story expired before any snapshot was ever recorded; store minimal metadata once
                expired_row = {
                    "ig_media_id": media_id,
                    "episode_id": item.episode_id,
                    "media_type": item.media_type,
                    "book_title": item.book_title,
                    "published_at": format_wib_iso(prelim_dt),
                    "permalink": "",
                    "views": "",
                    "reach": "",
                    "likes": "",
                    "comments": "",
                    "saved": "",
                    "shares": "",
                    "save_rate_pct": "",
                    "share_rate_pct": "",
                    "er_by_reach_pct": "",
                    "evaluation_note": "STORY_EXPIRED",
                    "last_synced_at": synced_at_str,
                }
                if dry_run:
                    logger.info("[DRY-RUN] Would record expired Story: %s", expired_row)
                else:
                    google_client.upsert_table_row(
                        ANALYTICS_TAB,
                        ANALYTICS_HEADERS,
                        "ig_media_id",
                        expired_row,
                        analytics_row_index,
                    )
                analytics_rows[media_id] = expired_row
                summary.stories_expired_preserved += 1
                continue

            # Active Story (< 24h)
            try:
                details = meta_client.get_media_details(media_id, is_story=True)
                pub_dt = _resolve_published_datetime(
                    item, existing, details.get("timestamp"), now
                )
                age_hours = max(0.0, (now - pub_dt).total_seconds() / 3600.0)

                low_views_waiting = False
                insights: dict[str, int | float | None] = {}
                try:
                    insights = meta_client.get_media_insights(media_id, STORY_METRICS)
                except MetaAPIError as exc:
                    if exc.code == 10:
                        logger.info(
                            "Story '%s' (%s) returned Meta Error #10 (Not enough viewers); "
                            "marking LOW_VIEWS_WAITING.",
                            item.episode_id,
                            media_id,
                        )
                        low_views_waiting = True
                        summary.stories_low_views += 1
                    else:
                        raise

                views_val = merge_metric_value(insights.get("views"), existing.get("views"))
                reach_val = merge_metric_value(insights.get("reach"), existing.get("reach"))
                comments_val = merge_metric_value(
                    insights.get("replies"), existing.get("comments")
                )
                shares_val = merge_metric_value(insights.get("shares"), existing.get("shares"))

                save_rate, share_rate, er_by_reach = calculate_rates(
                    reach=_to_number(reach_val),
                    likes=None,
                    comments=_to_number(comments_val),
                    saved=None,
                    shares=_to_number(shares_val),
                )
                note = classify_evaluation_note(
                    reach=_to_number(reach_val),
                    save_rate_pct=save_rate,
                    share_rate_pct=share_rate,
                    er_by_reach_pct=er_by_reach,
                    age_hours=age_hours,
                    low_views_waiting=low_views_waiting,
                )

                row_payload = {
                    "ig_media_id": media_id,
                    "episode_id": item.episode_id,
                    "media_type": item.media_type,
                    "book_title": item.book_title,
                    "published_at": format_wib_iso(pub_dt),
                    "permalink": details.get("permalink") or existing.get("permalink", ""),
                    "views": views_val,
                    "reach": reach_val,
                    "likes": "",
                    "comments": comments_val,
                    "saved": "",
                    "shares": shares_val,
                    "save_rate_pct": "" if save_rate is None else save_rate,
                    "share_rate_pct": "" if share_rate is None else share_rate,
                    "er_by_reach_pct": "" if er_by_reach is None else er_by_reach,
                    "evaluation_note": note,
                    "last_synced_at": synced_at_str,
                }
                if dry_run:
                    logger.info("[DRY-RUN] Story upsert %s: %s", item.episode_id, row_payload)
                else:
                    google_client.upsert_table_row(
                        ANALYTICS_TAB,
                        ANALYTICS_HEADERS,
                        "ig_media_id",
                        row_payload,
                        analytics_row_index,
                    )
                analytics_rows[media_id] = row_payload
                summary.media_synced += 1
            except Exception as exc:
                summary.media_errors += 1
                logger.error(
                    "Failed syncing Story '%s' (%s): %s",
                    item.episode_id,
                    media_id,
                    exc,
                )
            continue

        # Feed posts: IMAGE, CAROUSEL, REELS
        if item.media_type not in FEED_MEDIA_TYPES:
            logger.warning(
                "Skipping unknown media_type '%s' on %s.", item.media_type, item.episode_id
            )
            continue

        if prelim_age_hours > feed_window_days * 24.0 and media_id in analytics_rows:
            summary.feed_outside_window_skipped += 1
            logger.debug(
                "Skipping Feed '%s' (%s): age %.1f days > %d-day sync window.",
                item.episode_id,
                media_id,
                prelim_age_hours / 24.0,
                feed_window_days,
            )
            continue

        try:
            details = meta_client.get_media_details(media_id, is_story=False)
            pub_dt = _resolve_published_datetime(
                item, existing, details.get("timestamp"), now
            )
            age_hours = max(0.0, (now - pub_dt).total_seconds() / 3600.0)

            if item.media_type == "REELS":
                insights = _fetch_reels_insights_with_fallback(meta_client, media_id)
            else:
                insights = meta_client.get_media_insights(
                    media_id, IMAGE_CAROUSEL_METRICS
                )

            views_val = merge_metric_value(insights.get("views"), existing.get("views"))
            reach_val = merge_metric_value(insights.get("reach"), existing.get("reach"))
            likes_val = merge_metric_value(
                details.get("like_count"), existing.get("likes")
            )
            comments_val = merge_metric_value(
                details.get("comments_count"), existing.get("comments")
            )
            saved_val = merge_metric_value(insights.get("saved"), existing.get("saved"))
            shares_val = merge_metric_value(insights.get("shares"), existing.get("shares"))

            save_rate, share_rate, er_by_reach = calculate_rates(
                reach=_to_number(reach_val),
                likes=_to_number(likes_val),
                comments=_to_number(comments_val),
                saved=_to_number(saved_val),
                shares=_to_number(shares_val),
            )
            note = classify_evaluation_note(
                reach=_to_number(reach_val),
                save_rate_pct=save_rate,
                share_rate_pct=share_rate,
                er_by_reach_pct=er_by_reach,
                age_hours=age_hours,
            )

            row_payload = {
                "ig_media_id": media_id,
                "episode_id": item.episode_id,
                "media_type": item.media_type,
                "book_title": item.book_title,
                "published_at": format_wib_iso(pub_dt),
                "permalink": details.get("permalink") or existing.get("permalink", ""),
                "views": views_val,
                "reach": reach_val,
                "likes": likes_val,
                "comments": comments_val,
                "saved": saved_val,
                "shares": shares_val,
                "save_rate_pct": "" if save_rate is None else save_rate,
                "share_rate_pct": "" if share_rate is None else share_rate,
                "er_by_reach_pct": "" if er_by_reach is None else er_by_reach,
                "evaluation_note": note,
                "last_synced_at": synced_at_str,
            }

            if dry_run:
                logger.info("[DRY-RUN] Media upsert %s: %s", item.episode_id, row_payload)
            else:
                google_client.upsert_table_row(
                    ANALYTICS_TAB,
                    ANALYTICS_HEADERS,
                    "ig_media_id",
                    row_payload,
                    analytics_row_index,
                )
            analytics_rows[media_id] = row_payload
            summary.media_synced += 1
        except Exception as exc:
            summary.media_errors += 1
            logger.error(
                "Failed syncing Feed media '%s' (%s): %s",
                item.episode_id,
                media_id,
                exc,
            )

    # 3b. Facebook Page Post Analytics (`fb_marjin_analytics`)
    fb_analytics_rows: dict[str, dict[str, Any]] = {}
    fb_row_index: dict[str, int] = {}
    if fb_enabled and fb_analytics_client is not None:
        if fb_tab_existed:
            for row_num, row_dict in google_client.read_table_rows(
                FB_ANALYTICS_TAB, FB_ANALYTICS_HEADERS
            ):
                fid = str(row_dict.get("fb_post_id", "")).strip()
                if fid:
                    fb_analytics_rows[fid] = row_dict
                    fb_row_index[fid] = row_num

        fb_items = [item for item in queue_items if item.fb_post_id.strip()]
        for item in fb_items:
            fb_id = item.fb_post_id.strip()
            existing_fb = fb_analytics_rows.get(fb_id, {})
            prelim_dt = _resolve_published_datetime(item, existing_fb, None, now)
            prelim_age_hours = max(0.0, (now - prelim_dt).total_seconds() / 3600.0)

            if item.media_type == "STORY" and prelim_age_hours >= 24.0 and fb_id in fb_analytics_rows:
                continue
            if item.media_type != "STORY" and prelim_age_hours > feed_window_days * 24.0 and fb_id in fb_analytics_rows:
                continue

            try:
                is_story = item.media_type == "STORY"
                details = fb_analytics_client.get_post_details(fb_id, is_story=is_story)
                pub_dt = _resolve_published_datetime(
                    item, existing_fb, details.get("created_time"), now
                )
                insights = fb_analytics_client.get_post_insights(
                    fb_id, media_type=item.media_type
                )

                reach_val = merge_metric_value(insights.get("reach"), existing_fb.get("reach"))
                views_val = merge_metric_value(insights.get("views"), existing_fb.get("views"))
                reactions_val = merge_metric_value(
                    details.get("reactions"), existing_fb.get("reactions")
                )
                comments_val = merge_metric_value(
                    details.get("comments"), existing_fb.get("comments")
                )
                shares_val = merge_metric_value(
                    details.get("shares"), existing_fb.get("shares")
                )

                _, _, fb_er = calculate_rates(
                    reach=_to_number(reach_val),
                    likes=_to_number(reactions_val),
                    comments=_to_number(comments_val),
                    saved=None,
                    shares=_to_number(shares_val),
                )

                fb_payload = {
                    "fb_post_id": fb_id,
                    "episode_id": item.episode_id,
                    "media_type": item.media_type,
                    "book_title": item.book_title,
                    "published_at": format_wib_iso(pub_dt),
                    "permalink": details.get("permalink") or existing_fb.get("permalink", ""),
                    "reach": reach_val,
                    "views": views_val,
                    "reactions": reactions_val,
                    "comments": comments_val,
                    "shares": shares_val,
                    "er_by_reach_pct": "" if fb_er is None else fb_er,
                    "last_synced_at": synced_at_str,
                }
                if dry_run:
                    logger.info("[DRY-RUN] FB analytics upsert %s: %s", item.episode_id, fb_payload)
                else:
                    google_client.upsert_table_row(
                        FB_ANALYTICS_TAB,
                        FB_ANALYTICS_HEADERS,
                        "fb_post_id",
                        fb_payload,
                        fb_row_index,
                    )
                fb_analytics_rows[fb_id] = fb_payload
                summary.fb_media_synced += 1
            except Exception as exc:
                summary.fb_errors += 1
                logger.error(
                    "Failed syncing FB analytics for '%s' (%s): %s",
                    item.episode_id,
                    fb_id,
                    exc,
                )

    # 4. Daily account snapshot (`ig_account_daily`)
    try:
        daily_rows: dict[str, dict[str, Any]] = {}
        daily_row_index: dict[str, int] = {}
        if account_daily_existed:
            for row_num, row_dict in google_client.read_table_rows(
                ACCOUNT_DAILY_TAB, ACCOUNT_DAILY_HEADERS
            ):
                date_key = str(row_dict.get("date_wib", "")).strip()
                if date_key:
                    daily_rows[date_key] = row_dict
                    daily_row_index[date_key] = row_num

        wib_now = now.astimezone(WIB)
        today_wib = wib_now.strftime("%Y-%m-%d")
        existing_today = daily_rows.get(today_wib, {})

        account_info = meta_client.get_account_info()
        followers_num = _to_number(account_info.get("followers_count"))
        media_count_num = _to_number(account_info.get("media_count"))

        day_start_wib = wib_now.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end_wib = day_start_wib + timedelta(days=1)
        account_insights = meta_client.get_account_daily_insights(
            since_ts=int(day_start_wib.timestamp()),
            until_ts=int(day_end_wib.timestamp()),
        )

        followers_val = merge_metric_value(
            followers_num, existing_today.get("followers_count")
        )
        media_count_val = merge_metric_value(
            media_count_num, existing_today.get("media_count")
        )
        daily_reach_val = merge_metric_value(
            account_insights.get("daily_reach"), existing_today.get("daily_reach")
        )
        daily_views_val = merge_metric_value(
            account_insights.get("daily_views"), existing_today.get("daily_views")
        )

        parsed_followers = _to_number(followers_val)
        follower_delta = compute_follower_delta(
            int(parsed_followers) if parsed_followers is not None else None,
            daily_rows,
            today_wib,
        )

        daily_payload = {
            "date_wib": today_wib,
            "followers_count": followers_val,
            "follower_delta": follower_delta,
            "media_count": media_count_val,
            "daily_reach": daily_reach_val,
            "daily_views": daily_views_val,
            "last_synced_at": synced_at_str,
        }

        if dry_run:
            logger.info("[DRY-RUN] Account daily upsert %s: %s", today_wib, daily_payload)
        else:
            google_client.upsert_table_row(
                ACCOUNT_DAILY_TAB,
                ACCOUNT_DAILY_HEADERS,
                "date_wib",
                daily_payload,
                daily_row_index,
            )
        summary.account_snapshot_synced = True
    except Exception as exc:
        summary.media_errors += 1
        logger.error("Failed syncing daily account snapshot: %s", exc)

    # 5. Weekly Insights Summary (`weekly_insights_summary`) for AI producer
    try:
        weekly_row_index: dict[str, int] = {}
        if weekly_tab_existed:
            for row_num, row_dict in google_client.read_table_rows(
                WEEKLY_SUMMARY_TAB, WEEKLY_SUMMARY_HEADERS
            ):
                s_key = str(row_dict.get("summary_key", "")).strip()
                if s_key:
                    weekly_row_index[s_key] = row_num

        weekly_rows = build_weekly_summary_rows(
            list(analytics_rows.values()),
            list(fb_analytics_rows.values()),
            synced_at_str,
        )
        for w_row in weekly_rows:
            if dry_run:
                logger.info(
                    "[DRY-RUN] Weekly summary upsert %s: %s",
                    w_row["summary_key"],
                    w_row,
                )
            else:
                google_client.upsert_table_row(
                    WEEKLY_SUMMARY_TAB,
                    WEEKLY_SUMMARY_HEADERS,
                    "summary_key",
                    w_row,
                    weekly_row_index,
                )
            summary.weekly_rows_synced += 1
    except Exception as exc:
        summary.media_errors += 1
        logger.error("Failed building/syncing weekly insights summary: %s", exc)

    # 6. Cross-Platform 3-Platform Summary (`cross_platform_summary`)
    try:
        summary.cross_platform_rows_synced = sync_cross_platform_summary(
            google_client,
            existing_tabs_before_run=existing_tabs_before_run,
            synced_at_str=synced_at_str,
            dry_run=dry_run,
            ig_rows_override=list(analytics_rows.values()),
            fb_rows_override=list(fb_analytics_rows.values()),
        )
    except Exception as exc:
        logger.warning("Failed building/syncing cross-platform summary: %s", exc)

    logger.info(
        "Analytics sync complete | media_synced=%d stories_expired_preserved=%d "
        "stories_low_views=%d outside_window_skipped=%d fb_media_synced=%d fb_errors=%d "
        "weekly_rows_synced=%d cross_platform_rows_synced=%d account_snapshot=%s errors=%d",
        summary.media_synced,
        summary.stories_expired_preserved,
        summary.stories_low_views,
        summary.feed_outside_window_skipped,
        summary.fb_media_synced,
        summary.fb_errors,
        summary.weekly_rows_synced,
        summary.cross_platform_rows_synced,
        summary.account_snapshot_synced,
        summary.media_errors,
    )
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="MARJIN (@marjin.baca) Instagram Insights & daily evaluation sync."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch Meta Insights and compute evaluations without modifying Google Sheets.",
    )
    parser.add_argument(
        "--feed-window-days",
        type=int,
        default=30,
        help="Re-sync Feed posts published within the last N days (default: 30).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = build_arg_parser().parse_args(argv)
    setup_logging(verbose=args.verbose)
    try:
        summary = run_analytics(
            dry_run=args.dry_run,
            feed_window_days=args.feed_window_days,
        )
    except Exception as exc:
        logger.exception("Fatal error in ig_analytics: %s", exc)
        return 1

    return 1 if summary.media_errors > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
