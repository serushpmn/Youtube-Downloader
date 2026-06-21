from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, TypeAlias

import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

try:
    from yt_dlp import YoutubeDL
except ImportError:  # The GUI shows a friendly error on startup.
    YoutubeDL = None  # type: ignore[assignment]

try:
    import imageio_ffmpeg
except ImportError:
    imageio_ffmpeg = None  # type: ignore[assignment]


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DOWNLOADS_DIR = BASE_DIR / "downloads"
LINKS_DIR = BASE_DIR / "links"

QUALITY_OPTIONS = {
    "480p": 480,
    "720p": 720,
    "1080p": 1080,
    "2k": 1440,
}


@dataclass(frozen=True)
class DownloadChoice:
    media_type: str
    quality_label: str
    max_height: int | None


@dataclass(frozen=True)
class JobConfig:
    url: str
    is_playlist: bool
    choice: DownloadChoice
    output_dir: Path
    download_files: bool
    generate_links: bool


class GuiLogger:
    def __init__(self, emit: Callable[[str], None]) -> None:
        self.emit = emit

    def debug(self, message: str) -> None:
        if not message.startswith("[debug]"):
            self.emit(message)

    def info(self, message: str) -> None:
        self.emit(message)

    def warning(self, message: str) -> None:
        self.emit(f"Warning: {message}")

    def error(self, message: str) -> None:
        self.emit(f"Error: {message}")


AppEvent: TypeAlias = tuple[str, Any]


@lru_cache(maxsize=1)
def get_ffmpeg_location() -> str | None:
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    if imageio_ffmpeg is None:
        return None

    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def require_ffmpeg() -> str:
    ffmpeg_location = get_ffmpeg_location()
    if ffmpeg_location:
        return ffmpeg_location

    raise RuntimeError(
        "FFmpeg is required for MP3 conversion and MP4 audio/video merging. "
        "Run: pip install -r requirements.txt"
    )


def build_format_selector(choice: DownloadChoice) -> str:
    if choice.media_type == "mp3":
        return "bestaudio/best"

    height = choice.max_height
    return (
        f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={height}]+bestaudio/"
        f"best[height<={height}][ext=mp4]/"
        f"best[height<={height}]/best"
    )


