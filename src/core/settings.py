"""Runtime environment settings loader (zero-hardcoded credentials)."""

from __future__ import annotations

import os
from dataclasses import dataclass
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


def parse_bool_env(name: str, default: bool = True) -> bool:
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
    """Immutable runtime configuration loaded from `.env` and process environment."""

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
    """Load and validate environment settings from `.env` and process environment."""
    repo_root = Path(__file__).resolve().parents[2]
    dotenv_path = repo_root / ".env"
    if dotenv_path.exists():
        load_dotenv(dotenv_path=dotenv_path, override=False)
    else:
        load_dotenv(override=False)

    ig_user_id = os.getenv("IG_USER_ID", "").strip()
    meta_access_token = os.getenv("META_ACCESS_TOKEN", "").strip()
    meta_api_version = (
        os.getenv("META_GRAPH_API_VERSION", DEFAULT_META_API_VERSION).strip()
        or DEFAULT_META_API_VERSION
    )
    gdrive_sa = os.getenv("GDRIVE_SERVICE_ACCOUNT_JSON", "").strip()
    spreadsheet_id = (
        os.getenv("SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID).strip()
        or DEFAULT_SPREADSHEET_ID
    )

    github_token = (
        os.getenv("STAGING_GITHUB_TOKEN", "").strip()
        or os.getenv("GITHUB_TOKEN", "").strip()
    )
    github_repository = (
        os.getenv("STAGING_GITHUB_REPOSITORY", "").strip()
        or os.getenv("GITHUB_REPOSITORY", "").strip()
    )
    cdn_branch = (
        os.getenv("CDN_BRANCH", DEFAULT_CDN_BRANCH).strip() or DEFAULT_CDN_BRANCH
    )
    fb_page_id = os.getenv("FB_PAGE_ID", "").strip()
    enable_fb_crosspost = parse_bool_env("ENABLE_FB_CROSSPOST", default=True)
    fb_crosspost_stories = parse_bool_env("FB_CROSSPOST_STORIES", default=True)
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
