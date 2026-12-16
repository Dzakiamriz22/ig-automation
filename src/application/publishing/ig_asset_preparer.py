"""Asset preparation, Drive folder resolution, staging, and dry-run preview builder for IG/FB."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from src.core.settings import MEDIA_TYPE_DEFAULT_FOLDER
from src.domain.models import QueueItem
from src.domain.protocols import AssetStagerProtocol, GoogleWorkspaceProtocol
from src.domain.validators import sanitize_segment
from src.infrastructure.media.processor import convert_image_to_jpeg, validate_video_file

logger = logging.getLogger(__name__)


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


def build_dry_run_payload(
    item: QueueItem,
    prepared: dict[str, Any],
    cdn_branch: str,
    github_repo: str,
    *,
    enable_fb_crosspost: bool = True,
    fb_crosspost_stories: bool = True,
    fb_page_id: str = "",
) -> dict[str, Any]:
    """Construct simulated `cdn-temp` URLs and IG + FB Graph API payloads for `--dry-run`."""
    repo = github_repo or "owner/repo"
    prefix = f"staging/{sanitize_segment(item.episode_id)}_dryrun"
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
            "image_meta": {
                "width": img["width"],
                "height": img["height"],
                "size_bytes": img["size_bytes"],
            },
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
            "image_meta": {
                "width": img["width"],
                "height": img["height"],
                "size_bytes": img["size_bytes"],
            },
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
            payload["facebook_crosspost_preview"] = {
                "skipped": "FB_CROSSPOST_STORIES=false"
            }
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
                    "attached_media": [
                        {"media_fbid": f"<fbid_{i}>"} for i in range(1, len(urls) + 1)
                    ],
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


class IgAssetPreparer:
    """Downloads Google Drive assets, converts images to JPEG, and stages them to CDN."""

    def __init__(self, google_client: GoogleWorkspaceProtocol) -> None:
        self._google = google_client

    def prepare_local(self, item: QueueItem, work_dir: Path) -> dict[str, Any]:
        """Download Drive files for `item` and convert all images to RGB JPEG (quality=92)."""
        folder_id = resolve_drive_folder_id(item)
        raw_dir = work_dir / "raw"
        staged_dir = work_dir / "prepared"
        raw_dir.mkdir(parents=True, exist_ok=True)
        staged_dir.mkdir(parents=True, exist_ok=True)

        if item.media_type == "REELS":
            return self._prepare_reels(item, folder_id, raw_dir, staged_dir)

        prepared_files: list[dict[str, Any]] = []
        for idx, filename in enumerate(item.file_list, start=1):
            drive_meta = self._google.find_drive_file(folder_id, filename)
            raw_path = raw_dir / f"{idx:02d}_{filename}"
            self._google.download_drive_file(drive_meta["id"], raw_path)

            jpeg_name = f"{idx:02d}_{sanitize_segment(Path(filename).stem)}.jpg"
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

        return {"media_type": item.media_type, "images": prepared_files}

    def _prepare_reels(
        self,
        item: QueueItem,
        folder_id: str,
        raw_dir: Path,
        staged_dir: Path,
    ) -> dict[str, Any]:
        video_name = item.file_list[0]
        video_meta = self._google.find_drive_file(folder_id, video_name)
        raw_video_path = raw_dir / video_name
        self._google.download_drive_file(video_meta["id"], raw_video_path)
        video_info = validate_video_file(raw_video_path)

        cover_name = item.cover_file.strip()
        cover_meta = self._google.find_drive_file(folder_id, cover_name)
        raw_cover_path = raw_dir / cover_name
        self._google.download_drive_file(cover_meta["id"], raw_cover_path)
        jpeg_cover_name = f"{Path(cover_name).stem}.jpg"
        cover_info = convert_image_to_jpeg(
            raw_cover_path,
            staged_dir / jpeg_cover_name,
            quality=92,
        )

        return {
            "media_type": "REELS",
            "video": {
                "path": raw_video_path,
                "remote_name": sanitize_segment(video_name),
                **video_info,
            },
            "cover": {
                "path": cover_info["path"],
                "remote_name": sanitize_segment(jpeg_cover_name),
                **cover_info,
            },
        }

    @staticmethod
    def stage_assets(
        item: QueueItem,
        prepared: dict[str, Any],
        stager: AssetStagerProtocol,
        run_id: str,
    ) -> dict[str, Any]:
        """Stage local JPEG/MP4 assets to `cdn-temp` and return their raw HTTPS URLs."""
        prefix = f"staging/{sanitize_segment(item.episode_id)}_{run_id}"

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
