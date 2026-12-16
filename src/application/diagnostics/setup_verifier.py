"""Modular end-to-end diagnostic verifier for Google Workspace, Meta IG/FB, GitHub, and Threads."""

from __future__ import annotations

import os
from datetime import timedelta

from src.core.schemas import (
    ACCOUNT_DAILY_TAB,
    ANALYTICS_TAB,
    BACKLOG_TAB,
    CONFIG_TAB,
    CROSS_PLATFORM_TAB,
    FB_ANALYTICS_TAB,
    FB_REQUIRED_PERMISSION,
    QUEUE_FULL_HEADERS,
    QUEUE_HEADERS,
    QUEUE_TAB,
    REQUIRED_META_PERMISSIONS,
    THREADS_ANALYTICS_TAB,
    THREADS_QUEUE_TAB,
    WEEKLY_SUMMARY_TAB,
)
from src.core.settings import Settings, load_settings
from src.core.time_utils import now_utc
from src.domain.exceptions import MetaAPIError
from src.infrastructure.github.cdn_stager import GitHubCdnStager
from src.infrastructure.google.workspace import GoogleWorkspaceClient
from src.infrastructure.meta.facebook_publisher import FacebookPagePublisher
from src.infrastructure.meta.instagram_client import MetaGraphClient
from src.infrastructure.threads.threads_client import ThreadsGraphClient


