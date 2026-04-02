"""8mb-cli: TUI video compressor – Textual application."""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict
from pathlib import Path
from threading import Event, Thread
from typing import Optional

from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Collapsible,
    Footer,
    Header,
    Input,
    Label,
    ListItem,
    ListView,
    Log,
    OptionList,
    ProgressBar,
    RadioButton,
    RadioSet,
    RichLog,
    Select,
    Static,
    Switch,
)

from .compressor import CompressJob, CompressProgress, CompressResult, compress_video
from .hw_detect import get_available_codecs, get_hw_info
from .utils import ffprobe_info, format_size, format_time, is_audio_file, is_media_file

# -- History file --
HISTORY_FILE = os.path.expanduser("~/.local/share/8mb-cli/history.json")


def _load_history() -> list[dict]:
    try:
        if os.path.exists(HISTORY_FILE):
            with open(HISTORY_FILE) as f:
                return json.load(f)
    except Exception:
        pass
    return []


def _save_history(entries: list[dict]) -> None:
    try:
        os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
        with open(HISTORY_FILE, "w") as f:
            json.dump(entries[-100:], f, indent=2)  # keep last 100
    except Exception:
        pass


# ── File Browser Screen ──────────────────────────────────────────────

FILE_BROWSER_CSS = """
FileBrowserScreen {
    align: center middle;
}

#browser-dialog {
    width: 80;
    height: 30;
    border: thick $primary;
    background: $surface;
    padding: 1 2;
}

#browser-title {
    width: 100%;
    text-style: bold;
    margin-bottom: 1;
}

#browser-path {
    width: 100%;
    color: $text-muted;
    margin-bottom: 1;
}

#browser-list {
    width: 100%;
    height: 1fr;
    margin-bottom: 1;
}

#browser-buttons {
    width: 100%;
    height: auto;
    layout: horizontal;
    align: right middle;
}

#browser-cancel-btn {
    margin-right: 1;
}
"""


class FileBrowserScreen(ModalScreen[str]):
    """Modal screen for browsing the filesystem and picking a media file."""

    CSS = FILE_BROWSER_CSS
    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
    ]

    def __init__(self, start_dir: str | None = None) -> None:
        super().__init__()
        self.current_dir = start_dir or os.path.expanduser("~")

    def compose(self) -> ComposeResult:
        with Vertical(id="browser-dialog"):
            yield Static("📂 Select a media file", id="browser-title")
            yield Static(self.current_dir, id="browser-path")
            yield ListView(id="browser-list")
            with Horizontal(id="browser-buttons"):
                yield Button("Cancel", id="browser-cancel-btn", variant="default")

    def on_mount(self) -> None:
        self._refresh_listing()

    def _refresh_listing(self) -> None:
        """List the current directory contents."""
        try:
            self.query_one("#browser-path", Static).update(self.current_dir)
        except NoMatches:
            pass

        try:
            lv = self.query_one("#browser-list", ListView)
            lv.clear()
        except NoMatches:
            return

        # Parent directory entry
        parent = str(Path(self.current_dir).parent)
        if parent != self.current_dir:
            lv.append(ListItem(Label("📁 .."), name="__parent__"))

        try:
            entries = sorted(os.listdir(self.current_dir))
        except PermissionError:
            lv.append(ListItem(Label("⚠️ Permission denied")))
            return

        # Directories first
        dirs = []
        files = []
        for entry in entries:
            if entry.startswith("."):
                continue
            full = os.path.join(self.current_dir, entry)
            if os.path.isdir(full):
                dirs.append(entry)
            elif is_media_file(full):
                files.append(entry)

        for d in dirs:
            lv.append(ListItem(Label(f"📁 {d}"), name=f"dir:{d}"))
        for f in files:
            size = os.path.getsize(os.path.join(self.current_dir, f))
            icon = "🎵" if is_audio_file(os.path.join(self.current_dir, f)) else "🎬"
            lv.append(ListItem(Label(f"{icon} {f}  [{format_size(size)}]"), name=f"file:{f}"))

    @on(ListView.Selected, "#browser-list")
    def on_item_selected(self, event: ListView.Selected) -> None:
        name = event.item.name or ""
        if name == "__parent__":
            self.current_dir = str(Path(self.current_dir).parent)
            self._refresh_listing()
        elif name.startswith("dir:"):
            dirname = name[4:]
            self.current_dir = os.path.join(self.current_dir, dirname)
            self._refresh_listing()
        elif name.startswith("file:"):
            filename = name[5:]
            full_path = os.path.join(self.current_dir, filename)
            self.dismiss(full_path)

    @on(Button.Pressed, "#browser-cancel-btn")
    def on_cancel(self) -> None:
        self.dismiss("")

    def action_cancel(self) -> None:
        self.dismiss("")