def make_download_options(
    choice: DownloadChoice,
    is_playlist: bool,
    output_dir: Path,
    progress_hook: Callable[[dict[str, Any]], None] | None = None,
    logger: GuiLogger | None = None,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)

    if is_playlist:
        output_template = str(
            output_dir
            / "%(playlist_title).200B"
            / "%(playlist_index)03d - %(title).200B.%(ext)s"
        )
    else:
        output_template = str(output_dir / "%(title).200B.%(ext)s")

    options: dict[str, Any] = {
        "format": build_format_selector(choice),
        "outtmpl": output_template,
        "ignoreerrors": True,
        "noplaylist": not is_playlist,
        "windowsfilenames": True,
        "continuedl": True,
        "retries": 10,
        "fragment_retries": 10,
        "concurrent_fragment_downloads": 4,
        "quiet": True,
        "no_warnings": True,
    }

    options["ffmpeg_location"] = require_ffmpeg()

    if logger:
        options["logger"] = logger

    if progress_hook:
        options["progress_hooks"] = [progress_hook]

    if choice.media_type == "mp4":
        options["merge_output_format"] = "mp4"
    else:
        options["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]

    return options


def has_video(format_info: dict[str, Any]) -> bool:
    return format_info.get("vcodec") not in {None, "none"}


def has_audio(format_info: dict[str, Any]) -> bool:
    return format_info.get("acodec") not in {None, "none"}


def format_height(format_info: dict[str, Any]) -> int:
    return int(format_info.get("height") or 0)


def bitrate(format_info: dict[str, Any]) -> float:
    return float(format_info.get("tbr") or format_info.get("abr") or format_info.get("vbr") or 0)


def format_label(format_info: dict[str, Any]) -> str:
    ext = format_info.get("ext") or "unknown"
    height = format_info.get("height")
    resolution = f"{height}p" if height else "audio"
    format_id = format_info.get("format_id") or "?"
    return f"{format_id} | {ext} | {resolution} | {bitrate(format_info):.0f}kbps"


def get_url(format_info: dict[str, Any]) -> str | None:
    url = format_info.get("url")
    return url if isinstance(url, str) and url.startswith("http") else None


def choose_audio_format(formats: list[dict[str, Any]]) -> dict[str, Any] | None:
    candidates = [
        item
        for item in formats
        if has_audio(item) and not has_video(item) and get_url(item)
    ]
    if not candidates:
        candidates = [item for item in formats if has_audio(item) and get_url(item)]

    if not candidates:
        return None

    return max(
        candidates,
        key=lambda item: (
            item.get("ext") in {"m4a", "mp4"},
            bitrate(item),
            int(item.get("filesize") or item.get("filesize_approx") or 0),
        ),
    )


def choose_mp4_links(
    formats: list[dict[str, Any]], max_height: int
) -> list[tuple[str, dict[str, Any]]]:
    video_candidates = [
        item
        for item in formats
        if has_video(item)
        and not has_audio(item)
        and 0 < format_height(item) <= max_height
        and get_url(item)
    ]
    progressive_candidates = [
        item
        for item in formats
        if has_video(item)
        and has_audio(item)
        and 0 < format_height(item) <= max_height
        and get_url(item)
    ]

    best_progressive = max(
        progressive_candidates,
        key=lambda item: (item.get("ext") == "mp4", format_height(item), bitrate(item)),
        default=None,
    )
    best_video = max(
        video_candidates,
        key=lambda item: (item.get("ext") == "mp4", format_height(item), bitrate(item)),
        default=None,
    )
    best_audio = choose_audio_format(formats)

    if best_video and best_audio:
        progressive_height = format_height(best_progressive) if best_progressive else 0
        if format_height(best_video) > progressive_height:
            return [("video", best_video), ("audio", best_audio)]

    if best_progressive:
        return [("ready_mp4", best_progressive)]

    if best_video and best_audio:
        return [("video", best_video), ("audio", best_audio)]

    return []


def choose_direct_links(entry: dict[str, Any], choice: DownloadChoice) -> list[tuple[str, dict[str, Any]]]:
    formats = entry.get("formats") or []
    if not isinstance(formats, list):
        return []

    if choice.media_type == "mp3":
        audio = choose_audio_format(formats)
        return [("audio_source", audio)] if audio else []

    if choice.max_height is None:
        return []

    return choose_mp4_links(formats, choice.max_height)


def entry_title(entry: dict[str, Any]) -> str:
    return str(entry.get("title") or entry.get("id") or "untitled")


def normalize_entries(info: dict[str, Any], is_playlist: bool) -> list[dict[str, Any]]:
    if is_playlist and isinstance(info.get("entries"), list):
        return [item for item in info["entries"] if isinstance(item, dict)]
    return [info]


def write_direct_links(
    url: str,
    choice: DownloadChoice,
    is_playlist: bool,
    emit: Callable[[str], None] | None = None,
) -> tuple[Path, str]:
    if YoutubeDL is None:
        raise RuntimeError("yt-dlp is not installed. Run: pip install -r requirements.txt")

    LINKS_DIR.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    prefix = "playlist" if is_playlist else "single"
    output_file = LINKS_DIR / f"{prefix}_{timestamp}.txt"

    ydl_options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "noplaylist": not is_playlist,
        "extract_flat": False,
    }

    if emit:
        ydl_options["logger"] = GuiLogger(emit)

    lines: list[str] = []
    with YoutubeDL(ydl_options) as ydl:
        if emit:
            emit("Extracting video information for direct links...")

        info = ydl.extract_info(url, download=False)
        if not isinstance(info, dict):
            raise RuntimeError("Could not read information from the provided URL.")

        entries = normalize_entries(info, is_playlist)
        for index, entry in enumerate(entries, start=1):
            if "formats" not in entry and entry.get("url"):
                entry = ydl.extract_info(entry["url"], download=False)
                if not isinstance(entry, dict):
                    continue

            links = choose_direct_links(entry, choice)
            title = entry_title(entry)
            if emit:
                emit(f"Prepared direct links for {index}/{len(entries)}: {title}")

            lines.append(f"{index}. {title}")

            if not links:
                lines.append("  No direct link was found for this format and quality.")
                lines.append("")
                continue

            for kind, format_info in links:
                direct_url = get_url(format_info)
                if not direct_url:
                    continue
                lines.append(f"  [{kind}] {format_label(format_info)}")
                lines.append(f"  {direct_url}")

            lines.append("")

    text = "\n".join(lines)
    output_file.write_text(text, encoding="utf-8")
    return output_file, text


