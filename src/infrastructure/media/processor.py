"""Local media format conversion (PNG -> baseline RGB JPEG) and video validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageOps


def convert_image_to_jpeg(
    input_path: Path,
    output_path: Path,
    quality: int = 92,
) -> dict[str, Any]:
    """Convert PNG/image asset to baseline RGB JPEG with specified quality.

    Handles RGBA/LA/palette transparency by compositing over solid white.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(input_path) as img:
        img = ImageOps.exif_transpose(img)
        has_alpha = (
            img.mode in ("RGBA", "LA")
            or (img.mode == "P" and "transparency" in img.info)
        )
        if has_alpha:
            rgba = img.convert("RGBA")
            background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            rgb = Image.alpha_composite(background, rgba).convert("RGB")
        else:
            rgb = img.convert("RGB")

        rgb.save(
            output_path,
            format="JPEG",
            quality=quality,
            optimize=True,
            progressive=False,
        )
        width, height = rgb.size

    return {
        "path": output_path,
        "width": width,
        "height": height,
        "size_bytes": output_path.stat().st_size,
    }


def validate_video_file(video_path: Path, max_size_mb: int = 95) -> dict[str, Any]:
    """Validate local MP4/MOV video before GitHub staging (GitHub Contents API <= 100 MB)."""
    if not video_path.is_file():
        raise FileNotFoundError(f"Video file does not exist: {video_path}")
    size_bytes = video_path.stat().st_size
    if size_bytes == 0:
        raise ValueError(f"Video file is empty: {video_path}")
    max_bytes = max_size_mb * 1024 * 1024
    if size_bytes > max_bytes:
        raise ValueError(
            f"Video '{video_path.name}' is {size_bytes / (1024 * 1024):.1f} MB, "
            f"exceeding GitHub Contents API safe limit of {max_size_mb} MB."
        )
    if video_path.suffix.lower() not in {".mp4", ".mov"}:
        raise ValueError(f"Unsupported video extension for Reels: {video_path.name}")
    return {"path": video_path, "size_bytes": size_bytes}
