"""Diagnostic script to verify Google Drive, Google Sheets, Meta Graph API, and GitHub staging."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import timedelta
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common.config import (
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
    load_settings,
    now_utc,
    setup_logging,
)
from scripts.common.google_client import GoogleWorkspaceClient
from scripts.common.media_staging import GitHubCdnStager
from scripts.common.meta_client import MetaAPIError, MetaGraphClient
from scripts.common.threads_client import ThreadsGraphClient
from scripts.ig_autopost import FacebookPagePublisher


def _report(status: str, label: str, detail: str) -> None:
    print(f"[{status:<4}] {label:<34} | {detail}")


def run_verification() -> int:
    """Run all connectivity and permission checks. Returns 0 if healthy, 1 on any FAIL."""
    failures = 0

    try:
        settings = load_settings(
            require_meta=True,
            require_google=True,
            require_staging=False,
        )
        _report("PASS", "Environment Variables", f"SPREADSHEET_ID={settings.spreadsheet_id}")
    except Exception as exc:
        _report("FAIL", "Environment Variables", str(exc))
        return 1

    # 1. Google Sheets & Drive verification
    google_client: GoogleWorkspaceClient | None = None
    try:
        google_client = GoogleWorkspaceClient(
            settings.gdrive_service_account_json,
            settings.spreadsheet_id,
        )
        _report(
            "PASS",
            "Service Account JSON",
            f"client_email={google_client.service_account_email}",
        )
    except Exception as exc:
        _report("FAIL", "Service Account JSON", str(exc))
        failures += 1

    if google_client is not None:
        try:
            meta = google_client.get_spreadsheet_metadata()
            tabs = meta.get("tabs", [])
            _report(
                "PASS",
                "Google Sheets Access",
                f"title='{meta.get('title')}' tabs={tabs}",
            )

            for required_tab in (QUEUE_TAB, CONFIG_TAB, BACKLOG_TAB):
                if required_tab in tabs:
                    _report("PASS", f"Tab '{required_tab}'", "Present")
                else:
                    _report("FAIL", f"Tab '{required_tab}'", "Missing from spreadsheet")
                    failures += 1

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
                    _report("PASS", f"Tab '{auto_tab}'", "Already exists")
                else:
                    _report(
                        "WARN",
                        f"Tab '{auto_tab}'",
                        "Not created yet (created automatically on live run)",
                    )

            headers = google_client.read_queue_headers()
            if headers == QUEUE_FULL_HEADERS:
                _report("PASS", "Queue Header Schema (A1:O1)", "Matches all 15 columns (incl. FB)")
            elif headers[: len(QUEUE_HEADERS)] == QUEUE_HEADERS:
                _report("PASS", "Queue Header Schema (A1:M1)", "Matches core 13 IG columns")
                if settings.enable_fb_crosspost:
                    _report(
                        "WARN",
                        "Queue FB Columns (N1:O1)",
                        "fb_post_id / fb_error_log not created yet (added automatically on live autopost)",
                    )
            else:
                _report(
                    "FAIL",
                    "Queue Header Schema",
                    f"Mismatch. Found={headers} Expected={QUEUE_FULL_HEADERS}",
                )
                failures += 1
        except Exception as exc:
            _report("FAIL", "Google Sheets Access", str(exc))
            failures += 1

        # Drive folder checks (discovered dynamically from queue + optional env var)
        drive_targets: dict[str, str] = {}
        root_folder_id = os.getenv("GDRIVE_ROOT_FOLDER_ID", "").strip()
        if root_folder_id:
            drive_targets["root"] = root_folder_id

        try:
            queue_items = google_client.read_queue()
            for item in queue_items:
                fid = item.drive_folder_id.strip()
                if fid and fid not in drive_targets.values():
                    label = item.media_type or f"row_{item.row_number}"
                    if label in drive_targets:
                        label = f"{label}_{item.row_number}"
                    drive_targets[label] = fid
        except Exception as exc:
            _report("FAIL", "Queue Drive Discovery", str(exc))
            failures += 1

        if not drive_targets:
            _report(
                "WARN",
                "Google Drive Folders",
                "No drive_folder_id found in queue yet and GDRIVE_ROOT_FOLDER_ID not set.",
            )
        else:
            for folder_label, folder_id in drive_targets.items():
                try:
                    folder_meta = google_client.get_drive_folder_metadata(folder_id)
                    _report(
                        "PASS",
                        f"Drive '{folder_label}'",
                        f"name='{folder_meta.get('name')}'",
                    )
                except Exception as exc:
                    _report("FAIL", f"Drive '{folder_label}'", f"error={exc}")
                    failures += 1

    # 2. Meta Graph API verification
    meta_client = MetaGraphClient(
        ig_user_id=settings.ig_user_id,
        access_token=settings.meta_access_token,
        api_version=settings.meta_api_version,
    )

    try:
        acct = meta_client.get_account_info()
        _report(
            "PASS",
            "Meta IG Account",
            f"@{acct.get('username')} (id={acct.get('id')}, "
            f"followers={acct.get('followers_count')}, media={acct.get('media_count')})",
        )
    except Exception as exc:
        _report("FAIL", "Meta IG Account", str(exc))
        failures += 1

    try:
        perms = meta_client.get_token_permissions()
        granted = {
            p.get("permission")
            for p in perms
            if isinstance(p, dict) and p.get("status") == "granted"
        }
        missing_perms = [p for p in REQUIRED_META_PERMISSIONS if p not in granted]
        if not missing_perms:
            _report(
                "PASS",
                "Meta Token Scopes (IG)",
                "All 5 required Instagram permissions granted",
            )
        else:
            _report(
                "FAIL",
                "Meta Token Scopes (IG)",
                f"Missing granted scopes: {missing_perms} (found={sorted(granted)})",
            )
            failures += 1

        if settings.enable_fb_crosspost:
            if FB_REQUIRED_PERMISSION in granted:
                _report(
                    "PASS",
                    "Meta Token Scope (FB)",
                    f"'{FB_REQUIRED_PERMISSION}' granted",
                )
            else:
                _report(
                    "FAIL",
                    "Meta Token Scope (FB)",
                    f"Missing '{FB_REQUIRED_PERMISSION}' needed for Facebook Page cross-posting",
                )
                failures += 1
    except MetaAPIError as exc:
        _report("WARN", "Meta Token Scopes", f"Could not inspect /me/permissions: {exc}")

    # Facebook Page & Page Access Token verification
    if settings.enable_fb_crosspost:
        try:
            fb_pub = FacebookPagePublisher(
                meta_access_token=settings.meta_access_token,
                fb_page_id=settings.fb_page_id,
                api_version=settings.meta_api_version,
            )
            page_id, page_name, _ = fb_pub.resolve_page_credentials()
            _report(
                "PASS",
                "Facebook Page Token",
                f"Resolved Page '{page_name}' (id={page_id}, stories={settings.fb_crosspost_stories})",
            )
        except Exception as exc:
            _report("FAIL", "Facebook Page Token", str(exc))
            failures += 1
    else:
        _report("WARN", "Facebook Cross-Post", "Disabled via ENABLE_FB_CROSSPOST=false")

    # Live read-only Insights probe
    try:
        end_dt = now_utc()
        start_dt = end_dt - timedelta(days=2)
        insights = meta_client.get_account_daily_insights(
            since_ts=int(start_dt.timestamp()),
            until_ts=int(end_dt.timestamp()),
        )
        _report(
            "PASS",
            "Meta Insights Probe",
            f"instagram_manage_insights reachable (reach={insights.get('daily_reach')}, "
            f"views={insights.get('daily_views')})",
        )
    except Exception as exc:
        _report("FAIL", "Meta Insights Probe", str(exc))
        failures += 1

    # 3. GitHub temporary CDN staging check (optional locally, required in CI publish)
    if settings.github_token and settings.github_repository:
        try:
            stager = GitHubCdnStager(
                token=settings.github_token,
                repository=settings.github_repository,
                branch=settings.cdn_branch,
            )
            repo_info = stager.check_repo_access()
            if repo_info.get("private"):
                _report(
                    "WARN",
                    "GitHub CDN Staging Repo",
                    f"{repo_info.get('full_name')} is PRIVATE; raw.githubusercontent.com "
                    "URLs include a short-lived token or may fail Meta fetch. Prefer a public repo "
                    "via STAGING_GITHUB_REPOSITORY.",
                )
            else:
                _report(
                    "PASS",
                    "GitHub CDN Staging Repo",
                    f"{repo_info.get('full_name')} (public, branch={settings.cdn_branch})",
                )
        except Exception as exc:
            _report("FAIL", "GitHub CDN Staging Repo", str(exc))
            failures += 1
    else:
        _report(
            "WARN",
            "GitHub CDN Staging Repo",
            "GITHUB_TOKEN / GITHUB_REPOSITORY not set (required when publishing live).",
        )

    # 4. Official Threads API verification (optional until configured)
    if settings.threads_user_id and settings.threads_access_token:
        try:
            threads_client = ThreadsGraphClient(
                threads_user_id=settings.threads_user_id,
                access_token=settings.threads_access_token,
                api_base=settings.threads_api_base,
            )
            profile = threads_client.get_profile()
            _report(
                "PASS",
                "Threads Account",
                f"@{profile.get('username')} (id={profile.get('id')})",
            )
        except Exception as exc:
            _report("FAIL", "Threads Account", str(exc))
            failures += 1
    else:
        _report(
            "WARN",
            "Threads Account",
            "THREADS_USER_ID / THREADS_ACCESS_TOKEN not set (optional until Threads is enabled).",
        )

    print("-" * 80)
    if failures:
        print(f"Setup verification finished with {failures} failure(s).")
        return 1
    print("All required setup checks passed.")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Verify Google Drive/Sheets, Meta Graph API, and GitHub staging access."
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = build_arg_parser().parse_args(argv)
    setup_logging(verbose=args.verbose)
    return run_verification()


if __name__ == "__main__":
    sys.exit(main())
