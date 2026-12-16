"""Instagram + Facebook + Daily Account + Weekly + Cross-Platform analytics sync service."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from src.application.analytics.cross_platform_aggregator import CrossPlatformAggregator
from src.application.analytics.weekly_aggregator import WeeklySummaryAggregator
from src.core.metrics import (
    calculate_rates,
    classify_evaluation_note,
    compute_follower_delta,
    merge_metric_value,
    to_number,
)
from src.core.schemas import (
    ACCOUNT_DAILY_HEADERS,
    ACCOUNT_DAILY_TAB,
    ANALYTICS_HEADERS,
    ANALYTICS_TAB,
    FB_ANALYTICS_HEADERS,
    FB_ANALYTICS_TAB,
    FEED_MEDIA_TYPES,
    IMAGE_CAROUSEL_METRICS,
    REELS_METRICS,
    STORY_METRICS,
    WEEKLY_SUMMARY_HEADERS,
    WEEKLY_SUMMARY_TAB,
)
from src.core.settings import Settings, load_settings
from src.core.time_utils import WIB, format_wib_iso, now_utc, parse_iso_datetime
from src.domain.exceptions import MetaAPIError
from src.domain.models import AnalyticsSummary, QueueItem
from src.domain.protocols import (
    FacebookAnalyticsProtocol,
    GoogleWorkspaceProtocol,
    InstagramClientProtocol,
)
from src.infrastructure.google.workspace import GoogleWorkspaceClient
from src.infrastructure.meta.facebook_analytics import FacebookAnalyticsClient
from src.infrastructure.meta.instagram_client import MetaGraphClient

logger = logging.getLogger("ig_analytics")


class InstagramAnalyticsService:
    """Orchestrates IG insights, FB Page insights, daily account snapshots, and summaries."""

    def __init__(
        self,
        *,
        google_client: GoogleWorkspaceProtocol,
        meta_client: InstagramClientProtocol,
        fb_analytics_client: FacebookAnalyticsProtocol | None = None,
        enable_fb_analytics: bool = True,
    ) -> None:
        self._google = google_client
        self._meta = meta_client
        self._fb = fb_analytics_client
        self._enable_fb = enable_fb_analytics

    @classmethod
    def from_environment(
        cls,
        *,
        google_client: GoogleWorkspaceProtocol | None = None,
        meta_client: InstagramClientProtocol | None = None,
        fb_analytics_client: FacebookAnalyticsProtocol | None = None,
        enable_fb_analytics: bool | None = None,
    ) -> InstagramAnalyticsService:
        """Factory wiring concrete infrastructure clients from environment `Settings`."""
        settings: Settings | None = None
        if google_client is None or meta_client is None:
            settings = load_settings(
                require_meta=True, require_google=True, require_staging=False
            )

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

        return cls(
            google_client=google_client,
            meta_client=meta_client,
            fb_analytics_client=fb_analytics_client,
            enable_fb_analytics=fb_enabled,
        )

    def run(
        self,
        *,
        dry_run: bool = False,
        feed_window_days: int = 30,
        current_utc: datetime | None = None,
    ) -> AnalyticsSummary:
        """Execute a complete IG + FB + Daily + Weekly + Cross-Platform analytics sync."""
        summary = AnalyticsSummary()
        now = current_utc or now_utc()
        synced_at_str = format_wib_iso(now.astimezone(WIB))

        existing_tabs = set(self._google.get_spreadsheet_metadata().get("tabs", []))
        existing_tabs_before_run = set(existing_tabs)

        self._ensure_destination_tabs(existing_tabs, dry_run=dry_run)
        queue_items = self._google.read_queue()

        analytics_rows = self._sync_instagram_media(
            queue_items=queue_items,
            tab_existed=ANALYTICS_TAB in existing_tabs_before_run,
            feed_window_days=feed_window_days,
            now=now,
            synced_at_str=synced_at_str,
            dry_run=dry_run,
            summary=summary,
        )

        fb_analytics_rows = self._sync_facebook_media(
            queue_items=queue_items,
            tab_existed=FB_ANALYTICS_TAB in existing_tabs_before_run,
            feed_window_days=feed_window_days,
            now=now,
            synced_at_str=synced_at_str,
            dry_run=dry_run,
            summary=summary,
        )

        self._sync_daily_account_snapshot(
            tab_existed=ACCOUNT_DAILY_TAB in existing_tabs_before_run,
            now=now,
            synced_at_str=synced_at_str,
            dry_run=dry_run,
            summary=summary,
        )

        self._sync_weekly_summary(
            tab_existed=WEEKLY_SUMMARY_TAB in existing_tabs_before_run,
            ig_rows=list(analytics_rows.values()),
            fb_rows=list(fb_analytics_rows.values()),
            synced_at_str=synced_at_str,
            dry_run=dry_run,
            summary=summary,
        )

        try:
            summary.cross_platform_rows_synced = CrossPlatformAggregator.sync(
                self._google,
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

    def _ensure_destination_tabs(
        self, existing_tabs: set[str], *, dry_run: bool
    ) -> None:
        required_tabs: list[tuple[str, list[str]]] = [
            (ANALYTICS_TAB, ANALYTICS_HEADERS),
            (ACCOUNT_DAILY_TAB, ACCOUNT_DAILY_HEADERS),
            (WEEKLY_SUMMARY_TAB, WEEKLY_SUMMARY_HEADERS),
        ]
        if self._enable_fb:
            required_tabs.append((FB_ANALYTICS_TAB, FB_ANALYTICS_HEADERS))

        if not dry_run:
            for tab_name, headers in required_tabs:
                self._google.ensure_tab_with_headers(tab_name, headers)
                existing_tabs.add(tab_name)
        else:
            for tab_name, _ in required_tabs:
                if tab_name not in existing_tabs:
                    logger.info(
                        "[DRY-RUN] Tab '%s' does not exist yet (would be created).",
                        tab_name,
                    )

    @staticmethod
    def _resolve_published_datetime(
        item: QueueItem,
        existing_row: dict[str, Any],
        api_timestamp: str | None,
        fallback_now: datetime,
    ) -> datetime:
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

    def _fetch_reels_insights_with_fallback(
        self, ig_media_id: str
    ) -> dict[str, int | float | None]:
        try:
            return self._meta.get_media_insights(ig_media_id, REELS_METRICS)
        except MetaAPIError as exc:
            if exc.code != 100:
                raise
            logger.warning(
                "Reels insights metric unsupported on %s (%s); retrying core metrics...",
                ig_media_id,
                exc,
            )
        try:
            return self._meta.get_media_insights(ig_media_id, IMAGE_CAROUSEL_METRICS)
        except MetaAPIError as exc:
            if exc.code != 100:
                raise
            logger.warning(
                "Fallback Reels metric unsupported on %s (%s); retrying minimal metrics...",
                ig_media_id,
                exc,
            )
            return self._meta.get_media_insights(
                ig_media_id, ["views", "reach", "saved", "shares"]
            )

    def _sync_instagram_media(
        self,
        *,
        queue_items: list[QueueItem],
        tab_existed: bool,
        feed_window_days: int,
        now: datetime,
        synced_at_str: str,
        dry_run: bool,
        summary: AnalyticsSummary,
    ) -> dict[str, dict[str, Any]]:
        published_items = [
            item
            for item in queue_items
            if item.status == "PUBLISHED" and item.ig_media_id.strip()
        ]
        analytics_rows: dict[str, dict[str, Any]] = {}
        row_index: dict[str, int] = {}
        if tab_existed:
            for row_num, row_dict in self._google.read_table_rows(
                ANALYTICS_TAB, ANALYTICS_HEADERS
            ):
                media_id = str(row_dict.get("ig_media_id", "")).strip()
                if media_id:
                    analytics_rows[media_id] = row_dict
                    row_index[media_id] = row_num

        for item in published_items:
            media_id = item.ig_media_id.strip()
            existing = analytics_rows.get(media_id, {})
            prelim_dt = self._resolve_published_datetime(item, existing, None, now)
            prelim_age_hours = max(0.0, (now - prelim_dt).total_seconds() / 3600.0)

            if item.media_type == "STORY":
                self._sync_ig_story(
                    item=item,
                    media_id=media_id,
                    existing=existing,
                    analytics_rows=analytics_rows,
                    row_index=row_index,
                    prelim_dt=prelim_dt,
                    prelim_age_hours=prelim_age_hours,
                    now=now,
                    synced_at_str=synced_at_str,
                    dry_run=dry_run,
                    summary=summary,
                )
                continue

            if item.media_type not in FEED_MEDIA_TYPES:
                logger.warning(
                    "Skipping unknown media_type '%s' on %s.",
                    item.media_type,
                    item.episode_id,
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

            self._sync_ig_feed_item(
                item=item,
                media_id=media_id,
                existing=existing,
                analytics_rows=analytics_rows,
                row_index=row_index,
                now=now,
                synced_at_str=synced_at_str,
                dry_run=dry_run,
                summary=summary,
            )

        return analytics_rows

    def _sync_ig_story(
        self,
        *,
        item: QueueItem,
        media_id: str,
        existing: dict[str, Any],
        analytics_rows: dict[str, dict[str, Any]],
        row_index: dict[str, int],
        prelim_dt: datetime,
        prelim_age_hours: float,
        now: datetime,
        synced_at_str: str,
        dry_run: bool,
        summary: AnalyticsSummary,
    ) -> None:
        if prelim_age_hours >= 24.0:
            if media_id in analytics_rows:
                logger.info(
                    "Preserving expired Story '%s' (ig_media_id=%s, age=%.1fh >= 24h).",
                    item.episode_id,
                    media_id,
                    prelim_age_hours,
                )
                summary.stories_expired_preserved += 1
                return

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
                self._google.upsert_table_row(
                    ANALYTICS_TAB, ANALYTICS_HEADERS, "ig_media_id", expired_row, row_index
                )
            analytics_rows[media_id] = expired_row
            summary.stories_expired_preserved += 1
            return

        try:
            details = self._meta.get_media_details(media_id, is_story=True)
            pub_dt = self._resolve_published_datetime(
                item, existing, details.get("timestamp"), now
            )
            age_hours = max(0.0, (now - pub_dt).total_seconds() / 3600.0)

            low_views_waiting = False
            insights: dict[str, int | float | None] = {}
            try:
                insights = self._meta.get_media_insights(media_id, STORY_METRICS)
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
                reach=to_number(reach_val),
                likes=None,
                comments=to_number(comments_val),
                saved=None,
                shares=to_number(shares_val),
            )
            note = classify_evaluation_note(
                reach=to_number(reach_val),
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
                self._google.upsert_table_row(
                    ANALYTICS_TAB, ANALYTICS_HEADERS, "ig_media_id", row_payload, row_index
                )
            analytics_rows[media_id] = row_payload
            summary.media_synced += 1
        except Exception as exc:
            summary.media_errors += 1
            logger.error("Failed syncing Story '%s' (%s): %s", item.episode_id, media_id, exc)

    def _sync_ig_feed_item(
        self,
        *,
        item: QueueItem,
        media_id: str,
        existing: dict[str, Any],
        analytics_rows: dict[str, dict[str, Any]],
        row_index: dict[str, int],
        now: datetime,
        synced_at_str: str,
        dry_run: bool,
        summary: AnalyticsSummary,
    ) -> None:
        try:
            details = self._meta.get_media_details(media_id, is_story=False)
            pub_dt = self._resolve_published_datetime(
                item, existing, details.get("timestamp"), now
            )
            age_hours = max(0.0, (now - pub_dt).total_seconds() / 3600.0)

            if item.media_type == "REELS":
                insights = self._fetch_reels_insights_with_fallback(media_id)
            else:
                insights = self._meta.get_media_insights(media_id, IMAGE_CAROUSEL_METRICS)

            views_val = merge_metric_value(insights.get("views"), existing.get("views"))
            reach_val = merge_metric_value(insights.get("reach"), existing.get("reach"))
            likes_val = merge_metric_value(details.get("like_count"), existing.get("likes"))
            comments_val = merge_metric_value(
                details.get("comments_count"), existing.get("comments")
            )
            saved_val = merge_metric_value(insights.get("saved"), existing.get("saved"))
            shares_val = merge_metric_value(insights.get("shares"), existing.get("shares"))

            save_rate, share_rate, er_by_reach = calculate_rates(
                reach=to_number(reach_val),
                likes=to_number(likes_val),
                comments=to_number(comments_val),
                saved=to_number(saved_val),
                shares=to_number(shares_val),
            )
            note = classify_evaluation_note(
                reach=to_number(reach_val),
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
                self._google.upsert_table_row(
                    ANALYTICS_TAB, ANALYTICS_HEADERS, "ig_media_id", row_payload, row_index
                )
            analytics_rows[media_id] = row_payload
            summary.media_synced += 1
        except Exception as exc:
            summary.media_errors += 1
            logger.error(
                "Failed syncing Feed media '%s' (%s): %s", item.episode_id, media_id, exc
            )

    def _sync_facebook_media(
        self,
        *,
        queue_items: list[QueueItem],
        tab_existed: bool,
        feed_window_days: int,
        now: datetime,
        synced_at_str: str,
        dry_run: bool,
        summary: AnalyticsSummary,
    ) -> dict[str, dict[str, Any]]:
        fb_analytics_rows: dict[str, dict[str, Any]] = {}
        fb_row_index: dict[str, int] = {}
        if not (self._enable_fb and self._fb is not None):
            return fb_analytics_rows

        if tab_existed:
            for row_num, row_dict in self._google.read_table_rows(
                FB_ANALYTICS_TAB, FB_ANALYTICS_HEADERS
            ):
                fid = str(row_dict.get("fb_post_id", "")).strip()
                if fid:
                    fb_analytics_rows[fid] = row_dict
                    fb_row_index[fid] = row_num

        for item in [i for i in queue_items if i.fb_post_id.strip()]:
            fb_id = item.fb_post_id.strip()
            existing_fb = fb_analytics_rows.get(fb_id, {})
            prelim_dt = self._resolve_published_datetime(item, existing_fb, None, now)
            prelim_age_hours = max(0.0, (now - prelim_dt).total_seconds() / 3600.0)

            if (
                item.media_type == "STORY"
                and prelim_age_hours >= 24.0
                and fb_id in fb_analytics_rows
            ):
                continue
            if (
                item.media_type != "STORY"
                and prelim_age_hours > feed_window_days * 24.0
                and fb_id in fb_analytics_rows
            ):
                continue

            try:
                details = self._fb.get_post_details(
                    fb_id, is_story=(item.media_type == "STORY")
                )
                pub_dt = self._resolve_published_datetime(
                    item, existing_fb, details.get("created_time"), now
                )
                insights = self._fb.get_post_insights(fb_id, media_type=item.media_type)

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
                    reach=to_number(reach_val),
                    likes=to_number(reactions_val),
                    comments=to_number(comments_val),
                    saved=None,
                    shares=to_number(shares_val),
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
                    logger.info(
                        "[DRY-RUN] FB analytics upsert %s: %s", item.episode_id, fb_payload
                    )
                else:
                    self._google.upsert_table_row(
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

        return fb_analytics_rows

    def _sync_daily_account_snapshot(
        self,
        *,
        tab_existed: bool,
        now: datetime,
        synced_at_str: str,
        dry_run: bool,
        summary: AnalyticsSummary,
    ) -> None:
        try:
            daily_rows: dict[str, dict[str, Any]] = {}
            daily_row_index: dict[str, int] = {}
            if tab_existed:
                for row_num, row_dict in self._google.read_table_rows(
                    ACCOUNT_DAILY_TAB, ACCOUNT_DAILY_HEADERS
                ):
                    date_key = str(row_dict.get("date_wib", "")).strip()
                    if date_key:
                        daily_rows[date_key] = row_dict
                        daily_row_index[date_key] = row_num

            wib_now = now.astimezone(WIB)
            today_wib = wib_now.strftime("%Y-%m-%d")
            existing_today = daily_rows.get(today_wib, {})

            account_info = self._meta.get_account_info()
            followers_num = to_number(account_info.get("followers_count"))
            media_count_num = to_number(account_info.get("media_count"))

            day_start_wib = wib_now.replace(hour=0, minute=0, second=0, microsecond=0)
            day_end_wib = day_start_wib + timedelta(days=1)
            account_insights = self._meta.get_account_daily_insights(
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

            parsed_followers = to_number(followers_val)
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
                logger.info(
                    "[DRY-RUN] Account daily upsert %s: %s", today_wib, daily_payload
                )
            else:
                self._google.upsert_table_row(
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

    def _sync_weekly_summary(
        self,
        *,
        tab_existed: bool,
        ig_rows: list[dict[str, Any]],
        fb_rows: list[dict[str, Any]],
        synced_at_str: str,
        dry_run: bool,
        summary: AnalyticsSummary,
    ) -> None:
        try:
            weekly_row_index: dict[str, int] = {}
            if tab_existed:
                for row_num, row_dict in self._google.read_table_rows(
                    WEEKLY_SUMMARY_TAB, WEEKLY_SUMMARY_HEADERS
                ):
                    s_key = str(row_dict.get("summary_key", "")).strip()
                    if s_key:
                        weekly_row_index[s_key] = row_num

            weekly_rows = WeeklySummaryAggregator.build_rows(
                ig_rows, fb_rows, synced_at_str
            )
            for w_row in weekly_rows:
                if dry_run:
                    logger.info(
                        "[DRY-RUN] Weekly summary upsert %s: %s",
                        w_row["summary_key"],
                        w_row,
                    )
                else:
                    self._google.upsert_table_row(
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
