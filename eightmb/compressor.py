"""FFmpeg compression engine with GPU support, progress tracking, and auto-retry."""
from __future__ import annotations

import math
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Any, Callable, Optional

from .auto_resolution import choose_auto_resolution
from .hw_detect import get_hw_info, map_codec_to_hw
from .utils import calc_bitrates, ffprobe_info, format_size, format_time, get_gpu_env, parse_time


@dataclass
class CompressJob:
    """Parameters for a compression job."""
    input_path: str
    output_dir: str = ""
    target_size_mb: float = 8.0
    video_codec: str = "auto"
    audio_codec: str = "aac"
    audio_bitrate_kbps: int = 128
    preset: str = "p4"
    tune: str = "hq"
    container: str = "mp4"
    max_width: Optional[int] = None
    max_height: Optional[int] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    auto_resolution: bool = False
    min_auto_resolution: int = 240
    target_resolution: Optional[int] = None
    audio_only: bool = False
    fast_mp4_finalize: bool = False


@dataclass
class CompressProgress:
    """Progress update from a compression job."""
    percent: float = 0.0
    phase: str = "queued"  # queued, encoding, finalizing, done, error, canceled
    speed: Optional[float] = None
    eta_seconds: Optional[float] = None
    message: str = ""
    output_size_bytes: int = 0


@dataclass
class CompressResult:
    """Final result of a compression job."""
    success: bool = False
    input_path: str = ""
    output_path: str = ""
    input_size_mb: float = 0.0
    output_size_mb: float = 0.0
    target_size_mb: float = 0.0
    duration_s: float = 0.0
    encoder_used: str = ""
    compression_time_s: float = 0.0
    error: str = ""


ProgressCallback = Callable[[CompressProgress], None]
LogCallback = Callable[[str], None]


def _build_output_path(input_path: str, output_dir: str, container: str, audio_only: bool = False) -> str:
    """Build output file path."""
    stem = Path(input_path).stem
    ext = ".m4a" if audio_only else (".mp4" if container == "mp4" else ".mkv")
    suffix = f"_8mb{ext}"
    out_dir = output_dir or str(Path(input_path).parent)
    out_path = os.path.join(out_dir, f"{stem}{suffix}")
    # Avoid collisions
    counter = 1
    while os.path.exists(out_path):
        out_path = os.path.join(out_dir, f"{stem}{suffix.replace(ext, f'_{counter}{ext}')}")
        counter += 1
    return out_path


