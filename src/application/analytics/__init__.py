"""Analytics use-case services and aggregators across Instagram, Facebook, and Threads."""

from src.application.analytics.cross_platform_aggregator import (
    CrossPlatformAggregator,
    build_cross_platform_summary_rows,
    sync_cross_platform_summary,
)
from src.application.analytics.ig_analytics_service import InstagramAnalyticsService
from src.application.analytics.threads_analytics_service import ThreadsAnalyticsService
from src.application.analytics.weekly_aggregator import (
    WeeklySummaryAggregator,
    build_weekly_summary_rows,
)

__all__ = [
    "CrossPlatformAggregator",
    "InstagramAnalyticsService",
    "ThreadsAnalyticsService",
    "WeeklySummaryAggregator",
    "build_cross_platform_summary_rows",
    "build_weekly_summary_rows",
    "sync_cross_platform_summary",
]
