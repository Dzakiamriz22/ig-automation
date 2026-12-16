"""Official Threads Insights sync service (`threads_marjin_analytics` + cross-platform)."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from src.application.analytics.cross_platform_aggregator import CrossPlatformAggregator
from src.core.metrics import (
    calculate_threads_engagement_rate,
    merge_metric_value,
    to_number,
)
from src.core.schemas import (
    THREADS_ANALYTICS_HEADERS,
    THREADS_ANALYTICS_TAB,
    THREADS_INSIGHTS_METRICS,
    THREADS_QUEUE_TAB,
)
from src.core.settings import Settings, load_settings
from src.core.time_utils import WIB, format_wib_iso, now_utc, parse_iso_datetime
from src.domain.models import ThreadsAnalyticsSummary, ThreadsQueueItem
from src.domain.protocols import GoogleWorkspaceProtocol, ThreadsClientProtocol
from src.infrastructure.google.workspace import GoogleWorkspaceClient
from src.infrastructure.threads.threads_client import ThreadsGraphClient

logger = logging.getLogger("threads_analytics")


class ThreadsAnalyticsService:
    """Syncs Official Threads post insights and refreshes `cross_platform_summary`."""

    def __init__(
        self,
        *,
        google_client: GoogleWorkspaceProtocol,
        threads_client: ThreadsClientProtocol,
    ) -> None:
        self._google = google_client
        self._threads = threads_client

    @classmethod
    def from_environment(
        cls,
        *,
        google_client: GoogleWorkspaceProtocol | None = None,
        threads_client: ThreadsClientProtocol | None = None,
    ) -> ThreadsAnalyticsService:
        """Factory wiring concrete infrastructure clients from environment `Settings`."""
        settings: Settings | None = None
        if google_client is None or threads_client is None:
            settings = load_settings(
                require_meta=False,
                require_google=True,
                require_staging=False,
                require_threads=True,
            )

        if google_client is None:
            assert settings is not None
            google_client = GoogleWorkspaceClient(
                settings.gdrive_service_account_json,
                settings.spreadsheet_id,
            )
        if threads_client is None:
            assert settings is not None
            threads_client = ThreadsGraphClient(
                threads_user_id=settings.threads_user_id,
                access_token=settings.threads_access_token,
                api_base=settings.threads_api_base,
            )

        return cls(google_client=google_client, threads_client=threads_client)

    @staticmethod
    def _resolve_published_dt(
        item: ThreadsQueueItem,
        existing_row: dict[str, Any],
        api_timestamp: str | None,
        fallback_now: datetime,
    ) -> datetime:
        for candidate in (
            api_timestamp,
            str(existing_row.get("published_at", "")).strip(),
            item.published_at,
            item.publish_at,
        ):
            if candidate:
                try:
                    return parse_iso_datetime(candidate)
                except ValueError:
                    continue
        return fallback_now

    def run(
        self,
        *,
        dry_run: bool = False,
        window_days: int = 30,
        current_utc: datetime | None = None,
    ) -> ThreadsAnalyticsSummary:
        """Sync Threads post metrics into `threads_marjin_analytics`."""
        summary = ThreadsAnalyticsSummary()
        now = current_utc or now_utc()
        synced_at_str = format_wib_iso(now.astimezone(WIB))

        existing_tabs = set(self._google.get_spreadsheet_metadata().get("tabs", []))
        existing_tabs_before_run = set(existing_tabs)
        analytics_existed = THREADS_ANALYTICS_TAB in existing_tabs

        if not dry_run:
            self._google.ensure_tab_with_headers(
                THREADS_ANALYTICS_TAB, THREADS_ANALYTICS_HEADERS
            )
        elif not analytics_existed:
            logger.info(
                "[DRY-RUN] Tab '%s' does not exist yet (would be created).",
                THREADS_ANALYTICS_TAB,
            )

        if THREADS_QUEUE_TAB not in existing_tabs:
            logger.info(
                "Queue tab '%s' does not exist yet; nothing to sync.", THREADS_QUEUE_TAB
            )
            return summary

        queue_items = self._google.read_threads_queue()
        published_items = [
            item
            for item in queue_items
            if item.status == "PUBLISHED" and item.threads_post_id.strip()
        ]

        existing_rows: dict[str, dict[str, Any]] = {}
        row_index: dict[str, int] = {}
        if analytics_existed:
            for r_num, r_dict in self._google.read_table_rows(
                THREADS_ANALYTICS_TAB, THREADS_ANALYTICS_HEADERS
            ):
                tid = str(r_dict.get("threads_post_id", "")).strip()
                if tid:
                    existing_rows[tid] = r_dict
                    row_index[tid] = r_num

        for item in published_items:
            tid = item.threads_post_id.strip()
            existing = existing_rows.get(tid, {})
            prelim_dt = self._resolve_published_dt(item, existing, None, now)
            age_days = max(0.0, (now - prelim_dt).total_seconds() / 86400.0)

            if age_days > window_days and tid in existing_rows:
                summary.outside_window_skipped += 1
                continue

            try:
                details = self._threads.get_post_details(tid)
                pub_dt = self._resolve_published_dt(
                    item, existing, details.get("timestamp"), now
                )
                insights = self._threads.get_post_insights(tid, THREADS_INSIGHTS_METRICS)

                views_val = merge_metric_value(insights.get("views"), existing.get("views"))
                likes_val = merge_metric_value(insights.get("likes"), existing.get("likes"))
                replies_val = merge_metric_value(
                    insights.get("replies"), existing.get("replies")
                )
                reposts_val = merge_metric_value(
                    insights.get("reposts"), existing.get("reposts")
                )
                quotes_val = merge_metric_value(
                    insights.get("quotes"), existing.get("quotes")
                )

                er_pct = calculate_threads_engagement_rate(
                    views=to_number(views_val),
                    likes=to_number(likes_val),
                    replies=to_number(replies_val),
                    reposts=to_number(reposts_val),
                    quotes=to_number(quotes_val),
                )

                payload = {
                    "threads_post_id": tid,
                    "post_id": item.post_id,
                    "episode_ref": item.episode_ref,
                    "media_type": item.media_type,
                    "topic_tag": item.topic_tag or details.get("topic_tag", ""),
                    "published_at": format_wib_iso(pub_dt),
                    "permalink": details.get("permalink") or existing.get("permalink", ""),
                    "views": views_val,
                    "likes": likes_val,
                    "replies": replies_val,
                    "reposts": reposts_val,
                    "quotes": quotes_val,
                    "engagement_rate_pct": "" if er_pct is None else er_pct,
                    "last_synced_at": synced_at_str,
                }
                if dry_run:
                    logger.info(
                        "[DRY-RUN] Threads analytics upsert %s: %s", item.post_id, payload
                    )
                else:
                    self._google.upsert_table_row(
                        THREADS_ANALYTICS_TAB,
                        THREADS_ANALYTICS_HEADERS,
                        "threads_post_id",
                        payload,
                        row_index,
                    )
                existing_rows[tid] = payload
                summary.posts_synced += 1
            except Exception as exc:
                summary.errors += 1
                logger.error(
                    "Failed syncing Threads analytics for '%s' (%s): %s",
                    item.post_id,
                    tid,
                    exc,
                )

        try:
            summary.cross_platform_rows_synced = CrossPlatformAggregator.sync(
                self._google,
                existing_tabs_before_run=existing_tabs_before_run,
                synced_at_str=synced_at_str,
                dry_run=dry_run,
                threads_rows_override=list(existing_rows.values()),
            )
        except Exception as exc:
            logger.warning("Failed building/syncing cross-platform summary: %s", exc)

        logger.info(
            "Threads analytics sync complete | posts_synced=%d outside_window_skipped=%d "
            "cross_platform_rows_synced=%d errors=%d",
            summary.posts_synced,
            summary.outside_window_skipped,
            summary.cross_platform_rows_synced,
            summary.errors,
        )
        return summary