def compress_video(
    job: CompressJob,
    cancel_event: Optional[Event] = None,
    on_progress: Optional[ProgressCallback] = None,
    on_log: Optional[LogCallback] = None,
) -> CompressResult:
    """
    Run a full compression pipeline.

    This runs synchronously (call from a thread for async behavior).
    """
    if cancel_event is None:
        cancel_event = Event()

    def log(msg: str) -> None:
        if on_log:
            on_log(msg)

    def progress(p: CompressProgress) -> None:
        if on_progress:
            on_progress(p)

    result = CompressResult(input_path=job.input_path, target_size_mb=job.target_size_mb)

    try:
        # Detect hardware
        progress(CompressProgress(percent=0, phase="encoding", message="Detecting hardware…"))
        hw_info = get_hw_info()
        log(f"Hardware: {hw_info['type'].upper()} acceleration detected")

        # Probe input
        log("Probing input file…")
        info = ffprobe_info(job.input_path)
        duration = info.get("duration", 0.0)
        result.duration_s = duration
        result.input_size_mb = os.path.getsize(job.input_path) / (1024 * 1024)

        log(f"Duration: {format_time(duration)}")
        if info.get("width") and info.get("height"):
            log(f"Resolution: {info['width']}x{info['height']}")
        if info.get("video_bitrate_kbps"):
            log(f"Video bitrate: {int(info['video_bitrate_kbps'])} kbps")
        if info.get("video_codec"):
            log(f"Video codec: {info['video_codec']}")

        # Calculate bitrates
        total_kbps, video_kbps = calc_bitrates(job.target_size_mb, duration, job.audio_bitrate_kbps)
        if video_kbps < 100:
            log("⚠️ Warning: Very low video bitrate – quality will be poor")

        # Build output path
        output_path = _build_output_path(
            job.input_path, job.output_dir, job.container, job.audio_only
        )
        result.output_path = output_path

        # Map codec
        if job.video_codec == "auto":
            actual_encoder, v_flags, init_hw_flags = map_codec_to_hw("h264", hw_info)
        else:
            actual_encoder, v_flags, init_hw_flags = map_codec_to_hw(job.video_codec, hw_info)

        log(f"Encoder: {actual_encoder}")
        result.encoder_used = actual_encoder

        # Audio-only mode
        if job.audio_only:
            log("Audio-only mode – extracting audio")
            if not info.get("has_audio"):
                raise RuntimeError("Input file has no audio stream")
            a_codec = "aac" if output_path.lower().endswith(".m4a") else (
                job.audio_codec if job.audio_codec != "none" else "aac"
            )
            cmd = [
                "ffmpeg", "-hide_banner", "-y",
                "-i", job.input_path,
                "-vn", "-c:a", a_codec,
                "-b:a", f"{max(64, job.audio_bitrate_kbps)}k",
            ]
            if output_path.lower().endswith(".m4a"):
                cmd += ["-movflags", "+faststart"]
            cmd.append(output_path)
            log(f"Command: {' '.join(cmd)}")
            proc = subprocess.run(cmd, capture_output=True, text=True, env=get_gpu_env())
            if proc.returncode != 0:
                raise RuntimeError(f"Audio extraction failed: {proc.stderr[-500:]}")
            final_size = os.path.getsize(output_path)
            result.output_size_mb = round(final_size / (1024 * 1024), 2)
            result.success = True
            progress(CompressProgress(percent=100, phase="done", message="✅ Done"))
            return result

        # Build encoding parameters
        maxrate = int(video_kbps * 1.2)
        bufsize = int(video_kbps * 2)

        # Preset/tune flags
        preset_val = job.preset.lower()
        tune_val = (job.tune or "hq").lower()
        preset_flags = _build_preset_flags(actual_encoder, preset_val, tune_val)
        tune_flags = _build_tune_flags(actual_encoder, preset_val, tune_val)

        # Audio handling
        chosen_audio_codec = job.audio_codec
        if chosen_audio_codec == "none":
            chosen_audio_codec = None
            log("Audio: muted")
        elif output_path.lower().endswith(".mp4") and chosen_audio_codec == "libopus":
            chosen_audio_codec = "aac"
            log("Audio: switched libopus → aac for MP4 container")

        a_bitrate_str = f"{int(job.audio_bitrate_kbps)}k"

        # MP4 flags
        mp4_flags: list[str] = []
        if output_path.lower().endswith(".mp4"):
            if job.fast_mp4_finalize:
                mp4_flags = ["-movflags", "+frag_keyframe+empty_moov+default_base_moof"]
            else:
                mp4_flags = ["-movflags", "+faststart"]

        # Video filters
        vf_filters: list[str] = []

        # Auto resolution
        if job.auto_resolution:
            aw, ah = choose_auto_resolution(
                info.get("width"), info.get("height"), info.get("video_bitrate_kbps"),
                video_kbps, job.min_auto_resolution, job.target_resolution,
            )
            if ah:
                job.max_height = ah
                log(f"Auto-resolution: targeting ≤{ah}p")

        # Resolution scaling
        if job.max_width or job.max_height:
            if job.max_width and job.max_height:
                scale_expr = f"'min(iw,{job.max_width})':'min(ih,{job.max_height})':force_original_aspect_ratio=decrease"
            elif job.max_width:
                scale_expr = f"'min(iw,{job.max_width})':-2"
            else:
                scale_expr = f"-2:'min(ih,{job.max_height})'"
            vf_filters.append(f"scale={scale_expr}")
            log(f"Resolution: max {job.max_width or 'any'}x{job.max_height or 'any'}")

        # Trimming
        input_opts: list[str] = []
        duration_opts: list[str] = []
        if job.start_time:
            input_opts += ["-ss", str(job.start_time)]
            log(f"Trim start: {job.start_time}")
        if job.end_time:
            if job.start_time:
                try:
                    start_sec = parse_time(job.start_time)
                    end_sec = parse_time(job.end_time)
                    dur = end_sec - start_sec
                    if dur > 0:
                        duration_opts = ["-t", str(dur)]
                        duration = dur
                        log(f"Trim duration: {dur:.2f}s")
                except Exception:
                    pass
            else:
                duration_opts = ["-to", str(job.end_time)]
                log(f"Trim end: {job.end_time}")

        # GPU decode for NVENC
        in_codec = info.get("video_codec")
        if in_codec in ("h264", "hevc") and actual_encoder.endswith("_nvenc"):
            init_hw_flags = ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"] + init_hw_flags
            v_flags = [f for i, f in enumerate(v_flags) if not (f == "-pix_fmt" or (i > 0 and v_flags[i - 1] == "-pix_fmt"))]
            if vf_filters:
                vf_filters = [f.replace("scale=", "scale_npp=") for f in vf_filters]
            log(f"Decoder: CUDA ({in_codec})")

        # VAAPI filter chain
        vaapi_with_filters = actual_encoder.endswith("_vaapi") and vf_filters
        if vaapi_with_filters:
            vaapi_filters = [f.replace("scale=", "scale_vaapi=") for f in vf_filters]
            modified_v_flags = []
            for i, flag in enumerate(v_flags):
                if flag == "-vf" and i + 1 < len(v_flags):
                    vaapi_scale = ",".join(vaapi_filters)
                    modified_v_flags.append(flag)
                    modified_v_flags.append(f"{v_flags[i + 1]},{vaapi_scale}")
                elif flag != "-vf" and (i == 0 or v_flags[i - 1] != "-vf"):
                    modified_v_flags.append(flag)
            v_flags = modified_v_flags

        # Build command
        cmd = [
            "ffmpeg", "-hide_banner", "-y",
            *init_hw_flags,
            *input_opts,
            "-i", job.input_path,
            *duration_opts,
            "-c:v", actual_encoder,
            *v_flags,
        ]
        if vf_filters and not vaapi_with_filters:
            cmd += ["-vf", ",".join(vf_filters)]
        cmd += [
            "-b:v", f"{int(video_kbps)}k",
            "-maxrate", f"{maxrate}k",
            "-bufsize", f"{bufsize}k",
            *preset_flags,
            *tune_flags,
        ]
        if chosen_audio_codec is None:
            cmd += ["-an"]
        else:
            cmd += ["-c:a", chosen_audio_codec, "-b:a", a_bitrate_str]
        cmd += [*mp4_flags, "-progress", "pipe:2", output_path]

        log(f"FFmpeg: {' '.join(cmd)}")
        log("Starting compression…")

        # Progress model
        is_mp4 = output_path.lower().endswith(".mp4")
        if is_mp4 and job.fast_mp4_finalize:
            encoding_portion = 0.985
        elif is_mp4:
            encoding_portion = 0.90
        else:
            encoding_portion = 0.96

        start_ts = time.time()

        # Run FFmpeg
        rc, was_cancelled = _run_ffmpeg(
            cmd, duration, encoding_portion, job.target_size_mb,
            cancel_event, progress, log, start_ts, is_mp4, job.fast_mp4_finalize,
        )

        if was_cancelled:
            _cleanup_file(output_path)
            result.error = "Canceled by user"
            progress(CompressProgress(percent=0, phase="canceled", message="⛔ Canceled"))
            return result

        # CPU fallback on HW failure
        if rc != 0 and not actual_encoder.startswith("lib"):
            log(f"⚠️ Hardware encode failed (rc={rc}). Retrying on CPU…")
            if "h264" in actual_encoder:
                fb = "libx264"; fb_flags = ["-pix_fmt", "yuv420p", "-profile:v", "high"]
            elif "hevc" in actual_encoder or "h265" in actual_encoder:
                fb = "libx265"; fb_flags = ["-pix_fmt", "yuv420p"]
            else:
                fb = "libaom-av1"; fb_flags = ["-pix_fmt", "yuv420p"]

            actual_encoder = fb
            result.encoder_used = fb
            log(f"Encoder: CPU ({fb})")

            cmd2 = [
                "ffmpeg", "-hide_banner", "-y",
                *input_opts, "-i", job.input_path, *duration_opts,
                "-c:v", fb, *fb_flags,
            ]
            if vf_filters:
                cmd2 += ["-vf", ",".join(vf_filters)]
            cmd2 += [
                "-b:v", f"{int(video_kbps)}k",
                "-maxrate", f"{maxrate}k",
                "-bufsize", f"{bufsize}k",
            ]
            if fb == "libx264":
                cmd2 += ["-preset", "medium", "-tune", "film"]
            elif fb == "libx265":
                cmd2 += ["-preset", "medium"]
            elif fb == "libaom-av1":
                cmd2 += ["-cpu-used", "4"]
            if chosen_audio_codec is None:
                cmd2 += ["-an"]
            else:
                cmd2 += ["-c:a", chosen_audio_codec, "-b:a", a_bitrate_str]
            cmd2 += [*mp4_flags, "-progress", "pipe:2", output_path]

            rc, was_cancelled = _run_ffmpeg(
                cmd2, duration, encoding_portion, job.target_size_mb,
                cancel_event, progress, log, time.time(), is_mp4, job.fast_mp4_finalize,
            )

        if was_cancelled:
            _cleanup_file(output_path)
            result.error = "Canceled by user"
            progress(CompressProgress(percent=0, phase="canceled", message="⛔ Canceled"))
            return result

        if rc != 0:
            raise RuntimeError(f"FFmpeg failed with code {rc}")

        # Verify output
        progress(CompressProgress(percent=round(encoding_portion * 100, 1), phase="finalizing", message="Verifying output…"))
        if not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
            raise RuntimeError("Output file missing or empty")

        final_size = os.path.getsize(output_path)
        final_size_mb = round(final_size / (1024 * 1024), 2)
        log(f"Output: {format_size(final_size)}")

        # Auto-retry if too large (>2% over)
        overage_pct = ((final_size_mb - job.target_size_mb) / job.target_size_mb * 100) if job.target_size_mb > 0 else 0

        if overage_pct > 2.0 and final_size_mb > job.target_size_mb:
            reduction = max(0.5, 1.0 - (overage_pct / 100.0) - 0.05)
            if reduction >= 0.5:
                adjusted_kbps = int(video_kbps * reduction)
                log(f"⚠️ File is {overage_pct:.1f}% over target. Retrying with {adjusted_kbps} kbps…")
                _cleanup_file(output_path)

                # Rebuild command with adjusted bitrate
                retry_cmd = []
                i = 0
                while i < len(cmd):
                    if cmd[i] == "-b:v":
                        retry_cmd += [cmd[i], f"{adjusted_kbps}k"]
                        i += 2
                    elif cmd[i] == "-maxrate":
                        retry_cmd += [cmd[i], f"{int(adjusted_kbps * 1.2)}k"]
                        i += 2
                    elif cmd[i] == "-bufsize":
                        retry_cmd += [cmd[i], f"{int(adjusted_kbps * 2)}k"]
                        i += 2
                    else:
                        retry_cmd.append(cmd[i])
                        i += 1

                rc2, was_cancelled2 = _run_ffmpeg(
                    retry_cmd, duration, encoding_portion, job.target_size_mb,
                    cancel_event, progress, log, time.time(), is_mp4, job.fast_mp4_finalize,
                )
                if was_cancelled2:
                    _cleanup_file(output_path)
                    result.error = "Canceled by user"
                    return result
                if rc2 == 0 and os.path.exists(output_path):
                    final_size = os.path.getsize(output_path)
                    final_size_mb = round(final_size / (1024 * 1024), 2)
                    log(f"✅ Retry result: {format_size(final_size)}")
            else:
                log(f"⚠️ {overage_pct:.1f}% over target – reduction too extreme, keeping result")

        result.output_size_mb = final_size_mb
        result.compression_time_s = time.time() - start_ts
        result.success = True

        log(f"✅ Done: {format_size(final_size)} in {format_time(result.compression_time_s)}")
        progress(CompressProgress(percent=100, phase="done", message=f"✅ {format_size(final_size)}"))
        return result

    except Exception as e:
        result.error = str(e)
        log(f"❌ Error: {e}")
        progress(CompressProgress(percent=0, phase="error", message=f"❌ {e}"))
        return result


