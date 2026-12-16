"""Backward-compatible facade re-exporting cross-platform analytics aggregation."""

from __future__ import annotations

from src.application.analytics.cross_platform_aggregator import (
    CrossPlatformAggregator,
    build_cross_platform_summary_rows,
    sync_cross_platform_summary,
)
from src.core.metrics import extract_episode_ref

__all__ = [
    "CrossPlatformAggregator",
    "build_cross_platform_summary_rows",
    "extract_episode_ref",
    "sync_cross_platform_summary",
]
