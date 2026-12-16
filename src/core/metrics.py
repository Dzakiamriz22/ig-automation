"""Pure numeric parsing, rate formulas, and editorial evaluation classifiers."""

from __future__ import annotations

import re
from typing import Any

_EPISODE_PREFIX_RE = re.compile(r"^(EP\d+)", re.IGNORECASE)


def to_number(value: Any) -> int | float | None:
    """Convert non-empty numeric Sheet/API values to int or float, preserving blanks as None."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        text = str(value).strip()
        if not text:
            return None
        return float(text) if "." in text else int(text)
    except ValueError:
        return None


def to_float(value: Any) -> float | None:
    """Convert non-empty numeric value to float, or None."""
    num = to_number(value)
    return float(num) if num is not None else None


def mean_or_blank(values: list[float]) -> float | str:
    """Return rounded arithmetic mean for a non-empty list, or empty string."""
    if not values:
        return ""
    return round(sum(values) / len(values), 2)


def merge_metric_value(new_val: Any, existing_val: Any) -> int | float | str:
    """Prefer new non-null metric; otherwise preserve existing non-empty value (never overwrite with 0)."""
    parsed_new = to_number(new_val)
    if parsed_new is not None:
        return parsed_new
    parsed_existing = to_number(existing_val)
    if parsed_existing is not None:
        return parsed_existing
    return ""


def extract_episode_ref(value: str) -> str:
    """Normalize episode identifiers like `EP01_CAROUSEL` or `EP01` -> `EP01`."""
    text = (value or "").strip()
    if not text:
        return ""
    match = _EPISODE_PREFIX_RE.match(text)
    if match:
        return match.group(1).upper()
    return text.split("_", 1)[0].strip().upper()


def calculate_rates(
    reach: int | float | None,
    likes: int | float | None,
    comments: int | float | None,
    saved: int | float | None,
    shares: int | float | None,
) -> tuple[float | None, float | None, float | None]:
    """Compute `(save_rate_pct, share_rate_pct, er_by_reach_pct)` safely against zero/None."""
    reach_num = to_number(reach)
    if reach_num is None or reach_num <= 0:
        return None, None, None

    saved_num = to_number(saved)
    shares_num = to_number(shares)
    likes_num = to_number(likes)
    comments_num = to_number(comments)

    save_rate = round((saved_num / reach_num) * 100, 2) if saved_num is not None else None
    share_rate = round((shares_num / reach_num) * 100, 2) if shares_num is not None else None

    interaction_parts = [
        val for val in (likes_num, comments_num, saved_num, shares_num) if val is not None
    ]
    er_by_reach = (
        round((sum(interaction_parts) / reach_num) * 100, 2)
        if interaction_parts
        else None
    )
    return save_rate, share_rate, er_by_reach


def calculate_threads_engagement_rate(
    views: int | float | None,
    likes: int | float | None,
    replies: int | float | None,
    reposts: int | float | None,
    quotes: int | float | None,
) -> float | None:
    """Compute Threads engagement rate `(likes+replies+reposts+quotes)/views * 100` safely."""
    views_num = to_number(views)
    if views_num is None or views_num <= 0:
        return None
    valid_parts = [
        num
        for num in (
            to_number(likes),
            to_number(replies),
            to_number(reposts),
            to_number(quotes),
        )
        if num is not None
    ]
    if not valid_parts:
        return None
    return round((sum(valid_parts) / views_num) * 100, 2)


def classify_evaluation_note(
    reach: int | float | None,
    save_rate_pct: float | None,
    share_rate_pct: float | None,
    er_by_reach_pct: float | None,
    age_hours: float,
    *,
    low_views_waiting: bool = False,
) -> str:
    """Classify content performance for book/education editorial evaluation."""
    if low_views_waiting:
        return "LOW_VIEWS_WAITING"

    reach_num = to_number(reach)
    if age_hours < 24 or reach_num is None or reach_num < 100:
        return "COLLECTING_DATA"

    if (save_rate_pct is not None and save_rate_pct >= 5.0) or (
        share_rate_pct is not None and share_rate_pct >= 2.0
    ):
        return "TOP_PERFORMER"

    if er_by_reach_pct is not None and er_by_reach_pct >= 4.0:
        return "SOLID"

    if reach_num > 100 and er_by_reach_pct is not None and er_by_reach_pct < 2.0:
        return "NEEDS_HOOK_IMPROVEMENT"

    return "AVERAGE"


def classify_weekly_recommendation(
    avg_reach: float | None,
    avg_save_rate: float | None,
    avg_share_rate: float | None,
    avg_er: float | None,
) -> str:
    """Produce a concise strategic recommendation label for weekly AI producer planning."""
    if avg_reach is None or avg_reach < 100:
        return "COLLECTING_DATA"
    if avg_save_rate is not None and avg_save_rate >= 5.0:
        return "DOUBLE_DOWN_SAVE_HOOK"
    if avg_share_rate is not None and avg_share_rate >= 2.0:
        return "STRONG_SHAREABILITY"
    if avg_er is not None and avg_er >= 4.0:
        return "SOLID_MAINTAIN"
    if avg_er is not None and avg_er < 2.0:
        return "ITERATE_HOOK_AND_COVER"
    return "TEST_NEW_ANGLE"


def compute_follower_delta(
    current_followers: int | None,
    existing_daily_rows: dict[str, dict[str, Any]],
    today_wib: str,
) -> int | str:
    """Compute follower delta vs the most recent earlier `date_wib` snapshot."""
    if current_followers is None:
        return ""
    prior_dates = sorted(d for d in existing_daily_rows if d < today_wib)
    for prev_date in reversed(prior_dates):
        prev_followers = to_number(existing_daily_rows[prev_date].get("followers_count"))
        if prev_followers is not None:
            return int(current_followers - int(prev_followers))
    return ""
