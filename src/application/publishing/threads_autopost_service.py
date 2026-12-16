"""Official Threads auto-publisher service with anti-anomaly rate cap, jitter & self-reply."""

from __future__ import annotations

import json
import logging
import random
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src.core.schemas import THREADS_QUEUE_HEADERS, THREADS_QUEUE_TAB
from src.core.settings import Settings, load_settings
from src.core.time_utils import format_wib_iso, now_utc, now_wib
from src.domain.models import ThreadsQueueItem, ThreadsRunSummary
from src.domain.protocols import (
    AssetStagerProtocol,
    GoogleWorkspaceProtocol,
    ThreadsClientProtocol,
)
from src.domain.validators import (
    ThreadsItemValidator,
    sanitize_segment,
    sort_threads_queue_chronologically,
)
from src.infrastructure.github.cdn_stager import GitHubCdnStager
from src.infrastructure.google.workspace import GoogleWorkspaceClient
from src.infrastructure.media.processor import convert_image_to_jpeg
from src.infrastructure.threads.threads_client import ThreadsGraphClient

logger = logging.getLogger("threads_autopost")

DEFAULT_MAX_POSTS_PER_RUN = 1
PRE_PUBLISH_JITTER_RANGE = (10, 45)
SELF_REPLY_JITTER_RANGE = (45, 110)


