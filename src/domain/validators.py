"""Domain validators, chronological queue sorters, and 3-column grid integrity guard."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Protocol, TypeVar

from src.core.schemas import (
    FEED_MEDIA_TYPES,
    THREADS_VALID_MEDIA_TYPES,
    VALID_MEDIA_TYPES,
)
from src.core.time_utils import parse_iso_datetime
from src.domain.models import QueueItem, ThreadsQueueItem

logger = logging.getLogger(__name__)

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


class _SchedulableItem(Protocol):
    row_number: int
    publish_at: str


TItem = TypeVar("TItem", bound=_SchedulableItem)


def sanitize_segment(value: str) -> str:
    """Convert arbitrary text into a safe filename/URL path segment."""
    cleaned = _SAFE_NAME_RE.sub("_", value.strip())
    return cleaned.strip("._") or "asset"


def _sort_chronologically(
    items: list[TItem],
) -> tuple[list[tuple[TItem, datetime]], list[TItem]]:
    valid: list[tuple[TItem, datetime]] = []
    invalid: list[TItem] = []

    for item in items:
        if not item.publish_at:
            invalid.append(item)
            continue
        try:
            dt = parse_iso_datetime(item.publish_at)
            valid.append((item, dt))
        except ValueError:
            invalid.append(item)

    valid.sort(key=lambda pair: (pair[1], pair[0].row_number))
    return valid, invalid


def sort_queue_chronologically(
    items: list[QueueItem],
) -> tuple[list[tuple[QueueItem, datetime]], list[QueueItem]]:
    """Sort Instagram queue items chronologically by `publish_at` (tie-break by row_number)."""
    return _sort_chronologically(items)


def sort_threads_queue_chronologically(
    items: list[ThreadsQueueItem],
) -> tuple[list[tuple[ThreadsQueueItem, datetime]], list[ThreadsQueueItem]]:
    """Sort Threads queue items chronologically by `publish_at` (tie-break by row_number)."""
    return _sort_chronologically(items)


class QueueItemValidator:
    """Validates mandatory invariants on an Instagram/Facebook `QueueItem`."""

    @staticmethod
    def validate(item: QueueItem) -> None:
        if item.media_type not in VALID_MEDIA_TYPES:
            raise ValueError(
                f"Unsupported media_type '{item.media_type}' on episode '{item.episode_id}'."
            )

        files = item.file_list
        if not files:
            raise ValueError(f"Column 'files' is empty on episode '{item.episode_id}'.")

        if item.media_type == "CAROUSEL":
            if not (2 <= len(files) <= 10):
                raise ValueError(
                    f"CAROUSEL '{item.episode_id}' requires 2 to 10 slides, got {len(files)}."
                )
        elif item.media_type == "REELS":
            if len(files) != 1:
                raise ValueError(
                    f"REELS '{item.episode_id}' requires exactly 1 video file, got {len(files)}."
                )
            if not item.cover_file.strip():
                raise ValueError(
                    f"REELS '{item.episode_id}' is missing mandatory 'cover_file' (4:5 espresso cover)."
                )
        elif item.media_type in {"IMAGE", "STORY"}:
            if len(files) != 1:
                raise ValueError(
                    f"{item.media_type} '{item.episode_id}' requires exactly 1 file, got {len(files)}."
                )


class ThreadsItemValidator:
    """Validates Official Threads API constraints on a `ThreadsQueueItem`."""

    MAX_TEXT_LENGTH = 500
    MAX_TOPIC_TAG_LENGTH = 50

    @classmethod
    def validate(cls, item: ThreadsQueueItem) -> None:
        if item.media_type not in THREADS_VALID_MEDIA_TYPES:
            raise ValueError(
                f"Unsupported Threads media_type '{item.media_type}' on '{item.post_id}'. "
                f"Allowed: {sorted(THREADS_VALID_MEDIA_TYPES)}."
            )

        if len(item.text) > cls.MAX_TEXT_LENGTH:
            raise ValueError(
                f"Column 'text' on '{item.post_id}' is {len(item.text)} chars (max {cls.MAX_TEXT_LENGTH})."
            )

        if item.media_type == "TEXT" and not item.text.strip():
            raise ValueError(f"TEXT post '{item.post_id}' requires non-empty 'text'.")

        if item.self_reply_text.strip() and len(item.self_reply_text) > cls.MAX_TEXT_LENGTH:
            raise ValueError(
                f"Column 'self_reply_text' on '{item.post_id}' is {len(item.self_reply_text)} chars "
                f"(max {cls.MAX_TEXT_LENGTH})."
            )

        topic = item.topic_tag.strip()
        if topic:
            if not (1 <= len(topic) <= cls.MAX_TOPIC_TAG_LENGTH):
                raise ValueError(
                    f"Column 'topic_tag' on '{item.post_id}' must be 1..{cls.MAX_TOPIC_TAG_LENGTH} chars, "
                    f"got {len(topic)}."
                )
            if "." in topic:
                raise ValueError(
                    f"Column 'topic_tag' on '{item.post_id}' cannot contain '.' ({topic!r})."
                )

        file_ids = item.file_id_list
        if item.media_type == "IMAGE":
            if len(file_ids) != 1:
                raise ValueError(
                    f"IMAGE post '{item.post_id}' requires exactly 1 Drive file ID, got {len(file_ids)}."
                )
        elif item.media_type == "CAROUSEL":
            if not (2 <= len(file_ids) <= 10):
                raise ValueError(
                    f"CAROUSEL post '{item.post_id}' requires 2 to 10 Drive file IDs, got {len(file_ids)}."
                )


class GridIntegrityGuard:
    """Enforces 3-column Feed grid integrity (Light - Espresso Dark - Light).

    If any earlier Feed item (`CAROUSEL`, `REELS`, `IMAGE`) is in `ERROR` or fails
    during this run, all subsequent Feed items are blocked while `STORY` items continue.
    """

    def __init__(self) -> None:
        self._blocked: bool = False
        self._reason: str = ""

    @property
    def is_blocked(self) -> bool:
        return self._blocked

    @property
    def reason(self) -> str:
        return self._reason

    @staticmethod
    def is_feed_item(item: QueueItem) -> bool:
        return item.media_type in FEED_MEDIA_TYPES

    def inspect_existing_error(self, item: QueueItem) -> bool:
        """Record an existing ERROR on a Feed item. Returns True if caller should skip row."""
        if self.is_feed_item(item) and item.status == "ERROR":
            if not self._blocked:
                self._blocked = True
                self._reason = (
                    f"Existing Feed ERROR at row {item.row_number} ({item.episode_id}, "
                    f"publish_at={item.publish_at})"
                )
                logger.warning("Grid integrity guard triggered: %s", self._reason)
            return True
        return False

    def should_block(self, item: QueueItem) -> bool:
        """Return True if this item must be skipped to protect the 3-column Feed grid."""
        return self._blocked and self.is_feed_item(item)

    def record_failure(self, item: QueueItem, exc: Exception) -> None:
        """Trip the guard when a Feed item fails during publishing."""
        if self.is_feed_item(item):
            self._blocked = True
            self._reason = (
                f"Feed publish failed at row {item.row_number} ({item.episode_id}): {exc}"
            )
            logger.warning(
                "Halting remaining Feed posts to preserve 3-column grid integrity."
            )


def validate_queue_item(item: QueueItem) -> None:
    """Functional facade delegating to `QueueItemValidator.validate`."""
    QueueItemValidator.validate(item)


def validate_threads_item(item: ThreadsQueueItem) -> None:
    """Functional facade delegating to `ThreadsItemValidator.validate`."""
    ThreadsItemValidator.validate(item)
