"""Thin CLI entrypoint for Official Threads Insights sync (`threads_marjin_analytics`)."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.application.analytics.threads_analytics_service import ThreadsAnalyticsService
from src.core.logging_setup import setup_logging
from src.core.metrics import calculate_threads_engagement_rate
from src.domain.models import ThreadsAnalyticsSummary
from src.domain.protocols import GoogleWorkspaceProtocol, ThreadsClientProtocol

logger = logging.getLogger("threads_analytics")


def run_threads_analytics(
    *,
    dry_run: bool = False,
    window_days: int = 30,
    google_client: GoogleWorkspaceProtocol | None = None,
    threads_client: ThreadsClientProtocol | None = None,
    current_utc: datetime | None = None,
) -> ThreadsAnalyticsSummary:
    """Backward-compatible functional entrypoint delegating to `ThreadsAnalyticsService`."""
    service = ThreadsAnalyticsService.from_environment(
        google_client=google_client,
        threads_client=threads_client,
    )
    return service.run(
        dry_run=dry_run,
        window_days=window_days,
        current_utc=current_utc,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Official Threads API post metrics sync to Google Sheets."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch Threads metrics without modifying Google Sheets.",
    )
    parser.add_argument(
        "--window-days",
        type=int,
        default=30,
        help="Re-sync Threads posts published within the last N days (default: 30).",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = build_arg_parser().parse_args(argv)
    setup_logging(verbose=args.verbose)
    try:
        summary = run_threads_analytics(
            dry_run=args.dry_run,
            window_days=args.window_days,
        )
    except Exception as exc:
        logger.exception("Fatal error in threads_analytics: %s", exc)
        return 1

    return 1 if summary.errors > 0 else 0


__all__ = [
    "ThreadsAnalyticsService",
    "ThreadsAnalyticsSummary",
    "build_arg_parser",
    "calculate_threads_engagement_rate",
    "main",
    "run_threads_analytics",
]

if __name__ == "__main__":
    sys.exit(main())
