"""Automated Instagram Insights collector & content evaluator for MARJIN (@marjin.baca)."""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common.config import (
    ACCOUNT_DAILY_HEADERS,
    ACCOUNT_DAILY_TAB,
    ANALYTICS_HEADERS,
    ANALYTICS_TAB,
    FEED_MEDIA_TYPES,
    format_wib_iso,
    load_settings,
    now_utc,
    now_wib,
    parse_iso_datetime,
    setup_logging,
)
from scripts.common.google_client import GoogleWorkspaceClient, QueueItem
from scripts.common.meta_client import MetaAPIError, MetaGraphClient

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


@dataclass
class AnalyticsSummary:
    """Summary counters for an analytics sync run."""

    media_synced: int = 0
    stories_expired_preserved: int = 0
    stories_low_views: int = 0
    feed_outside_window_skipped: int = 0
    media_errors: int = 0
    account_snapshot_synced: bool = False


def run_analytics(
    *,
    dry_run: bool = False,
    feed_window_days: int = 30,
    google_client: GoogleWorkspaceClient | None = None,
    meta_client: MetaGraphClient | None = None,
    current_utc: datetime | None = None,
) -> AnalyticsSummary:
    """Sync content insights (`ig_marjin_analytics`) and daily account stats (`ig_account_daily`)."""
    settings = None
    if google_client is None or meta_client is None:
        settings = load_settings(require_meta=True, require_google=True, require_staging=False)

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

    summary = AnalyticsSummary()
    now = current_utc or now_utc()
    synced_at_str = format_wib_iso(now.astimezone(now_wib().tzinfo))

    # 1. Ensure destination analytics tabs exist
    existing_tabs = set(google_client.get_spreadsheet_metadata().get("tabs", []))
    if not dry_run:
        google_client.ensure_tab_with_headers(ANALYTICS_TAB, ANALYTICS_HEADERS)
        google_client.ensure_tab_with_headers(ACCOUNT_DAILY_TAB, ACCOUNT_DAILY_HEADERS)
        existing_tabs.update({ANALYTICS_TAB, ACCOUNT_DAILY_TAB})
    else:
        for tab_name in (ANALYTICS_TAB, ACCOUNT_DAILY_TAB):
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
    if ANALYTICS_TAB in existing_tabs:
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
            summary.media_synced += 1
        except Exception as exc:
            summary.media_errors += 1
            logger.error(
                "Failed syncing Feed media '%s' (%s): %s",
                item.episode_id,
                media_id,
                exc,
            )

    # 4. Daily account snapshot (`ig_account_daily`)
    try:
        daily_rows: dict[str, dict[str, Any]] = {}
        daily_row_index: dict[str, int] = {}
        if ACCOUNT_DAILY_TAB in existing_tabs:
            for row_num, row_dict in google_client.read_table_rows(
                ACCOUNT_DAILY_TAB, ACCOUNT_DAILY_HEADERS
            ):
                date_key = str(row_dict.get("date_wib", "")).strip()
                if date_key:
                    daily_rows[date_key] = row_dict
                    daily_row_index[date_key] = row_num

        wib_now = now.astimezone(now_wib().tzinfo)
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

    logger.info(
        "Analytics sync complete | media_synced=%d stories_expired_preserved=%d "
        "stories_low_views=%d outside_window_skipped=%d account_snapshot=%s errors=%d",
        summary.media_synced,
        summary.stories_expired_preserved,
        summary.stories_low_views,
        summary.feed_outside_window_skipped,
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
