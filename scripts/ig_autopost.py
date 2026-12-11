"""Deterministic, idempotent Instagram auto-publisher for MARJIN (@marjin.baca)."""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common.config import (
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
from scripts.common.meta_client import MetaGraphClient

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
) -> dict[str, Any]:
    """Construct simulated cdn-temp URLs and Meta Graph API payload for dry-run verification."""
    repo = github_repo or "owner/repo"
    prefix = f"staging/{_sanitize_segment(item.episode_id)}_dryrun"

    def sim_url(name: str) -> str:
        return f"https://raw.githubusercontent.com/{repo}/{cdn_branch}/{prefix}/{name}"

    if item.media_type == "IMAGE":
        img = prepared["images"][0]
        return {
            "container_payload": {
                "image_url": sim_url(img["remote_name"]),
                "caption": item.caption,
            },
            "image_meta": {"width": img["width"], "height": img["height"], "size_bytes": img["size_bytes"]},
        }
    if item.media_type == "STORY":
        img = prepared["images"][0]
        return {
            "container_payload": {
                "media_type": "STORIES",
                "image_url": sim_url(img["remote_name"]),
            },
            "image_meta": {"width": img["width"], "height": img["height"], "size_bytes": img["size_bytes"]},
        }
    if item.media_type == "CAROUSEL":
        children = [
            {"is_carousel_item": "true", "image_url": sim_url(img["remote_name"])}
            for img in prepared["images"]
        ]
        return {
            "child_containers": children,
            "parent_payload": {
                "media_type": "CAROUSEL",
                "children": "<child_ids>",
                "caption": item.caption,
            },
        }
    if item.media_type == "REELS":
        return {
            "container_payload": {
                "media_type": "REELS",
                "video_url": sim_url(prepared["video"]["remote_name"]),
                "cover_url": sim_url(prepared["cover"]["remote_name"]),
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
    raise ValueError(f"Unsupported media_type: {item.media_type}")


def _publish_prepared_item(
    item: QueueItem,
    prepared: dict[str, Any],
    meta_client: MetaGraphClient,
    stager: GitHubCdnStager,
    run_id: str,
) -> str:
    """Stage assets to `cdn-temp`, publish via Meta Graph API, and return `ig_media_id`."""
    prefix = f"staging/{_sanitize_segment(item.episode_id)}_{run_id}"

    if item.media_type == "IMAGE":
        img = prepared["images"][0]
        staged = stager.stage_file(img["path"], f"{prefix}/{img['remote_name']}")
        creation_id = meta_client.create_image_container(
            image_url=staged.raw_url,
            caption=item.caption,
            is_carousel_item=False,
        )
        meta_client.wait_for_container(creation_id, poll_interval=4.0, timeout=120.0)
        return meta_client.publish_container(creation_id)

    if item.media_type == "STORY":
        img = prepared["images"][0]
        staged = stager.stage_file(img["path"], f"{prefix}/{img['remote_name']}")
        creation_id = meta_client.create_story_container(image_url=staged.raw_url)
        meta_client.wait_for_container(creation_id, poll_interval=4.0, timeout=120.0)
        return meta_client.publish_container(creation_id)

    if item.media_type == "CAROUSEL":
        child_ids: list[str] = []
        for idx, img in enumerate(prepared["images"], start=1):
            staged = stager.stage_file(img["path"], f"{prefix}/{img['remote_name']}")
            child_id = meta_client.create_image_container(
                image_url=staged.raw_url,
                caption=None,
                is_carousel_item=True,
            )
            meta_client.wait_for_container(child_id, poll_interval=4.0, timeout=120.0)
            logger.info(
                "Carousel '%s' slide %d/%d ready (child_id=%s).",
                item.episode_id,
                idx,
                len(prepared["images"]),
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
        video_info = prepared["video"]
        cover_info = prepared["cover"]
        staged_video = stager.stage_file(
            video_info["path"], f"{prefix}/{video_info['remote_name']}"
        )
        staged_cover = stager.stage_file(
            cover_info["path"], f"{prefix}/{cover_info['remote_name']}"
        )
        creation_id = meta_client.create_reels_container(
            video_url=staged_video.raw_url,
            cover_url=staged_cover.raw_url,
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


def run_autopost(
    *,
    dry_run: bool = False,
    ignore_schedule: bool = False,
    google_client: GoogleWorkspaceClient | None = None,
    meta_client: MetaGraphClient | None = None,
    stager: GitHubCdnStager | None = None,
    current_utc: datetime | None = None,
) -> RunSummary:
    """Execute the deterministic, grid-safe MARJIN auto-publish pipeline."""
    if ignore_schedule and not dry_run:
        raise ValueError("--ignore-schedule can only be used together with --dry-run.")

    settings = None
    if google_client is None or (not dry_run and (meta_client is None or stager is None)):
        settings = load_settings(
            require_meta=not dry_run,
            require_google=True,
            require_staging=not dry_run,
        )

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

    summary = RunSummary()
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

    now = current_utc or now_utc()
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
                    preview = _build_dry_run_payload(item, prepared, cdn_branch, github_repo)
                    logger.info(
                        "[DRY-RUN] Validated %s (%s). Payload preview:\n%s",
                        item.episode_id,
                        item.media_type,
                        json.dumps(preview, indent=2, ensure_ascii=False),
                    )
                    summary.dry_run_validated += 1
                    continue

                assert meta_client is not None and stager is not None
                ig_media_id = _publish_prepared_item(
                    item=item,
                    prepared=prepared,
                    meta_client=meta_client,
                    stager=stager,
                    run_id=run_id,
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
        "grid_blocked=%d errors=%d",
        summary.total_rows,
        summary.eligible_rows,
        summary.published,
        summary.dry_run_validated,
        summary.grid_blocked,
        summary.errors,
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
        summary = run_autopost(dry_run=args.dry_run, ignore_schedule=args.ignore_schedule)
    except Exception as exc:
        logger.exception("Fatal error in ig_autopost: %s", exc)
        return 1

    return 1 if summary.errors > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
