"""Google Sheets tab names, header schemas, media enums, and API metric constants."""

from __future__ import annotations

# ----------------------------------------------------------------------
# Media Type Enums
# ----------------------------------------------------------------------
FEED_MEDIA_TYPES: frozenset[str] = frozenset({"CAROUSEL", "REELS", "IMAGE"})
VALID_MEDIA_TYPES: frozenset[str] = frozenset({"CAROUSEL", "REELS", "IMAGE", "STORY"})
THREADS_VALID_MEDIA_TYPES: frozenset[str] = frozenset({"TEXT", "IMAGE", "CAROUSEL"})

# ----------------------------------------------------------------------
# Google Sheets Tab Names
# ----------------------------------------------------------------------
QUEUE_TAB = "ig_marjin_queue"
ANALYTICS_TAB = "ig_marjin_analytics"
ACCOUNT_DAILY_TAB = "ig_account_daily"
FB_ANALYTICS_TAB = "fb_marjin_analytics"
WEEKLY_SUMMARY_TAB = "weekly_insights_summary"
THREADS_QUEUE_TAB = "threads_marjin_queue"
THREADS_ANALYTICS_TAB = "threads_marjin_analytics"
CROSS_PLATFORM_TAB = "cross_platform_summary"
CONFIG_TAB = "Config"
BACKLOG_TAB = "Book_Research_Backlog"

# ----------------------------------------------------------------------
# Google Sheets Column Headers
# ----------------------------------------------------------------------
QUEUE_HEADERS: list[str] = [
    "episode_id",
    "grid_col",
    "media_type",
    "book_title",
    "drive_folder_id",
    "files",
    "cover_file",
    "caption",
    "publish_at",
    "status",
    "ig_media_id",
    "error_log",
    "notes",
]

QUEUE_FB_HEADERS: list[str] = [
    "fb_post_id",
    "fb_error_log",
]

QUEUE_FULL_HEADERS: list[str] = QUEUE_HEADERS + QUEUE_FB_HEADERS

ANALYTICS_HEADERS: list[str] = [
    "ig_media_id",
    "episode_id",
    "media_type",
    "book_title",
    "published_at",
    "permalink",
    "views",
    "reach",
    "likes",
    "comments",
    "saved",
    "shares",
    "save_rate_pct",
    "share_rate_pct",
    "er_by_reach_pct",
    "evaluation_note",
    "last_synced_at",
]

ACCOUNT_DAILY_HEADERS: list[str] = [
    "date_wib",
    "followers_count",
    "follower_delta",
    "media_count",
    "daily_reach",
    "daily_views",
    "last_synced_at",
]

FB_ANALYTICS_HEADERS: list[str] = [
    "fb_post_id",
    "episode_id",
    "media_type",
    "book_title",
    "published_at",
    "permalink",
    "reach",
    "views",
    "reactions",
    "comments",
    "shares",
    "er_by_reach_pct",
    "last_synced_at",
]

WEEKLY_SUMMARY_HEADERS: list[str] = [
    "summary_key",
    "week_wib",
    "dimension",
    "label",
    "post_count",
    "avg_ig_reach",
    "avg_ig_views",
    "avg_save_rate_pct",
    "avg_share_rate_pct",
    "avg_er_by_reach_pct",
    "top_performer_count",
    "fb_total_reach",
    "ai_recommendation",
    "last_synced_at",
]

THREADS_QUEUE_HEADERS: list[str] = [
    "post_id",
    "episode_ref",
    "media_type",
    "drive_file_ids",
    "text",
    "topic_tag",
    "self_reply_text",
    "publish_at",
    "status",
    "threads_post_id",
    "threads_reply_id",
    "published_at",
    "error_log",
]

THREADS_ANALYTICS_HEADERS: list[str] = [
    "threads_post_id",
    "post_id",
    "episode_ref",
    "media_type",
    "topic_tag",
    "published_at",
    "permalink",
    "views",
    "likes",
    "replies",
    "reposts",
    "quotes",
    "engagement_rate_pct",
    "last_synced_at",
]

CROSS_PLATFORM_HEADERS: list[str] = [
    "summary_key",
    "record_type",
    "period_or_episode",
    "platform",
    "posts_count",
    "total_views_or_reach",
    "total_interactions",
    "avg_er_pct",
    "ig_er_pct",
    "fb_er_pct",
    "threads_er_pct",
    "winning_platform_or_top_post",
    "last_synced_at",
]

# ----------------------------------------------------------------------
# Permissions & Platform Insights Metric Sets (never uses impressions/plays)
# ----------------------------------------------------------------------
REQUIRED_META_PERMISSIONS: tuple[str, ...] = (
    "instagram_basic",
    "instagram_content_publish",
    "instagram_manage_insights",
    "pages_show_list",
    "pages_read_engagement",
)

FB_REQUIRED_PERMISSION = "pages_manage_posts"

IMAGE_CAROUSEL_METRICS: list[str] = [
    "views",
    "reach",
    "saved",
    "shares",
    "total_interactions",
]

REELS_METRICS: list[str] = [
    "views",
    "reach",
    "saved",
    "shares",
    "total_interactions",
    "ig_reels_avg_watch_time",
]

STORY_METRICS: list[str] = [
    "views",
    "reach",
    "replies",
    "shares",
    "navigation",
]

THREADS_INSIGHTS_METRICS: list[str] = [
    "views",
    "likes",
    "replies",
    "reposts",
    "quotes",
]
