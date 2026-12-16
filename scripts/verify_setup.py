"""Thin CLI entrypoint for verifying Google Workspace, Meta IG/FB, GitHub, and Threads setup."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.application.diagnostics.setup_verifier import SetupVerifier
from src.core.logging_setup import setup_logging


def run_verification() -> int:
    """Run all connectivity and permission checks. Returns 0 if healthy, 1 on any FAIL."""
    return SetupVerifier().run()


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Verify Google Drive/Sheets, Meta Graph API, GitHub staging, and Threads access."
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
