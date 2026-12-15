"""Deterministic, idempotent Threads auto-publisher with auto self-reply."""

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

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common.config import (
    THREADS_QUEUE_HEADERS,
    THREADS_QUEUE_TAB,
    THREADS_VALID_MEDIA_TYPES,
    format_wib_iso,
    load_settings,
    now_utc,
    now_wib,
    parse_iso_datetime,
    setup_logging,
)
from scripts.common.google_client import GoogleWorkspaceClient, ThreadsQueueItem
from scripts.common.media_staging import GitHubCdnStager, convert_image_to_jpeg
from scripts.common.threads_client import ThreadsGraphClient

logger = logging.getLogger("threads_autopost")

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
DEFAULT_MAX_POSTS_PER_RUN = 1
PRE_PUBLISH_JITTER_RANGE = (10, 45)
SELF_REPLY_JITTER_RANGE = (45, 110)


def _sanitize_segment(value: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", value.strip())
    return cleaned.strip("._") or "asset"


def sort_threads_queue_chronologically(
    items: list[ThreadsQueueItem],
) -> tuple[list[tuple[ThreadsQueueItem, datetime]], list[ThreadsQueueItem]]:
    """Sort Threads queue items chronologically by `publish_at`."""
    valid: list[tuple[ThreadsQueueItem, datetime]] = []
    invalid: list[ThreadsQueueItem] = []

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


def validate_threads_item(item: ThreadsQueueItem) -> None:
    """Validate Threads post constraints (`media_type`, UTF-8 lengths, `topic_tag`, Drive IDs)."""
    if item.media_type not in THREADS_VALID_MEDIA_TYPES:
        raise ValueError(
            f"Unsupported Threads media_type '{item.media_type}' on '{item.post_id}'. "
            f"Allowed: {sorted(THREADS_VALID_MEDIA_TYPES)}."
        )

    if len(item.text) > 500:
        raise ValueError(
            f"Column 'text' on '{item.post_id}' is {len(item.text)} chars (max 500)."
        )

    if item.media_type == "TEXT" and not item.text.strip():
        raise ValueError(f"TEXT post '{item.post_id}' requires non-empty 'text'.")

    if item.self_reply_text.strip() and len(item.self_reply_text) > 500:
        raise ValueError(
            f"Column 'self_reply_text' on '{item.post_id}' is {len(item.self_reply_text)} chars (max 500)."
        )

    topic = item.topic_tag.strip()
    if topic:
        if not (1 <= len(topic) <= 50):
            raise ValueError(
                f"Column 'topic_tag' on '{item.post_id}' must be 1..50 chars, got {len(topic)}."
            )
        if "." in topic:
            raise ValueError(
                f"Column 'topic_tag' on '{item.post_id}' cannot contain '.' ({topic!r})."
            )

    file_ids = item.file_id_list
    if item.media_type == "IMAGE":
        if len(file_ids) != 1:
            raise ValueError(
                f"IMAGE post '{item.post_id}' requires exactly 1 Drive file ID, got {len(file_ids)}."
            )
    elif item.media_type == "CAROUSEL":
        if not (2 <= len(file_ids) <= 10):
            raise ValueError(
                f"CAROUSEL post '{item.post_id}' requires 2 to 10 Drive file IDs, got {len(file_ids)}."
            )


def _prepare_threads_images(
    item: ThreadsQueueItem,
    google_client: GoogleWorkspaceClient,
    work_dir: Path,
) -> list[dict[str, Any]]:
    """Download Drive files by ID and convert each image to RGB JPEG (quality=92)."""
    if item.media_type == "TEXT":
        return []

    raw_dir = work_dir / "raw"
    staged_dir = work_dir / "prepared"
    raw_dir.mkdir(parents=True, exist_ok=True)
    staged_dir.mkdir(parents=True, exist_ok=True)

    prepared: list[dict[str, Any]] = []
    for idx, file_id in enumerate(item.file_id_list, start=1):
        meta = google_client.get_drive_file_metadata(file_id)
        orig_name = str(meta.get("name") or f"slide_{idx}.png")
        raw_path = raw_dir / f"{idx:02d}_{_sanitize_segment(orig_name)}"
        google_client.download_drive_file(file_id, raw_path)

        jpeg_name = f"{idx:02d}_{_sanitize_segment(Path(orig_name).stem)}.jpg"
        jpeg_info = convert_image_to_jpeg(raw_path, staged_dir / jpeg_name, quality=92)
        prepared.append(
            {
                "drive_file_id": file_id,
                "source_name": orig_name,
                "remote_name": jpeg_name,
                **jpeg_info,
            }
        )
    return prepared


def _build_dry_run_preview(
    item: ThreadsQueueItem,
    prepared_images: list[dict[str, Any]],
    cdn_branch: str,
    github_repo: str,
) -> dict[str, Any]:
    """Build simulated Threads API payloads for `--dry-run` verification."""
    repo = github_repo or "owner/repo"
    prefix = f"staging/threads_{_sanitize_segment(item.post_id)}_dryrun"

    def sim_url(name: str) -> str:
        return f"https://raw.githubusercontent.com/{repo}/{cdn_branch}/{prefix}/{name}"

    topic = item.topic_tag.strip()
    preview: dict[str, Any] = {}

    if item.media_type == "TEXT":
        payload: dict[str, Any] = {"media_type": "TEXT", "text": item.text}
        if topic:
            payload["topic_tag"] = topic
        preview["main_container"] = payload
    elif item.media_type == "IMAGE":
        img = prepared_images[0]
        payload = {
            "media_type": "IMAGE",
            "image_url": sim_url(img["remote_name"]),
            "text": item.text,
        }
        if topic:
            payload["topic_tag"] = topic
        preview["main_container"] = payload
        preview["image_meta"] = {
            "width": img["width"],
            "height": img["height"],
            "size_bytes": img["size_bytes"],
        }
    elif item.media_type == "CAROUSEL":
        preview["child_containers"] = [
            {
                "media_type": "IMAGE",
                "is_carousel_item": "true",
                "image_url": sim_url(img["remote_name"]),
            }
            for img in prepared_images
        ]
        parent: dict[str, Any] = {
            "media_type": "CAROUSEL",
            "children": "<child_ids>",
            "text": item.text,
        }
        if topic:
            parent["topic_tag"] = topic
        preview["parent_container"] = parent

    if item.self_reply_text.strip():
        preview["self_reply_after_jitter_45_110s"] = {
            "media_type": "TEXT",
            "text": item.self_reply_text,
            "reply_to_id": "<threads_post_id>",
        }

    preview["anti_anomaly"] = {
        "max_posts_per_run": DEFAULT_MAX_POSTS_PER_RUN,
        "pre_publish_jitter_sec": f"{PRE_PUBLISH_JITTER_RANGE[0]}-{PRE_PUBLISH_JITTER_RANGE[1]}",
        "self_reply_jitter_sec": f"{SELF_REPLY_JITTER_RANGE[0]}-{SELF_REPLY_JITTER_RANGE[1]}",
    }

    return preview


def _publish_threads_main(
    item: ThreadsQueueItem,
    prepared_images: list[dict[str, Any]],
    threads_client: ThreadsGraphClient,
    stager: GitHubCdnStager | None,
    run_id: str,
) -> str:
    """Create, poll (`FINISHED`), and publish the primary Threads post."""
    topic = item.topic_tag.strip()

    if item.media_type == "TEXT":
        creation_id = threads_client.create_text_container(item.text, topic_tag=topic)
        threads_client.wait_for_container(creation_id, poll_interval=5.0, max_attempts=12)
        return threads_client.publish_container(creation_id)

    if stager is None:
        raise EnvironmentError(
            "GITHUB_TOKEN and GITHUB_REPOSITORY are required to stage IMAGE/CAROUSEL assets."
        )

    prefix = f"staging/threads_{_sanitize_segment(item.post_id)}_{run_id}"

    if item.media_type == "IMAGE":
        img = prepared_images[0]
        staged = stager.stage_file(img["path"], f"{prefix}/{img['remote_name']}")
        creation_id = threads_client.create_image_container(
            staged.raw_url,
            text=item.text,
            topic_tag=topic,
            is_carousel_item=False,
        )
        threads_client.wait_for_container(creation_id, poll_interval=5.0, max_attempts=12)
        return threads_client.publish_container(creation_id)

    if item.media_type == "CAROUSEL":
        child_ids: list[str] = []
        for idx, img in enumerate(prepared_images, start=1):
            staged = stager.stage_file(img["path"], f"{prefix}/{img['remote_name']}")
            child_id = threads_client.create_image_container(
                staged.raw_url,
                is_carousel_item=True,
            )
            threads_client.wait_for_container(child_id, poll_interval=5.0, max_attempts=12)
            logger.info(
                "Threads carousel '%s' item %d/%d FINISHED (child_id=%s).",
                item.post_id,
                idx,
                len(prepared_images),
                child_id,
            )
            child_ids.append(child_id)

        parent_id = threads_client.create_carousel_container(
            child_ids,
            text=item.text,
            topic_tag=topic,
        )
        threads_client.wait_for_container(parent_id, poll_interval=5.0, max_attempts=12)
        return threads_client.publish_container(parent_id)

    raise ValueError(f"Unsupported Threads media_type: {item.media_type}")


@dataclass
class ThreadsRunSummary:
    """Summary counters for a Threads autopost execution."""

    total_rows: int = 0
    eligible_rows: int = 0
    published: int = 0
    deferred_due_rows: int = 0
    replies_published: int = 0
    reply_errors: int = 0
    dry_run_validated: int = 0
    errors: int = 0
    orphans_cleaned: int = 0


def run_threads_autopost(
    *,
    dry_run: bool = False,
    ignore_schedule: bool = False,
    max_posts_per_run: int = DEFAULT_MAX_POSTS_PER_RUN,
    pre_publish_jitter_range: tuple[int, int] = PRE_PUBLISH_JITTER_RANGE,
    reply_jitter_range: tuple[int, int] = SELF_REPLY_JITTER_RANGE,
    reply_delay_seconds: float | None = None,
    orphan_max_age_hours: float = 2.0,
    google_client: GoogleWorkspaceClient | None = None,
    threads_client: ThreadsGraphClient | None = None,
    stager: GitHubCdnStager | None = None,
    current_utc: datetime | None = None,
) -> ThreadsRunSummary:
    """Execute the deterministic Threads auto-publisher + auto self-reply pipeline."""
    if ignore_schedule and not dry_run:
        raise ValueError("--ignore-schedule can only be used together with --dry-run.")

    settings = None
    if google_client is None or (not dry_run and threads_client is None):
        settings = load_settings(
            require_meta=False,
            require_google=True,
            require_staging=False,
            require_threads=not dry_run,
        )

    if google_client is None:
        assert settings is not None
        google_client = GoogleWorkspaceClient(
            settings.gdrive_service_account_json,
            settings.spreadsheet_id,
        )

    if not dry_run:
        if threads_client is None:
            assert settings is not None
            threads_client = ThreadsGraphClient(
                threads_user_id=settings.threads_user_id,
                access_token=settings.threads_access_token,
                api_base=settings.threads_api_base,
            )
        if stager is None and settings is not None and settings.github_token and settings.github_repository:
            stager = GitHubCdnStager(
                token=settings.github_token,
                repository=settings.github_repository,
                branch=settings.cdn_branch,
            )

    summary = ThreadsRunSummary()
    now = current_utc or now_utc()

    existing_tabs = set(google_client.get_spreadsheet_metadata().get("tabs", []))
    if THREADS_QUEUE_TAB not in existing_tabs:
        if dry_run:
            logger.info(
                "[DRY-RUN] Tab '%s' does not exist yet (would be created); nothing to publish.",
                THREADS_QUEUE_TAB,
            )
            return summary
        google_client.ensure_tab_with_headers(THREADS_QUEUE_TAB, THREADS_QUEUE_HEADERS)
    elif not dry_run:
        google_client.ensure_tab_with_headers(THREADS_QUEUE_TAB, THREADS_QUEUE_HEADERS)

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
                        "Threads orphan sweep completed with %d warning(s).",
                        len(orphan_errors),
                    )
        except Exception as exc:
            logger.warning("Threads orphan sweep skipped due to error: %s", exc)

    all_items = google_client.read_threads_queue()
    summary.total_rows = len(all_items)

    sorted_items, invalid_items = sort_threads_queue_chronologically(all_items)
    for bad in invalid_items:
        logger.warning(
            "Skipping Threads row %d (%s): invalid or missing publish_at '%s'.",
            bad.row_number,
            bad.post_id,
            bad.publish_at,
        )

    run_id = uuid.uuid4().hex[:8]
    live_attempts = 0

    for item, scheduled_dt in sorted_items:
        if item.status != "READY":
            continue
        if item.threads_post_id.strip():
            logger.info(
                "Skipping Threads row %d (%s): already has threads_post_id=%s.",
                item.row_number,
                item.post_id,
                item.threads_post_id,
            )
            continue
        if not (dry_run and ignore_schedule) and scheduled_dt > now:
            logger.debug(
                "Skipping Threads row %d (%s): scheduled for %s (future).",
                item.row_number,
                item.post_id,
                item.publish_at,
            )
            continue

        summary.eligible_rows += 1
        if not dry_run and max_posts_per_run > 0 and live_attempts >= max_posts_per_run:
            summary.deferred_due_rows += 1
            logger.info(
                "Deferring Threads row %d (%s) to next run (max_posts_per_run=%d reached).",
                item.row_number,
                item.post_id,
                max_posts_per_run,
            )
            continue

        if not dry_run:
            live_attempts += 1

        logger.info(
            "Processing Threads row %d | post_id=%s | type=%s | scheduled=%s | dry_run=%s",
            item.row_number,
            item.post_id,
            item.media_type,
            item.publish_at,
            dry_run,
        )

        with tempfile.TemporaryDirectory(prefix=f"marjin_th_{item.post_id}_") as tmp_str:
            tmp_dir = Path(tmp_str)
            try:
                validate_threads_item(item)
                prepared_images = _prepare_threads_images(item, google_client, tmp_dir)

                if dry_run:
                    cdn_branch = settings.cdn_branch if settings else "cdn-temp"
                    github_repo = settings.github_repository if settings else ""
                    preview = _build_dry_run_preview(
                        item, prepared_images, cdn_branch, github_repo
                    )
                    logger.info(
                        "[DRY-RUN] Validated Threads %s (%s). Payload preview:\n%s",
                        item.post_id,
                        item.media_type,
                        json.dumps(preview, indent=2, ensure_ascii=False),
                    )
                    summary.dry_run_validated += 1
                    continue

                assert threads_client is not None
                low_pre, high_pre = pre_publish_jitter_range
                if high_pre > 0 and low_pre >= 0 and high_pre >= low_pre:
                    pre_delay = random.randint(low_pre, high_pre)
                    logger.info(
                        "Applying human-like pre-publish jitter of %ds before publishing %s...",
                        pre_delay,
                        item.post_id,
                    )
                    time.sleep(pre_delay)

                threads_post_id = _publish_threads_main(
                    item=item,
                    prepared_images=prepared_images,
                    threads_client=threads_client,
                    stager=stager,
                    run_id=run_id,
                )
                published_at_str = format_wib_iso(now_wib())

                google_client.update_threads_queue_row(
                    row_number=item.row_number,
                    status="PUBLISHED",
                    threads_post_id=threads_post_id,
                    threads_reply_id="",
                    published_at=published_at_str,
                    error_log="",
                )
                logger.info(
                    "Published Threads row %d (%s) -> threads_post_id=%s",
                    item.row_number,
                    item.post_id,
                    threads_post_id,
                )
                summary.published += 1

                # Auto Self-Reply (Thread Depth) with human-like jitter (45-110s)
                if item.self_reply_text.strip():
                    if reply_delay_seconds is not None:
                        reply_delay: float = reply_delay_seconds
                    else:
                        low_rep, high_rep = reply_jitter_range
                        reply_delay = (
                            float(random.randint(low_rep, high_rep))
                            if (high_rep > 0 and low_rep >= 0 and high_rep >= low_rep)
                            else 0.0
                        )
                    if reply_delay > 0:
                        logger.info(
                            "Waiting %.0fs (human-like jitter) before publishing auto self-reply for %s...",
                            reply_delay,
                            item.post_id,
                        )
                        time.sleep(reply_delay)
                    try:
                        reply_creation_id = threads_client.create_text_container(
                            item.self_reply_text,
                            reply_to_id=threads_post_id,
                        )
                        threads_client.wait_for_container(
                            reply_creation_id, poll_interval=5.0, max_attempts=12
                        )
                        threads_reply_id = threads_client.publish_container(
                            reply_creation_id
                        )
                        google_client.update_threads_queue_row(
                            row_number=item.row_number,
                            status="PUBLISHED",
                            threads_post_id=threads_post_id,
                            threads_reply_id=threads_reply_id,
                            published_at=published_at_str,
                            error_log="",
                        )
                        logger.info(
                            "Published Threads self-reply for %s -> threads_reply_id=%s",
                            item.post_id,
                            threads_reply_id,
                        )
                        summary.replies_published += 1
                    except Exception as reply_exc:
                        summary.reply_errors += 1
                        reply_err_text = (
                            f"[{format_wib_iso(now_wib())}] SelfReplyError: "
                            f"{type(reply_exc).__name__}: {reply_exc}"
                        )
                        logger.error(
                            "Self-reply failed for '%s' (main post stays PUBLISHED): %s",
                            item.post_id,
                            reply_exc,
                        )
                        google_client.update_threads_queue_row(
                            row_number=item.row_number,
                            status="PUBLISHED",
                            threads_post_id=threads_post_id,
                            threads_reply_id="",
                            published_at=published_at_str,
                            error_log=reply_err_text,
                        )

            except Exception as exc:
                summary.errors += 1
                err_text = f"[{format_wib_iso(now_wib())}] {type(exc).__name__}: {exc}"
                logger.exception(
                    "Failed processing Threads row %d (%s): %s",
                    item.row_number,
                    item.post_id,
                    exc,
                )
                if not dry_run:
                    try:
                        google_client.update_threads_queue_row(
                            row_number=item.row_number,
                            status="FAILED",
                            threads_post_id="",
                            threads_reply_id="",
                            published_at="",
                            error_log=err_text,
                        )
                    except Exception as sheet_exc:
                        logger.error(
                            "Failed writing FAILED status to Threads Sheet row %d: %s",
                            item.row_number,
                            sheet_exc,
                        )
            finally:
                if not dry_run and stager is not None:
                    cleanup_errors = stager.cleanup_all()
                    if cleanup_errors:
                        logger.error(
                            "Threads staging cleanup finished with %d warning(s).",
                            len(cleanup_errors),
                        )

    logger.info(
        "Threads autopost finished | total=%d eligible=%d published=%d deferred=%d "
        "replies=%d reply_errors=%d dry_run_ok=%d errors=%d orphans_cleaned=%d",
        summary.total_rows,
        summary.eligible_rows,
        summary.published,
        summary.deferred_due_rows,
        summary.replies_published,
        summary.reply_errors,
        summary.dry_run_validated,
        summary.errors,
        summary.orphans_cleaned,
    )
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Official Threads API auto-publisher with anti-anomaly jitter & self-reply."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate Threads queue rows, Drive downloads, and payloads without publishing.",
    )
    parser.add_argument(
        "--ignore-schedule",
        action="store_true",
        help="Validate future READY items too (only permitted together with --dry-run).",
    )
    parser.add_argument(
        "--max-posts-per-run",
        type=int,
        default=DEFAULT_MAX_POSTS_PER_RUN,
        help="Maximum live Threads posts to publish per run (default: 1).",
    )
    parser.add_argument(
        "--no-jitter",
        action="store_true",
        help="Disable pre-publish (10-45s) and self-reply (45-110s) random jitter.",
    )
    parser.add_argument(
        "--orphan-max-age-hours",
        type=float,
        default=2.0,
        help="Sweep orphan cdn-temp/staging files older than N hours (default: 2.0).",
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
        summary = run_threads_autopost(
            dry_run=args.dry_run,
            ignore_schedule=args.ignore_schedule,
            max_posts_per_run=args.max_posts_per_run,
            pre_publish_jitter_range=(0, 0) if args.no_jitter else PRE_PUBLISH_JITTER_RANGE,
            reply_jitter_range=(0, 0) if args.no_jitter else SELF_REPLY_JITTER_RANGE,
            orphan_max_age_hours=args.orphan_max_age_hours,
        )
    except Exception as exc:
        logger.exception("Fatal error in threads_autopost: %s", exc)
        return 1

    return 1 if summary.errors > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
