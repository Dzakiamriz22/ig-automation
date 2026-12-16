"""Consistent logging configuration for CLI entrypoints and services."""

from __future__ import annotations

import logging


def setup_logging(verbose: bool = False) -> None:
    """Configure root logger with consistent ISO-8601 timestamp formatting."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        force=True,
    )
