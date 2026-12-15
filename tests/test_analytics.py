"""Unit tests for `scripts.ig_analytics`."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock

from scripts.common.config import (
    ACCOUNT_DAILY_TAB,
    ANALYTICS_TAB,
    FB_ANALYTICS_TAB,
    WEEKLY_SUMMARY_TAB,
)
from scripts.common.cross_platform import (
    build_cross_platform_summary_rows,
    extract_episode_ref,
)
from scripts.common.google_client import QueueItem
from scripts.common.meta_client import MetaAPIError
from scripts.ig_analytics import (
    IMAGE_CAROUSEL_METRICS,
    REELS_METRICS,
    STORY_METRICS,
    FacebookAnalyticsClient,
    build_weekly_summary_rows,
    calculate_rates,
    classify_evaluation_note,
    compute_follower_delta,
    merge_metric_value,
    run_analytics,
)


def _published_item(
    row_number: int,
    episode_id: str,
    media_type: str,
    ig_media_id: str,
    publish_at: str,
    *,
    fb_post_id: str = "",
) -> QueueItem:
    return QueueItem(
        row_number=row_number,
        episode_id=episode_id,
        grid_col="Kiri (1)" if media_type != "STORY" else "Story",
        media_type=media_type,
        book_title="Filosofi Teras",
        drive_folder_id="folder_1",
        files="a.png",
        cover_file="",
        caption="Caption",
        publish_at=publish_at,
        status="PUBLISHED",
        ig_media_id=ig_media_id,
        error_log="",
        notes="",
        fb_post_id=fb_post_id,
        fb_error_log="",
    )


class TestAnalyticsHelpers(unittest.TestCase):
    def test_metric_lists_never_use_impressions_or_plays(self) -> None:
        for metric_list in (IMAGE_CAROUSEL_METRICS, REELS_METRICS, STORY_METRICS):
            self.assertIn("views", metric_list)
            self.assertNotIn("impressions", metric_list)
            self.assertNotIn("plays", metric_list)

    def test_calculate_rates_handles_zero_and_none_safely(self) -> None:
        self.assertEqual(calculate_rates(0, 10, 2, 5, 1), (None, None, None))
        self.assertEqual(calculate_rates(None, 10, 2, 5, 1), (None, None, None))

        save_rate, share_rate, er = calculate_rates(1000, 40, 5, 60, 25)
        self.assertEqual(save_rate, 6.0)
        self.assertEqual(share_rate, 2.5)
        self.assertEqual(er, 13.0)

    def test_classify_evaluation_note(self) -> None:
        self.assertEqual(
            classify_evaluation_note(500, 6.0, 1.0, 8.0, 48.0, low_views_waiting=True),
            "LOW_VIEWS_WAITING",
        )
        self.assertEqual(
            classify_evaluation_note(500, 6.0, 1.0, 8.0, 12.0),
            "COLLECTING_DATA",
        )
        self.assertEqual(
            classify_evaluation_note(80, 6.0, 1.0, 8.0, 48.0),
            "COLLECTING_DATA",
        )
        self.assertEqual(
            classify_evaluation_note(1000, 5.2, 0.5, 6.0, 48.0),
            "TOP_PERFORMER",
        )
        self.assertEqual(
            classify_evaluation_note(1000, 2.0, 2.1, 4.5, 48.0),
            "TOP_PERFORMER",
        )
        self.assertEqual(
            classify_evaluation_note(1000, 2.0, 1.0, 4.2, 48.0),
            "SOLID",
        )
        self.assertEqual(
            classify_evaluation_note(500, 0.5, 0.2, 1.5, 48.0),
            "NEEDS_HOOK_IMPROVEMENT",
        )
        self.assertEqual(
            classify_evaluation_note(500, 1.5, 0.5, 2.8, 48.0),
            "AVERAGE",
        )

    def test_merge_metric_value_never_overwrites_with_zero_on_empty(self) -> None:
        self.assertEqual(merge_metric_value(None, 240), 240)
        self.assertEqual(merge_metric_value(None, ""), "")
        self.assertEqual(merge_metric_value(0, 240), 0)
        self.assertEqual(merge_metric_value(300, 240), 300)

    def test_compute_follower_delta(self) -> None:
        existing = {
            "2026-12-09": {"followers_count": 120},
            "2026-12-10": {"followers_count": 135},
        }
        self.assertEqual(compute_follower_delta(142, existing, "2026-12-11"), 7)
        self.assertEqual(compute_follower_delta(142, {}, "2026-12-11"), "")


class TestAnalyticsPipeline(unittest.TestCase):
    def test_story_expired_is_preserved_and_low_views_story_handled(self) -> None:
        now = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
        items = [
            _published_item(2, "EP01_STORY_OLD", "STORY", "st_old", "2026-12-09T10:00:00+07:00"),
            _published_item(3, "EP01_STORY_NEW", "STORY", "st_new", "2026-12-11T12:00:00+07:00"),
            _published_item(4, "EP01_CAROUSEL", "CAROUSEL", "car_1", "2026-12-08T18:00:00+07:00"),
            _published_item(5, "EP01_REELS", "REELS", "reel_1", "2026-12-09T18:00:00+07:00"),
        ]

        google = MagicMock()
        google.get_spreadsheet_metadata.return_value = {
            "tabs": ["ig_marjin_queue", ANALYTICS_TAB, ACCOUNT_DAILY_TAB]
        }
        google.read_queue.return_value = items
        google.read_table_rows.side_effect = [
            [
                (
                    2,
                    {
                        "ig_media_id": "st_old",
                        "episode_id": "EP01_STORY_OLD",
                        "media_type": "STORY",
                        "published_at": "2026-12-09T10:00:00+07:00",
                        "views": 180,
                        "reach": 150,
                    },
                ),
            ],
            [
                (
                    2,
                    {
                        "date_wib": "2026-12-10",
                        "followers_count": 85,
                    },
                )
            ],
        ]

        meta = MagicMock()
        meta.get_account_info.return_value = {
            "id": "ig_1",
            "username": "marjin.baca",
            "followers_count": 90,
            "media_count": 12,
        }
        meta.get_account_daily_insights.return_value = {
            "daily_reach": None,
            "daily_views": None,
            "profile_views": None,
        }

        def _media_details(media_id: str, *, is_story: bool = False):
            if media_id == "st_new":
                return {"permalink": "https://ig.com/s", "timestamp": "2026-12-11T05:00:00+0000"}
            if media_id == "car_1":
                return {
                    "like_count": 50,
                    "comments_count": 6,
                    "permalink": "https://ig.com/c",
                    "timestamp": "2026-12-08T11:00:00+0000",
                }
            return {
                "like_count": 80,
                "comments_count": 10,
                "permalink": "https://ig.com/r",
                "timestamp": "2026-12-09T11:00:00+0000",
            }

        def _media_insights(media_id: str, metrics: list[str]):
            if media_id == "st_new":
                raise MetaAPIError("Not enough viewers", code=10)
            if media_id == "car_1":
                return {
                    "views": 1200,
                    "reach": 900,
                    "saved": 54,
                    "shares": 18,
                    "total_interactions": 128,
                }
            if media_id == "reel_1" and "ig_reels_avg_watch_time" in metrics:
                raise MetaAPIError("Unsupported metric", code=100)
            return {
                "views": 2200,
                "reach": 1500,
                "saved": 40,
                "shares": 35,
                "total_interactions": 165,
            }

        meta.get_media_details.side_effect = _media_details
        meta.get_media_insights.side_effect = _media_insights

        summary = run_analytics(
            dry_run=False,
            feed_window_days=30,
            google_client=google,
            meta_client=meta,
            current_utc=now,
        )

        self.assertEqual(summary.stories_expired_preserved, 1)
        self.assertEqual(summary.stories_low_views, 1)
        self.assertEqual(summary.media_synced, 3)
        self.assertEqual(summary.media_errors, 0)
        self.assertTrue(summary.account_snapshot_synced)

        # Verify st_old was never queried or overwritten
        queried_ids = [call.args[0] for call in meta.get_media_details.call_args_list]
        self.assertNotIn("st_old", queried_ids)

        upserts = google.upsert_table_row.call_args_list
        by_key = {
            call.args[3].get("ig_media_id") or call.args[3].get("date_wib"): call.args[3]
            for call in upserts
        }
        self.assertEqual(by_key["st_new"]["evaluation_note"], "LOW_VIEWS_WAITING")
        self.assertEqual(by_key["car_1"]["evaluation_note"], "TOP_PERFORMER")
        self.assertEqual(by_key["reel_1"]["evaluation_note"], "TOP_PERFORMER")
        self.assertEqual(by_key["2026-12-11"]["followers_count"], 90)
        self.assertEqual(by_key["2026-12-11"]["follower_delta"], 5)
        self.assertEqual(by_key["2026-12-11"]["daily_reach"], "")

    def test_outside_30_day_window_feed_post_is_skipped(self) -> None:
        now = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
        items = [
            _published_item(2, "EP00_OLD", "IMAGE", "img_old", "2026-10-01T18:00:00+07:00"),
        ]
        google = MagicMock()
        google.get_spreadsheet_metadata.return_value = {
            "tabs": ["ig_marjin_queue", ANALYTICS_TAB, ACCOUNT_DAILY_TAB]
        }
        google.read_queue.return_value = items
        google.read_table_rows.side_effect = [
            [
                (
                    2,
                    {
                        "ig_media_id": "img_old",
                        "episode_id": "EP00_OLD",
                        "published_at": "2026-10-01T18:00:00+07:00",
                    },
                )
            ],
            [],
        ]
        meta = MagicMock()
        meta.get_account_info.return_value = {"followers_count": 50, "media_count": 5}
        meta.get_account_daily_insights.return_value = {
            "daily_reach": None,
            "daily_views": None,
        }

        summary = run_analytics(
            dry_run=False,
            feed_window_days=30,
            google_client=google,
            meta_client=meta,
            current_utc=now,
        )

        self.assertEqual(summary.feed_outside_window_skipped, 1)
        meta.get_media_details.assert_not_called()

    def test_facebook_analytics_client_details_and_insights(self) -> None:
        fb_client = FacebookAnalyticsClient("sys_tok", fb_page_id="156")
        fb_client._cached_page = ("156", "Marjin", "page_tok")

        def _resp(code: int, payload: dict) -> MagicMock:
            r = MagicMock()
            r.status_code = code
            r.ok = 200 <= code < 300
            r.content = b"{}"
            r.json.return_value = payload
            r.text = str(payload)
            return r

        fb_client.session.request = MagicMock(
            return_value=_resp(
                200,
                {
                    "permalink_url": "https://fb.com/post/1",
                    "created_time": "2026-12-12T05:00:00+0000",
                    "shares": {"count": 4},
                    "reactions": {"summary": {"total_count": 19}},
                    "comments": {"summary": {"total_count": 3}},
                },
            )
        )
        details = fb_client.get_post_details("156_1")
        self.assertEqual(details["reactions"], 19)
        self.assertEqual(details["comments"], 3)
        self.assertEqual(details["shares"], 4)

        fb_client.session.request = MagicMock(
            side_effect=[
                _resp(200, {"data": [{"name": "post_impressions_unique", "values": [{"value": 340}]}]}),
                _resp(400, {"error": {"message": "Unsupported", "code": 100}}),
                _resp(200, {"data": [{"name": "post_video_views", "values": [{"value": 520}]}]}),
            ]
        )
        insights = fb_client.get_post_insights("156_1", media_type="REELS")
        self.assertEqual(insights, {"reach": 340, "views": 520})

    def test_build_weekly_summary_rows_and_end_to_end_fb_sync(self) -> None:
        ig_rows = [
            {
                "episode_id": "EP01_CAROUSEL",
                "media_type": "CAROUSEL",
                "book_title": "The Psychology of Money",
                "published_at": "2026-12-12T12:00:00+07:00",
                "reach": 500,
                "views": 700,
                "save_rate_pct": 6.0,
                "share_rate_pct": 2.4,
                "er_by_reach_pct": 10.0,
                "evaluation_note": "TOP_PERFORMER",
            },
            {
                "episode_id": "EP01_REELS",
                "media_type": "REELS",
                "book_title": "The Psychology of Money",
                "published_at": "2026-12-14T18:30:00+07:00",
                "reach": 300,
                "views": 900,
                "save_rate_pct": 2.0,
                "share_rate_pct": 1.0,
                "er_by_reach_pct": 4.5,
                "evaluation_note": "SOLID",
            },
        ]
        fb_rows = [
            {"episode_id": "EP01_CAROUSEL", "reach": 120},
            {"episode_id": "EP01_REELS", "reach": 280},
        ]
        summary_rows = build_weekly_summary_rows(ig_rows, fb_rows, "2026-12-15T00:00:00+07:00")
        by_key = {row["summary_key"]: row for row in summary_rows}

        # 2026-12-12 is 2026-W50, 2026-12-14 is 2026-W51
        self.assertEqual(by_key["2026-W50|OVERALL|ALL"]["post_count"], 1)
        self.assertEqual(by_key["2026-W50|OVERALL|ALL"]["fb_total_reach"], 120.0)
        self.assertEqual(by_key["2026-W50|OVERALL|ALL"]["ai_recommendation"], "DOUBLE_DOWN_SAVE_HOOK")
        self.assertEqual(by_key["2026-W51|FORMAT|REELS"]["avg_ig_views"], 900.0)
        self.assertEqual(by_key["2026-W51|BOOK|The Psychology of Money"]["fb_total_reach"], 280.0)

    def test_run_analytics_syncs_fb_and_weekly_summary_with_error_isolation(self) -> None:
        now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
        items = [
            _published_item(
                2,
                "EP01_CAROUSEL",
                "CAROUSEL",
                "ig_car_1",
                "2026-12-12T12:00:00+07:00",
                fb_post_id="fb_car_1",
            ),
            _published_item(
                3,
                "EP01_SINGLE",
                "IMAGE",
                "ig_img_1",
                "2026-12-12T15:00:00+07:00",
                fb_post_id="fb_img_broken",
            ),
        ]
        google = MagicMock()
        google.get_spreadsheet_metadata.return_value = {
            "tabs": [
                "ig_marjin_queue",
                ANALYTICS_TAB,
                ACCOUNT_DAILY_TAB,
                FB_ANALYTICS_TAB,
                WEEKLY_SUMMARY_TAB,
            ]
        }
        google.read_queue.return_value = items
        google.read_table_rows.side_effect = [
            [],  # ig_marjin_analytics
            [],  # fb_marjin_analytics
            [],  # ig_account_daily
            [],  # weekly_insights_summary
        ]

        meta = MagicMock()
        meta.get_account_info.return_value = {"followers_count": 430, "media_count": 2}
        meta.get_account_daily_insights.return_value = {"daily_reach": 400, "daily_views": 650}
        meta.get_media_details.return_value = {
            "like_count": 30,
            "comments_count": 4,
            "permalink": "https://ig.com/p/1",
            "timestamp": "2026-12-12T05:00:00+0000",
        }
        meta.get_media_insights.return_value = {
            "views": 600,
            "reach": 400,
            "saved": 25,
            "shares": 10,
            "total_interactions": 69,
        }

        fb_client = MagicMock()
        fb_client.get_post_details.side_effect = [
            {
                "permalink": "https://fb.com/1",
                "created_time": "2026-12-12T05:05:00+0000",
                "reactions": 12,
                "comments": 2,
                "shares": 3,
            },
            MetaAPIError("FB post unavailable", code=100),
        ]
        fb_client.get_post_insights.return_value = {"reach": 200, "views": 250}

        summary = run_analytics(
            dry_run=False,
            google_client=google,
            meta_client=meta,
            fb_analytics_client=fb_client,
            enable_fb_analytics=True,
            current_utc=now,
        )

        self.assertEqual(summary.media_synced, 2)
        self.assertEqual(summary.media_errors, 0)
        self.assertEqual(summary.fb_media_synced, 1)
        self.assertEqual(summary.fb_errors, 1)
        self.assertGreaterEqual(summary.weekly_rows_synced, 3)
        self.assertGreaterEqual(summary.cross_platform_rows_synced, 3)


class TestCrossPlatformSummary(unittest.TestCase):
    def test_extract_episode_ref_normalizes_all_formats(self) -> None:
        self.assertEqual(extract_episode_ref("EP01_CAROUSEL"), "EP01")
        self.assertEqual(extract_episode_ref("ep02_reels"), "EP02")
        self.assertEqual(extract_episode_ref("EP03"), "EP03")
        self.assertEqual(extract_episode_ref(""), "")

    def test_build_cross_platform_summary_rows_aggregates_3_platforms(self) -> None:
        ig_rows = [
            {
                "ig_media_id": "ig_1",
                "episode_id": "EP01_CAROUSEL",
                "published_at": "2026-12-12T12:00:00+07:00",
                "reach": 500,
                "views": 700,
                "likes": 25,
                "comments": 5,
                "saved": 20,
                "shares": 10,
                "er_by_reach_pct": 12.0,
            },
            {
                "ig_media_id": "ig_2",
                "episode_id": "EP02_IMAGE",
                "published_at": "2026-12-12T18:00:00+07:00",
                "reach": 200,
                "views": 250,
                "likes": 8,
                "comments": 2,
                "saved": 0,
                "shares": 0,
                "er_by_reach_pct": 5.0,
            },
        ]
        fb_rows = [
            {
                "fb_post_id": "fb_1",
                "episode_id": "EP01_CAROUSEL",
                "published_at": "2026-12-12T12:05:00+07:00",
                "reach": 300,
                "views": 350,
                "reactions": 15,
                "comments": 3,
                "shares": 6,
                "er_by_reach_pct": 8.0,
            },
            {
                "fb_post_id": "fb_2",
                "episode_id": "EP02_IMAGE",
                "published_at": "2026-12-12T18:05:00+07:00",
                "reach": 100,
                "views": 120,
                "reactions": 4,
                "comments": 1,
                "shares": 0,
                "er_by_reach_pct": 5.0,
            },
        ]
        threads_rows = [
            {
                "threads_post_id": "th_1",
                "post_id": "TH_EP01_01",
                "episode_ref": "EP01",
                "published_at": "2026-12-12T19:00:00+07:00",
                "views": 400,
                "likes": 40,
                "replies": 10,
                "reposts": 6,
                "quotes": 4,
                "engagement_rate_pct": 15.0,
            }
        ]

        rows = build_cross_platform_summary_rows(
            ig_rows, fb_rows, threads_rows, "2026-12-15T00:00:00+07:00"
        )
        by_key = {r["summary_key"]: r for r in rows}

        # Weekly per-platform summaries (2026-12-12 is 2026-W50)
        ig_wk = by_key["WEEKLY_PLATFORM|2026-W50|IG"]
        self.assertEqual(ig_wk["posts_count"], 2)
        self.assertEqual(ig_wk["total_views_or_reach"], 700.0)
        self.assertEqual(ig_wk["total_interactions"], 70)
        self.assertEqual(ig_wk["avg_er_pct"], 8.5)
        self.assertEqual(ig_wk["winning_platform_or_top_post"], "EP01_CAROUSEL")

        th_wk = by_key["WEEKLY_PLATFORM|2026-W50|THREADS"]
        self.assertEqual(th_wk["posts_count"], 1)
        self.assertEqual(th_wk["total_views_or_reach"], 400.0)
        self.assertEqual(th_wk["total_interactions"], 60)
        self.assertEqual(th_wk["avg_er_pct"], 15.0)
        self.assertEqual(th_wk["winning_platform_or_top_post"], "TH_EP01_01")

        # Episode comparisons
        ep1 = by_key["EPISODE|EP01"]
        self.assertEqual(ep1["posts_count"], 3)
        self.assertEqual(ep1["total_views_or_reach"], 1200.0)
        self.assertEqual(ep1["total_interactions"], 144)
        self.assertEqual(ep1["ig_er_pct"], 12.0)
        self.assertEqual(ep1["fb_er_pct"], 8.0)
        self.assertEqual(ep1["threads_er_pct"], 15.0)
        self.assertEqual(ep1["winning_platform_or_top_post"], "THREADS")

        ep2 = by_key["EPISODE|EP02"]
        self.assertEqual(ep2["winning_platform_or_top_post"], "TIE:IG+FB")


if __name__ == "__main__":
    unittest.main()
