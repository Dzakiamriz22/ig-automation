"""Shared Facebook Page base client handling dynamic `/me/accounts` Page Token resolution."""

from __future__ import annotations

from typing import Any

from src.core.settings import DEFAULT_META_API_VERSION
from src.domain.exceptions import MetaAPIError
from src.infrastructure.http.graph_http import GraphHttpClient


class FacebookPageBaseClient(GraphHttpClient):
    """Base client resolving and caching `(page_id, page_name, page_access_token)`."""

    service_label = "Facebook API"
    error_cls = MetaAPIError

    def __init__(
        self,
        meta_access_token: str,
        *,
        fb_page_id: str = "",
        api_version: str = DEFAULT_META_API_VERSION,
        max_retries: int = 4,
        preferred_page_name: str = "marjin",
    ) -> None:
        super().__init__(
            base_url=f"https://graph.facebook.com/{api_version}",
            max_retries=max_retries,
        )
        self.meta_access_token = meta_access_token
        self.fb_page_id = fb_page_id.strip()
        self.api_version = api_version
        self._preferred_page_name = preferred_page_name.strip().lower()
        self._cached_page: tuple[str, str, str] | None = None

    def resolve_page_credentials(self) -> tuple[str, str, str]:
        """Fetch `(page_id, page_name, page_access_token)` dynamically via `/me/accounts`."""
        if self._cached_page is not None:
            return self._cached_page

        resp = self.execute_request(
            "GET",
            f"{self.base_url}/me/accounts",
            headers={"Authorization": f"Bearer {self.meta_access_token}"},
            params={"fields": "id,name,access_token"},
            timeout=60,
        )
        pages = resp.get("data", [])
        if not isinstance(pages, list) or not pages:
            raise MetaAPIError(
                "No Facebook Pages returned by /me/accounts for this token."
            )

        chosen: dict[str, Any] | None = None
        if self.fb_page_id:
            for page in pages:
                if str(page.get("id", "")).strip() == self.fb_page_id:
                    chosen = page
                    break
            if chosen is None:
                available = [f"{p.get('name')} ({p.get('id')})" for p in pages]
                raise MetaAPIError(
                    f"Configured FB_PAGE_ID '{self.fb_page_id}' not found in /me/accounts: {available}"
                )
        else:
            if self._preferred_page_name:
                for page in pages:
                    if (
                        str(page.get("name", "")).strip().lower()
                        == self._preferred_page_name
                    ):
                        chosen = page
                        break
            if chosen is None:
                chosen = pages[0]

        page_id = str(chosen.get("id", "")).strip()
        page_name = str(chosen.get("name", "")).strip()
        page_token = str(chosen.get("access_token", "")).strip()
        if not page_id or not page_token:
            raise MetaAPIError(
                f"Facebook Page '{page_name or page_id}' did not return a Page Access Token."
            )

        self._cached_page = (page_id, page_name, page_token)
        return self._cached_page
