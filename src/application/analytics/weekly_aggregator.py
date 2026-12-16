"""Weekly editorial insights aggregator (`weekly_insights_summary`) for AI producer planning."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from src.core.metrics import (
    classify_weekly_recommendation,
    mean_or_blank,
    to_number,
)
from src.core.time_utils import extract_iso_week_wib


class WeeklySummaryAggregator:
    """Aggregates Instagram + Facebook performance by WIB ISO week across OVERALL, BOOK, and FORMAT."""

    @staticmethod
    def build_rows(
        ig_rows: list[dict[str, Any]],
        fb_rows: list[dict[str, Any]],
        synced_at_str: str,
    ) -> list[dict[str, Any]]:
        fb_reach_by_episode: dict[str, float] = defaultdict(float)
        for fb in fb_rows:
            ep = str(fb.get("episode_id", "")).strip()
            reach_num = to_number(fb.get("reach"))
            if ep and reach_num is not None:
                fb_reach_by_episode[ep] += float(reach_num)

        buckets: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)

        for row in ig_rows:
            week_wib = extract_iso_week_wib(str(row.get("published_at", "")))
            if not week_wib:
                continue

            buckets[(week_wib, "OVERALL", "ALL")].append(row)

            book = str(row.get("book_title", "")).strip()
            if book:
                buckets[(week_wib, "BOOK", book)].append(row)

            mtype = str(row.get("media_type", "")).strip().upper()
            if mtype:
                buckets[(week_wib, "FORMAT", mtype)].append(row)

        summary_rows: list[dict[str, Any]] = []
        for week_wib, dimension, label in sorted(buckets.keys()):
            group = buckets[(week_wib, dimension, label)]
            reaches = [
                float(v)
                for v in (to_number(r.get("reach")) for r in group)
                if v is not None
            ]
            views = [
                float(v)
                for v in (to_number(r.get("views")) for r in group)
                if v is not None
            ]
            save_rates = [
                float(v)
                for v in (to_number(r.get("save_rate_pct")) for r in group)
                if v is not None
            ]
            share_rates = [
                float(v)
                for v in (to_number(r.get("share_rate_pct")) for r in group)
                if v is not None
            ]
            er_rates = [
                float(v)
                for v in (to_number(r.get("er_by_reach_pct")) for r in group)
                if v is not None
            ]

            top_count = sum(
                1
                for r in group
                if str(r.get("evaluation_note", "")).strip() == "TOP_PERFORMER"
            )
            fb_total = sum(
                fb_reach_by_episode.get(str(r.get("episode_id", "")).strip(), 0.0)
                for r in group
            )
            fb_has_data = any(
                str(r.get("episode_id", "")).strip() in fb_reach_by_episode
                for r in group
            )

            avg_reach_val = mean_or_blank(reaches)
            avg_save_val = mean_or_blank(save_rates)
            avg_share_val = mean_or_blank(share_rates)
            avg_er_val = mean_or_blank(er_rates)

            recommendation = classify_weekly_recommendation(
                avg_reach_val if isinstance(avg_reach_val, float) else None,
                avg_save_val if isinstance(avg_save_val, float) else None,
                avg_share_val if isinstance(avg_share_val, float) else None,
                avg_er_val if isinstance(avg_er_val, float) else None,
            )

            summary_rows.append(
                {
                    "summary_key": f"{week_wib}|{dimension}|{label}",
                    "week_wib": week_wib,
                    "dimension": dimension,
                    "label": label,
                    "post_count": len(group),
                    "avg_ig_reach": avg_reach_val,
                    "avg_ig_views": mean_or_blank(views),
                    "avg_save_rate_pct": avg_save_val,
                    "avg_share_rate_pct": avg_share_val,
                    "avg_er_by_reach_pct": avg_er_val,
                    "top_performer_count": top_count,
                    "fb_total_reach": round(fb_total, 2) if fb_has_data else "",
                    "ai_recommendation": recommendation,
                    "last_synced_at": synced_at_str,
                }
            )

        return summary_rows


def build_weekly_summary_rows(
    ig_rows: list[dict[str, Any]],
    fb_rows: list[dict[str, Any]],
    synced_at_str: str,
) -> list[dict[str, Any]]:
    """Functional facade delegating to `WeeklySummaryAggregator.build_rows`."""
    return WeeklySummaryAggregator.build_rows(ig_rows, fb_rows, synced_at_str)