def _run_ffmpeg(
    cmd: list[str],
    duration: float,
    encoding_portion: float,
    target_size_mb: float,
    cancel_event: Event,
    progress: ProgressCallback,
    log: LogCallback,
    start_ts: float,
    is_mp4: bool,
    fast_mp4_finalize: bool,
) -> tuple[int, bool]:
    """Run FFmpeg process and stream progress. Returns (return_code, was_cancelled)."""
    proc = subprocess.Popen(
        cmd, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
        text=True, bufsize=1, env=get_gpu_env(),
    )
    cancelled = False
    last_progress = 0.0
    speed_ewma: Optional[float] = None
    ewma_alpha = 0.3
    current_time_s = 0.0
    current_size_bytes = 0
    last_update = time.time()
    finalize_portion = max(0.0, 1.0 - encoding_portion)

    try:
        assert proc.stderr is not None
        for line in proc.stderr:
            if cancel_event.is_set():
                cancelled = True
                log("Cancel received, stopping encoder…")
                try:
                    proc.terminate()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                break

            line = line.strip()
            if not line:
                continue

            if "=" in line:
                key, _, val = line.partition("=")
                if key == "out_time_ms":
                    try:
                        current_time_s = int(val) / 1000.0
                    except Exception:
                        pass
                elif key == "total_size":
                    try:
                        current_size_bytes = int(val)
                    except Exception:
                        pass
                elif key == "speed":
                    try:
                        sval = val.strip().rstrip("x")
                        sp = float(sval)
                        if math.isfinite(sp) and sp > 0:
                            speed_ewma = sp if speed_ewma is None else (ewma_alpha * sp + (1 - ewma_alpha) * speed_ewma)
                    except Exception:
                        pass

                # Calculate progress on time update
                if key == "out_time_ms" and duration > 0:
                    time_pct = min(max(current_time_s / duration, 0.0), 1.0)
                    elapsed = time.time() - start_ts

                    # Blend time + wallclock
                    if speed_ewma and speed_ewma > 0.1 and elapsed > 3:
                        wc_pct = min(elapsed / (duration / speed_ewma), 1.0)
                        scaled = (0.7 * time_pct + 0.3 * wc_pct) * encoding_portion
                    else:
                        scaled = time_pct * encoding_portion

                    scaled = min(max(scaled, 0.0), encoding_portion)

                    # Only report when real encoding is happening
                    if (scaled >= 0.03 and speed_ewma and speed_ewma > 0.1
                            and elapsed > 2 and current_size_bytes > 100000):
                        now = time.time()
                        if abs(scaled - last_progress) > 0.0005 or (now - last_update) > 2:
                            last_progress = scaled
                            last_update = now

                            eta = None
                            if speed_ewma and speed_ewma > 0.01 and duration > 0:
                                est_total = duration / speed_ewma
                                fin_factor = 1.15 if (is_mp4 and not fast_mp4_finalize) else 1.0
                                total_with_fin = est_total * (encoding_portion + fin_factor * finalize_portion)
                                eta = max(total_with_fin - elapsed, 0.0)

                            progress(CompressProgress(
                                percent=round(scaled * 100, 2),
                                phase="encoding",
                                speed=round(speed_ewma, 2) if speed_ewma else None,
                                eta_seconds=round(eta, 1) if eta else None,
                                output_size_bytes=current_size_bytes,
                            ))

                # Log non-progress keys
                if key not in ("out_time_ms", "total_size", "bitrate", "speed",
                               "frame", "fps", "stream_0_0_q", "dup_frames",
                               "drop_frames", "out_time_us", "out_time",
                               "progress"):
                    log(f"{key}={val}")
            else:
                log(line)

        if not cancelled:
            proc.wait()
    except Exception as e:
        log(f"FFmpeg process error: {e}")
        try:
            proc.kill()
        except Exception:
            pass

    return (proc.returncode or 0, cancelled)


