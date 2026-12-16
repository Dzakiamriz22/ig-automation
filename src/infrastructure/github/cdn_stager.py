"""Temporary HTTPS asset staging on a GitHub branch (`cdn-temp`) with orphan cleanup."""

from __future__ import annotations

import base64
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from src.core.settings import DEFAULT_CDN_BRANCH
from src.core.time_utils import now_utc, parse_iso_datetime
from src.domain.models import StagedAsset

logger = logging.getLogger(__name__)


class GitHubCdnStager:
    """Stage converted assets on a temporary GitHub branch and return raw HTTPS URLs."""

    def __init__(
        self,
        token: str,
        repository: str,
        branch: str = DEFAULT_CDN_BRANCH,
    ) -> None:
        if "/" not in repository:
            raise ValueError(
                f"GITHUB_REPOSITORY must be in 'owner/repo' format, got '{repository}'."
            )
        self.owner, self.repo = repository.split("/", 1)
        self.repository = repository
        self.branch = branch
        self.api_base = "https://api.github.com"
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
        )
        self._staged_assets: list[StagedAsset] = []

    def check_repo_access(self) -> dict[str, Any]:
        """Verify GitHub repository API access and return basic repository metadata."""
        resp = self.session.get(
            f"{self.api_base}/repos/{self.owner}/{self.repo}", timeout=30
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "full_name": data.get("full_name"),
            "private": bool(data.get("private", False)),
            "default_branch": data.get("default_branch"),
        }

    def ensure_branch_exists(self) -> None:
        """Ensure the temporary CDN branch exists on GitHub, creating it if needed."""
        ref_url = (
            f"{self.api_base}/repos/{self.owner}/{self.repo}/git/ref/heads/{self.branch}"
        )
        resp = self.session.get(ref_url, timeout=30)
        if resp.status_code == 200:
            return
        if resp.status_code != 404:
            resp.raise_for_status()

        repo_info = self.check_repo_access()
        default_branch = repo_info.get("default_branch") or "main"
        base_ref_resp = self.session.get(
            f"{self.api_base}/repos/{self.owner}/{self.repo}/git/ref/heads/{default_branch}",
            timeout=30,
        )
        base_ref_resp.raise_for_status()
        base_sha = base_ref_resp.json()["object"]["sha"]

        logger.info(
            "Creating staging branch '%s' from '%s'...", self.branch, default_branch
        )
        create_resp = self.session.post(
            f"{self.api_base}/repos/{self.owner}/{self.repo}/git/refs",
            json={"ref": f"refs/heads/{self.branch}", "sha": base_sha},
            timeout=30,
        )
        if create_resp.status_code not in (200, 201, 422):
            create_resp.raise_for_status()

    def build_raw_url(self, remote_path: str) -> str:
        """Build the `raw.githubusercontent.com` HTTPS URL for a staged asset."""
        quoted_path = quote(remote_path.lstrip("/"), safe="/")
        return f"https://raw.githubusercontent.com/{self.owner}/{self.repo}/{self.branch}/{quoted_path}"

    def _get_existing_file_sha(self, remote_path: str) -> str | None:
        quoted_path = quote(remote_path.lstrip("/"), safe="/")
        resp = self.session.get(
            f"{self.api_base}/repos/{self.owner}/{self.repo}/contents/{quoted_path}",
            params={"ref": self.branch},
            timeout=30,
        )
        if resp.status_code == 200:
            return resp.json().get("sha")
        return None

    def stage_file(self, local_path: Path, remote_path: str) -> StagedAsset:
        """Upload a local file to `cdn-temp` via GitHub Contents API and verify raw URL."""
        self.ensure_branch_exists()
        clean_remote = remote_path.lstrip("/")
        quoted_path = quote(clean_remote, safe="/")
        content_b64 = base64.b64encode(local_path.read_bytes()).decode("ascii")

        payload: dict[str, Any] = {
            "message": f"chore(cdn-temp): stage {clean_remote}",
            "content": content_b64,
            "branch": self.branch,
        }
        existing_sha = self._get_existing_file_sha(clean_remote)
        if existing_sha:
            payload["sha"] = existing_sha

        url = f"{self.api_base}/repos/{self.owner}/{self.repo}/contents/{quoted_path}"
        resp = self.session.put(url, json=payload, timeout=120)
        resp.raise_for_status()

        data = resp.json()
        content_meta = data.get("content", {})
        sha = str(content_meta.get("sha", ""))
        download_url = content_meta.get("download_url")
        raw_url = (
            download_url
            if isinstance(download_url, str) and download_url.startswith("https://")
            else self.build_raw_url(clean_remote)
        )

        asset = StagedAsset(remote_path=clean_remote, raw_url=raw_url, sha=sha)
        self._staged_assets.append(asset)
        self._verify_raw_url_accessible(raw_url)
        return asset

    def _verify_raw_url_accessible(self, raw_url: str) -> None:
        """Poll the staged raw URL briefly so Meta does not hit GitHub CDN propagation lag."""
        for attempt in range(5):
            try:
                head_resp = requests.head(raw_url, timeout=15, allow_redirects=True)
                if head_resp.status_code == 200:
                    return
            except requests.RequestException:
                pass
            if attempt < 4:
                time.sleep(2)
        logger.warning(
            "Staged URL did not return HTTP 200 during pre-check: %s", raw_url
        )

    def cleanup_asset(self, asset: StagedAsset) -> None:
        """Delete a single staged file from the `cdn-temp` branch."""
        quoted_path = quote(asset.remote_path.lstrip("/"), safe="/")
        url = f"{self.api_base}/repos/{self.owner}/{self.repo}/contents/{quoted_path}"
        sha = asset.sha

        for attempt in range(2):
            resp = self.session.delete(
                url,
                json={
                    "message": f"chore(cdn-temp): cleanup {asset.remote_path}",
                    "sha": sha,
                    "branch": self.branch,
                },
                timeout=30,
            )
            if resp.status_code in (200, 204, 404):
                return
            if resp.status_code == 409 and attempt == 0:
                latest_sha = self._get_existing_file_sha(asset.remote_path)
                if not latest_sha:
                    return
                sha = latest_sha
                continue
            resp.raise_for_status()

    def cleanup_all(self) -> list[str]:
        """Delete all files staged during this session. Returns list of failure messages."""
        errors: list[str] = []
        for asset in reversed(self._staged_assets):
            try:
                self.cleanup_asset(asset)
                logger.info(
                    "Cleaned up staged file from '%s': %s",
                    self.branch,
                    asset.remote_path,
                )
            except Exception as exc:
                msg = (
                    f"Failed to clean up '{asset.remote_path}' from '{self.branch}': {exc}"
                )
                logger.error(msg)
                errors.append(msg)
        self._staged_assets.clear()
        return errors

    def cleanup_orphan_files(
        self,
        *,
        max_age_hours: float = 2.0,
        current_utc: datetime | None = None,
    ) -> tuple[int, list[str]]:
        """Sweep orphan files under `staging/` on `cdn-temp` older than `max_age_hours`."""
        tree_url = (
            f"{self.api_base}/repos/{self.owner}/{self.repo}/git/trees/{self.branch}"
        )
        resp = self.session.get(tree_url, params={"recursive": "1"}, timeout=30)
        if resp.status_code == 404:
            return 0, []
        resp.raise_for_status()

        tree_entries = resp.json().get("tree", [])
        staging_blobs = [
            entry
            for entry in tree_entries
            if entry.get("type") == "blob"
            and str(entry.get("path", "")).startswith("staging/")
        ]
        if not staging_blobs:
            return 0, []

        now = current_utc or now_utc()
        deleted = 0
        errors: list[str] = []

        for blob in staging_blobs:
            path = str(blob["path"])
            sha = str(blob.get("sha", ""))
            try:
                commits_resp = self.session.get(
                    f"{self.api_base}/repos/{self.owner}/{self.repo}/commits",
                    params={"sha": self.branch, "path": path, "per_page": 1},
                    timeout=30,
                )
                commits_resp.raise_for_status()
                commits = commits_resp.json()
                if not isinstance(commits, list) or not commits:
                    continue

                commit_obj = commits[0].get("commit", {})
                date_str = (
                    commit_obj.get("committer", {}).get("date")
                    or commit_obj.get("author", {}).get("date")
                    or ""
                )
                if not date_str:
                    continue

                commit_dt = parse_iso_datetime(date_str)
                age_hours = (now - commit_dt).total_seconds() / 3600.0
                if age_hours > max_age_hours:
                    self.cleanup_asset(
                        StagedAsset(remote_path=path, raw_url="", sha=sha)
                    )
                    deleted += 1
                    logger.warning(
                        "Swept orphan file from '%s' (age=%.1fh > %.1fh): %s",
                        self.branch,
                        age_hours,
                        max_age_hours,
                        path,
                    )
            except Exception as exc:
                msg = f"Failed sweeping orphan '{path}' from '{self.branch}': {exc}"
                logger.error(msg)
                errors.append(msg)

        return deleted, errors
