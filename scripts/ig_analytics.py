"""Thin CLI entrypoint for Instagram + Facebook + Weekly + Cross-Platform analytics sync."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.application.analytics.ig_analytics_service import InstagramAnalyticsService
from src.application.analytics.weekly_aggregator import build_weekly_summary_rows
from src.core.logging_setup import setup_logging
from src.core.metrics import (
    calculate_rates,
    classify_evaluation_note,
    classify_weekly_recommendation,
    compute_follower_delta,
    merge_metric_value,
    to_number as _to_number,
)
from src.core.schemas import IMAGE_CAROUSEL_METRICS, REELS_METRICS, STORY_METRICS
from src.domain.models import AnalyticsSummary
from src.domain.protocols import (
    FacebookAnalyticsProtocol,
    GoogleWorkspaceProtocol,
    InstagramClientProtocol,
)
from src.infrastructure.meta.facebook_analytics import FacebookAnalyticsClient

logger = logging.getLogger("ig_analytics")


def run_analytics(
    *,
    dry_run: bool = False,
    feed_window_days: int = 30,
    google_client: GoogleWorkspaceProtocol | None = None,
    meta_client: InstagramClientProtocol | None = None,
    fb_analytics_client: FacebookAnalyticsProtocol | None = None,
    enable_fb_analytics: bool | None = None,
    current_utc: datetime | None = None,
) -> AnalyticsSummary:
    """Backward-compatible functional entrypoint delegating to `InstagramAnalyticsService`."""
    service = InstagramAnalyticsService.from_environment(
        google_client=google_client,
        meta_client=meta_client,
        fb_analytics_client=fb_analytics_client,
        enable_fb_analytics=enable_fb_analytics,
    )
    return service.run(
        dry_run=dry_run,
        feed_window_days=feed_window_days,
        current_utc=current_utc,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Instagram & Facebook Page Insights + daily & cross-platform evaluation sync."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch Meta Insights and compute evaluations without modifying Google Sheets.",
    )
    parser.add_argument(
        "--feed-window-days",
        type=int,
        default=30,
        help="Re-sync Feed posts published within the last N days (default: 30).",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = build_arg_parser().parse_args(argv)
    setup_logging(verbose=args.verbose)
    try:
        summary = run_analytics(
            dry_run=args.dry_run,
            feed_window_days=args.feed_window_days,
        )
    except Exception as exc:
        logger.exception("Fatal error in ig_analytics: %s", exc)
        return 1

    return 1 if summary.media_errors > 0 else 0


__all__ = [
    "AnalyticsSummary",
    "FacebookAnalyticsClient",
    "IMAGE_CAROUSEL_METRICS",
    "InstagramAnalyticsService",
    "REELS_METRICS",
    "STORY_METRICS",
    "_to_number",
    "build_arg_parser",
    "build_weekly_summary_rows",
    "calculate_rates",
    "classify_evaluation_note",
    "classify_weekly_recommendation",
    "compute_follower_delta",
    "main",
    "merge_metric_value",
    "run_analytics",
]

if __name__ == "__main__":
    sys.exit(main())
