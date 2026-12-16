"""Threads 60-day long-lived token refresh service with GitHub Secret & `.env` persistence."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Callable

from src.core.settings import load_settings
from src.domain.protocols import ThreadsClientProtocol
from src.infrastructure.github.secret_updater import (
    update_github_repo_secret,
    update_local_dotenv,
)
from src.infrastructure.threads.threads_client import ThreadsGraphClient

logger = logging.getLogger("threads_refresh_token")


class ThreadsTokenRefreshService:
    """Refreshes the 60-day Official Threads token and persists it safely."""

    def __init__(
        self,
        *,
        threads_client: ThreadsClientProtocol,
        gh_token: str = "",
        gh_repo: str = "",
        secret_updater: Callable[..., None] = update_github_repo_secret,
        dotenv_updater: Callable[[Path, str, str], None] = update_local_dotenv,
    ) -> None:
        self._threads = threads_client
        self._gh_token = gh_token
        self._gh_repo = gh_repo
        self._secret_updater = secret_updater
        self._dotenv_updater = dotenv_updater

    @classmethod
    def from_environment(
        cls,
        *,
        threads_client: ThreadsClientProtocol | None = None,
        gh_token: str | None = None,
        gh_repo: str | None = None,
        secret_updater: Callable[..., None] = update_github_repo_secret,
        dotenv_updater: Callable[[Path, str, str], None] = update_local_dotenv,
    ) -> ThreadsTokenRefreshService:
        """Factory wiring concrete clients and credentials from environment `Settings`."""
        settings = None
        if threads_client is None or gh_token is None or gh_repo is None:
            settings = load_settings(
                require_meta=False,
                require_google=False,
                require_staging=False,
                require_threads=True,
            )

        if threads_client is None:
            assert settings is not None
            threads_client = ThreadsGraphClient(
                threads_user_id=settings.threads_user_id,
                access_token=settings.threads_access_token,
                api_base=settings.threads_api_base,
            )

        resolved_gh_token = (
            gh_token
            if gh_token is not None
            else (
                settings.gh_secrets_token
                if settings
                else os.getenv("GH_SECRETS_TOKEN", "").strip()
            )
        )
        resolved_gh_repo = (
            gh_repo
            if gh_repo is not None
            else (
                (settings.github_repository if settings else "")
                or os.getenv("GITHUB_REPOSITORY", "").strip()
            )
        )

        return cls(
            threads_client=threads_client,
            gh_token=resolved_gh_token,
            gh_repo=resolved_gh_repo,
            secret_updater=secret_updater,
            dotenv_updater=dotenv_updater,
        )

    def run(
        self,
        *,
        dry_run: bool = False,
        update_env: bool = False,
        dotenv_path: Path | None = None,
    ) -> dict[str, Any]:
        """Execute token verification (`--dry-run`) or live refresh + persistence."""
        if dry_run:
            profile = self._threads.get_profile()
            logger.info(
                "[DRY-RUN] Verified Threads token for profile id=%s username=%s (skipping refresh).",
                profile.get("id"),
                profile.get("username"),
            )
            return {
                "dry_run": True,
                "profile_id": profile.get("id"),
                "secret_updated": False,
            }

        refreshed = self._threads.refresh_long_lived_token()
        new_token = str(refreshed.get("access_token", "")).strip()
        expires_in = refreshed.get("expires_in")
        if not new_token:
            raise RuntimeError(
                "Threads refresh_access_token response did not contain 'access_token'."
            )

        logger.info(
            "Refreshed Threads access token successfully (expires_in=%s seconds).",
            expires_in,
        )

        secret_updated = False
        if self._gh_token and self._gh_repo:
            self._secret_updater(
                repository=self._gh_repo,
                gh_token=self._gh_token,
                secret_name="THREADS_ACCESS_TOKEN",
                secret_value=new_token,
            )
            secret_updated = True
            logger.info(
                "Updated GitHub repository secret 'THREADS_ACCESS_TOKEN' in %s.",
                self._gh_repo,
            )
        else:
            logger.warning(
                "GH_SECRETS_TOKEN or GITHUB_REPOSITORY not set; skipping automatic GitHub Secret update."
            )

        env_updated = False
        if update_env:
            target_env = dotenv_path or (Path(__file__).resolve().parents[3] / ".env")
            self._dotenv_updater(target_env, "THREADS_ACCESS_TOKEN", new_token)
            env_updated = True
            logger.info("Updated THREADS_ACCESS_TOKEN in local %s.", target_env.name)

        return {
            "dry_run": False,
            "expires_in": expires_in,
            "secret_updated": secret_updated,
            "env_updated": env_updated,
        }
