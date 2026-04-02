# eightmb-TUI

**TUI media compressor for Linux** – compress videos or audio to a target file size using GPU-accelerated FFmpeg. Inspired by [8mb.local](https://github.com/JMS1717/8mb.local).

![screenshot](https://img.shields.io/badge/TUI-Textual-blueviolet)

## Features

- 🎮 **GPU acceleration** – Auto-detects NVIDIA NVENC, Intel QSV, AMD/Intel VAAPI
- 🖥️ **CPU fallback** – libx264/libx265/libaom-av1 when no GPU available
- 🎯 **Target size presets** – 8, 10, 25, 50, 100 MB or custom
- 🎬 **Codec selection** – H.264, HEVC, AV1 (hardware or software)
- 🎵 **Audio support** – Accepts audio inputs and can export `.m4a`
- ✂️ **Video trimming** – Start/end time in seconds or HH:MM:SS
- 📐 **Resolution control** – Max width/height, auto-resolution by bitrate
- 🔄 **Auto-retry** – Re-encodes with lower bitrate if output exceeds target
- 📊 **Real-time progress** – Progress bar, speed, ETA, output size
- 📋 **History** – Tracks completed jobs
- ⛔ **Cancel support** – Stop encoding mid-job

## Requirements

- Python ≥ 3.10
- `ffmpeg` and `ffprobe` on PATH
- Optional: NVIDIA drivers, Intel media-driver, or AMD Mesa for GPU acceleration

## Install

```bash
# Create virtual environment
python -m venv .venv

# Activate it (choose your shell)
source .venv/bin/activate        # bash/zsh
source .venv/bin/activate.fish   # fish 

# Install the application
pip install -e .
```

## Usage

```bash
# Run locally (if environment is active)
eightmb

# Or run globally from anywhere (linking to ~/.local/bin)
mkdir -p ~/.local/bin
ln -sf $(pwd)/.venv/bin/eightmb ~/.local/bin/eightmb

# Run globally anywhere
eightmb
```

1. Enter a video or audio file path
2. Select target size (default: 8 MB)
3. Choose codec (auto-detects best available)
4. Click **Compress** or press Enter
5. Watch progress in real-time

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `q` | Quit |
| `Ctrl+C` | Cancel current job |

## Credits & Inspiration

This project is a TUI port of [8mb.local](https://github.com/JMS1717/8mb.local) by **JMS1717**. It uses the same logic for hardware detection, bitrate calculation, and smart resolution scaling, but redesigned as a standalone terminal application.

## License

This project is licensed under the [Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)](https://creativecommons.org/licenses/by-nc/4.0/) License, inheriting the license from the original `8mb.local` project.
