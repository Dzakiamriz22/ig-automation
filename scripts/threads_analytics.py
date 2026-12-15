"""Automated Official Threads Insights collector (`threads_marjin_analytics`)."""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common.config import (
    THREADS_ANALYTICS_HEADERS,
    THREADS_ANALYTICS_TAB,
    THREADS_QUEUE_TAB,
    WIB,
    format_wib_iso,
    load_settings,
    now_utc,
    parse_iso_datetime,
    setup_logging,
)
from scripts.common.cross_platform import sync_cross_platform_summary
from scripts.common.google_client import GoogleWorkspaceClient, ThreadsQueueItem
from scripts.common.threads_client import THREADS_INSIGHTS_METRICS, ThreadsGraphClient
from scripts.ig_analytics import _to_number, merge_metric_value

logger = logging.getLogger("threads_analytics")


def calculate_threads_engagement_rate(
    views: int | float | None,
    likes: int | float | None,
    replies: int | float | None,
    reposts: int | float | None,
    quotes: int | float | None,
) -> float | None:
    """Compute Threads engagement rate `(likes+replies+reposts+quotes)/views * 100` safely."""
    views_num = _to_number(views)
    if views_num is None or views_num <= 0:
        return None
    parts = [
        _to_number(val)
        for val in (likes, replies, reposts, quotes)
    ]
    valid_parts = [p for p in parts if p is not None]
    if not valid_parts:
        return None
    return round((sum(valid_parts) / views_num) * 100, 2)


def _resolve_threads_published_dt(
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


@dataclass
class ThreadsAnalyticsSummary:
    """Summary counters for a Threads analytics sync run."""

    posts_synced: int = 0
    outside_window_skipped: int = 0
    cross_platform_rows_synced: int = 0
    errors: int = 0


def run_threads_analytics(
    *,
    dry_run: bool = False,
    window_days: int = 30,
    google_client: GoogleWorkspaceClient | None = None,
    threads_client: ThreadsGraphClient | None = None,
    current_utc: datetime | None = None,
) -> ThreadsAnalyticsSummary:
    """Sync Threads post metrics into `threads_marjin_analytics`."""
    settings = None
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

    summary = ThreadsAnalyticsSummary()
    now = current_utc or now_utc()
    synced_at_str = format_wib_iso(now.astimezone(WIB))

    existing_tabs = set(google_client.get_spreadsheet_metadata().get("tabs", []))
    existing_tabs_before_run = set(existing_tabs)
    analytics_existed = THREADS_ANALYTICS_TAB in existing_tabs

    if not dry_run:
        google_client.ensure_tab_with_headers(
            THREADS_ANALYTICS_TAB, THREADS_ANALYTICS_HEADERS
        )
    elif not analytics_existed:
        logger.info(
            "[DRY-RUN] Tab '%s' does not exist yet (would be created).",
            THREADS_ANALYTICS_TAB,
        )

    if THREADS_QUEUE_TAB not in existing_tabs:
        logger.info("Queue tab '%s' does not exist yet; nothing to sync.", THREADS_QUEUE_TAB)
        return summary

    queue_items = google_client.read_threads_queue()
    published_items = [
        item
        for item in queue_items
        if item.status == "PUBLISHED" and item.threads_post_id.strip()
    ]

    existing_rows: dict[str, dict[str, Any]] = {}
    row_index: dict[str, int] = {}
    if analytics_existed:
        for r_num, r_dict in google_client.read_table_rows(
            THREADS_ANALYTICS_TAB, THREADS_ANALYTICS_HEADERS
        ):
            tid = str(r_dict.get("threads_post_id", "")).strip()
            if tid:
                existing_rows[tid] = r_dict
                row_index[tid] = r_num

    for item in published_items:
        tid = item.threads_post_id.strip()
        existing = existing_rows.get(tid, {})
        prelim_dt = _resolve_threads_published_dt(item, existing, None, now)
        age_days = max(0.0, (now - prelim_dt).total_seconds() / 86400.0)

        if age_days > window_days and tid in existing_rows:
            summary.outside_window_skipped += 1
            continue

        try:
            details = threads_client.get_post_details(tid)
            pub_dt = _resolve_threads_published_dt(
                item, existing, details.get("timestamp"), now
            )
            insights = threads_client.get_post_insights(tid, THREADS_INSIGHTS_METRICS)

            views_val = merge_metric_value(insights.get("views"), existing.get("views"))
            likes_val = merge_metric_value(insights.get("likes"), existing.get("likes"))
            replies_val = merge_metric_value(insights.get("replies"), existing.get("replies"))
            reposts_val = merge_metric_value(insights.get("reposts"), existing.get("reposts"))
            quotes_val = merge_metric_value(insights.get("quotes"), existing.get("quotes"))

            er_pct = calculate_threads_engagement_rate(
                views=_to_number(views_val),
                likes=_to_number(likes_val),
                replies=_to_number(replies_val),
                reposts=_to_number(reposts_val),
                quotes=_to_number(quotes_val),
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
                logger.info("[DRY-RUN] Threads analytics upsert %s: %s", item.post_id, payload)
            else:
                google_client.upsert_table_row(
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
        summary.cross_platform_rows_synced = sync_cross_platform_summary(
            google_client,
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


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Official Threads API post metrics sync to Google Sheets."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch Threads metrics without modifying Google Sheets.",
    )
    parser.add_argument(
        "--window-days",
        type=int,
        default=30,
        help="Re-sync Threads posts published within the last N days (default: 30).",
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
        summary = run_threads_analytics(
            dry_run=args.dry_run,
            window_days=args.window_days,
        )
    except Exception as exc:
        logger.exception("Fatal error in threads_analytics: %s", exc)
        return 1

    return 1 if summary.errors > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