class ThreadsAutopostService:
    """Orchestrates Official Threads publishing with anti-anomaly jitter and auto self-reply."""

    def __init__(
        self,
        *,
        google_client: GoogleWorkspaceProtocol,
        threads_client: ThreadsClientProtocol | None = None,
        stager: AssetStagerProtocol | None = None,
        cdn_branch: str = "cdn-temp",
        github_repo: str = "",
        sleep_fn: Callable[[float], None] = time.sleep,
        randint_fn: Callable[[int, int], int] = random.randint,
    ) -> None:
        self._google = google_client
        self._threads = threads_client
        self._stager = stager
        self._cdn_branch = cdn_branch
        self._github_repo = github_repo
        self._sleep = sleep_fn
        self._randint = randint_fn

    @classmethod
    def from_environment(
        cls,
        *,
        dry_run: bool = False,
        google_client: GoogleWorkspaceProtocol | None = None,
        threads_client: ThreadsClientProtocol | None = None,
        stager: AssetStagerProtocol | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        randint_fn: Callable[[int, int], int] = random.randint,
    ) -> ThreadsAutopostService:
        """Factory wiring concrete infrastructure clients from environment `Settings`."""
        settings: Settings | None = None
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
            if (
                stager is None
                and settings is not None
                and settings.github_token
                and settings.github_repository
            ):
                stager = GitHubCdnStager(
                    token=settings.github_token,
                    repository=settings.github_repository,
                    branch=settings.cdn_branch,
                )

        return cls(
            google_client=google_client,
            threads_client=threads_client,
            stager=stager,
            cdn_branch=settings.cdn_branch if settings else "cdn-temp",
            github_repo=settings.github_repository if settings else "",
            sleep_fn=sleep_fn,
            randint_fn=randint_fn,
        )

    def run(
        self,
        *,
        dry_run: bool = False,
        ignore_schedule: bool = False,
        max_posts_per_run: int = DEFAULT_MAX_POSTS_PER_RUN,
        pre_publish_jitter_range: tuple[int, int] = PRE_PUBLISH_JITTER_RANGE,
        reply_jitter_range: tuple[int, int] = SELF_REPLY_JITTER_RANGE,
        reply_delay_seconds: float | None = None,
        orphan_max_age_hours: float = 2.0,
        current_utc: datetime | None = None,
    ) -> ThreadsRunSummary:
        """Execute one deterministic Threads publishing pass."""
        if ignore_schedule and not dry_run:
            raise ValueError("--ignore-schedule can only be used together with --dry-run.")

        summary = ThreadsRunSummary()
        now = current_utc or now_utc()

        existing_tabs = set(self._google.get_spreadsheet_metadata().get("tabs", []))
        if THREADS_QUEUE_TAB not in existing_tabs:
            if dry_run:
                logger.info(
                    "[DRY-RUN] Tab '%s' does not exist yet (would be created); nothing to publish.",
                    THREADS_QUEUE_TAB,
                )
                return summary
            self._google.ensure_tab_with_headers(THREADS_QUEUE_TAB, THREADS_QUEUE_HEADERS)
        elif not dry_run:
            self._google.ensure_tab_with_headers(THREADS_QUEUE_TAB, THREADS_QUEUE_HEADERS)

        if not dry_run and self._stager is not None:
            summary.orphans_cleaned = self._sweep_orphans(orphan_max_age_hours, now)

        all_items = self._google.read_threads_queue()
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
            if not self._is_item_due(item, scheduled_dt, now, dry_run, ignore_schedule):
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

            self._process_item(
                item=item,
                dry_run=dry_run,
                run_id=run_id,
                pre_publish_jitter_range=pre_publish_jitter_range,
                reply_jitter_range=reply_jitter_range,
                reply_delay_seconds=reply_delay_seconds,
                summary=summary,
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

    def _sweep_orphans(self, max_age_hours: float, now: datetime) -> int:
        assert self._stager is not None
        try:
            orphan_res = self._stager.cleanup_orphan_files(
                max_age_hours=max_age_hours,
                current_utc=now,
            )
            if isinstance(orphan_res, tuple) and len(orphan_res) == 2:
                cleaned_count, orphan_errors = orphan_res
                if orphan_errors:
                    logger.warning(
                        "Threads orphan sweep completed with %d warning(s).",
                        len(orphan_errors),
                    )
                return cleaned_count if isinstance(cleaned_count, int) else 0
        except Exception as exc:
            logger.warning("Threads orphan sweep skipped due to error: %s", exc)
        return 0

    @staticmethod
    def _is_item_due(
        item: ThreadsQueueItem,
        scheduled_dt: datetime,
        now: datetime,
        dry_run: bool,
        ignore_schedule: bool,
    ) -> bool:
        if item.status != "READY":
            return False
        if item.threads_post_id.strip():
            logger.info(
                "Skipping Threads row %d (%s): already has threads_post_id=%s.",
                item.row_number,
                item.post_id,
                item.threads_post_id,
            )
            return False
        if not (dry_run and ignore_schedule) and scheduled_dt > now:
            logger.debug(
                "Skipping Threads row %d (%s): scheduled for %s (future).",
                item.row_number,
                item.post_id,
                item.publish_at,
            )
            return False
        return True

    def _prepare_images(
        self, item: ThreadsQueueItem, work_dir: Path
    ) -> list[dict[str, Any]]:
        if item.media_type == "TEXT":
            return []

        raw_dir = work_dir / "raw"
        staged_dir = work_dir / "prepared"
        raw_dir.mkdir(parents=True, exist_ok=True)
        staged_dir.mkdir(parents=True, exist_ok=True)

        prepared: list[dict[str, Any]] = []
        for idx, file_id in enumerate(item.file_id_list, start=1):
            meta = self._google.get_drive_file_metadata(file_id)
            orig_name = str(meta.get("name") or f"slide_{idx}.png")
            raw_path = raw_dir / f"{idx:02d}_{sanitize_segment(orig_name)}"
            self._google.download_drive_file(file_id, raw_path)

            jpeg_name = f"{idx:02d}_{sanitize_segment(Path(orig_name).stem)}.jpg"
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
        self,
        item: ThreadsQueueItem,
        prepared_images: list[dict[str, Any]],
    ) -> dict[str, Any]:
        repo = self._github_repo or "owner/repo"
        prefix = f"staging/threads_{sanitize_segment(item.post_id)}_dryrun"

        def sim_url(name: str) -> str:
            return f"https://raw.githubusercontent.com/{repo}/{self._cdn_branch}/{prefix}/{name}"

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

    def _publish_main(
        self,
        item: ThreadsQueueItem,
        prepared_images: list[dict[str, Any]],
        run_id: str,
    ) -> str:
        assert self._threads is not None
        topic = item.topic_tag.strip()

        if item.media_type == "TEXT":
            creation_id = self._threads.create_text_container(item.text, topic_tag=topic)
            self._threads.wait_for_container(creation_id, poll_interval=5.0, max_attempts=12)
            return self._threads.publish_container(creation_id)

        if self._stager is None:
            raise EnvironmentError(
                "GITHUB_TOKEN and GITHUB_REPOSITORY are required to stage IMAGE/CAROUSEL assets."
            )

        prefix = f"staging/threads_{sanitize_segment(item.post_id)}_{run_id}"

        if item.media_type == "IMAGE":
            img = prepared_images[0]
            staged = self._stager.stage_file(img["path"], f"{prefix}/{img['remote_name']}")
            creation_id = self._threads.create_image_container(
                staged.raw_url,
                text=item.text,
                topic_tag=topic,
                is_carousel_item=False,
            )
            self._threads.wait_for_container(creation_id, poll_interval=5.0, max_attempts=12)
            return self._threads.publish_container(creation_id)

        if item.media_type == "CAROUSEL":
            child_ids: list[str] = []
            for idx, img in enumerate(prepared_images, start=1):
                staged = self._stager.stage_file(
                    img["path"], f"{prefix}/{img['remote_name']}"
                )
                child_id = self._threads.create_image_container(
                    staged.raw_url,
                    is_carousel_item=True,
                )
                self._threads.wait_for_container(
                    child_id, poll_interval=5.0, max_attempts=12
                )
                logger.info(
                    "Threads carousel '%s' item %d/%d FINISHED (child_id=%s).",
                    item.post_id,
                    idx,
                    len(prepared_images),
                    child_id,
                )
                child_ids.append(child_id)

            parent_id = self._threads.create_carousel_container(
                child_ids,
                text=item.text,
                topic_tag=topic,
            )
            self._threads.wait_for_container(parent_id, poll_interval=5.0, max_attempts=12)
            return self._threads.publish_container(parent_id)

        raise ValueError(f"Unsupported Threads media_type: {item.media_type}")

    def _process_item(
        self,
        *,
        item: ThreadsQueueItem,
        dry_run: bool,
        run_id: str,
        pre_publish_jitter_range: tuple[int, int],
        reply_jitter_range: tuple[int, int],
        reply_delay_seconds: float | None,
        summary: ThreadsRunSummary,
    ) -> None:
        logger.info(
            "Processing Threads row %d | post_id=%s | type=%s | scheduled=%s | dry_run=%s",
            item.row_number,
            item.post_id,
            item.media_type,
            item.publish_at,
            dry_run,
        )

        with tempfile.TemporaryDirectory(prefix=f"th_{item.post_id}_") as tmp_str:
            tmp_dir = Path(tmp_str)
            try:
                ThreadsItemValidator.validate(item)
                prepared_images = self._prepare_images(item, tmp_dir)

                if dry_run:
                    preview = self._build_dry_run_preview(item, prepared_images)
                    logger.info(
                        "[DRY-RUN] Validated Threads %s (%s). Payload preview:\n%s",
                        item.post_id,
                        item.media_type,
                        json.dumps(preview, indent=2, ensure_ascii=False),
                    )
                    summary.dry_run_validated += 1
                    return

                self._apply_pre_publish_jitter(item.post_id, pre_publish_jitter_range)
                threads_post_id = self._publish_main(item, prepared_images, run_id)
                published_at_str = format_wib_iso(now_wib())

                self._google.update_threads_queue_row(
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

                if item.self_reply_text.strip():
                    self._publish_self_reply(
                        item=item,
                        threads_post_id=threads_post_id,
                        published_at_str=published_at_str,
                        reply_jitter_range=reply_jitter_range,
                        reply_delay_seconds=reply_delay_seconds,
                        summary=summary,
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
                    self._safe_write_threads_failure(item.row_number, err_text)
            finally:
                if not dry_run and self._stager is not None:
                    cleanup_errors = self._stager.cleanup_all()
                    if cleanup_errors:
                        logger.error(
                            "Threads staging cleanup finished with %d warning(s).",
                            len(cleanup_errors),
                        )

    def _apply_pre_publish_jitter(
        self, post_id: str, jitter_range: tuple[int, int]
    ) -> None:
        low_pre, high_pre = jitter_range
        if high_pre > 0 and low_pre >= 0 and high_pre >= low_pre:
            pre_delay = self._randint(low_pre, high_pre)
            logger.info(
                "Applying human-like pre-publish jitter of %ds before publishing %s...",
                pre_delay,
                post_id,
            )
            self._sleep(pre_delay)

    def _publish_self_reply(
        self,
        *,
        item: ThreadsQueueItem,
        threads_post_id: str,
        published_at_str: str,
        reply_jitter_range: tuple[int, int],
        reply_delay_seconds: float | None,
        summary: ThreadsRunSummary,
    ) -> None:
        assert self._threads is not None
        if reply_delay_seconds is not None:
            reply_delay = reply_delay_seconds
        else:
            low_rep, high_rep = reply_jitter_range
            reply_delay = (
                float(self._randint(low_rep, high_rep))
                if (high_rep > 0 and low_rep >= 0 and high_rep >= low_rep)
                else 0.0
            )
        if reply_delay > 0:
            logger.info(
                "Waiting %.0fs (human-like jitter) before publishing auto self-reply for %s...",
                reply_delay,
                item.post_id,
            )
            self._sleep(reply_delay)

        try:
            reply_creation_id = self._threads.create_text_container(
                item.self_reply_text,
                reply_to_id=threads_post_id,
            )
            self._threads.wait_for_container(
                reply_creation_id, poll_interval=5.0, max_attempts=12
            )
            threads_reply_id = self._threads.publish_container(reply_creation_id)
            self._google.update_threads_queue_row(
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
            self._google.update_threads_queue_row(
                row_number=item.row_number,
                status="PUBLISHED",
                threads_post_id=threads_post_id,
                threads_reply_id="",
                published_at=published_at_str,
                error_log=reply_err_text,
            )

    def _safe_write_threads_failure(self, row_number: int, err_text: str) -> None:
        try:
            self._google.update_threads_queue_row(
                row_number=row_number,
                status="FAILED",
                threads_post_id="",
                threads_reply_id="",
                published_at="",
                error_log=err_text,
            )
        except Exception as sheet_exc:
            logger.error(
                "Failed writing FAILED status to Threads Sheet row %d: %s",
                row_number,
                sheet_exc,
            )
