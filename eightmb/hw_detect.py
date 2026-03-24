"""Hardware acceleration detection for FFmpeg encoders."""
from __future__ import annotations

import glob
import os
import subprocess
from typing import Any, Dict, Optional

from .utils import get_gpu_env


_HW_CACHE: Optional[Dict] = None


def _first_render_node(preferred: Optional[str] = None) -> Optional[str]:
    """Return the first available /dev/dri render node."""
    if preferred and os.path.exists(preferred):
        return preferred
    try:
        render_nodes = sorted(glob.glob("/dev/dri/renderD*"))
        if render_nodes:
            return render_nodes[0]
    except Exception:
        pass
    return None


def _check_nvidia() -> bool:
    """Check if NVIDIA GPU is available."""
    try:
        q = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=2,
        )
        if q.returncode == 0:
            return True
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    # Check via ffmpeg hwaccels + device nodes
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-hwaccels"],
            capture_output=True, text=True, timeout=2,
        )
        if "cuda" in result.stdout.lower():
            if any(os.path.exists(p) for p in ["/dev/nvidiactl", "/dev/nvidia0", "/dev/dxg"]):
                return True
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return False


def _check_intel_qsv() -> bool:
    """Check if Intel QSV is available."""
    render_node = _first_render_node()
    if not render_node:
        return False
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-hwaccels"],
            capture_output=True, text=True, timeout=2,
        )
        if "qsv" not in result.stdout.lower():
            return False
        encoders = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=2,
        )
        if "h264_qsv" not in encoders.stdout:
            return False
        # Test QSV initialization
        test_cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-qsv_device", render_node,
            "-f", "lavfi", "-i", "nullsrc=s=64x64:d=0.1",
            "-frames:v", "1", "-c:v", "h264_qsv", "-f", "null", "-",
        ]
        test_result = subprocess.run(test_cmd, capture_output=True, text=True, timeout=8)
        return test_result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return False


def _check_vaapi() -> Dict[str, Any]:
    """Check if VAAPI is available (Intel/AMD on Linux)."""
    result: Dict[str, Any] = {
        "available": False, "vendor": "unknown",
        "device": "/dev/dri/renderD128", "av1_supported": False,
    }
    try:
        render_nodes = sorted(glob.glob("/dev/dri/renderD*"))
        if not render_nodes:
            return result
        hwaccels = subprocess.run(
            ["ffmpeg", "-hide_banner", "-hwaccels"],
            capture_output=True, text=True, timeout=2,
        )
        if "vaapi" not in hwaccels.stdout.lower():
            return result
        encoders = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=2,
        )
        if "h264_vaapi" not in encoders.stdout:
            return result
        result["available"] = True
        result["device"] = render_nodes[0]
        if "av1_vaapi" in encoders.stdout:
            result["av1_supported"] = True
        # Detect vendor
        for rn in render_nodes:
            device_name = os.path.basename(rn)
            card_paths = [
                f"/sys/class/drm/{device_name}/device/uevent",
                "/sys/class/drm/card0/device/uevent",
            ]
            for cp in card_paths:
                if os.path.exists(cp):
                    with open(cp, "r") as f:
                        content = f.read().lower()
                        if "pci:v00008086" in content or "intel" in content:
                            result["vendor"] = "intel"
                            break
                        elif "pci:v00001002" in content or "amd" in content:
                            result["vendor"] = "amd"
                            break
            if result["vendor"] != "unknown":
                break
        # Fallback: lspci
        if result["vendor"] == "unknown":
            try:
                lspci = subprocess.run(["lspci"], capture_output=True, text=True, timeout=2)
                out = lspci.stdout.lower()
                if "intel" in out and "vga" in out:
                    result["vendor"] = "intel"
                elif ("amd" in out or "radeon" in out) and "vga" in out:
                    result["vendor"] = "amd"
            except (FileNotFoundError, subprocess.TimeoutExpired):
                pass
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return result


def _build_qsv_init_flags(hw_info: Optional[Dict[str, Any]] = None) -> list[str]:
    """Build QSV init flags."""
    preferred = None
    if hw_info:
        preferred = hw_info.get("qsv_device") or hw_info.get("vaapi_device")
    render_node = _first_render_node(preferred)
    if render_node:
        return ["-qsv_device", render_node]
    return []


def detect_hw_accel() -> Dict[str, Any]:
    """Detect available hardware acceleration. Returns info dict."""
    result: Dict[str, Any] = {
        "type": "cpu",
        "available_encoders": {},
        "decode_method": None,
        "vaapi_device": None,
        "qsv_device": None,
    }
    # NVIDIA first
    if _check_nvidia():
        result.update({
            "type": "nvidia",
            "decode_method": "cuda",
            "available_encoders": {
                "h264": "h264_nvenc", "hevc": "hevc_nvenc", "av1": "av1_nvenc",
            },
        })
        return result
    # Intel QSV
    if _check_intel_qsv():
        vaapi_info = _check_vaapi()
        qsv_device = _first_render_node(vaapi_info.get("device"))
        result.update({
            "type": "intel",
            "decode_method": "qsv",
            "qsv_device": qsv_device,
            "vaapi_device": qsv_device,
            "available_encoders": {
                "h264": "h264_qsv", "hevc": "hevc_qsv", "av1": "av1_qsv",
            },
        })
        return result
    # VAAPI (AMD/Intel)
    vaapi_info = _check_vaapi()
    if vaapi_info.get("available"):
        encoders = {"h264": "h264_vaapi", "hevc": "hevc_vaapi"}
        if vaapi_info.get("av1_supported"):
            encoders["av1"] = "av1_vaapi"
        result.update({
            "type": vaapi_info.get("vendor", "unknown"),
            "decode_method": "vaapi",
            "vaapi_device": vaapi_info.get("device"),
            "available_encoders": encoders,
        })
        return result
    # CPU fallback
    result["available_encoders"] = {
        "h264": "libx264", "hevc": "libx265", "av1": "libaom-av1",
    }
    return result


