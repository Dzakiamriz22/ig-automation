"""Unit tests for Official Threads API client, autopost, analytics, and token refresh."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, call, patch

from nacl import encoding, public
from PIL import Image

from scripts.common.config import CROSS_PLATFORM_TAB, THREADS_ANALYTICS_TAB, THREADS_QUEUE_TAB
from scripts.common.google_client import ThreadsQueueItem
from scripts.common.media_staging import StagedAsset
from scripts.common.threads_client import ThreadsAPIError, ThreadsGraphClient
from scripts.threads_analytics import (
    calculate_threads_engagement_rate,
    run_threads_analytics,
)
from scripts.threads_autopost import run_threads_autopost, validate_threads_item
from scripts.threads_refresh_token import encrypt_github_secret, run_refresh


def _make_threads_item(
    row_number: int,
    post_id: str,
    media_type: str,
    publish_at: str,
    *,
    drive_file_ids: str = "",
    text: str = "Ringkasan buku hari ini.",
    topic_tag: str = "BukuNonFiksi",
    self_reply_text: str = "",
    status: str = "READY",
    threads_post_id: str = "",
    threads_reply_id: str = "",
    published_at: str = "",
) -> ThreadsQueueItem:
    return ThreadsQueueItem(
        row_number=row_number,
        post_id=post_id,
        episode_ref="EP01",
        media_type=media_type,
        drive_file_ids=drive_file_ids,
        text=text,
        topic_tag=topic_tag,
        self_reply_text=self_reply_text,
        publish_at=publish_at,
        status=status,
        threads_post_id=threads_post_id,
        threads_reply_id=threads_reply_id,
        published_at=published_at,
        error_log="",
    )


def _mock_google_for_threads(items: list[ThreadsQueueItem]) -> MagicMock:
    google = MagicMock()
    google.get_spreadsheet_metadata.return_value = {
        "tabs": [THREADS_QUEUE_TAB, THREADS_ANALYTICS_TAB]
    }
    google.read_threads_queue.return_value = items
    google.get_drive_file_metadata.side_effect = lambda fid: {
        "id": fid,
        "name": f"{fid}.png",
        "mimeType": "image/png",
    }

    def _download(file_id: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (120, 150), (245, 241, 232, 255)).save(dest, format="PNG")
        return dest

    google.download_drive_file.side_effect = _download
    return google


def _mock_stager() -> MagicMock:
    stager = MagicMock()
    stager.cleanup_orphan_files.return_value = (0, [])
    stager.cleanup_all.return_value = []
    stager.stage_file.side_effect = lambda path, remote_path: StagedAsset(
        remote_path=remote_path,
        raw_url=f"https://raw.githubusercontent.com/org/repo/cdn-temp/{remote_path}",
        sha="abc123",
    )
    return stager


class TestThreadsValidationAndClient(unittest.TestCase):
    def test_validate_threads_item_constraints(self) -> None:
        validate_threads_item(
            _make_threads_item(2, "TH_01", "TEXT", "2026-12-15T12:00:00+07:00")
        )
        with self.assertRaises(ValueError):
            validate_threads_item(
                _make_threads_item(
                    2, "TH_LONG", "TEXT", "2026-12-15T12:00:00+07:00", text="a" * 501
                )
            )
        with self.assertRaises(ValueError):
            validate_threads_item(
                _make_threads_item(
                    2,
                    "TH_REPLY_LONG",
                    "TEXT",
                    "2026-12-15T12:00:00+07:00",
                    self_reply_text="b" * 501,
                )
            )
        with self.assertRaises(ValueError):
            validate_threads_item(
                _make_threads_item(
                    2, "TH_DOT", "TEXT", "2026-12-15T12:00:00+07:00", topic_tag="buku.bagus"
                )
            )
        with self.assertRaises(ValueError):
            validate_threads_item(
                _make_threads_item(
                    2, "TH_TAG_LONG", "TEXT", "2026-12-15T12:00:00+07:00", topic_tag="x" * 51
                )
            )
        with self.assertRaises(ValueError):
            validate_threads_item(
                _make_threads_item(
                    2, "TH_CAR_ONE", "CAROUSEL", "2026-12-15T12:00:00+07:00", drive_file_ids="id1"
                )
            )

    def test_threads_client_polling_and_insights_fallback(self) -> None:
        client = ThreadsGraphClient("th_user_1", "th_tok_1", max_retries=1)

        def _resp(code: int, payload: dict) -> MagicMock:
            r = MagicMock()
            r.status_code = code
            r.ok = 200 <= code < 300
            r.content = b"{}"
            r.json.return_value = payload
            r.text = str(payload)
            return r

        with patch("src.infrastructure.threads.threads_client.time.sleep") as mock_sleep:
            client.session.request = MagicMock(
                side_effect=[
                    _resp(200, {"status": "IN_PROGRESS"}),
                    _resp(200, {"status": "FINISHED"}),
                ]
            )
            self.assertEqual(client.wait_for_container("cont_1", poll_interval=5.0), "FINISHED")
            mock_sleep.assert_called_once_with(5.0)

        # Timeout after 12 polls
        with patch("src.infrastructure.threads.threads_client.time.sleep"):
            client.session.request = MagicMock(return_value=_resp(200, {"status": "IN_PROGRESS"}))
            with self.assertRaises(TimeoutError):
                client.wait_for_container("cont_2", poll_interval=5.0, max_attempts=12)

        # Insights fallback on Error 100
        client.session.request = MagicMock(
            side_effect=[
                _resp(400, {"error": {"message": "Metric invalid", "code": 100}}),
                _resp(200, {"data": [{"name": "views", "values": [{"value": 250}]}]}),
                _resp(200, {"data": [{"name": "likes", "values": [{"value": 15}]}]}),
                _resp(200, {"data": [{"name": "replies", "values": [{"value": 3}]}]}),
                _resp(200, {"data": [{"name": "reposts", "values": [{"value": 2}]}]}),
                _resp(400, {"error": {"message": "quotes unsupported", "code": 100}}),
            ]
        )
        parsed = client.get_post_insights("th_post_1")
        self.assertEqual(
            parsed,
            {"views": 250, "likes": 15, "replies": 3, "reposts": 2, "quotes": None},
        )


class TestThreadsAutopostPipeline(unittest.TestCase):
    def test_text_post_and_auto_self_reply_uses_human_like_jitter(self) -> None:
        now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        items = [
            _make_threads_item(
                2,
                "TH_01",
                "TEXT",
                "2026-12-15T12:00:00+07:00",
                text="Hook utama thread.",
                self_reply_text="Tulis buku favoritmu di bawah!",
            )
        ]
        google = _mock_google_for_threads(items)
        threads = MagicMock()
        threads.create_text_container.side_effect = ["c_main", "c_reply"]
        threads.publish_container.side_effect = ["th_post_100", "th_reply_200"]

        with (
            patch("scripts.threads_autopost.random.randint", side_effect=[22, 73]) as mock_rand,
            patch("scripts.threads_autopost.time.sleep") as mock_sleep,
        ):
            summary = run_threads_autopost(
                dry_run=False,
                google_client=google,
                threads_client=threads,
                stager=_mock_stager(),
                current_utc=now,
            )

        self.assertEqual(summary.published, 1)
        self.assertEqual(summary.deferred_due_rows, 0)
        self.assertEqual(summary.replies_published, 1)
        self.assertEqual(summary.errors, 0)
        self.assertEqual(mock_rand.call_args_list, [call(10, 45), call(45, 110)])
        self.assertEqual(mock_sleep.call_args_list, [call(22), call(73.0)])

        threads.create_text_container.assert_any_call(
            "Tulis buku favoritmu di bawah!",
            reply_to_id="th_post_100",
        )
        final_update = google.update_threads_queue_row.call_args_list[-1].kwargs
        self.assertEqual(final_update["status"], "PUBLISHED")
        self.assertEqual(final_update["threads_post_id"], "th_post_100")
        self.assertEqual(final_update["threads_reply_id"], "th_reply_200")

    def test_max_one_post_per_run_publishes_oldest_and_defers_rest(self) -> None:
        now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        # Intentionally unsorted in sheet: row 3 is oldest and must be published first
        items = [
            _make_threads_item(
                2, "TH_02", "TEXT", "2026-12-15T14:00:00+07:00", text="Post kedua"
            ),
            _make_threads_item(
                3, "TH_01", "TEXT", "2026-12-15T11:00:00+07:00", text="Post tertua"
            ),
            _make_threads_item(
                4, "TH_03", "TEXT", "2026-12-15T15:00:00+07:00", text="Post ketiga"
            ),
        ]
        google = _mock_google_for_threads(items)
        threads = MagicMock()
        threads.create_text_container.return_value = "c_oldest"
        threads.publish_container.return_value = "th_oldest_id"

        with (
            patch("scripts.threads_autopost.random.randint", return_value=15),
            patch("scripts.threads_autopost.time.sleep") as mock_sleep,
        ):
            summary = run_threads_autopost(
                dry_run=False,
                google_client=google,
                threads_client=threads,
                stager=_mock_stager(),
                current_utc=now,
            )

        self.assertEqual(summary.eligible_rows, 3)
        self.assertEqual(summary.published, 1)
        self.assertEqual(summary.deferred_due_rows, 2)
        self.assertEqual(summary.errors, 0)
        threads.create_text_container.assert_called_once_with(
            "Post tertua", topic_tag="BukuNonFiksi"
        )
        threads.publish_container.assert_called_once_with("c_oldest")
        mock_sleep.assert_called_once_with(15)
        google.update_threads_queue_row.assert_called_once()
        self.assertEqual(google.update_threads_queue_row.call_args.kwargs["row_number"], 3)

    def test_carousel_publishes_and_cleans_staging_even_if_reply_fails(self) -> None:
        now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        items = [
            _make_threads_item(
                2,
                "TH_CAR_01",
                "CAROUSEL",
                "2026-12-15T12:00:00+07:00",
                drive_file_ids="fid_1,fid_2",
                self_reply_text="Link ringkasan.",
            )
        ]
        google = _mock_google_for_threads(items)
        stager = _mock_stager()
        threads = MagicMock()
        threads.create_image_container.side_effect = ["item_1", "item_2"]
        threads.create_carousel_container.return_value = "parent_1"
        threads.publish_container.return_value = "th_car_99"
        threads.create_text_container.side_effect = ThreadsAPIError("Reply rate limited", code=32)

        with patch("scripts.threads_autopost.time.sleep"):
            summary = run_threads_autopost(
                dry_run=False,
                reply_delay_seconds=30.0,
                google_client=google,
                threads_client=threads,
                stager=stager,
                current_utc=now,
            )

        self.assertEqual(summary.published, 1)
        self.assertEqual(summary.replies_published, 0)
        self.assertEqual(summary.reply_errors, 1)
        self.assertEqual(summary.errors, 0)
        stager.cleanup_all.assert_called_once()
        final_update = google.update_threads_queue_row.call_args_list[-1].kwargs
        self.assertEqual(final_update["status"], "PUBLISHED")
        self.assertEqual(final_update["threads_post_id"], "th_car_99")
        self.assertIn("SelfReplyError", final_update["error_log"])

    def test_main_publish_failure_sets_failed_and_dry_run_writes_nothing(self) -> None:
        now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        items = [
            _make_threads_item(
                2,
                "TH_IMG_01",
                "IMAGE",
                "2026-12-15T12:00:00+07:00",
                drive_file_ids="fid_img",
                self_reply_text="Self reply",
            )
        ]
        google = _mock_google_for_threads(items)
        stager = _mock_stager()
        threads = MagicMock()

        dry_summary = run_threads_autopost(
            dry_run=True,
            google_client=google,
            threads_client=threads,
            stager=stager,
            current_utc=now,
        )
        self.assertEqual(dry_summary.dry_run_validated, 1)
        stager.stage_file.assert_not_called()
        threads.create_image_container.assert_not_called()
        google.update_threads_queue_row.assert_not_called()

        threads.create_image_container.side_effect = ThreadsAPIError("Bad image URL", code=100)
        with patch("scripts.threads_autopost.time.sleep"):
            live_summary = run_threads_autopost(
                dry_run=False,
                google_client=google,
                threads_client=threads,
                stager=stager,
                current_utc=now,
            )
        self.assertEqual(live_summary.errors, 1)
        self.assertEqual(live_summary.published, 0)
        stager.cleanup_all.assert_called_once()
        fail_update = google.update_threads_queue_row.call_args.kwargs
        self.assertEqual(fail_update["status"], "FAILED")
        self.assertIn("Bad image URL", fail_update["error_log"])


class TestThreadsAnalyticsAndRefresh(unittest.TestCase):
    def test_threads_analytics_sync_and_er_calculation(self) -> None:
        self.assertEqual(calculate_threads_engagement_rate(0, 10, 2, 1, 0), None)
        self.assertEqual(calculate_threads_engagement_rate(500, 20, 5, 3, 2), 6.0)

        now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        items = [
            _make_threads_item(
                2,
                "TH_01",
                "TEXT",
                "2026-12-15T12:00:00+07:00",
                status="PUBLISHED",
                threads_post_id="th_101",
                published_at="2026-12-15T12:05:00+07:00",
            )
        ]
        google = _mock_google_for_threads(items)
        google.read_table_rows.return_value = [
            (2, {"threads_post_id": "th_101", "views": 180, "likes": 10})
        ]
        threads = MagicMock()
        threads.get_post_details.return_value = {
            "permalink": "https://www.threads.net/t/101",
            "timestamp": "2026-12-15T05:05:00+0000",
        }
        threads.get_post_insights.return_value = {
            "views": 250,
            "likes": None,  # Existing likes=10 should be preserved!
            "replies": 4,
            "reposts": 3,
            "quotes": 1,
        }

        summary = run_threads_analytics(
            dry_run=False,
            google_client=google,
            threads_client=threads,
            current_utc=now,
        )
        self.assertEqual(summary.posts_synced, 1)
        self.assertEqual(summary.cross_platform_rows_synced, 2)
        self.assertEqual(summary.errors, 0)

        by_tab: dict[str, list[dict]] = {}
        for call_obj in google.upsert_table_row.call_args_list:
            tab_name = call_obj.args[0]
            by_tab.setdefault(tab_name, []).append(call_obj.args[3])

        upserted = by_tab[THREADS_ANALYTICS_TAB][0]
        self.assertEqual(upserted["views"], 250)
        self.assertEqual(upserted["likes"], 10)
        self.assertEqual(upserted["engagement_rate_pct"], 7.2)

        cp_rows = {r["summary_key"]: r for r in by_tab[CROSS_PLATFORM_TAB]}
        self.assertIn("EPISODE|EP01", cp_rows)
        self.assertEqual(cp_rows["EPISODE|EP01"]["winning_platform_or_top_post"], "THREADS")

    def test_refresh_token_encrypts_and_updates_secret_and_dotenv(self) -> None:
        sk = public.PrivateKey.generate()
        pub_b64 = sk.public_key.encode(encoder=encoding.Base64Encoder).decode("utf-8")
        encrypted_b64 = encrypt_github_secret(pub_b64, "new_secret_token_xyz")
        decrypted = public.SealedBox(sk).decrypt(
            encoding.Base64Encoder.decode(encrypted_b64.encode("utf-8"))
        )
        self.assertEqual(decrypted.decode("utf-8"), "new_secret_token_xyz")

        threads = MagicMock()
        threads.refresh_long_lived_token.return_value = {
            "access_token": "refreshed_th_tok",
            "expires_in": 5184000,
        }
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("THREADS_ACCESS_TOKEN=old_tok\nOTHER=1\n", encoding="utf-8")

            with patch("scripts.threads_refresh_token.update_github_repo_secret") as mock_gh:
                res = run_refresh(
                    dry_run=False,
                    update_env=True,
                    threads_client=threads,
                    gh_token="dummy_secret_updater_token",
                    gh_repo="org/repo",
                    dotenv_path=env_file,
                )

            self.assertTrue(res["secret_updated"])
            self.assertTrue(res["env_updated"])
            mock_gh.assert_called_once_with(
                repository="org/repo",
                gh_token="dummy_secret_updater_token",
                secret_name="THREADS_ACCESS_TOKEN",
                secret_value="refreshed_th_tok",
            )
            env_text = env_file.read_text(encoding="utf-8")
            self.assertIn("THREADS_ACCESS_TOKEN=refreshed_th_tok", env_text)
            self.assertIn("OTHER=1", env_text)


if __name__ == "__main__":
    unittest.main()
