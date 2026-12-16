"""Thin CLI entrypoint for deterministic Instagram + Facebook Page auto-publishing."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.application.publishing.ig_asset_preparer import (
    build_dry_run_payload as _build_dry_run_payload,
    resolve_drive_folder_id,
)
from src.application.publishing.ig_autopost_service import InstagramAutopostService
from src.core.logging_setup import setup_logging
from src.domain.models import RunSummary
from src.domain.protocols import (
    AssetStagerProtocol,
    FacebookPublisherProtocol,
    GoogleWorkspaceProtocol,
    InstagramClientProtocol,
)
from src.domain.validators import sort_queue_chronologically, validate_queue_item
from src.infrastructure.meta.facebook_publisher import FacebookPagePublisher

logger = logging.getLogger("ig_autopost")


def run_autopost(
    *,
    dry_run: bool = False,
    ignore_schedule: bool = False,
    orphan_max_age_hours: float = 2.0,
    google_client: GoogleWorkspaceProtocol | None = None,
    meta_client: InstagramClientProtocol | None = None,
    stager: AssetStagerProtocol | None = None,
    fb_publisher: FacebookPublisherProtocol | None = None,
    enable_fb_crosspost: bool | None = None,
    fb_crosspost_stories: bool | None = None,
    current_utc: datetime | None = None,
) -> RunSummary:
    """Backward-compatible functional entrypoint delegating to `InstagramAutopostService`."""
    service = InstagramAutopostService.from_environment(
        dry_run=dry_run,
        google_client=google_client,
        meta_client=meta_client,
        stager=stager,
        fb_publisher=fb_publisher,
        enable_fb_crosspost=enable_fb_crosspost,
        fb_crosspost_stories=fb_crosspost_stories,
    )
    return service.run(
        dry_run=dry_run,
        ignore_schedule=ignore_schedule,
        orphan_max_age_hours=orphan_max_age_hours,
        current_utc=current_utc,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Deterministic Instagram auto-publisher with isolated Facebook cross-posting."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate Sheet rows, Drive downloads, JPEG conversion, and payloads without publishing.",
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
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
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


__all__ = [
    "FacebookPagePublisher",
    "InstagramAutopostService",
    "RunSummary",
    "_build_dry_run_payload",
    "build_arg_parser",
    "main",
    "resolve_drive_folder_id",
    "run_autopost",
    "sort_queue_chronologically",
    "validate_queue_item",
]

if __name__ == "__main__":
    sys.exit(main())
