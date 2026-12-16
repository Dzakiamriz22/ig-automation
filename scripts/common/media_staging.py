"""Backward-compatible facade re-exporting media processor and GitHub CDN stager."""

from __future__ import annotations

from src.domain.models import StagedAsset
from src.infrastructure.github.cdn_stager import GitHubCdnStager
from src.infrastructure.media.processor import convert_image_to_jpeg, validate_video_file

__all__ = [
    "GitHubCdnStager",
    "StagedAsset",
    "convert_image_to_jpeg",
    "validate_video_file",
]
