"""Cross-platform 3-platform (Instagram + Facebook Page + Threads) analytics aggregator."""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any

from src.core.metrics import extract_episode_ref, mean_or_blank, to_float
from src.core.schemas import (
    ANALYTICS_HEADERS,
    ANALYTICS_TAB,
    CROSS_PLATFORM_HEADERS,
    CROSS_PLATFORM_TAB,
    FB_ANALYTICS_HEADERS,
    FB_ANALYTICS_TAB,
    THREADS_ANALYTICS_HEADERS,
    THREADS_ANALYTICS_TAB,
)
from src.core.time_utils import extract_iso_week_wib
from src.domain.protocols import GoogleWorkspaceProtocol

logger = logging.getLogger(__name__)


class CrossPlatformAggregator:
    """Normalizes and aggregates IG, FB, and Threads metrics into `cross_platform_summary`."""

    @staticmethod
    def _normalize_ig(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for r in rows:
            reach = to_float(r.get("reach"))
            views = to_float(r.get("views"))
            exposure = reach if reach is not None else (views if views is not None else 0.0)
            interactions = sum(
                v
                for v in (
                    to_float(r.get("likes")),
                    to_float(r.get("comments")),
                    to_float(r.get("saved")),
                    to_float(r.get("shares")),
                )
                if v is not None
            )
            out.append(
                {
                    "platform": "IG",
                    "post_ref": str(r.get("episode_id") or r.get("ig_media_id") or "").strip(),
                    "episode_ref": extract_episode_ref(str(r.get("episode_id", ""))),
                    "week_wib": extract_iso_week_wib(str(r.get("published_at", ""))),
                    "exposure": exposure,
                    "interactions": interactions,
                    "er_pct": to_float(r.get("er_by_reach_pct")),
                }
            )
        return out

    @staticmethod
    def _normalize_fb(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for r in rows:
            reach = to_float(r.get("reach"))
            views = to_float(r.get("views"))
            exposure = reach if reach is not None else (views if views is not None else 0.0)
            interactions = sum(
                v
                for v in (
                    to_float(r.get("reactions")),
                    to_float(r.get("comments")),
                    to_float(r.get("shares")),
                )
                if v is not None
            )
            out.append(
                {
                    "platform": "FB",
                    "post_ref": str(r.get("episode_id") or r.get("fb_post_id") or "").strip(),
                    "episode_ref": extract_episode_ref(str(r.get("episode_id", ""))),
                    "week_wib": extract_iso_week_wib(str(r.get("published_at", ""))),
                    "exposure": exposure,
                    "interactions": interactions,
                    "er_pct": to_float(r.get("er_by_reach_pct")),
                }
            )
        return out

    @staticmethod
    def _normalize_threads(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for r in rows:
            views = to_float(r.get("views"))
            exposure = views if views is not None else 0.0
            interactions = sum(
                v
                for v in (
                    to_float(r.get("likes")),
                    to_float(r.get("replies")),
                    to_float(r.get("reposts")),
                    to_float(r.get("quotes")),
                )
                if v is not None
            )
            out.append(
                {
                    "platform": "THREADS",
                    "post_ref": str(r.get("post_id") or r.get("threads_post_id") or "").strip(),
                    "episode_ref": extract_episode_ref(
                        str(r.get("episode_ref") or r.get("post_id") or "")
                    ),
                    "week_wib": extract_iso_week_wib(str(r.get("published_at", ""))),
                    "exposure": exposure,
                    "interactions": interactions,
                    "er_pct": to_float(r.get("engagement_rate_pct")),
                }
            )
        return out

    @classmethod
    def build_rows(
        cls,
        ig_rows: list[dict[str, Any]],
        fb_rows: list[dict[str, Any]],
        threads_rows: list[dict[str, Any]],
        synced_at_str: str,
    ) -> list[dict[str, Any]]:
        """Build `WEEKLY_PLATFORM` and `EPISODE_COMPARISON` rows across IG, FB, and Threads."""
        records = (
            cls._normalize_ig(ig_rows)
            + cls._normalize_fb(fb_rows)
            + cls._normalize_threads(threads_rows)
        )
        rows: list[dict[str, Any]] = []

        # 1. Weekly summary per platform (IG, FB, THREADS)
        by_week_platform: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for rec in records:
            if rec["week_wib"]:
                by_week_platform[(rec["week_wib"], rec["platform"])].append(rec)

        for week_wib, platform in sorted(by_week_platform.keys()):
            group = by_week_platform[(week_wib, platform)]
            total_exposure = round(sum(r["exposure"] for r in group), 2)
            total_interactions = int(round(sum(r["interactions"] for r in group)))
            er_vals = [r["er_pct"] for r in group if r["er_pct"] is not None]
            avg_er = mean_or_blank(er_vals)

            top_rec = max(
                group,
                key=lambda r: (
                    r["er_pct"] if r["er_pct"] is not None else -1.0,
                    r["exposure"],
                ),
            )
            rows.append(
                {
                    "summary_key": f"WEEKLY_PLATFORM|{week_wib}|{platform}",
                    "record_type": "WEEKLY_PLATFORM",
                    "period_or_episode": week_wib,
                    "platform": platform,
                    "posts_count": len(group),
                    "total_views_or_reach": total_exposure,
                    "total_interactions": total_interactions,
                    "avg_er_pct": avg_er,
                    "ig_er_pct": avg_er if platform == "IG" else "",
                    "fb_er_pct": avg_er if platform == "FB" else "",
                    "threads_er_pct": avg_er if platform == "THREADS" else "",
                    "winning_platform_or_top_post": top_rec["post_ref"],
                    "last_synced_at": synced_at_str,
                }
            )

        # 2. Episode comparison across all 3 platforms (EP01, EP02, ...)
        by_episode: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for rec in records:
            if rec["episode_ref"]:
                by_episode[rec["episode_ref"]].append(rec)

        for ep in sorted(by_episode.keys()):
            group = by_episode[ep]
            total_exposure = round(sum(r["exposure"] for r in group), 2)
            total_interactions = int(round(sum(r["interactions"] for r in group)))
            all_er_vals = [r["er_pct"] for r in group if r["er_pct"] is not None]

            plat_ers: dict[str, float | str] = {}
            numeric_plat_ers: dict[str, float] = {}
            for plat in ("IG", "FB", "THREADS"):
                p_vals = [
                    r["er_pct"]
                    for r in group
                    if r["platform"] == plat and r["er_pct"] is not None
                ]
                mean_val = mean_or_blank(p_vals)
                plat_ers[plat] = mean_val
                if isinstance(mean_val, float):
                    numeric_plat_ers[plat] = mean_val

            if not numeric_plat_ers:
                winner = "INSUFFICIENT_DATA"
            else:
                max_er = max(numeric_plat_ers.values())
                winners = [p for p, val in numeric_plat_ers.items() if val == max_er]
                winner = winners[0] if len(winners) == 1 else "TIE:" + "+".join(winners)

            rows.append(
                {
                    "summary_key": f"EPISODE|{ep}",
                    "record_type": "EPISODE_COMPARISON",
                    "period_or_episode": ep,
                    "platform": "ALL_3_PLATFORMS",
                    "posts_count": len(group),
                    "total_views_or_reach": total_exposure,
                    "total_interactions": total_interactions,
                    "avg_er_pct": mean_or_blank(all_er_vals),
                    "ig_er_pct": plat_ers["IG"],
                    "fb_er_pct": plat_ers["FB"],
                    "threads_er_pct": plat_ers["THREADS"],
                    "winning_platform_or_top_post": winner,
                    "last_synced_at": synced_at_str,
                }
            )

        return rows

    @classmethod
    def sync(
        cls,
        google_client: GoogleWorkspaceProtocol,
        *,
        existing_tabs_before_run: set[str],
        synced_at_str: str,
        dry_run: bool = False,
        ig_rows_override: list[dict[str, Any]] | None = None,
        fb_rows_override: list[dict[str, Any]] | None = None,
        threads_rows_override: list[dict[str, Any]] | None = None,
    ) -> int:
        """Compute and upsert `cross_platform_summary` across IG, FB, and Threads tabs."""
        cp_tab_existed = CROSS_PLATFORM_TAB in existing_tabs_before_run
        if not dry_run:
            google_client.ensure_tab_with_headers(
                CROSS_PLATFORM_TAB, CROSS_PLATFORM_HEADERS
            )
        elif not cp_tab_existed:
            logger.info(
                "[DRY-RUN] Tab '%s' does not exist yet (would be created).",
                CROSS_PLATFORM_TAB,
            )

        ig_rows = cls._resolve_source_rows(
            google_client,
            ANALYTICS_TAB,
            ANALYTICS_HEADERS,
            existing_tabs_before_run,
            ig_rows_override,
        )
        fb_rows = cls._resolve_source_rows(
            google_client,
            FB_ANALYTICS_TAB,
            FB_ANALYTICS_HEADERS,
            existing_tabs_before_run,
            fb_rows_override,
        )
        threads_rows = cls._resolve_source_rows(
            google_client,
            THREADS_ANALYTICS_TAB,
            THREADS_ANALYTICS_HEADERS,
            existing_tabs_before_run,
            threads_rows_override,
        )

        cp_rows = cls.build_rows(ig_rows, fb_rows, threads_rows, synced_at_str)
        if not cp_rows:
            return 0

        row_index: dict[str, int] = {}
        if cp_tab_existed:
            for r_num, r_dict in google_client.read_table_rows(
                CROSS_PLATFORM_TAB, CROSS_PLATFORM_HEADERS
            ):
                key = str(r_dict.get("summary_key", "")).strip()
                if key:
                    row_index[key] = r_num

        synced = 0
        for row in cp_rows:
            if dry_run:
                logger.info(
                    "[DRY-RUN] Cross-platform summary upsert %s: %s",
                    row["summary_key"],
                    row,
                )
            else:
                google_client.upsert_table_row(
                    CROSS_PLATFORM_TAB,
                    CROSS_PLATFORM_HEADERS,
                    "summary_key",
                    row,
                    row_index,
                )
            synced += 1

        return synced

    @staticmethod
    def _resolve_source_rows(
        google_client: GoogleWorkspaceProtocol,
        tab_name: str,
        headers: list[str],
        existing_tabs: set[str],
        override: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        if override is not None:
            return override
        if tab_name in existing_tabs:
            return [row for _, row in google_client.read_table_rows(tab_name, headers)]
        return []


def build_cross_platform_summary_rows(
    ig_rows: list[dict[str, Any]],
    fb_rows: list[dict[str, Any]],
    threads_rows: list[dict[str, Any]],
    synced_at_str: str,
) -> list[dict[str, Any]]:
    """Functional facade delegating to `CrossPlatformAggregator.build_rows`."""
    return CrossPlatformAggregator.build_rows(
        ig_rows, fb_rows, threads_rows, synced_at_str
    )


def sync_cross_platform_summary(
    google_client: GoogleWorkspaceProtocol,
    *,
    existing_tabs_before_run: set[str],
    synced_at_str: str,
    dry_run: bool = False,
    ig_rows_override: list[dict[str, Any]] | None = None,
    fb_rows_override: list[dict[str, Any]] | None = None,
    threads_rows_override: list[dict[str, Any]] | None = None,
) -> int:
    """Functional facade delegating to `CrossPlatformAggregator.sync`."""
    return CrossPlatformAggregator.sync(
        google_client,
        existing_tabs_before_run=existing_tabs_before_run,
        synced_at_str=synced_at_str,
        dry_run=dry_run,
        ig_rows_override=ig_rows_override,
        fb_rows_override=fb_rows_override,
        threads_rows_override=threads_rows_override,
    )
