"""Instagram + Facebook Page deterministic auto-publisher service (SOLID / DI)."""

from __future__ import annotations

import json
import logging
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from src.application.publishing.ig_asset_preparer import (
    IgAssetPreparer,
    build_dry_run_payload,
)
from src.core.settings import Settings, load_settings
from src.core.time_utils import format_wib_iso, now_utc, now_wib
from src.domain.models import QueueItem, RunSummary
from src.domain.protocols import (
    AssetStagerProtocol,
    FacebookPublisherProtocol,
    GoogleWorkspaceProtocol,
    InstagramClientProtocol,
)
from src.domain.validators import (
    GridIntegrityGuard,
    QueueItemValidator,
    sort_queue_chronologically,
)
from src.infrastructure.github.cdn_stager import GitHubCdnStager
from src.infrastructure.google.workspace import GoogleWorkspaceClient
from src.infrastructure.meta.facebook_publisher import FacebookPagePublisher
from src.infrastructure.meta.instagram_client import MetaGraphClient

logger = logging.getLogger("ig_autopost")


class InstagramAutopostService:
    """Orchestrates grid-safe Instagram publishing with error-isolated Facebook cross-posting."""

    def __init__(
        self,
        *,
        google_client: GoogleWorkspaceProtocol,
        meta_client: InstagramClientProtocol | None = None,
        stager: AssetStagerProtocol | None = None,
        fb_publisher: FacebookPublisherProtocol | None = None,
        enable_fb_crosspost: bool = True,
        fb_crosspost_stories: bool = True,
        cdn_branch: str = "cdn-temp",
        github_repo: str = "",
        fb_page_id: str = "",
    ) -> None:
        self._google = google_client
        self._meta = meta_client
        self._stager = stager
        self._fb_publisher = fb_publisher
        self._enable_fb = enable_fb_crosspost
        self._fb_stories = fb_crosspost_stories
        self._cdn_branch = cdn_branch
        self._github_repo = github_repo
        self._fb_page_id = fb_page_id
        self._preparer = IgAssetPreparer(google_client)

    @classmethod
    def from_environment(
        cls,
        *,
        dry_run: bool = False,
        google_client: GoogleWorkspaceProtocol | None = None,
        meta_client: InstagramClientProtocol | None = None,
        stager: AssetStagerProtocol | None = None,
        fb_publisher: FacebookPublisherProtocol | None = None,
        enable_fb_crosspost: bool | None = None,
        fb_crosspost_stories: bool | None = None,
    ) -> InstagramAutopostService:
        """Factory wiring concrete infrastructure clients from environment `Settings`."""
        settings: Settings | None = None
        if google_client is None or (
            not dry_run and (meta_client is None or stager is None)
        ):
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

        return cls(
            google_client=google_client,
            meta_client=meta_client,
            stager=stager,
            fb_publisher=fb_publisher,
            enable_fb_crosspost=fb_enabled,
            fb_crosspost_stories=fb_stories_enabled,
            cdn_branch=settings.cdn_branch if settings else "cdn-temp",
            github_repo=settings.github_repository if settings else "",
            fb_page_id=settings.fb_page_id if settings else "",
        )

    def run(
        self,
        *,
        dry_run: bool = False,
        ignore_schedule: bool = False,
        orphan_max_age_hours: float = 2.0,
        current_utc: datetime | None = None,
    ) -> RunSummary:
        """Execute one deterministic auto-publish pass."""
        if ignore_schedule and not dry_run:
            raise ValueError("--ignore-schedule can only be used together with --dry-run.")

        if not dry_run and self._enable_fb:
            self._google.ensure_queue_fb_headers()

        now = current_utc or now_utc()
        summary = RunSummary()

        if not dry_run and self._stager is not None:
            summary.orphans_cleaned = self._sweep_orphans(orphan_max_age_hours, now)

        all_items = self._google.read_queue()
        summary.total_rows = len(all_items)

        sorted_items, invalid_items = sort_queue_chronologically(all_items)
        for bad in invalid_items:
            logger.warning(
                "Skipping row %d (%s): invalid or missing publish_at '%s'.",
                bad.row_number,
                bad.episode_id,
                bad.publish_at,
            )

        grid_guard = GridIntegrityGuard()
        run_id = uuid.uuid4().hex[:8]

        for item, scheduled_dt in sorted_items:
            if grid_guard.inspect_existing_error(item):
                continue
            if not self._is_item_due(item, scheduled_dt, now, dry_run, ignore_schedule):
                continue

            summary.eligible_rows += 1
            if grid_guard.should_block(item):
                summary.grid_blocked += 1
                logger.warning(
                    "GRID PROTECTION: Skipping Feed row %d (%s, %s) because %s. "
                    "Fix the failed Feed item and reset its status to READY to resume.",
                    item.row_number,
                    item.episode_id,
                    item.media_type,
                    grid_guard.reason,
                )
                continue

            self._process_item(
                item=item,
                dry_run=dry_run,
                run_id=run_id,
                grid_guard=grid_guard,
                summary=summary,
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
                        "Orphan sweep completed with %d warning(s).",
                        len(orphan_errors),
                    )
                return cleaned_count if isinstance(cleaned_count, int) else 0
        except Exception as exc:
            logger.warning("Orphan sweep on cdn-temp skipped due to error: %s", exc)
        return 0

    @staticmethod
    def _is_item_due(
        item: QueueItem,
        scheduled_dt: datetime,
        now: datetime,
        dry_run: bool,
        ignore_schedule: bool,
    ) -> bool:
        if item.status != "READY":
            return False
        if item.ig_media_id.strip():
            logger.info(
                "Skipping row %d (%s): already has ig_media_id=%s.",
                item.row_number,
                item.episode_id,
                item.ig_media_id,
            )
            return False
        if not (dry_run and ignore_schedule) and scheduled_dt > now:
            logger.debug(
                "Skipping row %d (%s): scheduled for %s (future).",
                item.row_number,
                item.episode_id,
                item.publish_at,
            )
            return False
        return True

    def _process_item(
        self,
        *,
        item: QueueItem,
        dry_run: bool,
        run_id: str,
        grid_guard: GridIntegrityGuard,
        summary: RunSummary,
    ) -> None:
        logger.info(
            "Processing row %d | episode=%s | type=%s | scheduled=%s | dry_run=%s",
            item.row_number,
            item.episode_id,
            item.media_type,
            item.publish_at,
            dry_run,
        )

        with tempfile.TemporaryDirectory(prefix=f"ig_{item.episode_id}_") as tmp_str:
            tmp_dir = Path(tmp_str)
            try:
                QueueItemValidator.validate(item)
                prepared = self._preparer.prepare_local(item, tmp_dir)

                if dry_run:
                    preview = build_dry_run_payload(
                        item,
                        prepared,
                        self._cdn_branch,
                        self._github_repo,
                        enable_fb_crosspost=self._enable_fb,
                        fb_crosspost_stories=self._fb_stories,
                        fb_page_id=self._fb_page_id,
                    )
                    logger.info(
                        "[DRY-RUN] Validated %s (%s). Payload preview:\n%s",
                        item.episode_id,
                        item.media_type,
                        json.dumps(preview, indent=2, ensure_ascii=False),
                    )
                    summary.dry_run_validated += 1
                    return

                assert self._meta is not None and self._stager is not None
                staged_urls = self._preparer.stage_assets(
                    item=item,
                    prepared=prepared,
                    stager=self._stager,
                    run_id=run_id,
                )
                ig_media_id = self._publish_to_instagram(item, staged_urls)
                self._google.update_queue_row(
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

                self._crosspost_to_facebook(item, staged_urls, summary)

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
                    self._safe_write_ig_error(item.row_number, err_text)
                grid_guard.record_failure(item, exc)
            finally:
                if not dry_run and self._stager is not None:
                    cleanup_errors = self._stager.cleanup_all()
                    if cleanup_errors:
                        logger.error(
                            "Completed staging cleanup with %d warning(s).",
                            len(cleanup_errors),
                        )

    def _publish_to_instagram(
        self,
        item: QueueItem,
        staged_urls: dict[str, Any],
    ) -> str:
        assert self._meta is not None
        if item.media_type == "IMAGE":
            creation_id = self._meta.create_image_container(
                image_url=staged_urls["images"][0],
                caption=item.caption,
                is_carousel_item=False,
            )
            self._meta.wait_for_container(creation_id, poll_interval=4.0, timeout=120.0)
            return self._meta.publish_container(creation_id)

        if item.media_type == "STORY":
            creation_id = self._meta.create_story_container(
                image_url=staged_urls["images"][0]
            )
            self._meta.wait_for_container(creation_id, poll_interval=4.0, timeout=120.0)
            return self._meta.publish_container(creation_id)

        if item.media_type == "CAROUSEL":
            child_ids: list[str] = []
            image_urls = staged_urls["images"]
            for idx, img_url in enumerate(image_urls, start=1):
                child_id = self._meta.create_image_container(
                    image_url=img_url,
                    caption=None,
                    is_carousel_item=True,
                )
                self._meta.wait_for_container(child_id, poll_interval=4.0, timeout=120.0)
                logger.info(
                    "Carousel '%s' slide %d/%d ready (child_id=%s).",
                    item.episode_id,
                    idx,
                    len(image_urls),
                    child_id,
                )
                child_ids.append(child_id)

            parent_id = self._meta.create_carousel_container(
                children_ids=child_ids,
                caption=item.caption,
            )
            self._meta.wait_for_container(parent_id, poll_interval=5.0, timeout=180.0)
            return self._meta.publish_container(parent_id)

        if item.media_type == "REELS":
            creation_id = self._meta.create_reels_container(
                video_url=staged_urls["video_url"],
                cover_url=staged_urls["cover_url"],
                caption=item.caption,
                share_to_feed=True,
            )
            self._meta.wait_for_container(creation_id, poll_interval=8.0, timeout=300.0)
            return self._meta.publish_container(creation_id)

        raise ValueError(f"Unsupported media_type: {item.media_type}")

    def _crosspost_to_facebook(
        self,
        item: QueueItem,
        staged_urls: dict[str, Any],
        summary: RunSummary,
    ) -> None:
        if not (self._enable_fb and self._fb_publisher is not None):
            return

        if item.fb_post_id.strip():
            logger.info(
                "Skipping Facebook cross-post for row %d (%s): already has fb_post_id=%s.",
                item.row_number,
                item.episode_id,
                item.fb_post_id,
            )
            summary.fb_skipped += 1
            return

        if item.media_type == "STORY" and not self._fb_stories:
            logger.info(
                "Skipping Facebook Story cross-post for row %d (%s): FB_CROSSPOST_STORIES=false.",
                item.row_number,
                item.episode_id,
            )
            summary.fb_skipped += 1
            return

        try:
            fb_post_id = self._fb_publisher.crosspost(
                media_type=item.media_type,
                staged_urls=staged_urls,
                caption=item.caption,
            )
            self._google.update_queue_fb_row(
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
                self._google.update_queue_fb_row(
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

    def _safe_write_ig_error(self, row_number: int, err_text: str) -> None:
        try:
            self._google.update_queue_row(
                row_number=row_number,
                status="ERROR",
                ig_media_id="",
                error_log=err_text,
            )
        except Exception as sheet_exc:
            logger.error(
                "Failed to write ERROR back to Sheet row %d: %s",
                row_number,
                sheet_exc,
            )
