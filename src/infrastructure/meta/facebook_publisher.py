"""Facebook Page publisher supporting IMAGE, CAROUSEL, REELS (with fallback), and STORY."""

from __future__ import annotations

import logging
from typing import Any

from src.domain.exceptions import MetaAPIError
from src.infrastructure.meta.facebook_base import FacebookPageBaseClient

logger = logging.getLogger(__name__)


class FacebookPagePublisher(FacebookPageBaseClient):
    """Publish staged JPEG/MP4 assets to a Facebook Page using a dynamic Page Access Token."""

    def publish_image(self, image_url: str, caption: str) -> str:
        """Publish a single photo post to Facebook Page."""
        page_id, _, page_token = self.resolve_page_credentials()
        data: dict[str, Any] = {"url": image_url, "published": "true"}
        if caption:
            data["message"] = caption
        resp = self.execute_request(
            "POST",
            f"{self.base_url}/{page_id}/photos",
            headers={"Authorization": f"Bearer {page_token}"},
            data=data,
            timeout=120,
        )
        return str(resp.get("post_id") or resp.get("id"))

    def publish_carousel(self, image_urls: list[str], caption: str) -> str:
        """Publish a multi-photo album post to Facebook Page (`attached_media`)."""
        page_id, _, page_token = self.resolve_page_credentials()
        headers = {"Authorization": f"Bearer {page_token}"}
        attached_media: list[dict[str, str]] = []

        for idx, url in enumerate(image_urls, start=1):
            photo_resp = self.execute_request(
                "POST",
                f"{self.base_url}/{page_id}/photos",
                headers=headers,
                data={"url": url, "published": "false"},
                timeout=120,
            )
            fbid = str(photo_resp["id"])
            attached_media.append({"media_fbid": fbid})
            logger.debug(
                "Facebook unpublished slide %d/%d -> media_fbid=%s",
                idx,
                len(image_urls),
                fbid,
            )

        feed_body: dict[str, Any] = {"attached_media": attached_media}
        if caption:
            feed_body["message"] = caption
        feed_resp = self.execute_request(
            "POST",
            f"{self.base_url}/{page_id}/feed",
            headers=headers,
            json_body=feed_body,
            timeout=120,
        )
        return str(feed_resp["id"])

    def publish_reels(self, video_url: str, caption: str) -> str:
        """Publish Reels via Page Reels API (`video_reels`), falling back to `/videos`."""
        page_id, _, page_token = self.resolve_page_credentials()
        headers = {"Authorization": f"Bearer {page_token}"}

        try:
            start_resp = self.execute_request(
                "POST",
                f"{self.base_url}/{page_id}/video_reels",
                headers=headers,
                data={"upload_phase": "start"},
                timeout=120,
            )
            video_id = str(start_resp["video_id"])
            upload_url = str(
                start_resp.get("upload_url")
                or f"https://rupload.facebook.com/video-upload/{self.api_version}/{video_id}"
            )

            self.execute_request(
                "POST",
                upload_url,
                headers={
                    "Authorization": f"OAuth {page_token}",
                    "file_url": video_url,
                },
                timeout=300,
            )

            finish_data: dict[str, Any] = {
                "upload_phase": "finish",
                "video_id": video_id,
                "video_state": "PUBLISHED",
            }
            if caption:
                finish_data["description"] = caption
            finish_resp = self.execute_request(
                "POST",
                f"{self.base_url}/{page_id}/video_reels",
                headers=headers,
                data=finish_data,
                timeout=120,
            )
            return str(finish_resp.get("post_id") or finish_resp.get("id") or video_id)

        except (MetaAPIError, KeyError) as exc:
            logger.warning(
                "Facebook /video_reels failed (%s); falling back to /%s/videos...",
                exc,
                page_id,
            )
            fallback_data: dict[str, Any] = {"file_url": video_url}
            if caption:
                fallback_data["description"] = caption
            fallback_resp = self.execute_request(
                "POST",
                f"{self.base_url}/{page_id}/videos",
                headers=headers,
                data=fallback_data,
                timeout=300,
            )
            return str(fallback_resp.get("post_id") or fallback_resp["id"])

    def publish_story(self, image_url: str) -> str:
        """Publish a photo Story to Facebook Page (`photo_stories`)."""
        page_id, _, page_token = self.resolve_page_credentials()
        headers = {"Authorization": f"Bearer {page_token}"}
        photo_resp = self.execute_request(
            "POST",
            f"{self.base_url}/{page_id}/photos",
            headers=headers,
            data={"url": image_url, "published": "false"},
            timeout=120,
        )
        photo_id = str(photo_resp["id"])
        story_resp = self.execute_request(
            "POST",
            f"{self.base_url}/{page_id}/photo_stories",
            headers=headers,
            data={"photo_id": photo_id},
            timeout=120,
        )
        return str(story_resp.get("post_id") or story_resp.get("id") or photo_id)

    def crosspost(
        self,
        media_type: str,
        staged_urls: dict[str, Any],
        caption: str,
    ) -> str:
        """Dispatch Facebook Page cross-post for a staged media item."""
        if media_type == "IMAGE":
            return self.publish_image(staged_urls["images"][0], caption)
        if media_type == "CAROUSEL":
            return self.publish_carousel(staged_urls["images"], caption)
        if media_type == "REELS":
            return self.publish_reels(staged_urls["video_url"], caption)
        if media_type == "STORY":
            return self.publish_story(staged_urls["images"][0])
        raise ValueError(f"Unsupported media_type for Facebook crosspost: {media_type}")