CSS = """
Screen {
    background: $surface;
}

#main-container {
    width: 1fr;
    height: 1fr;
    padding: 1 2;
}

#hw-banner {
    width: 100%;
    height: auto;
    padding: 0 1;
    background: $primary-background;
    color: $text;
    text-style: bold;
    margin-bottom: 1;
}

#file-row {
    width: 100%;
    height: auto;
    layout: horizontal;
    margin-bottom: 1;
}

#file-input {
    width: 1fr;
}

#browse-btn {
    min-width: 12;
    margin-left: 1;
}

#file-info-box {
    width: 100%;
    height: auto;
    padding: 0 1;
    margin-bottom: 1;
    background: $surface-darken-1;
}

#target-row {
    width: 100%;
    height: auto;
    layout: horizontal;
    margin-bottom: 1;
}

.size-button {
    min-width: 8;
    margin-right: 1;
}

.size-button.-active {
    background: $accent;
    color: $text;
    text-style: bold;
}

#custom-size-input {
    width: 12;
    margin-left: 1;
}

#codec-row {
    width: 100%;
    height: auto;
    layout: horizontal;
    margin-bottom: 1;
}

#codec-select {
    width: 40;
}

#compress-btn {
    margin-left: 2;
    min-width: 16;
    background: $success;
    color: $text;
    text-style: bold;
}

#cancel-btn {
    margin-left: 1;
    min-width: 10;
    background: $error;
    color: $text;
    display: none;
}

#advanced-section {
    width: 100%;
    margin-bottom: 1;
}

#advanced-grid {
    width: 100%;
    height: auto;
    layout: grid;
    grid-size: 4;
    grid-gutter: 1;
    padding: 1;
}

.adv-label {
    width: auto;
    content-align: right middle;
}

#progress-section {
    width: 100%;
    height: auto;
    margin-bottom: 1;
}

#progress-bar {
    width: 100%;
    margin-bottom: 0;
}

#progress-info {
    width: 100%;
    height: auto;
    padding: 0 1;
    text-style: bold;
}

#log-panel {
    width: 100%;
    height: 1fr;
    min-height: 8;
    border: solid $primary;
}

#history-section {
    width: 100%;
    height: auto;
    max-height: 12;
    margin-top: 1;
}

#history-log {
    width: 100%;
    height: auto;
    max-height: 10;
}

.hidden {
    display: none;
}
"""

SIZE_PRESETS = [8, 10, 25, 50, 100]
PRESET_OPTIONS = [
    ("p1 (Fastest)", "p1"),
    ("p2", "p2"),
    ("p3", "p3"),
    ("p4 (Default)", "p4"),
    ("p5", "p5"),
    ("p6", "p6"),
    ("p7 (Slowest/Best)", "p7"),
    ("Extra Quality", "extraquality"),
]


