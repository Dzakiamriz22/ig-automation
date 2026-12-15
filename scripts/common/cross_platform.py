"""Cross-platform 3-platform (Instagram + Facebook Page + Threads) analytics aggregation."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Any

from scripts.common.config import (
    ANALYTICS_HEADERS,
    ANALYTICS_TAB,
    CROSS_PLATFORM_HEADERS,
    CROSS_PLATFORM_TAB,
    FB_ANALYTICS_HEADERS,
    FB_ANALYTICS_TAB,
    THREADS_ANALYTICS_HEADERS,
    THREADS_ANALYTICS_TAB,
    WIB,
    parse_iso_datetime,
)
from scripts.common.google_client import GoogleWorkspaceClient

logger = logging.getLogger(__name__)

_EPISODE_PREFIX_RE = re.compile(r"^(EP\d+)", re.IGNORECASE)


def _to_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        text = str(value).strip()
        return float(text) if text else None
    except ValueError:
        return None


def extract_episode_ref(value: str) -> str:
    """Normalize episode identifiers like 'EP01_CAROUSEL' or 'EP01' -> 'EP01'."""
    text = (value or "").strip()
    if not text:
        return ""
    match = _EPISODE_PREFIX_RE.match(text)
    if match:
        return match.group(1).upper()
    return text.split("_", 1)[0].strip().upper()


def _extract_iso_week_wib(published_at: str) -> str:
    text = (published_at or "").strip()
    if not text:
        return ""
    try:
        dt = parse_iso_datetime(text).astimezone(WIB)
    except ValueError:
        return ""
    iso_year, iso_week, _ = dt.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def _mean_or_blank(values: list[float]) -> float | str:
    if not values:
        return ""
    return round(sum(values) / len(values), 2)


def _normalize_platform_records(
    ig_rows: list[dict[str, Any]],
    fb_rows: list[dict[str, Any]],
    threads_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Convert IG, FB, and Threads rows into a uniform cross-platform record list."""
    records: list[dict[str, Any]] = []

    for r in ig_rows:
        reach = _to_float(r.get("reach"))
        views = _to_float(r.get("views"))
        exposure = reach if reach is not None else (views if views is not None else 0.0)
        interactions = sum(
            v
            for v in (
                _to_float(r.get("likes")),
                _to_float(r.get("comments")),
                _to_float(r.get("saved")),
                _to_float(r.get("shares")),
            )
            if v is not None
        )
        records.append(
            {
                "platform": "IG",
                "post_ref": str(r.get("episode_id") or r.get("ig_media_id") or "").strip(),
                "episode_ref": extract_episode_ref(str(r.get("episode_id", ""))),
                "week_wib": _extract_iso_week_wib(str(r.get("published_at", ""))),
                "exposure": exposure,
                "interactions": interactions,
                "er_pct": _to_float(r.get("er_by_reach_pct")),
            }
        )

    for r in fb_rows:
        reach = _to_float(r.get("reach"))
        views = _to_float(r.get("views"))
        exposure = reach if reach is not None else (views if views is not None else 0.0)
        interactions = sum(
            v
            for v in (
                _to_float(r.get("reactions")),
                _to_float(r.get("comments")),
                _to_float(r.get("shares")),
            )
            if v is not None
        )
        records.append(
            {
                "platform": "FB",
                "post_ref": str(r.get("episode_id") or r.get("fb_post_id") or "").strip(),
                "episode_ref": extract_episode_ref(str(r.get("episode_id", ""))),
                "week_wib": _extract_iso_week_wib(str(r.get("published_at", ""))),
                "exposure": exposure,
                "interactions": interactions,
                "er_pct": _to_float(r.get("er_by_reach_pct")),
            }
        )

    for r in threads_rows:
        views = _to_float(r.get("views"))
        exposure = views if views is not None else 0.0
        interactions = sum(
            v
            for v in (
                _to_float(r.get("likes")),
                _to_float(r.get("replies")),
                _to_float(r.get("reposts")),
                _to_float(r.get("quotes")),
            )
            if v is not None
        )
        records.append(
            {
                "platform": "THREADS",
                "post_ref": str(r.get("post_id") or r.get("threads_post_id") or "").strip(),
                "episode_ref": extract_episode_ref(
                    str(r.get("episode_ref") or r.get("post_id") or "")
                ),
                "week_wib": _extract_iso_week_wib(str(r.get("published_at", ""))),
                "exposure": exposure,
                "interactions": interactions,
                "er_pct": _to_float(r.get("engagement_rate_pct")),
            }
        )

    return records


def build_cross_platform_summary_rows(
    ig_rows: list[dict[str, Any]],
    fb_rows: list[dict[str, Any]],
    threads_rows: list[dict[str, Any]],
    synced_at_str: str,
) -> list[dict[str, Any]]:
    """Build WEEKLY_PLATFORM and EPISODE_COMPARISON summary rows across IG, FB, and Threads."""
    records = _normalize_platform_records(ig_rows, fb_rows, threads_rows)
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
        avg_er = _mean_or_blank(er_vals)

        # Best post by ER%, tie-break by exposure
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
            mean_val = _mean_or_blank(p_vals)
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
                "avg_er_pct": _mean_or_blank(all_er_vals),
                "ig_er_pct": plat_ers["IG"],
                "fb_er_pct": plat_ers["FB"],
                "threads_er_pct": plat_ers["THREADS"],
                "winning_platform_or_top_post": winner,
                "last_synced_at": synced_at_str,
            }
        )

    return rows


def sync_cross_platform_summary(
    google_client: GoogleWorkspaceClient,
    *,
    existing_tabs_before_run: set[str],
    synced_at_str: str,
    dry_run: bool = False,
    ig_rows_override: list[dict[str, Any]] | None = None,
    fb_rows_override: list[dict[str, Any]] | None = None,
    threads_rows_override: list[dict[str, Any]] | None = None,
) -> int:
    """Compute and upsert `cross_platform_summary` across IG, FB, and Threads analytics tabs."""
    cp_tab_existed = CROSS_PLATFORM_TAB in existing_tabs_before_run
    if not dry_run:
        google_client.ensure_tab_with_headers(CROSS_PLATFORM_TAB, CROSS_PLATFORM_HEADERS)
    elif not cp_tab_existed:
        logger.info(
            "[DRY-RUN] Tab '%s' does not exist yet (would be created).",
            CROSS_PLATFORM_TAB,
        )

    if ig_rows_override is not None:
        ig_rows = ig_rows_override
    elif ANALYTICS_TAB in existing_tabs_before_run:
        ig_rows = [
            row for _, row in google_client.read_table_rows(ANALYTICS_TAB, ANALYTICS_HEADERS)
        ]
    else:
        ig_rows = []

    if fb_rows_override is not None:
        fb_rows = fb_rows_override
    elif FB_ANALYTICS_TAB in existing_tabs_before_run:
        fb_rows = [
            row for _, row in google_client.read_table_rows(FB_ANALYTICS_TAB, FB_ANALYTICS_HEADERS)
        ]
    else:
        fb_rows = []

    if threads_rows_override is not None:
        threads_rows = threads_rows_override
    elif THREADS_ANALYTICS_TAB in existing_tabs_before_run:
        threads_rows = [
            row
            for _, row in google_client.read_table_rows(
                THREADS_ANALYTICS_TAB, THREADS_ANALYTICS_HEADERS
            )
        ]
    else:
        threads_rows = []

    cp_rows = build_cross_platform_summary_rows(
        ig_rows, fb_rows, threads_rows, synced_at_str
    )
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