def _build_preset_flags(encoder: str, preset: str, tune: str) -> list[str]:
    """Build encoder-specific preset flags."""
    if preset == "extraquality":
        if encoder.endswith("_nvenc"):
            return ["-preset", "p7", "-rc:v", "vbr", "-cq:v", "19", "-b:v", "0"]
        elif encoder.endswith("_qsv"):
            return ["-preset", "veryslow"]
        elif encoder.endswith("_vaapi"):
            return ["-compression_level", "7", "-quality", "1"]
        elif encoder in ("libx264", "libx265"):
            crf = "18" if encoder == "libx264" else "20"
            return ["-preset", "veryslow", "-crf", crf]
        elif encoder == "libaom-av1":
            return ["-cpu-used", "0", "-crf", "20"]
        return []

    if encoder.endswith("_nvenc"):
        return ["-preset", preset]
    elif encoder.endswith("_qsv"):
        qsv_map = {"p1": "veryfast", "p2": "faster", "p3": "fast", "p4": "medium", "p5": "slow", "p6": "slower", "p7": "veryslow"}
        return ["-preset", qsv_map.get(preset, "medium")]
    elif encoder.endswith("_amf"):
        amf_map = {"p1": "speed", "p2": "speed", "p3": "balanced", "p4": "balanced", "p5": "quality", "p6": "quality", "p7": "quality"}
        return ["-quality", amf_map.get(preset, "balanced")]
    elif encoder.endswith("_vaapi"):
        return ["-compression_level", "7"]
    elif encoder in ("libx264", "libx265", "libsvtav1"):
        cpu_map = {"p1": "ultrafast", "p2": "superfast", "p3": "veryfast", "p4": "faster", "p5": "fast", "p6": "medium", "p7": "slow"}
        return ["-preset", cpu_map.get(preset, "medium")]
    elif encoder == "libaom-av1":
        return ["-cpu-used", "4"]
    return []


def _build_tune_flags(encoder: str, preset: str, tune: str) -> list[str]:
    """Build encoder-specific tune flags."""
    if preset == "extraquality":
        if encoder == "libx264":
            return ["-tune", "film"]
        if encoder.endswith("_nvenc"):
            return ["-tune", "hq"]
        return []
    if encoder.endswith("_nvenc"):
        return ["-tune", tune]
    elif encoder == "libx264":
        return ["-tune", "film"]
    return []


def _cleanup_file(path: str) -> None:
    """Remove a file if it exists."""
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass
