"""Smart resolution scaling based on bitrate budget."""
from __future__ import annotations

from typing import Optional


#: Minimum kbps-per-pixel density at standard resolutions (height → density).
DENSITY_TABLE: dict[int, float] = {
    2160: 0.005,
    1440: 0.008,
    1080: 0.012,
    720:  0.020,
    480:  0.035,
    360:  0.050,
    240:  0.080,
}

SORTED_HEIGHTS = sorted(DENSITY_TABLE.keys(), reverse=True)


def choose_auto_resolution(
    orig_width: Optional[int],
    orig_height: Optional[int],
    orig_video_bitrate_kbps: Optional[float],
    target_video_kbps: float,
    min_auto_resolution: int = 240,
    target_resolution: Optional[int] = None,
) -> tuple[Optional[int], Optional[int]]:
    """
    Choose an output resolution that fits within the bitrate budget.

    Returns (width, height) – width is always None (let FFmpeg scale by aspect ratio).
    """
    if target_resolution and target_resolution > 0:
        return (None, target_resolution)

    if not orig_height or orig_height <= 0:
        return (None, None)
    if target_video_kbps <= 0:
        return (None, None)

    # Pixel count at a given height (assume 16:9)
    def pixels_at(h: int) -> float:
        return h * (h * 16.0 / 9.0)

    # kbps per pixel density at the target height
    def d_for(h: int) -> float:
        return target_video_kbps / max(pixels_at(h), 1.0) * 1000.0

    # Find the largest height where density is above the minimum threshold
    limited_h = min_auto_resolution
    for h in SORTED_HEIGHTS:
        if h > orig_height:
            continue
        if h < min_auto_resolution:
            break
        density = d_for(h)
        min_density = DENSITY_TABLE.get(h, 0.02)
        if density >= min_density:
            limited_h = h
            break

    MIN_FALLBACK = 350
    EXTREME_FLOOR = 220

    # Prefer 1080p when source >= 1440p
    if orig_height >= 1440 and limited_h < 1080:
        if d_for(1080) >= MIN_FALLBACK:
            limited_h = 1080

    # Enforce a soft 720p floor
    if orig_height >= 720 and limited_h < 720:
        d720 = d_for(720)
        if d720 >= EXTREME_FLOOR:
            limited_h = 720

    return (None, limited_h)
