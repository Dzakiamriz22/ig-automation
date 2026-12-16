"""Thin CLI entrypoint for refreshing 60-day Official Threads API access token."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.application.tokens.threads_token_service import ThreadsTokenRefreshService
from src.core.logging_setup import setup_logging
from src.domain.protocols import ThreadsClientProtocol
from src.infrastructure.github.secret_updater import (
    encrypt_github_secret,
    update_github_repo_secret,
    update_local_dotenv,
)

logger = logging.getLogger("threads_refresh_token")


def run_refresh(
    *,
    dry_run: bool = False,
    update_env: bool = False,
    threads_client: ThreadsClientProtocol | None = None,
    gh_token: str | None = None,
    gh_repo: str | None = None,
    dotenv_path: Path | None = None,
) -> dict[str, Any]:
    """Backward-compatible functional entrypoint delegating to `ThreadsTokenRefreshService`."""
    service = ThreadsTokenRefreshService.from_environment(
        threads_client=threads_client,
        gh_token=gh_token,
        gh_repo=gh_repo,
        secret_updater=update_github_repo_secret,
        dotenv_updater=update_local_dotenv,
    )
    return service.run(
        dry_run=dry_run,
        update_env=update_env,
        dotenv_path=dotenv_path,
    )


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
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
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


__all__ = [
    "ThreadsTokenRefreshService",
    "build_arg_parser",
    "encrypt_github_secret",
    "main",
    "run_refresh",
    "update_github_repo_secret",
    "update_local_dotenv",
]

if __name__ == "__main__":
    sys.exit(main())