class SetupVerifier:
    """Runs modular read-only health checks across every external dependency."""

    def __init__(self) -> None:
        self._failures = 0

    @staticmethod
    def _report(status: str, label: str, detail: str) -> None:
        print(f"[{status:<4}] {label:<34} | {detail}")

    def _fail(self, label: str, detail: str) -> None:
        self._report("FAIL", label, detail)
        self._failures += 1

    def run(self) -> int:
        """Execute all connectivity and permission checks. Returns 0 if healthy, 1 on FAIL."""
        self._failures = 0
        try:
            settings = load_settings(
                require_meta=True,
                require_google=True,
                require_staging=False,
            )
            self._report(
                "PASS", "Environment Variables", f"SPREADSHEET_ID={settings.spreadsheet_id}"
            )
        except Exception as exc:
            self._fail("Environment Variables", str(exc))
            return 1

        self._check_google_workspace(settings)
        self._check_meta_and_facebook(settings)
        self._check_github_staging(settings)
        self._check_threads(settings)

        print("-" * 80)
        if self._failures:
            print(f"Setup verification finished with {self._failures} failure(s).")
            return 1
        print("All required setup checks passed.")
        return 0

    def _check_google_workspace(self, settings: Settings) -> None:
        try:
            google_client = GoogleWorkspaceClient(
                settings.gdrive_service_account_json,
                settings.spreadsheet_id,
            )
            self._report(
                "PASS",
                "Service Account JSON",
                f"client_email={google_client.service_account_email}",
            )
        except Exception as exc:
            self._fail("Service Account JSON", str(exc))
            return

        try:
            meta = google_client.get_spreadsheet_metadata()
            tabs = meta.get("tabs", [])
            self._report(
                "PASS",
                "Google Sheets Access",
                f"title='{meta.get('title')}' tabs={tabs}",
            )

            for required_tab in (QUEUE_TAB, CONFIG_TAB, BACKLOG_TAB):
                if required_tab in tabs:
                    self._report("PASS", f"Tab '{required_tab}'", "Present")
                else:
                    self._fail(f"Tab '{required_tab}'", "Missing from spreadsheet")

            for auto_tab in (
                ANALYTICS_TAB,
                ACCOUNT_DAILY_TAB,
                FB_ANALYTICS_TAB,
                WEEKLY_SUMMARY_TAB,
                THREADS_QUEUE_TAB,
                THREADS_ANALYTICS_TAB,
                CROSS_PLATFORM_TAB,
            ):
                if auto_tab in tabs:
                    self._report("PASS", f"Tab '{auto_tab}'", "Already exists")
                else:
                    self._report(
                        "WARN",
                        f"Tab '{auto_tab}'",
                        "Not created yet (created automatically on live run)",
                    )

            headers = google_client.read_queue_headers()
            if headers == QUEUE_FULL_HEADERS:
                self._report(
                    "PASS", "Queue Header Schema (A1:O1)", "Matches all 15 columns (incl. FB)"
                )
            elif headers[: len(QUEUE_HEADERS)] == QUEUE_HEADERS:
                self._report("PASS", "Queue Header Schema (A1:M1)", "Matches core 13 IG columns")
                if settings.enable_fb_crosspost:
                    self._report(
                        "WARN",
                        "Queue FB Columns (N1:O1)",
                        "fb_post_id / fb_error_log not created yet (added automatically on live autopost)",
                    )
            else:
                self._fail(
                    "Queue Header Schema",
                    f"Mismatch. Found={headers} Expected={QUEUE_FULL_HEADERS}",
                )
        except Exception as exc:
            self._fail("Google Sheets Access", str(exc))

        self._check_drive_folders(google_client)

    def _check_drive_folders(self, google_client: GoogleWorkspaceClient) -> None:
        drive_targets: dict[str, str] = {}
        root_folder_id = os.getenv("GDRIVE_ROOT_FOLDER_ID", "").strip()
        if root_folder_id:
            drive_targets["root"] = root_folder_id

        try:
            for item in google_client.read_queue():
                fid = item.drive_folder_id.strip()
                if fid and fid not in drive_targets.values():
                    label = item.media_type or f"row_{item.row_number}"
                    if label in drive_targets:
                        label = f"{label}_{item.row_number}"
                    drive_targets[label] = fid
        except Exception as exc:
            self._fail("Queue Drive Discovery", str(exc))

        if not drive_targets:
            self._report(
                "WARN",
                "Google Drive Folders",
                "No drive_folder_id found in queue yet and GDRIVE_ROOT_FOLDER_ID not set.",
            )
            return

        for folder_label, folder_id in drive_targets.items():
            try:
                folder_meta = google_client.get_drive_folder_metadata(folder_id)
                self._report(
                    "PASS", f"Drive '{folder_label}'", f"name='{folder_meta.get('name')}'"
                )
            except Exception as exc:
                self._fail(f"Drive '{folder_label}'", f"error={exc}")

    def _check_meta_and_facebook(self, settings: Settings) -> None:
        meta_client = MetaGraphClient(
            ig_user_id=settings.ig_user_id,
            access_token=settings.meta_access_token,
            api_version=settings.meta_api_version,
        )

        try:
            acct = meta_client.get_account_info()
            self._report(
                "PASS",
                "Meta IG Account",
                f"@{acct.get('username')} (id={acct.get('id')}, "
                f"followers={acct.get('followers_count')}, media={acct.get('media_count')})",
            )
        except Exception as exc:
            self._fail("Meta IG Account", str(exc))

        try:
            perms = meta_client.get_token_permissions()
            granted = {
                p.get("permission")
                for p in perms
                if isinstance(p, dict) and p.get("status") == "granted"
            }
            missing_perms = [p for p in REQUIRED_META_PERMISSIONS if p not in granted]
            if not missing_perms:
                self._report(
                    "PASS",
                    "Meta Token Scopes (IG)",
                    "All 5 required Instagram permissions granted",
                )
            else:
                self._fail(
                    "Meta Token Scopes (IG)",
                    f"Missing granted scopes: {missing_perms} (found={sorted(granted)})",
                )

            if settings.enable_fb_crosspost:
                if FB_REQUIRED_PERMISSION in granted:
                    self._report(
                        "PASS",
                        "Meta Token Scope (FB)",
                        f"'{FB_REQUIRED_PERMISSION}' granted",
                    )
                else:
                    self._fail(
                        "Meta Token Scope (FB)",
                        f"Missing '{FB_REQUIRED_PERMISSION}' needed for Facebook Page cross-posting",
                    )
        except MetaAPIError as exc:
            self._report("WARN", "Meta Token Scopes", f"Could not inspect /me/permissions: {exc}")

        if settings.enable_fb_crosspost:
            try:
                fb_pub = FacebookPagePublisher(
                    meta_access_token=settings.meta_access_token,
                    fb_page_id=settings.fb_page_id,
                    api_version=settings.meta_api_version,
                )
                page_id, page_name, _ = fb_pub.resolve_page_credentials()
                self._report(
                    "PASS",
                    "Facebook Page Token",
                    f"Resolved Page '{page_name}' (id={page_id}, stories={settings.fb_crosspost_stories})",
                )
            except Exception as exc:
                self._fail("Facebook Page Token", str(exc))
        else:
            self._report("WARN", "Facebook Cross-Post", "Disabled via ENABLE_FB_CROSSPOST=false")

        try:
            end_dt = now_utc()
            start_dt = end_dt - timedelta(days=2)
            insights = meta_client.get_account_daily_insights(
                since_ts=int(start_dt.timestamp()),
                until_ts=int(end_dt.timestamp()),
            )
            self._report(
                "PASS",
                "Meta Insights Probe",
                f"instagram_manage_insights reachable (reach={insights.get('daily_reach')}, "
                f"views={insights.get('daily_views')})",
            )
        except Exception as exc:
            self._fail("Meta Insights Probe", str(exc))

    def _check_github_staging(self, settings: Settings) -> None:
        if settings.github_token and settings.github_repository:
            try:
                stager = GitHubCdnStager(
                    token=settings.github_token,
                    repository=settings.github_repository,
                    branch=settings.cdn_branch,
                )
                repo_info = stager.check_repo_access()
                if repo_info.get("private"):
                    self._report(
                        "WARN",
                        "GitHub CDN Staging Repo",
                        f"{repo_info.get('full_name')} is PRIVATE; raw.githubusercontent.com "
                        "URLs include a short-lived token or may fail Meta fetch. Prefer a public repo "
                        "via STAGING_GITHUB_REPOSITORY.",
                    )
                else:
                    self._report(
                        "PASS",
                        "GitHub CDN Staging Repo",
                        f"{repo_info.get('full_name')} (public, branch={settings.cdn_branch})",
                    )
            except Exception as exc:
                self._fail("GitHub CDN Staging Repo", str(exc))
        else:
            self._report(
                "WARN",
                "GitHub CDN Staging Repo",
                "GITHUB_TOKEN / GITHUB_REPOSITORY not set (required when publishing live).",
            )

    def _check_threads(self, settings: Settings) -> None:
        if settings.threads_user_id and settings.threads_access_token:
            try:
                threads_client = ThreadsGraphClient(
                    threads_user_id=settings.threads_user_id,
                    access_token=settings.threads_access_token,
                    api_base=settings.threads_api_base,
                )
                profile = threads_client.get_profile()
                self._report(
                    "PASS",
                    "Threads Account",
                    f"@{profile.get('username')} (id={profile.get('id')})",
                )
            except Exception as exc:
                self._fail("Threads Account", str(exc))
        else:
            self._report(
                "WARN",
                "Threads Account",
                "THREADS_USER_ID / THREADS_ACCESS_TOKEN not set (optional until Threads is enabled).",
            )
