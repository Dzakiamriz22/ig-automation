"""Unit tests verifying SOLID OOP architecture, Protocols, and DI contracts."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock

from src.application.publishing.threads_autopost_service import ThreadsAutopostService
from src.domain.exceptions import GraphAPIError, MetaAPIError, ThreadsAPIError
from src.domain.models import QueueItem, ThreadsQueueItem
from src.domain.protocols import (
    AssetStagerProtocol,
    FacebookAnalyticsProtocol,
    FacebookPublisherProtocol,
    InstagramClientProtocol,
    ThreadsClientProtocol,
)
from src.domain.validators import GridIntegrityGuard
from src.infrastructure.github.cdn_stager import GitHubCdnStager
from src.infrastructure.http.graph_http import GraphHttpClient
from src.infrastructure.meta.facebook_analytics import FacebookAnalyticsClient
from src.infrastructure.meta.facebook_base import FacebookPageBaseClient
from src.infrastructure.meta.facebook_publisher import FacebookPagePublisher
from src.infrastructure.meta.instagram_client import MetaGraphClient
from src.infrastructure.threads.threads_client import ThreadsGraphClient


class TestSolidArchitecture(unittest.TestCase):
    def test_exception_and_client_inheritance_lsp(self) -> None:
        self.assertTrue(issubclass(MetaAPIError, GraphAPIError))
        self.assertTrue(issubclass(ThreadsAPIError, GraphAPIError))

        self.assertTrue(issubclass(MetaGraphClient, GraphHttpClient))
        self.assertTrue(issubclass(FacebookPageBaseClient, GraphHttpClient))
        self.assertTrue(issubclass(FacebookPagePublisher, FacebookPageBaseClient))
        self.assertTrue(issubclass(FacebookAnalyticsClient, FacebookPageBaseClient))
        self.assertTrue(issubclass(ThreadsGraphClient, GraphHttpClient))

    def test_concrete_adapters_satisfy_domain_protocols(self) -> None:
        self.assertIsInstance(MetaGraphClient("1", "tok"), InstagramClientProtocol)
        self.assertIsInstance(FacebookPagePublisher("tok"), FacebookPublisherProtocol)
        self.assertIsInstance(FacebookAnalyticsClient("tok"), FacebookAnalyticsProtocol)
        self.assertIsInstance(ThreadsGraphClient("1", "tok"), ThreadsClientProtocol)
        self.assertIsInstance(GitHubCdnStager("tok", "org/repo"), AssetStagerProtocol)

    def test_grid_integrity_guard_blocks_feed_only_not_story(self) -> None:
        guard = GridIntegrityGuard()
        err_carousel = QueueItem(
            row_number=2,
            episode_id="EP01_CAROUSEL",
            grid_col="Kiri (1)",
            media_type="CAROUSEL",
            book_title="Book",
            drive_folder_id="f1",
            files="1.png,2.png",
            cover_file="",
            caption="cap",
            publish_at="2026-12-10T12:00:00+07:00",
            status="ERROR",
            ig_media_id="",
            error_log="boom",
            notes="",
        )
        next_reels = QueueItem(
            row_number=3,
            episode_id="EP01_REELS",
            grid_col="Tengah (2)",
            media_type="REELS",
            book_title="Book",
            drive_folder_id="f2",
            files="v.mp4",
            cover_file="c.png",
            caption="cap",
            publish_at="2026-12-12T18:00:00+07:00",
            status="READY",
            ig_media_id="",
            error_log="",
            notes="",
        )
        story = QueueItem(
            row_number=4,
            episode_id="EP01_STORY_01",
            grid_col="Story",
            media_type="STORY",
            book_title="Book",
            drive_folder_id="f3",
            files="s.png",
            cover_file="",
            caption="",
            publish_at="2026-12-12T19:00:00+07:00",
            status="READY",
            ig_media_id="",
            error_log="",
            notes="",
        )

        self.assertTrue(guard.inspect_existing_error(err_carousel))
        self.assertTrue(guard.is_blocked)
        self.assertTrue(guard.should_block(next_reels))
        self.assertFalse(guard.should_block(story))

    def test_threads_autopost_service_pure_dependency_injection(self) -> None:
        slept: list[float] = []
        google = MagicMock()
        google.get_spreadsheet_metadata.return_value = {"tabs": ["threads_marjin_queue"]}
        google.read_threads_queue.return_value = [
            ThreadsQueueItem(
                row_number=2,
                post_id="TH_DI_01",
                episode_ref="EP02",
                media_type="TEXT",
                drive_file_ids="",
                text="Pure DI test",
                topic_tag="Testing",
                self_reply_text="Follow up reply",
                publish_at="2026-12-15T10:00:00+07:00",
                status="READY",
                threads_post_id="",
                threads_reply_id="",
                published_at="",
                error_log="",
            )
        ]

        threads = MagicMock()
        threads.create_text_container.side_effect = ["c_main", "c_reply"]
        threads.wait_for_container.return_value = "FINISHED"
        threads.publish_container.side_effect = ["p_main", "p_reply"]

        service = ThreadsAutopostService(
            google_client=google,
            threads_client=threads,
            sleep_fn=lambda sec: slept.append(sec),
            randint_fn=lambda low, high: low + 5,
        )
        summary = service.run(
            dry_run=False,
            current_utc=datetime(2026, 12, 15, 5, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(summary.published, 1)
        self.assertEqual(summary.replies_published, 1)
        self.assertEqual(slept, [15, 50.0])


if __name__ == "__main__":
    unittest.main()
