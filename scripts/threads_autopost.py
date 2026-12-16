"""Thin CLI entrypoint for Official Threads auto-publishing with anti-anomaly jitter."""

from __future__ import annotations

import argparse
import logging
import random
import sys
import time
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.application.publishing.threads_autopost_service import (
    DEFAULT_MAX_POSTS_PER_RUN,
    PRE_PUBLISH_JITTER_RANGE,
    SELF_REPLY_JITTER_RANGE,
    ThreadsAutopostService,
)
from src.core.logging_setup import setup_logging
from src.domain.models import ThreadsRunSummary
from src.domain.protocols import (
    AssetStagerProtocol,
    GoogleWorkspaceProtocol,
    ThreadsClientProtocol,
)
from src.domain.validators import (
    sort_threads_queue_chronologically,
    validate_threads_item,
)

logger = logging.getLogger("threads_autopost")


def run_threads_autopost(
    *,
    dry_run: bool = False,
    ignore_schedule: bool = False,
    max_posts_per_run: int = DEFAULT_MAX_POSTS_PER_RUN,
    pre_publish_jitter_range: tuple[int, int] = PRE_PUBLISH_JITTER_RANGE,
    reply_jitter_range: tuple[int, int] = SELF_REPLY_JITTER_RANGE,
    reply_delay_seconds: float | None = None,
    orphan_max_age_hours: float = 2.0,
    google_client: GoogleWorkspaceProtocol | None = None,
    threads_client: ThreadsClientProtocol | None = None,
    stager: AssetStagerProtocol | None = None,
    current_utc: datetime | None = None,
) -> ThreadsRunSummary:
    """Backward-compatible functional entrypoint delegating to `ThreadsAutopostService`."""
    service = ThreadsAutopostService.from_environment(
        dry_run=dry_run,
        google_client=google_client,
        threads_client=threads_client,
        stager=stager,
        sleep_fn=time.sleep,
        randint_fn=random.randint,
    )
    return service.run(
        dry_run=dry_run,
        ignore_schedule=ignore_schedule,
        max_posts_per_run=max_posts_per_run,
        pre_publish_jitter_range=pre_publish_jitter_range,
        reply_jitter_range=reply_jitter_range,
        reply_delay_seconds=reply_delay_seconds,
        orphan_max_age_hours=orphan_max_age_hours,
        current_utc=current_utc,
    )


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


__all__ = [
    "DEFAULT_MAX_POSTS_PER_RUN",
    "PRE_PUBLISH_JITTER_RANGE",
    "SELF_REPLY_JITTER_RANGE",
    "ThreadsAutopostService",
    "ThreadsRunSummary",
    "build_arg_parser",
    "main",
    "run_threads_autopost",
    "sort_threads_queue_chronologically",
    "validate_threads_item",
]

if __name__ == "__main__":
    sys.exit(main())
