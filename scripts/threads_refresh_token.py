"""Refresh 60-day long-lived Official Threads API token and optionally update GitHub Secret."""

from __future__ import annotations

import argparse
import base64
import logging
import os
import sys
from pathlib import Path
from typing import Any

import requests
from nacl import encoding, public

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common.config import load_settings, setup_logging
from scripts.common.threads_client import ThreadsGraphClient

logger = logging.getLogger("threads_refresh_token")


def encrypt_github_secret(public_key_b64: str, secret_value: str) -> str:
    """Encrypt a secret value using a repository's NaCl public key."""
    pub_key = public.PublicKey(public_key_b64.encode("utf-8"), encoding.Base64Encoder())
    sealed_box = public.SealedBox(pub_key)
    encrypted = sealed_box.encrypt(secret_value.encode("utf-8"))
    return base64.b64encode(encrypted).decode("utf-8")


def update_github_repo_secret(
    *,
    repository: str,
    gh_token: str,
    secret_name: str,
    secret_value: str,
) -> None:
    """Update a GitHub Actions repository secret via REST API without logging the value."""
    if "/" not in repository:
        raise ValueError(f"GITHUB_REPOSITORY must be 'owner/repo', got '{repository}'.")
    owner, repo = repository.split("/", 1)
    base_api = f"https://api.github.com/repos/{owner}/{repo}/actions/secrets"
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    key_resp = requests.get(f"{base_api}/public-key", headers=headers, timeout=30)
    key_resp.raise_for_status()
    key_data = key_resp.json()

    encrypted_value = encrypt_github_secret(key_data["key"], secret_value)
    put_resp = requests.put(
        f"{base_api}/{secret_name}",
        headers=headers,
        json={
            "encrypted_value": encrypted_value,
            "key_id": key_data["key_id"],
        },
        timeout=30,
    )
    put_resp.raise_for_status()


def update_local_dotenv(dotenv_path: Path, key: str, new_value: str) -> None:
    """Replace or append `KEY=value` in local `.env` cleanly."""
    lines = dotenv_path.read_text(encoding="utf-8").splitlines() if dotenv_path.exists() else []
    replaced = False
    out_lines: list[str] = []
    for line in lines:
        if line.startswith(f"{key}="):
            out_lines.append(f"{key}={new_value}")
            replaced = True
        else:
            out_lines.append(line)
    if not replaced:
        out_lines.append(f"{key}={new_value}")
    dotenv_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


def run_refresh(
    *,
    dry_run: bool = False,
    update_env: bool = False,
    threads_client: ThreadsGraphClient | None = None,
    gh_token: str | None = None,
    gh_repo: str | None = None,
    dotenv_path: Path | None = None,
) -> dict[str, Any]:
    """Refresh long-lived Threads token and persist to GitHub Secret / local .env."""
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

    if gh_token is None:
        gh_token = settings.gh_secrets_token if settings else os.getenv("GH_SECRETS_TOKEN", "").strip()
    if gh_repo is None:
        gh_repo = (
            (settings.github_repository if settings else "")
            or os.getenv("GITHUB_REPOSITORY", "").strip()
        )

    if dry_run:
        profile = threads_client.get_profile()
        logger.info(
            "[DRY-RUN] Verified Threads token for profile id=%s username=%s (skipping refresh).",
            profile.get("id"),
            profile.get("username"),
        )
        return {"dry_run": True, "profile_id": profile.get("id"), "secret_updated": False}

    refreshed = threads_client.refresh_long_lived_token()
    new_token = str(refreshed.get("access_token", "")).strip()
    expires_in = refreshed.get("expires_in")
    if not new_token:
        raise RuntimeError("Threads refresh_access_token response did not contain 'access_token'.")

    logger.info(
        "Refreshed Threads access token successfully (expires_in=%s seconds).",
        expires_in,
    )

    secret_updated = False
    if gh_token and gh_repo:
        update_github_repo_secret(
            repository=gh_repo,
            gh_token=gh_token,
            secret_name="THREADS_ACCESS_TOKEN",
            secret_value=new_token,
        )
        secret_updated = True
        logger.info("Updated GitHub repository secret 'THREADS_ACCESS_TOKEN' in %s.", gh_repo)
    else:
        logger.warning(
            "GH_SECRETS_TOKEN or GITHUB_REPOSITORY not set; skipping automatic GitHub Secret update."
        )

    env_updated = False
    if update_env:
        target_env = dotenv_path or (Path(__file__).resolve().parents[1] / ".env")
        update_local_dotenv(target_env, "THREADS_ACCESS_TOKEN", new_token)
        env_updated = True
        logger.info("Updated THREADS_ACCESS_TOKEN in local %s.", target_env.name)

    return {
        "dry_run": False,
        "expires_in": expires_in,
        "secret_updated": secret_updated,
        "env_updated": env_updated,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Refresh 60-day Official Threads API access token."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify current Threads token without refreshing or modifying secrets.",
    )
    parser.add_argument(
        "--update-env",
        action="store_true",
        help="Also update THREADS_ACCESS_TOKEN in local .env file.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = build_arg_parser().parse_args(argv)
    setup_logging(verbose=args.verbose)
    try:
        run_refresh(dry_run=args.dry_run, update_env=args.update_env)
    except Exception as exc:
        logger.exception("Fatal error in threads_refresh_token: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
