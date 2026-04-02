"""FFprobe helpers, bitrate calculation, GPU environment setup."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Optional


VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".flv",
    ".mpeg", ".mpg", ".ts", ".m2ts", ".3gp", ".3g2", ".mts", ".mxf",
    ".ogv", ".vob",
}

AUDIO_EXTENSIONS = {
    ".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".oga", ".opus",
    ".wma", ".alac", ".aiff", ".aif", ".m4b",
}


def get_gpu_env() -> dict[str, str]:
    """Return an environment dict with NVIDIA/CUDA library paths set."""
    env = os.environ.copy()
    env["NVIDIA_VISIBLE_DEVICES"] = env.get("NVIDIA_VISIBLE_DEVICES", "all")
    env["NVIDIA_DRIVER_CAPABILITIES"] = env.get(
        "NVIDIA_DRIVER_CAPABILITIES", "compute,video,utility"
    )
    lib_paths = [
        "/usr/local/nvidia/lib64",
        "/usr/local/nvidia/lib",
        "/usr/local/cuda/lib64",
        "/usr/local/cuda/lib",
        "/usr/lib/wsl/lib",
        "/usr/lib/x86_64-linux-gnu",
    ]
    existing = env.get("LD_LIBRARY_PATH", "")
    add = ":".join(p for p in lib_paths if p)
    if existing and add:
        env["LD_LIBRARY_PATH"] = f"{existing}:{add}"
    elif add:
        env["LD_LIBRARY_PATH"] = add
    return env


def ffprobe_info(input_path: str) -> dict:
    """Run ffprobe and return media info dict."""
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration:stream=index,codec_type,codec_name,bit_rate,width,height",
        "-of", "json",
        input_path,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=get_gpu_env())
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {proc.stderr.strip()}")
    data = json.loads(proc.stdout)
    duration = float(data.get("format", {}).get("duration", 0.0))
    v_bitrate: Optional[float] = None
    a_bitrate: Optional[float] = None
    v_codec: Optional[str] = None
    v_width: Optional[int] = None
    v_height: Optional[int] = None
    has_audio = False
    has_video = False
    for s in data.get("streams", []):
        if s.get("codec_type") == "video":
            has_video = True
            if s.get("bit_rate"):
                v_bitrate = float(s["bit_rate"]) / 1000.0
            if s.get("codec_name") and not v_codec:
                v_codec = s.get("codec_name")
            if s.get("width") and not v_width:
                v_width = int(s["width"])
            if s.get("height") and not v_height:
                v_height = int(s["height"])
        if s.get("codec_type") == "audio":
            has_audio = True
            if s.get("bit_rate"):
                a_bitrate = float(s["bit_rate"]) / 1000.0
    return {
        "duration": duration,
        "video_bitrate_kbps": v_bitrate,
        "audio_bitrate_kbps": a_bitrate,
        "video_codec": v_codec,
        "width": v_width,
        "height": v_height,
        "has_audio": has_audio,
        "has_video": has_video,
    }


def calc_bitrates(target_mb: float, duration_s: float, audio_kbps: int) -> tuple[float, float]:
    """Calculate total and video bitrate (kbps) for a target file size."""
    if duration_s <= 0:
        return 0.0, 0.0
    total_kbps = (target_mb * 8192.0) / duration_s
    video_kbps = max(total_kbps - float(audio_kbps), 0.0)
    return total_kbps, video_kbps


def parse_time(t: str | int | float | None) -> float:
    """Parse a time value (seconds or HH:MM:SS) to float seconds."""
    if t is None:
        return 0.0
    if isinstance(t, (int, float)):
        return float(t)
    s = str(t).strip()
    if ":" in s:
        parts = s.split(":")
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        elif len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
    return float(s)


def format_time(seconds: float) -> str:
    """Format seconds as HH:MM:SS."""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_size(size_bytes: int) -> str:
    """Format bytes as human-readable size."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def is_video_file(path: str) -> bool:
    """Check if a file path has a video extension."""
    return Path(path).suffix.lower() in VIDEO_EXTENSIONS


def is_audio_file(path: str) -> bool:
    """Check if a file path has an audio extension."""
    return Path(path).suffix.lower() in AUDIO_EXTENSIONS


def is_media_file(path: str) -> bool:
    """Check if a file path is recognized as audio or video."""
    suffix = Path(path).suffix.lower()
    return suffix in VIDEO_EXTENSIONS or suffix in AUDIO_EXTENSIONS