def download(
    url: str,
    choice: DownloadChoice,
    is_playlist: bool,
    output_dir: Path,
    progress_hook: Callable[[dict[str, Any]], None] | None = None,
    logger: GuiLogger | None = None,
) -> None:
    if YoutubeDL is None:
        raise RuntimeError("yt-dlp is not installed. Run: pip install -r requirements.txt")

    require_ffmpeg()
    options = make_download_options(choice, is_playlist, output_dir, progress_hook, logger)
    with YoutubeDL(options) as ydl:
        ydl.download([url])


def ffmpeg_warning() -> str | None:
    if get_ffmpeg_location():
        return None

    return "FFmpeg was not found. Install the requirements again before downloading files."


def open_folder(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if hasattr(os, "startfile"):
        os.startfile(path)  # type: ignore[attr-defined]
        return

    if sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


class YouTubeDownloaderApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.events: queue.Queue[AppEvent] = queue.Queue()
        self.is_running = False

        self.url_var = tk.StringVar()
        self.mode_var = tk.StringVar(value="single")
        self.format_var = tk.StringVar(value="mp4")
        self.quality_var = tk.StringVar(value="720p")
        self.output_dir_var = tk.StringVar(value=str(DEFAULT_DOWNLOADS_DIR))
        self.download_var = tk.BooleanVar(value=True)
        self.links_var = tk.BooleanVar(value=True)
        self.status_var = tk.StringVar(value="Ready")
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_text_var = tk.StringVar(value="0%")

        self.root.title("YouTube Downloader")
        self.root.minsize(900, 680)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        self.configure_style()
        self.build_ui()
        self.update_quality_state()
        self.root.after(100, self.process_events)

        if YoutubeDL is None:
            messagebox.showerror(
                "Missing dependency",
                "yt-dlp is not installed.\n\nRun this command first:\npip install -r requirements.txt",
            )
        elif get_ffmpeg_location() is None:
            messagebox.showwarning(
                "Missing FFmpeg",
                "FFmpeg was not found.\n\nRun this command first:\npip install -r requirements.txt",
            )

    def configure_style(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        default_font = ("Segoe UI", 10)
        self.root.option_add("*Font", default_font)
        style.configure("Title.TLabel", font=("Segoe UI", 18, "bold"))
        style.configure("Subtitle.TLabel", foreground="#505050")
        style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"))
        style.configure("Status.TLabel", foreground="#404040")

    def build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=16)
        main.grid(row=0, column=0, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(6, weight=1)

        ttk.Label(main, text="YouTube Downloader", style="Title.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(
            main,
            text="Download single videos or playlists as MP4/MP3, and generate copyable direct links.",
            style="Subtitle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(2, 14))

        url_frame = ttk.LabelFrame(main, text="Source")
        url_frame.grid(row=2, column=0, sticky="ew")
        url_frame.columnconfigure(1, weight=1)

        ttk.Label(url_frame, text="YouTube URL").grid(row=0, column=0, sticky="w", padx=10, pady=10)
        ttk.Entry(url_frame, textvariable=self.url_var).grid(
            row=0, column=1, sticky="ew", padx=(0, 10), pady=10
        )

        mode_frame = ttk.Frame(url_frame)
        mode_frame.grid(row=1, column=1, sticky="w", padx=(0, 10), pady=(0, 10))
        ttk.Radiobutton(mode_frame, text="Single video", variable=self.mode_var, value="single").grid(
            row=0, column=0, sticky="w", padx=(0, 16)
        )
        ttk.Radiobutton(mode_frame, text="Playlist", variable=self.mode_var, value="playlist").grid(
            row=0, column=1, sticky="w"
        )

        options_frame = ttk.LabelFrame(main, text="Output options")
        options_frame.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        options_frame.columnconfigure(5, weight=1)

        ttk.Label(options_frame, text="Format").grid(row=0, column=0, sticky="w", padx=10, pady=10)
        ttk.Radiobutton(
            options_frame,
            text="MP4",
            variable=self.format_var,
            value="mp4",
            command=self.update_quality_state,
        ).grid(row=0, column=1, sticky="w", padx=(0, 12), pady=10)
        ttk.Radiobutton(
            options_frame,
            text="MP3",
            variable=self.format_var,
            value="mp3",
            command=self.update_quality_state,
        ).grid(row=0, column=2, sticky="w", padx=(0, 20), pady=10)

        ttk.Label(options_frame, text="Video quality").grid(row=0, column=3, sticky="w", pady=10)
        self.quality_combo = ttk.Combobox(
            options_frame,
            textvariable=self.quality_var,
            values=list(QUALITY_OPTIONS.keys()),
            state="readonly",
            width=10,
        )
        self.quality_combo.grid(row=0, column=4, sticky="w", padx=(8, 20), pady=10)

        self.audio_note = ttk.Label(
            options_frame,
            text="MP3 uses the best available audio and converts it to 192 kbps.",
            style="Subtitle.TLabel",
        )
        self.audio_note.grid(row=1, column=0, columnspan=6, sticky="w", padx=10, pady=(0, 10))

        actions_frame = ttk.LabelFrame(main, text="Actions")
        actions_frame.grid(row=4, column=0, sticky="ew", pady=(12, 0))
        actions_frame.columnconfigure(1, weight=1)

        ttk.Checkbutton(actions_frame, text="Download files", variable=self.download_var).grid(
            row=0, column=0, sticky="w", padx=10, pady=10
        )
        ttk.Checkbutton(actions_frame, text="Generate direct links", variable=self.links_var).grid(
            row=0, column=1, sticky="w", pady=10
        )

        ttk.Label(actions_frame, text="Download folder").grid(
            row=1, column=0, sticky="w", padx=10, pady=(0, 10)
        )
        ttk.Entry(actions_frame, textvariable=self.output_dir_var).grid(
            row=1, column=1, sticky="ew", padx=(0, 8), pady=(0, 10)
        )
        ttk.Button(actions_frame, text="Browse", command=self.browse_output_dir).grid(
            row=1, column=2, padx=(0, 8), pady=(0, 10)
        )
        ttk.Button(actions_frame, text="Open", command=self.open_output_dir).grid(
            row=1, column=3, padx=(0, 10), pady=(0, 10)
        )

        controls = ttk.Frame(main)
        controls.grid(row=5, column=0, sticky="ew", pady=(14, 10))
        controls.columnconfigure(2, weight=1)

        self.start_button = ttk.Button(
            controls, text="Start", style="Primary.TButton", command=self.start_job
        )
        self.start_button.grid(row=0, column=0, sticky="w")

        ttk.Button(controls, text="Copy direct links", command=self.copy_links).grid(
            row=0, column=1, padx=(8, 0), sticky="w"
        )
        ttk.Button(controls, text="Clear", command=self.clear_output).grid(
            row=0, column=2, padx=(8, 0), sticky="w"
        )

        ttk.Label(controls, textvariable=self.progress_text_var, width=6, anchor="e").grid(
            row=0, column=3, sticky="e", padx=(8, 6)
        )
        self.progress = ttk.Progressbar(
            controls,
            mode="determinate",
            maximum=100,
            variable=self.progress_var,
            length=220,
        )
        self.progress.grid(row=0, column=4, sticky="e")

        notebook = ttk.Notebook(main)
        notebook.grid(row=6, column=0, sticky="nsew")

        log_frame = ttk.Frame(notebook, padding=8)
        links_frame = ttk.Frame(notebook, padding=8)
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        links_frame.columnconfigure(0, weight=1)
        links_frame.rowconfigure(0, weight=1)

        self.log_text = scrolledtext.ScrolledText(log_frame, wrap="word", height=14)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        self.log_text.configure(state="disabled")

        self.links_text = scrolledtext.ScrolledText(links_frame, wrap="word", height=14)
        self.links_text.grid(row=0, column=0, sticky="nsew")

        notebook.add(log_frame, text="Activity")
        notebook.add(links_frame, text="Direct links")

        status_bar = ttk.Frame(main)
        status_bar.grid(row=7, column=0, sticky="ew", pady=(10, 0))
        status_bar.columnconfigure(0, weight=1)
        ttk.Label(status_bar, textvariable=self.status_var, style="Status.TLabel").grid(
            row=0, column=0, sticky="w"
        )

    def update_quality_state(self) -> None:
        if self.format_var.get() == "mp3":
            self.quality_combo.configure(state="disabled")
            self.audio_note.configure(text="MP3 uses the best available audio and converts it to 192 kbps.")
        else:
            self.quality_combo.configure(state="readonly")
            self.audio_note.configure(text="For MP4, the selected quality is treated as the maximum height.")

    def browse_output_dir(self) -> None:
        selected = filedialog.askdirectory(initialdir=self.output_dir_var.get() or str(BASE_DIR))
        if selected:
            self.output_dir_var.set(selected)

    def open_output_dir(self) -> None:
        try:
            open_folder(Path(self.output_dir_var.get()).expanduser())
        except OSError as exc:
            messagebox.showerror("Could not open folder", str(exc))

    def clear_output(self) -> None:
        if self.is_running:
            return
        self.set_text(self.log_text, "")
        self.links_text.delete("1.0", tk.END)
        self.status_var.set("Ready")

    def copy_links(self) -> None:
        text = self.links_text.get("1.0", tk.END).strip()
        if not text:
            messagebox.showinfo("Nothing to copy", "No direct links have been generated yet.")
            return

        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set("Direct links copied to clipboard.")

    def start_job(self) -> None:
        if self.is_running:
            return

        config = self.read_config()
        if config is None:
            return

        self.is_running = True
        self.start_button.configure(state="disabled")
        self.set_progress(0.0)
        self.status_var.set("Working...")
        self.log(f"Starting {config.choice.media_type.upper()} job.")

        if config.generate_links:
            self.links_text.delete("1.0", tk.END)

        worker = threading.Thread(target=self.run_job, args=(config,), daemon=True)
        worker.start()

    def read_config(self) -> JobConfig | None:
        url = self.url_var.get().strip()
        if not url:
            messagebox.showerror("Missing URL", "Please enter a YouTube video or playlist URL.")
            return None

        download_files = self.download_var.get()
        generate_links = self.links_var.get()
        if not download_files and not generate_links:
            messagebox.showerror("No action selected", "Select Download files, Generate direct links, or both.")
            return None

        media_type = self.format_var.get()
        if media_type == "mp4":
            quality_label = self.quality_var.get()
            max_height = QUALITY_OPTIONS[quality_label]
        else:
            quality_label = "192 kbps audio"
            max_height = None

        output_dir = Path(self.output_dir_var.get()).expanduser()
        return JobConfig(
            url=url,
            is_playlist=self.mode_var.get() == "playlist",
            choice=DownloadChoice(media_type, quality_label, max_height),
            output_dir=output_dir,
            download_files=download_files,
            generate_links=generate_links,
        )

    def run_job(self, config: JobConfig) -> None:
        try:
            if config.download_files:
                warning = ffmpeg_warning()
                if warning:
                    raise RuntimeError(warning)

                self.emit("log", f"Using FFmpeg: {require_ffmpeg()}")

            if config.generate_links:
                self.emit("progress", 0.0)
                self.emit("log", "Generating direct links...")
                link_file, link_text = write_direct_links(
                    config.url,
                    config.choice,
                    config.is_playlist,
                    emit=lambda message: self.emit("log", message),
                )
                self.emit("links", link_text)
                self.emit("log", f"Direct links saved to: {link_file}")
                self.emit("log", "Direct YouTube links are usually temporary and may expire.")
                if not config.download_files:
                    self.emit("progress", 100.0)

            if config.download_files:
                self.emit("progress", 0.0)
                self.emit("log", f"Downloading to: {config.output_dir}")
                download(
                    config.url,
                    config.choice,
                    config.is_playlist,
                    config.output_dir,
                    progress_hook=self.progress_hook,
                    logger=GuiLogger(lambda message: self.emit("log", message)),
                )
                self.emit("progress", 100.0)
                self.emit("log", "Download finished.")

            self.emit("done", "Finished.")
        except Exception as exc:  # yt-dlp raises detailed exceptions; surface them in the GUI.
            self.emit("error", str(exc))

    def progress_hook(self, data: dict[str, Any]) -> None:
        status = data.get("status")
        filename = Path(str(data.get("filename") or "")).name

        if status == "downloading":
            downloaded = float(data.get("downloaded_bytes") or 0)
            total = float(data.get("total_bytes") or data.get("total_bytes_estimate") or 0)
            if total > 0:
                self.emit("progress", min(100.0, max(0.0, downloaded / total * 100.0)))

            eta = str(data.get("_eta_str") or "").strip()
            speed = str(data.get("_speed_str") or "").strip()
            details = " ".join(part for part in [filename, speed, f"ETA {eta}" if eta else ""] if part)
            self.emit("status", f"Downloading {details}".strip())

        elif status == "finished":
            self.emit("progress", 100.0)
            self.emit("log", f"Downloaded {filename}. Processing file...")
            self.emit("status", "Processing file...")

    def process_events(self) -> None:
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "log":
                    self.log(payload)
                elif event == "links":
                    self.links_text.delete("1.0", tk.END)
                    self.links_text.insert(tk.END, payload)
                elif event == "progress":
                    self.set_progress(float(payload))
                elif event == "status":
                    self.status_var.set(str(payload))
                elif event == "done":
                    self.finish_job(payload)
                elif event == "error":
                    self.finish_job("Failed.")
                    self.log(f"Error: {payload}")
                    messagebox.showerror("Job failed", payload)
        except queue.Empty:
            pass

        self.root.after(100, self.process_events)

    def finish_job(self, message: str) -> None:
        self.is_running = False
        self.start_button.configure(state="normal")
        self.status_var.set(message)

    def emit(self, event: str, payload: Any) -> None:
        self.events.put((event, payload))

    def set_progress(self, value: float) -> None:
        normalized = min(100.0, max(0.0, value))
        self.progress_var.set(normalized)
        self.progress_text_var.set(f"{normalized:.0f}%")

    def log(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert(tk.END, f"[{timestamp}] {message}\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state="disabled")

    @staticmethod
    def set_text(widget: scrolledtext.ScrolledText, text: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", tk.END)
        widget.insert(tk.END, text)
        widget.configure(state="disabled")


def main() -> None:
    root = tk.Tk()
    YouTubeDownloaderApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