class EightMBApp(App):
    """8mb-cli TUI application."""

    TITLE = "8mb-cli"
    SUB_TITLE = "Media Compressor"
    CSS = CSS
    BINDINGS = [
        Binding("q", "quit", "Quit", show=True),
        Binding("ctrl+c", "cancel_job", "Cancel Job", show=True),
    ]

    # State
    selected_size: reactive[float] = reactive(8.0)
    is_compressing: reactive[bool] = reactive(False)
    probe_info: reactive[Optional[dict]] = reactive(None)
    cancel_event: Optional[Event] = None

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="main-container"):
            # HW banner
            yield Static("🔍 Detecting hardware…", id="hw-banner")

            # File input
            with Horizontal(id="file-row"):
                yield Input(placeholder="Video or audio file path (drag & drop or type)…", id="file-input")
                yield Button("📂 Browse", id="browse-btn", variant="primary")

            yield Static("", id="file-info-box")

            # Target size presets
            with Horizontal(id="target-row"):
                yield Label("Target: ", classes="adv-label")
                for size in SIZE_PRESETS:
                    cls = "size-button"
                    if size == 8:
                        cls += " -active"
                    yield Button(f"{size} MB", id=f"size-{size}", classes=cls)
                yield Input(placeholder="MB", id="custom-size-input", type="number")

            # Codec + compress
            with Horizontal(id="codec-row"):
                yield Label("Codec: ", classes="adv-label")
                yield Select(
                    [("Auto (detect best)", "auto")],
                    value="auto",
                    id="codec-select",
                    allow_blank=False,
                )
                yield Button("⚡ Compress", id="compress-btn", variant="success")
                yield Button("⛔ Cancel", id="cancel-btn", variant="error")

            # Advanced options
            with Collapsible(title="⚙ Advanced Options", id="advanced-section", collapsed=True):
                with Horizontal(id="advanced-grid"):
                    # Preset
                    yield Label("Preset:")
                    yield Select(
                        [(label, val) for label, val in PRESET_OPTIONS],
                        value="p4", id="preset-select", allow_blank=False,
                    )
                    # Container
                    yield Label("Container:")
                    yield Select(
                        [("MP4", "mp4"), ("MKV", "mkv")],
                        value="mp4", id="container-select", allow_blank=False,
                    )
                    # Audio codec
                    yield Label("Audio:")
                    yield Select(
                        [("AAC", "aac"), ("Opus", "libopus"), ("None (mute)", "none")],
                        value="aac", id="audio-codec-select", allow_blank=False,
                    )
                    # Audio bitrate
                    yield Label("Audio kbps:")
                    yield Input(value="128", id="audio-bitrate-input", type="integer")
                    # Trim start
                    yield Label("Trim start:")
                    yield Input(placeholder="e.g. 0:30 or 30", id="trim-start-input")
                    # Trim end
                    yield Label("Trim end:")
                    yield Input(placeholder="e.g. 2:00 or 120", id="trim-end-input")
                    # Max resolution
                    yield Label("Max height:")
                    yield Input(placeholder="e.g. 720", id="max-height-input", type="integer")
                    # Auto res
                    yield Label("Auto res:")
                    yield Switch(value=False, id="auto-res-switch")

            # Progress section
            with Vertical(id="progress-section"):
                yield ProgressBar(total=100, show_eta=False, id="progress-bar")
                yield Static("Ready", id="progress-info")

            # Log panel
            yield RichLog(id="log-panel", highlight=True, markup=True, wrap=True, max_lines=500)

            # History
            with Collapsible(title="📋 History", id="history-section", collapsed=True):
                yield RichLog(id="history-log", highlight=True, markup=True, wrap=True, max_lines=200)

        yield Footer()

    def on_mount(self) -> None:
        """Initialize after mount."""
        self._detect_hardware()
        self._load_history_ui()

    @work(thread=True)
    def _detect_hardware(self) -> None:
        """Detect hardware in background thread."""
        hw_info = get_hw_info()
        hw_type = hw_info.get("type", "cpu").upper()
        encoders = hw_info.get("available_encoders", {})

        if hw_type == "CPU":
            banner = "🖥️  CPU mode (no GPU acceleration detected)"
        else:
            enc_list = ", ".join(encoders.values())
            banner = f"🎮  {hw_type} GPU detected │ Encoders: {enc_list}"

        codecs = get_available_codecs(hw_info)
        options = [("Auto (detect best)", "auto")] + [(label, enc) for enc, label in codecs]

        self.call_from_thread(self._update_hw_ui, banner, options)

    def _update_hw_ui(self, banner: str, codec_options: list[tuple[str, str]]) -> None:
        """Update UI after hardware detection."""
        try:
            self.query_one("#hw-banner", Static).update(banner)
            codec_sel = self.query_one("#codec-select", Select)
            codec_sel.set_options(codec_options)
        except NoMatches:
            pass

    def _load_history_ui(self) -> None:
        """Load history entries into the log."""
        entries = _load_history()
        if not entries:
            return
        try:
            history_log = self.query_one("#history-log", RichLog)
            for entry in reversed(entries[-20:]):
                ts = entry.get("timestamp", "")
                name = Path(entry.get("input", "")).name
                inp_size = entry.get("input_size_mb", 0)
                out_size = entry.get("output_size_mb", 0)
                codec = entry.get("encoder", "?")
                dur = entry.get("compression_time_s", 0)
                history_log.write(
                    f"[dim]{ts}[/dim]  {name}  "
                    f"[bold]{inp_size:.1f}MB → {out_size:.1f}MB[/bold]  "
                    f"[italic]{codec}[/italic]  {format_time(dur)}"
                )
        except NoMatches:
            pass

    # --- Event handlers ---

    @on(Button.Pressed, "#browse-btn")
    def on_browse_pressed(self) -> None:
        """Open file browser."""
        start = os.path.expanduser("~")
        # If there's already a path in the input, start from its directory
        try:
            current = self.query_one("#file-input", Input).value.strip().strip("'\"")
            if current and os.path.exists(os.path.dirname(current)):
                start = os.path.dirname(current)
        except NoMatches:
            pass
        self.push_screen(FileBrowserScreen(start), callback=self._on_file_selected)

    def _on_file_selected(self, path: str) -> None:
        """Handle file selection from browser."""
        if path:
            try:
                self.query_one("#file-input", Input).value = path
            except NoMatches:
                pass
            self._probe_file(path)

    @on(Input.Submitted, "#file-input")
    @on(Input.Changed, "#file-input")
    def on_file_input_changed(self, event: Input.Changed | Input.Submitted) -> None:
        """Probe file when path changes."""
        path = event.value.strip().strip("'\"")
        if path and os.path.isfile(path) and is_media_file(path):
            self._probe_file(path)
        else:
            try:
                self.query_one("#file-info-box", Static).update("")
            except NoMatches:
                pass

    @work(thread=True)
    def _probe_file(self, path: str) -> None:
        """Probe media file in background."""
        try:
            info = ffprobe_info(path)
            self.probe_info = info
            size = os.path.getsize(path)
            parts = []
            parts.append(f"📁 {Path(path).name}")
            parts.append(f"📦 {format_size(size)}")
            if info.get("duration"):
                parts.append(f"⏱ {format_time(info['duration'])}")
            if info.get("width") and info.get("height"):
                parts.append(f"📐 {info['width']}x{info['height']}")
            if info.get("video_codec"):
                parts.append(f"🎬 {info['video_codec']}")
            if info.get("video_bitrate_kbps"):
                parts.append(f"📊 {int(info['video_bitrate_kbps'])} kbps")
            if info.get("has_audio"):
                parts.append("🔊 Audio")
            text = "  │  ".join(parts)
            self.call_from_thread(self._update_file_info, text)
        except Exception as e:
            self.call_from_thread(self._update_file_info, f"❌ Probe failed: {e}")

    def _update_file_info(self, text: str) -> None:
        try:
            self.query_one("#file-info-box", Static).update(text)
        except NoMatches:
            pass

    @on(Button.Pressed, ".size-button")
    def on_size_button(self, event: Button.Pressed) -> None:
        """Handle size preset buttons."""
        btn_id = event.button.id or ""
        size = int(btn_id.replace("size-", ""))
        self.selected_size = float(size)
        # Update button styles
        for s in SIZE_PRESETS:
            try:
                btn = self.query_one(f"#size-{s}", Button)
                btn.remove_class("-active")
            except NoMatches:
                pass
        event.button.add_class("-active")
        try:
            self.query_one("#custom-size-input", Input).value = ""
        except NoMatches:
            pass

    @on(Input.Changed, "#custom-size-input")
    def on_custom_size_changed(self, event: Input.Changed) -> None:
        """Handle custom size input."""
        val = event.value.strip()
        if val:
            try:
                self.selected_size = float(val)
                for s in SIZE_PRESETS:
                    try:
                        self.query_one(f"#size-{s}", Button).remove_class("-active")
                    except NoMatches:
                        pass
            except ValueError:
                pass

    @on(Button.Pressed, "#compress-btn")
    def on_compress_pressed(self) -> None:
        """Start compression."""
        if self.is_compressing:
            return
        file_input = self.query_one("#file-input", Input)
        path = file_input.value.strip().strip("'\"")
        if not path or not os.path.isfile(path):
            self._log("❌ Please enter a valid media file path")
            return
        if not is_media_file(path):
            self._log("❌ Not a recognized video or audio file extension")
            return

        # Gather options
        codec_select = self.query_one("#codec-select", Select)
        preset_select = self.query_one("#preset-select", Select)
        container_select = self.query_one("#container-select", Select)
        audio_codec_select = self.query_one("#audio-codec-select", Select)
        audio_bitrate_input = self.query_one("#audio-bitrate-input", Input)
        trim_start = self.query_one("#trim-start-input", Input)
        trim_end = self.query_one("#trim-end-input", Input)
        max_height_input = self.query_one("#max-height-input", Input)
        auto_res_switch = self.query_one("#auto-res-switch", Switch)

        audio_kbps = 128
        try:
            audio_kbps = int(audio_bitrate_input.value)
        except (ValueError, TypeError):
            pass

        max_h = None
        try:
            if max_height_input.value.strip():
                max_h = int(max_height_input.value)
        except (ValueError, TypeError):
            pass

        job = CompressJob(
            input_path=path,
            target_size_mb=self.selected_size,
            video_codec=str(codec_select.value),
            audio_codec=str(audio_codec_select.value),
            audio_bitrate_kbps=audio_kbps,
            preset=str(preset_select.value),
            container=str(container_select.value),
            max_height=max_h,
            start_time=trim_start.value.strip() or None,
            end_time=trim_end.value.strip() or None,
            auto_resolution=auto_res_switch.value,
            audio_only=is_audio_file(path),
        )

        if job.audio_only:
            self._log("🎵 Audio input detected – compressing to M4A audio-only output")

        self._start_compression(job)

    @on(Button.Pressed, "#cancel-btn")
    def on_cancel_pressed(self) -> None:
        """Cancel current job."""
        self.action_cancel_job()

    def action_cancel_job(self) -> None:
        """Cancel the current compression job."""
        if self.cancel_event:
            self.cancel_event.set()
            self._log("⛔ Canceling…")

    def _start_compression(self, job: CompressJob) -> None:
        """Launch compression in a worker thread."""
        self.is_compressing = True
        self.cancel_event = Event()

        # Clear log
        try:
            self.query_one("#log-panel", RichLog).clear()
        except NoMatches:
            pass

        # Show cancel button
        try:
            self.query_one("#cancel-btn", Button).styles.display = "block"
            self.query_one("#compress-btn", Button).styles.display = "none"
        except NoMatches:
            pass

        self._run_compression(job)

    @work(thread=True)
    def _run_compression(self, job: CompressJob) -> None:
        """Run compression in background thread."""
        def on_progress(p: CompressProgress) -> None:
            self.call_from_thread(self._update_progress, p)

        def on_log(msg: str) -> None:
            self.call_from_thread(self._log, msg)

        result = compress_video(
            job=job,
            cancel_event=self.cancel_event,
            on_progress=on_progress,
            on_log=on_log,
        )

        self.call_from_thread(self._on_compression_done, result)

    def _update_progress(self, p: CompressProgress) -> None:
        """Update progress bar and info label."""
        try:
            bar = self.query_one("#progress-bar", ProgressBar)
            bar.update(progress=max(0, min(100, p.percent)))
        except NoMatches:
            pass

        parts = []
        if p.phase == "encoding":
            parts.append(f"🔄 {p.percent:.1f}%")
            if p.speed:
                parts.append(f"Speed: {p.speed}x")
            if p.eta_seconds is not None:
                parts.append(f"ETA: {format_time(p.eta_seconds)}")
            if p.output_size_bytes > 0:
                parts.append(f"Size: {format_size(p.output_size_bytes)}")
        elif p.phase == "finalizing":
            parts.append(f"⏳ Finalizing… {p.percent:.1f}%")
        elif p.phase == "done":
            parts.append(f"✅ {p.message}")
        elif p.phase == "error":
            parts.append(f"❌ {p.message}")
        elif p.phase == "canceled":
            parts.append(f"⛔ {p.message}")
        else:
            parts.append(p.message or p.phase)

        try:
            self.query_one("#progress-info", Static).update("  │  ".join(parts) if parts else "")
        except NoMatches:
            pass

    def _log(self, msg: str) -> None:
        """Append a line to the log panel."""
        try:
            self.query_one("#log-panel", RichLog).write(msg)
        except NoMatches:
            pass

    def _on_compression_done(self, result: CompressResult) -> None:
        """Handle compression completion."""
        self.is_compressing = False
        self.cancel_event = None

        # Toggle buttons
        try:
            self.query_one("#cancel-btn", Button).styles.display = "none"
            self.query_one("#compress-btn", Button).styles.display = "block"
        except NoMatches:
            pass

        if result.success:
            # Update progress to 100%
            try:
                bar = self.query_one("#progress-bar", ProgressBar)
                bar.update(progress=100)
            except NoMatches:
                pass

            self._log(f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            self._log(f"✅ Compression complete!")
            self._log(f"   Input:  {format_size(int(result.input_size_mb * 1024 * 1024))}")
            self._log(f"   Output: {format_size(int(result.output_size_mb * 1024 * 1024))}")
            ratio = (1 - result.output_size_mb / result.input_size_mb) * 100 if result.input_size_mb > 0 else 0
            self._log(f"   Ratio:  {ratio:.1f}% smaller")
            self._log(f"   Codec:  {result.encoder_used}")
            self._log(f"   Time:   {format_time(result.compression_time_s)}")
            self._log(f"   Saved:  {result.output_path}")
            self._log(f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

            # Save to history
            entry = {
                "timestamp": time.strftime("%Y-%m-%d %H:%M"),
                "input": result.input_path,
                "output": result.output_path,
                "input_size_mb": result.input_size_mb,
                "output_size_mb": result.output_size_mb,
                "target_size_mb": result.target_size_mb,
                "encoder": result.encoder_used,
                "duration_s": result.duration_s,
                "compression_time_s": result.compression_time_s,
            }
            history = _load_history()
            history.append(entry)
            _save_history(history)

            # Update history UI
            try:
                history_log = self.query_one("#history-log", RichLog)
                name = Path(result.input_path).name
                history_log.write(
                    f"[dim]{entry['timestamp']}[/dim]  {name}  "
                    f"[bold]{result.input_size_mb:.1f}MB → {result.output_size_mb:.1f}MB[/bold]  "
                    f"[italic]{result.encoder_used}[/italic]  {format_time(result.compression_time_s)}"
                )
            except NoMatches:
                pass

            self.notify(
                f"Done: {format_size(int(result.output_size_mb * 1024 * 1024))}",
                title="Compression Complete",
                severity="information",
            )
        elif result.error and "Cancel" in result.error:
            self._log("⛔ Job canceled")
            try:
                bar = self.query_one("#progress-bar", ProgressBar)
                bar.update(progress=0)
                self.query_one("#progress-info", Static).update("Canceled")
            except NoMatches:
                pass
        else:
            self._log(f"❌ Failed: {result.error}")
            try:
                self.query_one("#progress-info", Static).update(f"❌ {result.error}")
            except NoMatches:
                pass
            self.notify(f"Error: {result.error}", title="Compression Failed", severity="error")


def main() -> None:
    """Entry point."""
    app = EightMBApp()
    app.run()


if __name__ == "__main__":
    main()
