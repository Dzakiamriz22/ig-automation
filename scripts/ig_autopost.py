"""Deterministic, idempotent Instagram auto-publisher for MARJIN (@marjin.baca)."""

from __future__ import annotations

import argparse
import json
import logging
import random
import re
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common.config import (
    DEFAULT_META_API_VERSION,
    FEED_MEDIA_TYPES,
    MEDIA_TYPE_DEFAULT_FOLDER,
    VALID_MEDIA_TYPES,
    format_wib_iso,
    load_settings,
    now_utc,
    now_wib,
    parse_iso_datetime,
    setup_logging,
)
from scripts.common.google_client import GoogleWorkspaceClient, QueueItem
from scripts.common.media_staging import (
    GitHubCdnStager,
    convert_image_to_jpeg,
    validate_video_file,
)
from scripts.common.meta_client import (
    TRANSIENT_HTTP_STATUSES,
    TRANSIENT_META_ERROR_CODES,
    MetaAPIError,
    MetaGraphClient,
)

logger = logging.getLogger("ig_autopost")

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_segment(value: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", value.strip())
    return cleaned.strip("._") or "asset"


def sort_queue_chronologically(
    items: list[QueueItem],
) -> tuple[list[tuple[QueueItem, datetime]], list[QueueItem]]:
    """Sort queue items chronologically by `publish_at` (tie-break by row_number).

    Returns `(sorted_valid_items, invalid_publish_at_items)`.
    """
    valid: list[tuple[QueueItem, datetime]] = []
    invalid: list[QueueItem] = []

    for item in items:
        if not item.publish_at:
            invalid.append(item)
            continue
        try:
            dt = parse_iso_datetime(item.publish_at)
            valid.append((item, dt))
        except ValueError:
            invalid.append(item)

    valid.sort(key=lambda pair: (pair[1], pair[0].row_number))
    return valid, invalid


def validate_queue_item(item: QueueItem) -> None:
    """Validate mandatory fields for a queue item before downloading or publishing."""
    if item.media_type not in VALID_MEDIA_TYPES:
        raise ValueError(
            f"Unsupported media_type '{item.media_type}' on episode '{item.episode_id}'."
        )

    files = item.file_list
    if not files:
        raise ValueError(f"Column 'files' is empty on episode '{item.episode_id}'.")

    if item.media_type == "CAROUSEL":
        if not (2 <= len(files) <= 10):
            raise ValueError(
                f"CAROUSEL '{item.episode_id}' requires 2 to 10 slides, got {len(files)}."
            )
    elif item.media_type == "REELS":
        if len(files) != 1:
            raise ValueError(
                f"REELS '{item.episode_id}' requires exactly 1 video file, got {len(files)}."
            )
        if not item.cover_file.strip():
            raise ValueError(
                f"REELS '{item.episode_id}' is missing mandatory 'cover_file' (4:5 espresso cover)."
            )
    elif item.media_type in {"IMAGE", "STORY"}:
        if len(files) != 1:
            raise ValueError(
                f"{item.media_type} '{item.episode_id}' requires exactly 1 file, got {len(files)}."
            )


def resolve_drive_folder_id(item: QueueItem) -> str:
    """Resolve Google Drive folder ID, falling back to the media type's default folder."""
    if item.drive_folder_id.strip():
        return item.drive_folder_id.strip()
    default_id = MEDIA_TYPE_DEFAULT_FOLDER.get(item.media_type, "")
    if not default_id:
        raise ValueError(
            f"No drive_folder_id specified and no default folder for '{item.media_type}'."
        )
    logger.warning(
        "Row %d (%s) missing drive_folder_id; using default folder %s for %s.",
        item.row_number,
        item.episode_id,
        default_id,
        item.media_type,
    )
    return default_id


def _prepare_local_assets(
    item: QueueItem,
    google_client: GoogleWorkspaceClient,
    work_dir: Path,
) -> dict[str, Any]:
    """Download Drive files for an item and convert all images to RGB JPEG (quality=92)."""
    folder_id = resolve_drive_folder_id(item)
    raw_dir = work_dir / "raw"
    staged_dir = work_dir / "prepared"
    raw_dir.mkdir(parents=True, exist_ok=True)
    staged_dir.mkdir(parents=True, exist_ok=True)

    prepared_files: list[dict[str, Any]] = []

    if item.media_type == "REELS":
        video_name = item.file_list[0]
        video_meta = google_client.find_drive_file(folder_id, video_name)
        raw_video_path = raw_dir / video_name
        google_client.download_drive_file(video_meta["id"], raw_video_path)
        video_info = validate_video_file(raw_video_path)

        cover_name = item.cover_file.strip()
        cover_meta = google_client.find_drive_file(folder_id, cover_name)
        raw_cover_path = raw_dir / cover_name
        google_client.download_drive_file(cover_meta["id"], raw_cover_path)
        jpeg_cover_name = f"{Path(cover_name).stem}.jpg"
        cover_info = convert_image_to_jpeg(
            raw_cover_path,
            staged_dir / jpeg_cover_name,
            quality=92,
        )

        return {
            "media_type": "REELS",
            "video": {"path": raw_video_path, "remote_name": _sanitize_segment(video_name), **video_info},
            "cover": {"path": cover_info["path"], "remote_name": _sanitize_segment(jpeg_cover_name), **cover_info},
        }

    for idx, filename in enumerate(item.file_list, start=1):
        drive_meta = google_client.find_drive_file(folder_id, filename)
        raw_path = raw_dir / f"{idx:02d}_{filename}"
        google_client.download_drive_file(drive_meta["id"], raw_path)

        jpeg_name = f"{idx:02d}_{_sanitize_segment(Path(filename).stem)}.jpg"
        jpeg_info = convert_image_to_jpeg(
            raw_path,
            staged_dir / jpeg_name,
            quality=92,
        )
        prepared_files.append(
            {
                "source_name": filename,
                "remote_name": jpeg_name,
                **jpeg_info,
            }
        )

    return {
        "media_type": item.media_type,
        "images": prepared_files,
    }


def _build_dry_run_payload(
    item: QueueItem,
    prepared: dict[str, Any],
    cdn_branch: str,
    github_repo: str,
    *,
    enable_fb_crosspost: bool = True,
    fb_crosspost_stories: bool = True,
    fb_page_id: str = "",
) -> dict[str, Any]:
    """Construct simulated cdn-temp URLs and IG + FB Graph API payloads for dry-run."""
    repo = github_repo or "owner/repo"
    prefix = f"staging/{_sanitize_segment(item.episode_id)}_dryrun"
    page_target = fb_page_id or "<auto-detected-fb-page-id>"

    def sim_url(name: str) -> str:
        return f"https://raw.githubusercontent.com/{repo}/{cdn_branch}/{prefix}/{name}"

    if item.media_type == "IMAGE":
        img = prepared["images"][0]
        img_url = sim_url(img["remote_name"])
        payload: dict[str, Any] = {
            "container_payload": {
                "image_url": img_url,
                "caption": item.caption,
            },
            "image_meta": {"width": img["width"], "height": img["height"], "size_bytes": img["size_bytes"]},
        }
        if enable_fb_crosspost:
            payload["facebook_crosspost_preview"] = {
                "endpoint": f"POST /{page_target}/photos",
                "payload": {"url": img_url, "message": item.caption, "published": "true"},
            }
        return payload

    if item.media_type == "STORY":
        img = prepared["images"][0]
        img_url = sim_url(img["remote_name"])
        payload = {
            "container_payload": {
                "media_type": "STORIES",
                "image_url": img_url,
            },
            "image_meta": {"width": img["width"], "height": img["height"], "size_bytes": img["size_bytes"]},
        }
        if enable_fb_crosspost and fb_crosspost_stories:
            payload["facebook_crosspost_preview"] = {
                "step_1": {
                    "endpoint": f"POST /{page_target}/photos",
                    "payload": {"url": img_url, "published": "false"},
                },
                "step_2": {
                    "endpoint": f"POST /{page_target}/photo_stories",
                    "payload": {"photo_id": "<photo_id>"},
                },
            }
        elif enable_fb_crosspost:
            payload["facebook_crosspost_preview"] = {"skipped": "FB_CROSSPOST_STORIES=false"}
        return payload

    if item.media_type == "CAROUSEL":
        urls = [sim_url(img["remote_name"]) for img in prepared["images"]]
        children = [{"is_carousel_item": "true", "image_url": u} for u in urls]
        payload = {
            "child_containers": children,
            "parent_payload": {
                "media_type": "CAROUSEL",
                "children": "<child_ids>",
                "caption": item.caption,
            },
        }
        if enable_fb_crosspost:
            payload["facebook_crosspost_preview"] = {
                "step_1_unpublished_photos": [
                    {"endpoint": f"POST /{page_target}/photos", "url": u, "published": "false"}
                    for u in urls
                ],
                "step_2_feed_album": {
                    "endpoint": f"POST /{page_target}/feed",
                    "message": item.caption,
                    "attached_media": [{"media_fbid": f"<fbid_{i}>"} for i in range(1, len(urls) + 1)],
                },
            }
        return payload

    if item.media_type == "REELS":
        video_url = sim_url(prepared["video"]["remote_name"])
        cover_url = sim_url(prepared["cover"]["remote_name"])
        payload = {
            "container_payload": {
                "media_type": "REELS",
                "video_url": video_url,
                "cover_url": cover_url,
                "caption": item.caption,
                "share_to_feed": "true",
            },
            "video_size_bytes": prepared["video"]["size_bytes"],
            "cover_meta": {
                "width": prepared["cover"]["width"],
                "height": prepared["cover"]["height"],
                "size_bytes": prepared["cover"]["size_bytes"],
            },
        }
        if enable_fb_crosspost:
            payload["facebook_crosspost_preview"] = {
                "primary": {
                    "start": f"POST /{page_target}/video_reels (upload_phase=start)",
                    "upload": f"POST <rupload_url> (file_url={video_url})",
                    "finish": f"POST /{page_target}/video_reels (upload_phase=finish, video_state=PUBLISHED)",
                },
                "fallback": {
                    "endpoint": f"POST /{page_target}/videos",
                    "payload": {"file_url": video_url, "description": item.caption},
                },
            }
        return payload

    raise ValueError(f"Unsupported media_type: {item.media_type}")


class FacebookPagePublisher:
    """Publish staged JPEG/MP4 assets to a Facebook Page using a dynamic Page Access Token."""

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
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: int = 120,
    ) -> dict[str, Any]:
        """Execute a Graph/rupload request with exponential backoff for transient errors."""
        for attempt in range(self.max_retries):
            try:
                resp = self.session.request(
                    method=method.upper(),
                    url=url,
                    headers=headers,
                    params=params,
                    data=data,
                    json=json_body,
                    timeout=timeout,
                )
            except requests.RequestException as exc:
                if attempt < self.max_retries - 1:
                    delay = (2 ** (attempt + 1)) + random.uniform(0.1, 0.8)
                    logger.warning(
                        "Network error calling Facebook %s %s (%s); retrying in %.1fs...",
                        method,
                        url,
                        exc,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise MetaAPIError(f"Network error calling Facebook API: {exc}") from exc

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
                logger.warning(
                    "Transient Facebook API error (%s); retrying in %.1fs...",
                    api_err,
                    delay,
                )
                time.sleep(delay)
                continue

            raise api_err

        raise MetaAPIError("Exhausted Facebook API retries unexpectedly.")

    def resolve_page_credentials(self) -> tuple[str, str, str]:
        """Fetch `(page_id, page_name, page_access_token)` dynamically via `/me/accounts`."""
        if self._cached_page is not None:
            return self._cached_page

        resp = self._request(
            "GET",
            f"{self.base_url}/me/accounts",
            headers={"Authorization": f"Bearer {self.meta_access_token}"},
            params={"fields": "id,name,access_token"},
            timeout=60,
        )
        pages = resp.get("data", [])
        if not isinstance(pages, list) or not pages:
            raise MetaAPIError("No Facebook Pages returned by /me/accounts for this token.")

        chosen: dict[str, Any] | None = None
        if self.fb_page_id:
            for page in pages:
                if str(page.get("id", "")).strip() == self.fb_page_id:
                    chosen = page
                    break
            if chosen is None:
                available = [f"{p.get('name')} ({p.get('id')})" for p in pages]
                raise MetaAPIError(
                    f"Configured FB_PAGE_ID '{self.fb_page_id}' not found in /me/accounts: {available}"
                )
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
            raise MetaAPIError(
                f"Facebook Page '{page_name or page_id}' did not return a Page Access Token."
            )

        self._cached_page = (page_id, page_name, page_token)
        return self._cached_page

    def publish_image(self, image_url: str, caption: str) -> str:
        """Publish a single photo post to Facebook Page."""
        page_id, _, page_token = self.resolve_page_credentials()
        data: dict[str, Any] = {"url": image_url, "published": "true"}
        if caption:
            data["message"] = caption
        resp = self._request(
            "POST",
            f"{self.base_url}/{page_id}/photos",
            headers={"Authorization": f"Bearer {page_token}"},
            data=data,
        )
        return str(resp.get("post_id") or resp.get("id"))

    def publish_carousel(self, image_urls: list[str], caption: str) -> str:
        """Publish a multi-photo album post to Facebook Page (`attached_media`)."""
        page_id, _, page_token = self.resolve_page_credentials()
        headers = {"Authorization": f"Bearer {page_token}"}
        attached_media: list[dict[str, str]] = []

        for idx, url in enumerate(image_urls, start=1):
            photo_resp = self._request(
                "POST",
                f"{self.base_url}/{page_id}/photos",
                headers=headers,
                data={"url": url, "published": "false"},
            )
            fbid = str(photo_resp["id"])
            attached_media.append({"media_fbid": fbid})
            logger.debug("Facebook unpublished slide %d/%d -> media_fbid=%s", idx, len(image_urls), fbid)

        feed_body: dict[str, Any] = {"attached_media": attached_media}
        if caption:
            feed_body["message"] = caption
        feed_resp = self._request(
            "POST",
            f"{self.base_url}/{page_id}/feed",
            headers=headers,
            json_body=feed_body,
        )
        return str(feed_resp["id"])

    def publish_reels(self, video_url: str, caption: str) -> str:
        """Publish Reels via Page Reels API (`video_reels`), falling back to `/videos`."""
        page_id, _, page_token = self.resolve_page_credentials()
        headers = {"Authorization": f"Bearer {page_token}"}

        try:
            start_resp = self._request(
                "POST",
                f"{self.base_url}/{page_id}/video_reels",
                headers=headers,
                data={"upload_phase": "start"},
            )
            video_id = str(start_resp["video_id"])
            upload_url = str(
                start_resp.get("upload_url")
                or f"https://rupload.facebook.com/video-upload/{self.api_version}/{video_id}"
            )

            self._request(
                "POST",
                upload_url,
                headers={
                    "Authorization": f"OAuth {page_token}",
                    "file_url": video_url,
                },
                timeout=300,
            )

            finish_data: dict[str, Any] = {
                "upload_phase": "finish",
                "video_id": video_id,
                "video_state": "PUBLISHED",
            }
            if caption:
                finish_data["description"] = caption
            finish_resp = self._request(
                "POST",
                f"{self.base_url}/{page_id}/video_reels",
                headers=headers,
                data=finish_data,
                timeout=120,
            )
            return str(finish_resp.get("post_id") or finish_resp.get("id") or video_id)

        except (MetaAPIError, KeyError) as exc:
            logger.warning(
                "Facebook /video_reels failed (%s); falling back to /%s/videos...",
                exc,
                page_id,
            )
            fallback_data: dict[str, Any] = {"file_url": video_url}
            if caption:
                fallback_data["description"] = caption
            fallback_resp = self._request(
                "POST",
                f"{self.base_url}/{page_id}/videos",
                headers=headers,
                data=fallback_data,
                timeout=300,
            )
            return str(fallback_resp.get("post_id") or fallback_resp["id"])

    def publish_story(self, image_url: str) -> str:
        """Publish a photo Story to Facebook Page (`photo_stories`)."""
        page_id, _, page_token = self.resolve_page_credentials()
        headers = {"Authorization": f"Bearer {page_token}"}
        photo_resp = self._request(
            "POST",
            f"{self.base_url}/{page_id}/photos",
            headers=headers,
            data={"url": image_url, "published": "false"},
        )
        photo_id = str(photo_resp["id"])
        story_resp = self._request(
            "POST",
            f"{self.base_url}/{page_id}/photo_stories",
            headers=headers,
            data={"photo_id": photo_id},
        )
        return str(story_resp.get("post_id") or story_resp.get("id") or photo_id)

    def crosspost(
        self,
        media_type: str,
        staged_urls: dict[str, Any],
        caption: str,
    ) -> str:
        """Dispatch Facebook Page cross-post for a staged media item."""
        if media_type == "IMAGE":
            return self.publish_image(staged_urls["images"][0], caption)
        if media_type == "CAROUSEL":
            return self.publish_carousel(staged_urls["images"], caption)
        if media_type == "REELS":
            return self.publish_reels(staged_urls["video_url"], caption)
        if media_type == "STORY":
            return self.publish_story(staged_urls["images"][0])
        raise ValueError(f"Unsupported media_type for Facebook crosspost: {media_type}")


def _stage_prepared_assets(
    item: QueueItem,
    prepared: dict[str, Any],
    stager: GitHubCdnStager,
    run_id: str,
) -> dict[str, Any]:
    """Stage local JPEG/MP4 assets to `cdn-temp` and return their raw HTTPS URLs."""
    prefix = f"staging/{_sanitize_segment(item.episode_id)}_{run_id}"

    if item.media_type in {"IMAGE", "STORY", "CAROUSEL"}:
        urls = [
            stager.stage_file(img["path"], f"{prefix}/{img['remote_name']}").raw_url
            for img in prepared["images"]
        ]
        return {"media_type": item.media_type, "images": urls}

    if item.media_type == "REELS":
        video_info = prepared["video"]
        cover_info = prepared["cover"]
        staged_video = stager.stage_file(
            video_info["path"], f"{prefix}/{video_info['remote_name']}"
        )
        staged_cover = stager.stage_file(
            cover_info["path"], f"{prefix}/{cover_info['remote_name']}"
        )
        return {
            "media_type": "REELS",
            "video_url": staged_video.raw_url,
            "cover_url": staged_cover.raw_url,
        }

    raise ValueError(f"Unsupported media_type: {item.media_type}")


def _publish_staged_to_instagram(
    item: QueueItem,
    staged_urls: dict[str, Any],
    meta_client: MetaGraphClient,
) -> str:
    """Create, poll, and publish Instagram Graph API media containers from staged URLs."""
    if item.media_type == "IMAGE":
        creation_id = meta_client.create_image_container(
            image_url=staged_urls["images"][0],
            caption=item.caption,
            is_carousel_item=False,
        )
        meta_client.wait_for_container(creation_id, poll_interval=4.0, timeout=120.0)
        return meta_client.publish_container(creation_id)

    if item.media_type == "STORY":
        creation_id = meta_client.create_story_container(image_url=staged_urls["images"][0])
        meta_client.wait_for_container(creation_id, poll_interval=4.0, timeout=120.0)
        return meta_client.publish_container(creation_id)

    if item.media_type == "CAROUSEL":
        child_ids: list[str] = []
        image_urls = staged_urls["images"]
        for idx, img_url in enumerate(image_urls, start=1):
            child_id = meta_client.create_image_container(
                image_url=img_url,
                caption=None,
                is_carousel_item=True,
            )
            meta_client.wait_for_container(child_id, poll_interval=4.0, timeout=120.0)
            logger.info(
                "Carousel '%s' slide %d/%d ready (child_id=%s).",
                item.episode_id,
                idx,
                len(image_urls),
                child_id,
            )
            child_ids.append(child_id)

        parent_id = meta_client.create_carousel_container(
            children_ids=child_ids,
            caption=item.caption,
        )
        meta_client.wait_for_container(parent_id, poll_interval=5.0, timeout=180.0)
        return meta_client.publish_container(parent_id)

    if item.media_type == "REELS":
        creation_id = meta_client.create_reels_container(
            video_url=staged_urls["video_url"],
            cover_url=staged_urls["cover_url"],
            caption=item.caption,
            share_to_feed=True,
        )
        meta_client.wait_for_container(creation_id, poll_interval=8.0, timeout=300.0)
        return meta_client.publish_container(creation_id)

    raise ValueError(f"Unsupported media_type: {item.media_type}")


@dataclass
class RunSummary:
    """Summary counters for an autopost execution."""

    total_rows: int = 0
    eligible_rows: int = 0
    published: int = 0
    dry_run_validated: int = 0
    grid_blocked: int = 0
    errors: int = 0
    fb_published: int = 0
    fb_skipped: int = 0
    fb_errors: int = 0
    orphans_cleaned: int = 0


def run_autopost(
    *,
    dry_run: bool = False,
    ignore_schedule: bool = False,
    orphan_max_age_hours: float = 2.0,
    google_client: GoogleWorkspaceClient | None = None,
    meta_client: MetaGraphClient | None = None,
    stager: GitHubCdnStager | None = None,
    fb_publisher: FacebookPagePublisher | None = None,
    enable_fb_crosspost: bool | None = None,
    fb_crosspost_stories: bool | None = None,
    current_utc: datetime | None = None,
) -> RunSummary:
    """Execute the deterministic, grid-safe MARJIN auto-publish pipeline (+ FB cross-post)."""
    if ignore_schedule and not dry_run:
        raise ValueError("--ignore-schedule can only be used together with --dry-run.")

    settings = None
    if google_client is None or (not dry_run and (meta_client is None or stager is None)):
        settings = load_settings(
            require_meta=not dry_run,
            require_google=True,
            require_staging=not dry_run,
        )

    if enable_fb_crosspost is not None:
        fb_enabled = enable_fb_crosspost
    elif settings is not None:
        fb_enabled = settings.enable_fb_crosspost
    else:
        fb_enabled = fb_publisher is not None

    if fb_crosspost_stories is not None:
        fb_stories_enabled = fb_crosspost_stories
    elif settings is not None:
        fb_stories_enabled = settings.fb_crosspost_stories
    else:
        fb_stories_enabled = True

    if google_client is None:
        assert settings is not None
        google_client = GoogleWorkspaceClient(
            settings.gdrive_service_account_json,
            settings.spreadsheet_id,
        )

    if not dry_run:
        if meta_client is None:
            assert settings is not None
            meta_client = MetaGraphClient(
                ig_user_id=settings.ig_user_id,
                access_token=settings.meta_access_token,
                api_version=settings.meta_api_version,
            )
        if stager is None:
            assert settings is not None
            stager = GitHubCdnStager(
                token=settings.github_token,
                repository=settings.github_repository,
                branch=settings.cdn_branch,
            )
        if fb_enabled and fb_publisher is None:
            assert settings is not None
            fb_publisher = FacebookPagePublisher(
                meta_access_token=settings.meta_access_token,
                fb_page_id=settings.fb_page_id,
                api_version=settings.meta_api_version,
            )

    if not dry_run and fb_enabled:
        google_client.ensure_queue_fb_headers()

    now = current_utc or now_utc()
    summary = RunSummary()

    if not dry_run and stager is not None:
        try:
            orphan_res = stager.cleanup_orphan_files(
                max_age_hours=orphan_max_age_hours,
                current_utc=now,
            )
            if isinstance(orphan_res, tuple) and len(orphan_res) == 2:
                cleaned_count, orphan_errors = orphan_res
                if isinstance(cleaned_count, int):
                    summary.orphans_cleaned = cleaned_count
                if orphan_errors:
                    logger.warning(
                        "Orphan sweep completed with %d warning(s).",
                        len(orphan_errors),
                    )
        except Exception as exc:
            logger.warning("Orphan sweep on cdn-temp skipped due to error: %s", exc)

    all_items = google_client.read_queue()
    summary.total_rows = len(all_items)

    sorted_items, invalid_items = sort_queue_chronologically(all_items)
    for bad in invalid_items:
        logger.warning(
            "Skipping row %d (%s): invalid or missing publish_at '%s'.",
            bad.row_number,
            bad.episode_id,
            bad.publish_at,
        )

    feed_blocked = False
    blocking_reason = ""
    run_id = uuid.uuid4().hex[:8]

    for item, scheduled_dt in sorted_items:
        is_feed = item.media_type in FEED_MEDIA_TYPES

        # Existing ERROR on an earlier Feed post halts all subsequent Feed posts
        # to protect the 3-column grid (Light - Espresso Dark - Light).
        if is_feed and item.status == "ERROR":
            if not feed_blocked:
                feed_blocked = True
                blocking_reason = (
                    f"Existing Feed ERROR at row {item.row_number} ({item.episode_id}, "
                    f"publish_at={item.publish_at})"
                )
                logger.warning("Grid integrity guard triggered: %s", blocking_reason)
            continue

        # Idempotency & schedule gate
        if item.status != "READY":
            continue
        if item.ig_media_id.strip():
            logger.info(
                "Skipping row %d (%s): already has ig_media_id=%s.",
                item.row_number,
                item.episode_id,
                item.ig_media_id,
            )
            continue
        if not (dry_run and ignore_schedule) and scheduled_dt > now:
            logger.debug(
                "Skipping row %d (%s): scheduled for %s (future).",
                item.row_number,
                item.episode_id,
                item.publish_at,
            )
            continue

        summary.eligible_rows += 1

        if is_feed and feed_blocked:
            summary.grid_blocked += 1
            logger.warning(
                "GRID PROTECTION: Skipping Feed row %d (%s, %s) because %s. "
                "Fix the failed Feed item and reset its status to READY to resume.",
                item.row_number,
                item.episode_id,
                item.media_type,
                blocking_reason,
            )
            continue

        logger.info(
            "Processing row %d | episode=%s | type=%s | scheduled=%s | dry_run=%s",
            item.row_number,
            item.episode_id,
            item.media_type,
            item.publish_at,
            dry_run,
        )

        with tempfile.TemporaryDirectory(prefix=f"marjin_{item.episode_id}_") as tmp_str:
            tmp_dir = Path(tmp_str)
            try:
                validate_queue_item(item)
                prepared = _prepare_local_assets(item, google_client, tmp_dir)

                if dry_run:
                    cdn_branch = settings.cdn_branch if settings else "cdn-temp"
                    github_repo = settings.github_repository if settings else ""
                    fb_page_id = settings.fb_page_id if settings else ""
                    preview = _build_dry_run_payload(
                        item,
                        prepared,
                        cdn_branch,
                        github_repo,
                        enable_fb_crosspost=fb_enabled,
                        fb_crosspost_stories=fb_stories_enabled,
                        fb_page_id=fb_page_id,
                    )
                    logger.info(
                        "[DRY-RUN] Validated %s (%s). Payload preview:\n%s",
                        item.episode_id,
                        item.media_type,
                        json.dumps(preview, indent=2, ensure_ascii=False),
                    )
                    summary.dry_run_validated += 1
                    continue

                assert meta_client is not None and stager is not None
                staged_urls = _stage_prepared_assets(
                    item=item,
                    prepared=prepared,
                    stager=stager,
                    run_id=run_id,
                )
                ig_media_id = _publish_staged_to_instagram(
                    item=item,
                    staged_urls=staged_urls,
                    meta_client=meta_client,
                )
                google_client.update_queue_row(
                    row_number=item.row_number,
                    status="PUBLISHED",
                    ig_media_id=ig_media_id,
                    error_log="",
                )
                logger.info(
                    "Published row %d (%s) -> ig_media_id=%s",
                    item.row_number,
                    item.episode_id,
                    ig_media_id,
                )
                summary.published += 1

                # Isolated Facebook Page cross-post (reuses staged cdn-temp URLs before cleanup)
                if fb_enabled and fb_publisher is not None:
                    if item.fb_post_id.strip():
                        logger.info(
                            "Skipping Facebook cross-post for row %d (%s): already has fb_post_id=%s.",
                            item.row_number,
                            item.episode_id,
                            item.fb_post_id,
                        )
                        summary.fb_skipped += 1
                    elif item.media_type == "STORY" and not fb_stories_enabled:
                        logger.info(
                            "Skipping Facebook Story cross-post for row %d (%s): FB_CROSSPOST_STORIES=false.",
                            item.row_number,
                            item.episode_id,
                        )
                        summary.fb_skipped += 1
                    else:
                        try:
                            fb_post_id = fb_publisher.crosspost(
                                media_type=item.media_type,
                                staged_urls=staged_urls,
                                caption=item.caption,
                            )
                            google_client.update_queue_fb_row(
                                row_number=item.row_number,
                                fb_post_id=fb_post_id,
                                fb_error_log="",
                            )
                            logger.info(
                                "Cross-posted row %d (%s) to Facebook Page -> fb_post_id=%s",
                                item.row_number,
                                item.episode_id,
                                fb_post_id,
                            )
                            summary.fb_published += 1
                        except Exception as fb_exc:
                            summary.fb_errors += 1
                            fb_err_text = f"[{format_wib_iso(now_wib())}] {type(fb_exc).__name__}: {fb_exc}"
                            logger.error(
                                "Facebook cross-post failed on row %d (%s); IG remains PUBLISHED: %s",
                                item.row_number,
                                item.episode_id,
                                fb_exc,
                            )
                            try:
                                google_client.update_queue_fb_row(
                                    row_number=item.row_number,
                                    fb_post_id="",
                                    fb_error_log=fb_err_text,
                                )
                            except Exception as fb_sheet_exc:
                                logger.error(
                                    "Failed to write fb_error_log back to Sheet row %d: %s",
                                    item.row_number,
                                    fb_sheet_exc,
                                )

            except Exception as exc:
                summary.errors += 1
                err_text = f"[{format_wib_iso(now_wib())}] {type(exc).__name__}: {exc}"
                logger.exception(
                    "Failed processing row %d (%s): %s",
                    item.row_number,
                    item.episode_id,
                    exc,
                )

                if not dry_run:
                    try:
                        google_client.update_queue_row(
                            row_number=item.row_number,
                            status="ERROR",
                            ig_media_id="",
                            error_log=err_text,
                        )
                    except Exception as sheet_exc:
                        logger.error(
                            "Failed to write ERROR back to Sheet row %d: %s",
                            item.row_number,
                            sheet_exc,
                        )

                if is_feed:
                    feed_blocked = True
                    blocking_reason = (
                        f"Feed publish failed at row {item.row_number} ({item.episode_id}): {exc}"
                    )
                    logger.warning(
                        "Halting remaining Feed posts to preserve 3-column grid integrity."
                    )
            finally:
                if not dry_run and stager is not None:
                    cleanup_errors = stager.cleanup_all()
                    if cleanup_errors:
                        logger.error(
                            "Completed staging cleanup with %d warning(s).",
                            len(cleanup_errors),
                        )

    logger.info(
        "Autopost finished | total=%d eligible=%d published=%d dry_run_ok=%d "
        "grid_blocked=%d errors=%d | fb_published=%d fb_skipped=%d fb_errors=%d "
        "| orphans_cleaned=%d",
        summary.total_rows,
        summary.eligible_rows,
        summary.published,
        summary.dry_run_validated,
        summary.grid_blocked,
        summary.errors,
        summary.fb_published,
        summary.fb_skipped,
        summary.fb_errors,
        summary.orphans_cleaned,
    )
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="MARJIN (@marjin.baca) deterministic Instagram auto-publisher."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate Sheet rows, Drive downloads, JPEG conversion, and Meta payloads without publishing.",
    )
    parser.add_argument(
        "--ignore-schedule",
        action="store_true",
        help="Validate future READY items too (only permitted together with --dry-run).",
    )
    parser.add_argument(
        "--orphan-max-age-hours",
        type=float,
        default=2.0,
        help="Delete orphan files in cdn-temp/staging/ older than N hours (default: 2.0).",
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
    if args.ignore_schedule and not args.dry_run:
        logger.error("--ignore-schedule can only be used together with --dry-run.")
        return 2
    try:
        summary = run_autopost(
            dry_run=args.dry_run,
            ignore_schedule=args.ignore_schedule,
            orphan_max_age_hours=args.orphan_max_age_hours,
        )
    except Exception as exc:
        logger.exception("Fatal error in ig_autopost: %s", exc)
        return 1

    return 1 if summary.errors > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