def get_hw_info() -> Dict[str, Any]:
    """Get cached hardware info."""
    global _HW_CACHE
    if _HW_CACHE is None:
        _HW_CACHE = detect_hw_accel()
    return _HW_CACHE


def map_codec_to_hw(requested_codec: str, hw_info: Dict) -> tuple[str, list, list]:
    """Map user-requested codec to actual encoder + flags + init_hw_flags."""
    # Explicit CPU encoders
    if requested_codec in ("libx264", "libx265", "libsvtav1", "libaom-av1"):
        encoder = requested_codec if requested_codec != "libsvtav1" else "libaom-av1"
        flags: list[str] = []
        if encoder == "libx264":
            flags = ["-pix_fmt", "yuv420p", "-profile:v", "high"]
        elif encoder == "libx265":
            flags = ["-pix_fmt", "yuv420p"]
        return encoder, flags, []

    # Explicit hardware encoders
    hw_encoders = {
        "h264_nvenc", "hevc_nvenc", "av1_nvenc",
        "h264_qsv", "hevc_qsv", "av1_qsv",
        "h264_vaapi", "hevc_vaapi", "av1_vaapi",
    }
    if requested_codec in hw_encoders:
        encoder = requested_codec
        flags = []
        init_flags = []
        if encoder.endswith("_nvenc"):
            flags = ["-pix_fmt", "yuv420p"]
            if "h264" in encoder:
                flags += ["-profile:v", "high"]
            elif "hevc" in encoder:
                flags += ["-profile:v", "main"]
        elif encoder.endswith("_qsv"):
            init_flags = _build_qsv_init_flags(hw_info)
            flags = ["-pix_fmt", "nv12"]
            if "h264" in encoder:
                flags += ["-profile:v", "high"]
        elif encoder.endswith("_vaapi"):
            vaapi_device = hw_info.get("vaapi_device") or "/dev/dri/renderD128"
            init_flags = [
                "-init_hw_device", f"vaapi=va:{vaapi_device}",
                "-hwaccel", "vaapi", "-hwaccel_output_format", "vaapi",
                "-hwaccel_device", "va",
            ]
            flags = ["-vf", "format=nv12|vaapi,hwupload"]
        return encoder, flags, init_flags

    # Legacy / base codec mapping
    if "h264" in requested_codec:
        base = "h264"
    elif "hevc" in requested_codec or "h265" in requested_codec:
        base = "hevc"
    elif "av1" in requested_codec:
        base = "av1"
    else:
        base = "h264"

    encoder = hw_info["available_encoders"].get(base, "libx264")
    flags = []
    init_flags = []

    if encoder.endswith("_nvenc"):
        flags = ["-pix_fmt", "yuv420p"]
        if base == "h264":
            flags += ["-profile:v", "high"]
        elif base == "hevc":
            flags += ["-profile:v", "main"]
    elif encoder.endswith("_qsv"):
        init_flags = _build_qsv_init_flags(hw_info)
        flags = ["-pix_fmt", "nv12"]
        if base == "h264":
            flags += ["-profile:v", "high"]
    elif encoder.endswith("_vaapi"):
        vaapi_device = hw_info.get("vaapi_device") or "/dev/dri/renderD128"
        init_flags = [
            "-init_hw_device", f"vaapi=va:{vaapi_device}",
            "-hwaccel", "vaapi", "-hwaccel_output_format", "vaapi",
            "-hwaccel_device", "va",
        ]
        flags = ["-vf", "format=nv12|vaapi,hwupload"]
    elif encoder == "libx264":
        flags = ["-pix_fmt", "yuv420p", "-profile:v", "high"]
    elif encoder == "libx265":
        flags = ["-pix_fmt", "yuv420p"]

    return encoder, flags, init_flags


def get_available_codecs(hw_info: Optional[Dict] = None) -> list[tuple[str, str]]:
    """Return list of (encoder_name, display_label) for UI."""
    if hw_info is None:
        hw_info = get_hw_info()
    codecs: list[tuple[str, str]] = []
    hw_type = hw_info.get("type", "cpu")
    available = hw_info.get("available_encoders", {})

    # Hardware codecs first
    for base, enc in available.items():
        if not enc.startswith("lib"):
            label_map = {
                "h264_nvenc": "H.264 (NVENC)",
                "hevc_nvenc": "HEVC (NVENC)",
                "av1_nvenc": "AV1 (NVENC)",
                "h264_qsv": "H.264 (QSV)",
                "hevc_qsv": "HEVC (QSV)",
                "av1_qsv": "AV1 (QSV)",
                "h264_vaapi": "H.264 (VAAPI)",
                "hevc_vaapi": "HEVC (VAAPI)",
                "av1_vaapi": "AV1 (VAAPI)",
            }
            codecs.append((enc, label_map.get(enc, enc)))

    # CPU codecs always available
    codecs.extend([
        ("libx264", "H.264 (CPU)"),
        ("libx265", "HEVC (CPU)"),
        ("libaom-av1", "AV1 (CPU)"),
    ])
    return codecs
