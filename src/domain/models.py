"""Domain entities and execution summary value objects."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class QueueItem:
    """Represents a single row in the `ig_marjin_queue` Google Sheet tab."""

    row_number: int
    episode_id: str
    grid_col: str
    media_type: str
    book_title: str
    drive_folder_id: str
    files: str
    cover_file: str
    caption: str
    publish_at: str
    status: str
    ig_media_id: str
    error_log: str
    notes: str
    fb_post_id: str = ""
    fb_error_log: str = ""

    @property
    def file_list(self) -> list[str]:
        """Return individual filenames split by comma, ignoring blanks."""
        return [item.strip() for item in self.files.split(",") if item.strip()]


@dataclass
class ThreadsQueueItem:
    """Represents a single row in the `threads_marjin_queue` Google Sheet tab."""

    row_number: int
    post_id: str
    episode_ref: str
    media_type: str
    drive_file_ids: str
    text: str
    topic_tag: str
    self_reply_text: str
    publish_at: str
    status: str
    threads_post_id: str
    threads_reply_id: str
    published_at: str
    error_log: str

    @property
    def file_id_list(self) -> list[str]:
        """Return Google Drive file IDs split by comma, ignoring blanks."""
        return [fid.strip() for fid in self.drive_file_ids.split(",") if fid.strip()]


@dataclass
class StagedAsset:
    """Tracks a file staged on the temporary `cdn-temp` branch for cleanup."""

    remote_path: str
    raw_url: str
    sha: str


@dataclass
class RunSummary:
    """Summary counters for an Instagram + Facebook autopost execution."""

    total_rows: int = 0
    eligible_rows: int = 0
    published: int = 0
    dry_run_validated: int = 0
    grid_blocked: int = 0
    errors: int = 0
    fb_published: int = 0
    fb_skipped: int = 0
    fb_errors: int = 0
    orphans_cleaned: int = 0


@dataclass
class ThreadsRunSummary:
    """Summary counters for a Threads autopost execution."""

    total_rows: int = 0
    eligible_rows: int = 0
    published: int = 0
    deferred_due_rows: int = 0
    replies_published: int = 0
    reply_errors: int = 0
    dry_run_validated: int = 0
    errors: int = 0
    orphans_cleaned: int = 0


@dataclass
class AnalyticsSummary:
    """Summary counters for an Instagram + Facebook + Weekly + Cross-Platform analytics sync."""

    media_synced: int = 0
    stories_expired_preserved: int = 0
    stories_low_views: int = 0
    feed_outside_window_skipped: int = 0
    media_errors: int = 0
    account_snapshot_synced: bool = False
    fb_media_synced: int = 0
    fb_errors: int = 0
    weekly_rows_synced: int = 0
    cross_platform_rows_synced: int = 0


@dataclass
class ThreadsAnalyticsSummary:
    """Summary counters for a Threads analytics sync run."""

    posts_synced: int = 0
    outside_window_skipped: int = 0
    cross_platform_rows_synced: int = 0
    errors: int = 0
