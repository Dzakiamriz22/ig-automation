"""Unit tests for `scripts.ig_autopost` and `scripts.common.media_staging`."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from PIL import Image

from scripts.common.config import WIB, parse_iso_datetime
from scripts.common.google_client import QueueItem
from scripts.common.media_staging import GitHubCdnStager, StagedAsset, convert_image_to_jpeg
from scripts.common.meta_client import MetaAPIError
from scripts.ig_autopost import (
    FacebookPagePublisher,
    _build_dry_run_payload,
    run_autopost,
    sort_queue_chronologically,
)


def _make_item(
    row_number: int,
    episode_id: str,
    media_type: str,
    publish_at: str,
    *,
    status: str = "READY",
    ig_media_id: str = "",
    files: str = "slide1.png",
    cover_file: str = "",
    drive_folder_id: str = "folder_123",
    caption: str = "Test caption",
    fb_post_id: str = "",
    fb_error_log: str = "",
) -> QueueItem:
    return QueueItem(
        row_number=row_number,
        episode_id=episode_id,
        grid_col="Kiri (1)" if media_type != "STORY" else "Story",
        media_type=media_type,
        book_title="Atomic Habits",
        drive_folder_id=drive_folder_id,
        files=files,
        cover_file=cover_file,
        caption=caption,
        publish_at=publish_at,
        status=status,
        ig_media_id=ig_media_id,
        error_log="",
        notes="",
        fb_post_id=fb_post_id,
        fb_error_log=fb_error_log,
    )


def _mock_google_with_png(items: list[QueueItem]) -> MagicMock:
    google = MagicMock()
    google.read_queue.return_value = items
    google.find_drive_file.side_effect = lambda folder_id, name: {
        "id": f"drive_{name}",
        "name": name,
    }

    def _download(file_id: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if file_id.endswith(".mp4"):
            dest.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        else:
            img = Image.new("RGBA", (100, 125), (28, 25, 23, 200))
            img.save(dest, format="PNG")
        return dest

    google.download_drive_file.side_effect = _download
    return google


def _mock_stager() -> MagicMock:
    stager = MagicMock()

    def _stage(local_path: Path, remote_path: str) -> StagedAsset:
        return StagedAsset(
            remote_path=remote_path,
            raw_url=f"https://raw.githubusercontent.com/org/repo/cdn-temp/{remote_path}",
            sha="deadbeef",
        )

    stager.stage_file.side_effect = _stage
    stager.cleanup_all.return_value = []
    stager.cleanup_orphan_files.return_value = (0, [])
    return stager


class TestAutopost(unittest.TestCase):
    def test_parse_iso_datetime_formats(self) -> None:
        dt_wib = parse_iso_datetime("2026-12-10T18:00:00+07:00")
        dt_z = parse_iso_datetime("2026-12-10T11:00:00Z")
        dt_compact = parse_iso_datetime("2026-12-10T11:00:00+0000")
        self.assertEqual(dt_wib.astimezone(timezone.utc), dt_z)
        self.assertEqual(dt_z, dt_compact)

        dt_naive = parse_iso_datetime("2026-12-10T18:00:00")
        self.assertEqual(dt_naive.tzinfo, WIB)

    def test_chronological_sorting(self) -> None:
        items = [
            _make_item(4, "EP01_SINGLE", "IMAGE", "2026-12-10T18:00:00+07:00"),
            _make_item(2, "EP01_CAROUSEL", "CAROUSEL", "2026-12-08T18:00:00+07:00", files="a.png,b.png"),
            _make_item(3, "EP01_REELS", "REELS", "2026-12-09T18:00:00+07:00", files="v.mp4", cover_file="c.png"),
        ]
        sorted_items, invalid = sort_queue_chronologically(items)
        self.assertEqual(invalid, [])
        self.assertEqual(
            [item.episode_id for item, _ in sorted_items],
            ["EP01_CAROUSEL", "EP01_REELS", "EP01_SINGLE"],
        )

    def test_convert_rgba_png_to_rgb_jpeg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "slide.png"
            dst = Path(tmp) / "slide.jpg"
            Image.new("RGBA", (108, 135), (245, 241, 232, 128)).save(src, format="PNG")

            meta = convert_image_to_jpeg(src, dst, quality=92)
            self.assertTrue(dst.exists())
            self.assertEqual((meta["width"], meta["height"]), (108, 135))
            with Image.open(dst) as out:
                self.assertEqual(out.format, "JPEG")
                self.assertEqual(out.mode, "RGB")

    def test_eligibility_ignores_non_ready_published_and_future(self) -> None:
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        items = [
            _make_item(2, "EP01_PLANNED", "IMAGE", "2026-12-10T10:00:00+07:00", status="PLANNED"),
            _make_item(3, "EP01_HAS_ID", "IMAGE", "2026-12-10T11:00:00+07:00", status="READY", ig_media_id="999"),
            _make_item(4, "EP01_FUTURE", "IMAGE", "2026-12-12T10:00:00+07:00", status="READY"),
            _make_item(5, "EP01_OK", "IMAGE", "2026-12-11T10:00:00+07:00", status="READY"),
        ]
        google = _mock_google_with_png(items)
        meta = MagicMock()
        meta.create_image_container.return_value = "c_1"
        meta.publish_container.return_value = "ig_1"
        stager = _mock_stager()

        summary = run_autopost(
            dry_run=False,
            google_client=google,
            meta_client=meta,
            stager=stager,
            current_utc=now,
        )

        self.assertEqual(summary.eligible_rows, 1)
        self.assertEqual(summary.published, 1)
        google.update_queue_row.assert_called_once_with(
            row_number=5,
            status="PUBLISHED",
            ig_media_id="ig_1",
            error_log="",
        )
        stager.cleanup_all.assert_called_once()

    def test_prior_feed_error_blocks_subsequent_feed_but_allows_story(self) -> None:
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        items = [
            _make_item(2, "EP01_CAROUSEL", "CAROUSEL", "2026-12-08T18:00:00+07:00", status="ERROR", files="s1.png,s2.png"),
            _make_item(3, "EP01_REELS", "REELS", "2026-12-09T18:00:00+07:00", status="READY", files="r.mp4", cover_file="c.png"),
            _make_item(4, "EP01_STORY_01", "STORY", "2026-12-09T19:00:00+07:00", status="READY", files="st.png"),
        ]
        google = _mock_google_with_png(items)
        meta = MagicMock()
        meta.create_story_container.return_value = "c_story"
        meta.publish_container.return_value = "ig_story_1"
        stager = _mock_stager()

        summary = run_autopost(
            dry_run=False,
            google_client=google,
            meta_client=meta,
            stager=stager,
            current_utc=now,
        )

        self.assertEqual(summary.grid_blocked, 1)
        self.assertEqual(summary.published, 1)
        meta.create_reels_container.assert_not_called()
        meta.create_story_container.assert_called_once()
        google.update_queue_row.assert_called_once_with(
            row_number=4,
            status="PUBLISHED",
            ig_media_id="ig_story_1",
            error_log="",
        )

    def test_reels_missing_cover_fails_and_blocks_next_feed_in_same_run(self) -> None:
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        items = [
            _make_item(2, "EP01_REELS", "REELS", "2026-12-09T18:00:00+07:00", files="r.mp4", cover_file=""),
            _make_item(3, "EP01_SINGLE", "IMAGE", "2026-12-10T18:00:00+07:00", files="single.png"),
            _make_item(4, "EP01_STORY_01", "STORY", "2026-12-10T19:00:00+07:00", files="story.png"),
        ]
        google = _mock_google_with_png(items)
        meta = MagicMock()
        meta.create_story_container.return_value = "c_story"
        meta.publish_container.return_value = "ig_story"
        stager = _mock_stager()

        summary = run_autopost(
            dry_run=False,
            google_client=google,
            meta_client=meta,
            stager=stager,
            current_utc=now,
        )

        self.assertEqual(summary.errors, 1)
        self.assertEqual(summary.grid_blocked, 1)
        self.assertEqual(summary.published, 1)
        meta.create_image_container.assert_not_called()

        # First update was ERROR on row 2, second was PUBLISHED on row 4
        calls = google.update_queue_row.call_args_list
        self.assertEqual(calls[0].kwargs["row_number"], 2)
        self.assertEqual(calls[0].kwargs["status"], "ERROR")
        self.assertIn("cover_file", calls[0].kwargs["error_log"])
        self.assertEqual(calls[1].kwargs["row_number"], 4)
        self.assertEqual(calls[1].kwargs["status"], "PUBLISHED")

    def test_carousel_aborts_if_one_child_fails_and_cleans_up_staging(self) -> None:
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        items = [
            _make_item(
                2,
                "EP01_CAROUSEL",
                "CAROUSEL",
                "2026-12-08T18:00:00+07:00",
                files="slide1.png,slide2.png,slide3.png",
            )
        ]
        google = _mock_google_with_png(items)
        meta = MagicMock()
        meta.create_image_container.side_effect = ["child_1", MetaAPIError("Slide 2 rejected", code=100)]
        stager = _mock_stager()

        summary = run_autopost(
            dry_run=False,
            google_client=google,
            meta_client=meta,
            stager=stager,
            current_utc=now,
        )

        self.assertEqual(summary.errors, 1)
        self.assertEqual(summary.published, 0)
        meta.create_carousel_container.assert_not_called()
        meta.publish_container.assert_not_called()
        stager.cleanup_all.assert_called_once()
        google.update_queue_row.assert_called_once()
        self.assertEqual(google.update_queue_row.call_args.kwargs["status"], "ERROR")

    def test_dry_run_makes_zero_external_writes(self) -> None:
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        items = [
            _make_item(
                2,
                "EP01_REELS",
                "REELS",
                "2026-12-09T18:00:00+07:00",
                files="reels.mp4",
                cover_file="cover.png",
            )
        ]
        google = _mock_google_with_png(items)
        meta = MagicMock()
        stager = _mock_stager()

        summary = run_autopost(
            dry_run=True,
            google_client=google,
            meta_client=meta,
            stager=stager,
            current_utc=now,
        )

        self.assertEqual(summary.dry_run_validated, 1)
        self.assertEqual(summary.errors, 0)
        stager.stage_file.assert_not_called()
        meta.create_reels_container.assert_not_called()
        google.update_queue_row.assert_not_called()

    def test_ignore_schedule_requires_dry_run_and_validates_future_ready_rows(self) -> None:
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        items = [
            _make_item(
                2,
                "EP01_FUTURE",
                "IMAGE",
                "2026-12-16T12:00:00+07:00",
                status="READY",
                files="single.png",
            )
        ]
        google = _mock_google_with_png(items)
        meta = MagicMock()
        stager = _mock_stager()

        with self.assertRaises(ValueError):
            run_autopost(
                dry_run=False,
                ignore_schedule=True,
                google_client=google,
                meta_client=meta,
                stager=stager,
                current_utc=now,
            )

        summary = run_autopost(
            dry_run=True,
            ignore_schedule=True,
            google_client=google,
            meta_client=meta,
            stager=stager,
            current_utc=now,
        )

        self.assertEqual(summary.eligible_rows, 1)
        self.assertEqual(summary.dry_run_validated, 1)
        self.assertEqual(summary.errors, 0)
        stager.stage_file.assert_not_called()
        meta.create_image_container.assert_not_called()
        google.update_queue_row.assert_not_called()


class TestFacebookCrosspost(unittest.TestCase):
    def _mock_response(self, status_code: int, payload: dict) -> MagicMock:
        resp = MagicMock()
        resp.status_code = status_code
        resp.ok = 200 <= status_code < 300
        resp.content = b"{}"
        resp.json.return_value = payload
        resp.text = str(payload)
        return resp

    def test_resolve_page_credentials_explicit_and_auto_marjin(self) -> None:
        accounts_resp = self._mock_response(
            200,
            {
                "data": [
                    {"id": "111", "name": "Other Page", "access_token": "tok_other"},
                    {"id": "222", "name": "Marjin", "access_token": "tok_marjin"},
                ]
            },
        )
        pub_auto = FacebookPagePublisher("sys_tok")
        pub_auto.session.request = MagicMock(return_value=accounts_resp)
        self.assertEqual(pub_auto.resolve_page_credentials(), ("222", "Marjin", "tok_marjin"))

        pub_explicit = FacebookPagePublisher("sys_tok", fb_page_id="111")
        pub_explicit.session.request = MagicMock(return_value=accounts_resp)
        self.assertEqual(pub_explicit.resolve_page_credentials(), ("111", "Other Page", "tok_other"))

        pub_missing = FacebookPagePublisher("sys_tok", fb_page_id="999")
        pub_missing.session.request = MagicMock(return_value=accounts_resp)
        with self.assertRaises(MetaAPIError):
            pub_missing.resolve_page_credentials()

    def test_fb_publish_image_carousel_story_and_reels_fallback(self) -> None:
        pub = FacebookPagePublisher("sys_tok", fb_page_id="222")
        pub._cached_page = ("222", "Marjin", "page_tok")

        # IMAGE
        pub.session.request = MagicMock(return_value=self._mock_response(200, {"post_id": "222_1"}))
        self.assertEqual(pub.publish_image("https://cdn/img.jpg", "Cap"), "222_1")

        # CAROUSEL
        pub.session.request = MagicMock(
            side_effect=[
                self._mock_response(200, {"id": "fbid_1"}),
                self._mock_response(200, {"id": "fbid_2"}),
                self._mock_response(200, {"id": "222_album"}),
            ]
        )
        self.assertEqual(
            pub.publish_carousel(["https://cdn/1.jpg", "https://cdn/2.jpg"], "Album"),
            "222_album",
        )
        feed_call = pub.session.request.call_args_list[-1]
        self.assertEqual(
            feed_call.kwargs["json"]["attached_media"],
            [{"media_fbid": "fbid_1"}, {"media_fbid": "fbid_2"}],
        )

        # STORY
        pub.session.request = MagicMock(
            side_effect=[
                self._mock_response(200, {"id": "photo_123"}),
                self._mock_response(200, {"post_id": "story_456"}),
            ]
        )
        self.assertEqual(pub.publish_story("https://cdn/story.jpg"), "story_456")

        # REELS primary 3-phase flow
        pub.session.request = MagicMock(
            side_effect=[
                self._mock_response(200, {"video_id": "vid_1", "upload_url": "https://rupload.facebook.com/up/vid_1"}),
                self._mock_response(200, {"success": True}),
                self._mock_response(200, {"post_id": "222_reel"}),
            ]
        )
        self.assertEqual(pub.publish_reels("https://cdn/reel.mp4", "Reels cap"), "222_reel")

        # REELS fallback to /videos when /video_reels fails
        pub.session.request = MagicMock(
            side_effect=[
                self._mock_response(400, {"error": {"message": "Reels endpoint blocked", "code": 100}}),
                self._mock_response(200, {"id": "222_vid_fallback"}),
            ]
        )
        self.assertEqual(pub.publish_reels("https://cdn/reel.mp4", "Reels cap"), "222_vid_fallback")

    def test_fb_failure_isolated_from_ig_grid_and_cleans_up_staging(self) -> None:
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        items = [
            _make_item(2, "EP01_CAROUSEL", "CAROUSEL", "2026-12-08T18:00:00+07:00", files="s1.png,s2.png"),
            _make_item(3, "EP01_SINGLE", "IMAGE", "2026-12-10T18:00:00+07:00", files="single.png"),
        ]
        google = _mock_google_with_png(items)
        meta = MagicMock()
        meta.create_image_container.side_effect = ["c1", "c2", "c3"]
        meta.create_carousel_container.return_value = "p1"
        meta.publish_container.side_effect = ["ig_car_1", "ig_img_2"]
        stager = _mock_stager()

        fb_pub = MagicMock()
        fb_pub.crosspost.side_effect = [
            MetaAPIError("FB permissions missing", code=200),
            "fb_post_2",
        ]

        summary = run_autopost(
            dry_run=False,
            google_client=google,
            meta_client=meta,
            stager=stager,
            fb_publisher=fb_pub,
            enable_fb_crosspost=True,
            current_utc=now,
        )

        # Both IG items published without triggering grid_blocked or IG errors!
        self.assertEqual(summary.published, 2)
        self.assertEqual(summary.errors, 0)
        self.assertEqual(summary.grid_blocked, 0)
        self.assertEqual(summary.fb_errors, 1)
        self.assertEqual(summary.fb_published, 1)

        google.ensure_queue_fb_headers.assert_called_once()
        self.assertEqual(stager.cleanup_all.call_count, 2)

        fb_calls = google.update_queue_fb_row.call_args_list
        self.assertEqual(fb_calls[0].kwargs["row_number"], 2)
        self.assertEqual(fb_calls[0].kwargs["fb_post_id"], "")
        self.assertIn("FB permissions missing", fb_calls[0].kwargs["fb_error_log"])
        self.assertEqual(fb_calls[1].kwargs["row_number"], 3)
        self.assertEqual(fb_calls[1].kwargs["fb_post_id"], "fb_post_2")
        self.assertEqual(fb_calls[1].kwargs["fb_error_log"], "")

    def test_fb_idempotency_and_story_toggle(self) -> None:
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        items = [
            _make_item(2, "EP01_IMG", "IMAGE", "2026-12-09T18:00:00+07:00", fb_post_id="already_fb_1"),
            _make_item(3, "EP01_STORY", "STORY", "2026-12-10T18:00:00+07:00"),
        ]
        google = _mock_google_with_png(items)
        meta = MagicMock()
        meta.create_image_container.return_value = "c_img"
        meta.create_story_container.return_value = "c_st"
        meta.publish_container.side_effect = ["ig_img", "ig_st"]
        stager = _mock_stager()
        fb_pub = MagicMock()

        summary = run_autopost(
            dry_run=False,
            google_client=google,
            meta_client=meta,
            stager=stager,
            fb_publisher=fb_pub,
            enable_fb_crosspost=True,
            fb_crosspost_stories=False,
            current_utc=now,
        )

        self.assertEqual(summary.published, 2)
        self.assertEqual(summary.fb_skipped, 2)
        self.assertEqual(summary.fb_published, 0)
        fb_pub.crosspost.assert_not_called()

    def test_dry_run_includes_facebook_preview(self) -> None:
        item = _make_item(2, "EP01_SINGLE", "IMAGE", "2026-12-10T18:00:00+07:00", files="single.png")
        prepared = {
            "media_type": "IMAGE",
            "images": [{"remote_name": "01_single.jpg", "width": 1080, "height": 1350, "size_bytes": 1000}],
        }
        preview = _build_dry_run_payload(
            item,
            prepared,
            "cdn-temp",
            "org/repo",
            enable_fb_crosspost=True,
            fb_page_id="page_42",
        )
        self.assertIn("facebook_crosspost_preview", preview)
        self.assertEqual(preview["facebook_crosspost_preview"]["endpoint"], "POST /page_42/photos")


class TestOrphanCleanup(unittest.TestCase):
    def _mock_resp(self, status_code: int, payload: object) -> MagicMock:
        resp = MagicMock()
        resp.status_code = status_code
        resp.ok = 200 <= status_code < 300
        resp.json.return_value = payload
        return resp

    def test_cleanup_orphan_files_only_sweeps_old_staging_blobs(self) -> None:
        now = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
        stager = GitHubCdnStager(token="tok", repository="org/repo", branch="cdn-temp")

        tree_payload = {
            "tree": [
                {"path": "README.md", "type": "blob", "sha": "sha_readme"},
                {"path": "staging/old/slide1.jpg", "type": "blob", "sha": "sha_old"},
                {"path": "staging/fresh/slide2.jpg", "type": "blob", "sha": "sha_fresh"},
                {"path": "staging/old", "type": "tree", "sha": "sha_dir"},
            ]
        }
        old_commit = [{"commit": {"committer": {"date": "2026-12-12T06:00:00Z"}}}]
        fresh_commit = [{"commit": {"committer": {"date": "2026-12-12T09:15:00Z"}}}]

        stager.session.get = MagicMock(
            side_effect=[
                self._mock_resp(200, tree_payload),
                self._mock_resp(200, old_commit),
                self._mock_resp(200, fresh_commit),
            ]
        )
        stager.cleanup_asset = MagicMock()

        deleted, errors = stager.cleanup_orphan_files(max_age_hours=2.0, current_utc=now)
        self.assertEqual(deleted, 1)
        self.assertEqual(errors, [])
        stager.cleanup_asset.assert_called_once()
        deleted_asset = stager.cleanup_asset.call_args.args[0]
        self.assertEqual(deleted_asset.remote_path, "staging/old/slide1.jpg")
        self.assertEqual(deleted_asset.sha, "sha_old")

    def test_cleanup_orphan_files_returns_zero_when_branch_missing(self) -> None:
        stager = GitHubCdnStager(token="tok", repository="org/repo", branch="cdn-temp")
        stager.session.get = MagicMock(return_value=self._mock_resp(404, {}))
        deleted, errors = stager.cleanup_orphan_files()
        self.assertEqual((deleted, errors), (0, []))

    def test_run_autopost_runs_orphan_sweep_in_live_mode(self) -> None:
        now = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
        google = MagicMock()
        google.read_queue.return_value = []
        meta = MagicMock()
        stager = _mock_stager()
        stager.cleanup_orphan_files.return_value = (2, [])

        summary = run_autopost(
            dry_run=False,
            google_client=google,
            meta_client=meta,
            stager=stager,
            current_utc=now,
        )
        self.assertEqual(summary.orphans_cleaned, 2)
        stager.cleanup_orphan_files.assert_called_once()


if __name__ == "__main__":
    unittest.main()
