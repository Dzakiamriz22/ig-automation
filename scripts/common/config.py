"""Configuration, constants, datetime utilities, and logging setup for MARJIN IG automation."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

DEFAULT_SPREADSHEET_ID = ""
DEFAULT_META_API_VERSION = "v22.0"
DEFAULT_CDN_BRANCH = "cdn-temp"
DEFAULT_THREADS_API_BASE = "https://graph.threads.net/v1.0"
DEFAULT_THREADS_REFRESH_URL = "https://graph.threads.net/refresh_access_token"

MEDIA_TYPE_DEFAULT_FOLDER: dict[str, str] = {
    "CAROUSEL": os.getenv("GDRIVE_CAROUSEL_FOLDER_ID", "").strip(),
    "REELS": os.getenv("GDRIVE_REELS_FOLDER_ID", "").strip(),
    "IMAGE": os.getenv("GDRIVE_IMAGE_FOLDER_ID", "").strip(),
    "STORY": os.getenv("GDRIVE_STORY_FOLDER_ID", "").strip(),
}

FEED_MEDIA_TYPES: frozenset[str] = frozenset({"CAROUSEL", "REELS", "IMAGE"})
VALID_MEDIA_TYPES: frozenset[str] = frozenset({"CAROUSEL", "REELS", "IMAGE", "STORY"})
THREADS_VALID_MEDIA_TYPES: frozenset[str] = frozenset({"TEXT", "IMAGE", "CAROUSEL"})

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

REQUIRED_META_PERMISSIONS: tuple[str, ...] = (
    "instagram_basic",
    "instagram_content_publish",
    "instagram_manage_insights",
    "pages_show_list",
    "pages_read_engagement",
)

FB_REQUIRED_PERMISSION = "pages_manage_posts"

WIB = timezone(timedelta(hours=7), name="WIB")

_COMPACT_TZ_RE = re.compile(r"([+-]\d{2})(\d{2})$")


def now_utc() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def now_wib() -> datetime:
    """Return current timezone-aware WIB (UTC+7) datetime."""
    return datetime.now(WIB)


def format_wib_iso(dt: datetime) -> str:
    """Format a datetime as ISO-8601 WIB string (YYYY-MM-DDTHH:MM:SS+07:00)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=WIB)
    return dt.astimezone(WIB).replace(microsecond=0).isoformat()


def parse_iso_datetime(value: str) -> datetime:
    """Parse an ISO-8601 datetime string into a timezone-aware datetime.

    Compatible with Python 3.10: handles trailing 'Z' and compact '+0000'/'-0700'
    offsets returned by Meta Graph API. Naive timestamps are assumed WIB.
    """
    text = (value or "").strip()
    if not text:
        raise ValueError("Datetime string is empty.")

    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    else:
        text = _COMPACT_TZ_RE.sub(r"\1:\2", text)

    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=WIB)
    return parsed


def setup_logging(verbose: bool = False) -> None:
    """Configure root logger with consistent formatting."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        force=True,
    )


def _parse_bool_env(name: str, default: bool = True) -> bool:
    """Parse boolean environment variable supporting true/1/yes/on and false/0/no/off."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    return default


@dataclass(frozen=True)
class Settings:
    """Runtime configuration loaded from environment variables."""

    ig_user_id: str
    meta_access_token: str
    meta_api_version: str
    gdrive_service_account_json: str
    spreadsheet_id: str
    github_token: str
    github_repository: str
    cdn_branch: str
    fb_page_id: str = ""
    enable_fb_crosspost: bool = True
    fb_crosspost_stories: bool = True
    threads_user_id: str = ""
    threads_access_token: str = ""
    threads_api_base: str = DEFAULT_THREADS_API_BASE
    gh_secrets_token: str = ""


def load_settings(
    require_meta: bool = True,
    require_google: bool = True,
    require_staging: bool = False,
    require_threads: bool = False,
) -> Settings:
    """Load and validate environment settings from .env and process env."""
    repo_root = Path(__file__).resolve().parents[2]
    dotenv_path = repo_root / ".env"
    if dotenv_path.exists():
        load_dotenv(dotenv_path=dotenv_path, override=False)
    else:
        load_dotenv(override=False)

    ig_user_id = os.getenv("IG_USER_ID", "").strip()
    meta_access_token = os.getenv("META_ACCESS_TOKEN", "").strip()
    meta_api_version = os.getenv("META_GRAPH_API_VERSION", DEFAULT_META_API_VERSION).strip() or DEFAULT_META_API_VERSION
    gdrive_sa = os.getenv("GDRIVE_SERVICE_ACCOUNT_JSON", "").strip()
    spreadsheet_id = os.getenv("SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID).strip() or DEFAULT_SPREADSHEET_ID

    github_token = (
        os.getenv("STAGING_GITHUB_TOKEN", "").strip()
        or os.getenv("GITHUB_TOKEN", "").strip()
    )
    github_repository = (
        os.getenv("STAGING_GITHUB_REPOSITORY", "").strip()
        or os.getenv("GITHUB_REPOSITORY", "").strip()
    )
    cdn_branch = os.getenv("CDN_BRANCH", DEFAULT_CDN_BRANCH).strip() or DEFAULT_CDN_BRANCH
    fb_page_id = os.getenv("FB_PAGE_ID", "").strip()
    enable_fb_crosspost = _parse_bool_env("ENABLE_FB_CROSSPOST", default=True)
    fb_crosspost_stories = _parse_bool_env("FB_CROSSPOST_STORIES", default=True)
    threads_user_id = os.getenv("THREADS_USER_ID", "").strip()
    threads_access_token = os.getenv("THREADS_ACCESS_TOKEN", "").strip()
    threads_api_base = (
        os.getenv("THREADS_API_BASE", DEFAULT_THREADS_API_BASE).strip().rstrip("/")
        or DEFAULT_THREADS_API_BASE
    )
    gh_secrets_token = os.getenv("GH_SECRETS_TOKEN", "").strip()

    missing: list[str] = []
    if require_meta:
        if not ig_user_id:
            missing.append("IG_USER_ID")
        if not meta_access_token:
            missing.append("META_ACCESS_TOKEN")
    if require_threads:
        if not threads_user_id:
            missing.append("THREADS_USER_ID")
        if not threads_access_token:
            missing.append("THREADS_ACCESS_TOKEN")
    if require_google:
        if not gdrive_sa:
            missing.append("GDRIVE_SERVICE_ACCOUNT_JSON")
        if not spreadsheet_id:
            missing.append("SPREADSHEET_ID")
    if require_staging:
        if not github_token:
            missing.append("GITHUB_TOKEN (or STAGING_GITHUB_TOKEN)")
        if not github_repository:
            missing.append("GITHUB_REPOSITORY (or STAGING_GITHUB_REPOSITORY)")

    if missing:
        raise EnvironmentError(
            "Missing required environment variable(s): " + ", ".join(missing)
        )

    return Settings(
        ig_user_id=ig_user_id,
        meta_access_token=meta_access_token,
        meta_api_version=meta_api_version,
        gdrive_service_account_json=gdrive_sa,
        spreadsheet_id=spreadsheet_id,
        github_token=github_token,
        github_repository=github_repository,
        cdn_branch=cdn_branch,
        fb_page_id=fb_page_id,
        enable_fb_crosspost=enable_fb_crosspost,
        fb_crosspost_stories=fb_crosspost_stories,
        threads_user_id=threads_user_id,
        threads_access_token=threads_access_token,
        threads_api_base=threads_api_base,
        gh_secrets_token=gh_secrets_token,
    )
