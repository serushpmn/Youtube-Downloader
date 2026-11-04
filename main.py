from __future__ import annotations

import os
import queue
import re
import shutil
import socket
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
except ImportError:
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
    "Best": None,
    "2160p (4K)": 2160,
    "1440p (2K)": 1440,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
    "360p": 360,
}

BROWSER_OPTIONS = ("none", "firefox", "chrome", "edge", "brave", "opera")
BROWSER_LABELS = {
    "none": "None",
    "firefox": "Firefox (recommended)",
    "chrome": "Chrome",
    "edge": "Edge",
    "brave": "Brave",
    "opera": "Opera",
}
BROWSER_LABEL_TO_VALUE = {label: value for value, label in BROWSER_LABELS.items()}

YOUTUBE_URL_RE = re.compile(
    r"(https?://)?(www\.)?(youtube\.com|youtu\.be|music\.youtube\.com)/",
    re.IGNORECASE,
)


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
    browser_cookies: str
    cookie_file: Path | None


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


# ---------------------------------------------------------------------------
# Theme — modern compact single-page UI
# ---------------------------------------------------------------------------

THEME_FILE = BASE_DIR / ".ui_theme"

LIGHT_THEME: dict[str, str] = {
    "bg": "#f4f5f7",
    "surface": "#ffffff",
    "surface_alt": "#eef0f3",
    "surface_container": "#f8f9fb",
    "outline": "#e5e7eb",
    "outline_strong": "#111827",
    "text": "#111827",
    "muted": "#6b7280",
    "primary": "#0f766e",
    "primary_hover": "#0d9488",
    "on_primary": "#ffffff",
    "primary_container": "#ccfbf1",
    "on_primary_container": "#134e4a",
    "link": "#0f766e",
    "input_bg": "#ffffff",
    "input_border": "#d1d5db",
    "danger": "#b91c1c",
    "success": "#047857",
    "progress_trough": "#e5e7eb",
    "chip": "#eef0f3",
    "chip_active": "#ccfbf1",
    "chip_active_text": "#134e4a",
}

DARK_THEME: dict[str, str] = {
    "bg": "#0b0f14",
    "surface": "#151b23",
    "surface_alt": "#1e2630",
    "surface_container": "#10161d",
    "outline": "#2a3441",
    "outline_strong": "#e5e7eb",
    "text": "#e8eaed",
    "muted": "#9aa3af",
    "primary": "#2dd4bf",
    "primary_hover": "#5eead4",
    "on_primary": "#042f2e",
    "primary_container": "#134e4a",
    "on_primary_container": "#ccfbf1",
    "link": "#5eead4",
    "input_bg": "#10161d",
    "input_border": "#2a3441",
    "danger": "#f87171",
    "success": "#34d399",
    "progress_trough": "#2a3441",
    "chip": "#1e2630",
    "chip_active": "#134e4a",
    "chip_active_text": "#5eead4",
}

THEMES = {"light": LIGHT_THEME, "dark": DARK_THEME}

# Segoe Fluent / MDL2 icon glyphs (Windows)
ICON = {
    "download": "\uE896",
    "folder": "\uE8B7",
    "open": "\uE8A7",
    "link": "\uE71B",
    "clear": "\uE74D",
    "help": "\uE897",
    "moon": "\uE708",
    "sun": "\uE706",
    "video": "\uE714",
    "music": "\uE8D6",
    "copy": "\uE8C8",
    "cookie": "\uE715",
}


def load_theme_name() -> str:
    try:
        name = THEME_FILE.read_text(encoding="utf-8").strip().lower()
        if name in THEMES:
            return name
    except OSError:
        pass
    return "light"


def save_theme_name(name: str) -> None:
    try:
        THEME_FILE.write_text(name, encoding="utf-8")
    except OSError:
        pass


def pick_ui_font(root: tk.Misc) -> str:
    available = {str(name).lower() for name in root.tk.call("font", "families")}
    for candidate in (
        "Segoe UI Variable Display",
        "Segoe UI Variable Text",
        "Segoe UI",
        "Bahnschrift",
        "Calibri",
    ):
        if candidate.lower() in available:
            return candidate
    return "TkDefaultFont"


def pick_icon_font(root: tk.Misc) -> str:
    available = {str(name).lower() for name in root.tk.call("font", "families")}
    for candidate in ("Segoe Fluent Icons", "Segoe MDL2 Assets"):
        if candidate.lower() in available:
            return candidate
    return "Segoe UI Symbol"


class SurfacePanel(tk.Frame):
    """Rounded-feel panel via hairline border (tk has no real radius)."""

    def __init__(self, master: tk.Misc, colors: dict[str, str], padding: int = 16) -> None:
        super().__init__(master, bg=colors["bg"], highlightthickness=0, bd=0)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self._shell = tk.Frame(
            self,
            bg=colors["surface"],
            highlightthickness=1,
            highlightbackground=colors["outline"],
            highlightcolor=colors["outline"],
            bd=0,
        )
        self._shell.grid(row=0, column=0, sticky="nsew")
        self._shell.columnconfigure(0, weight=1)
        self._shell.rowconfigure(0, weight=1)
        self.body = ttk.Frame(self._shell, style="Card.TFrame", padding=padding)
        self.body.grid(row=0, column=0, sticky="nsew")

    def apply_colors(self, colors: dict[str, str]) -> None:
        self.configure(bg=colors["bg"])
        self._shell.configure(
            bg=colors["surface"],
            highlightbackground=colors["outline"],
            highlightcolor=colors["outline"],
        )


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


@lru_cache(maxsize=1)
def get_node_path() -> str | None:
    node = shutil.which("node")
    if node:
        return node

    candidates = [
        Path(r"C:\Program Files\nodejs\node.exe"),
        Path(r"C:\Program Files (x86)\nodejs\node.exe"),
        Path.home() / "AppData" / "Local" / "Programs" / "nodejs" / "node.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def require_ffmpeg() -> str:
    ffmpeg_location = get_ffmpeg_location()
    if ffmpeg_location:
        return ffmpeg_location

    raise RuntimeError(
        "FFmpeg is required for MP3 conversion and MP4 audio/video merging. "
        "Run: pip install -r requirements.txt"
    )


def extract_video_id(url: str) -> str | None:
    match = re.search(r"(?:youtu\.be/|youtube\.com/shorts/)([A-Za-z0-9_-]{11})", url)
    if match:
        return match.group(1)
    match = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", url)
    if match:
        return match.group(1)
    return None


def looks_like_playlist(url: str) -> bool:
    """True only for playlist/channel pages — not watch URLs that merely carry list=."""
    lowered = url.lower()
    if "/playlist" in lowered or "/channel/" in lowered:
        return True
    if "/videos" in lowered and ("/@" in lowered or "/channel/" in lowered):
        return True
    # Mix / radio / watch-with-sidebar list params must stay single-video by default.
    if extract_video_id(url):
        return False
    return "list=" in lowered


def normalize_url(url: str) -> str:
    url = url.strip()
    if url.startswith("youtu.be/") or url.startswith("youtube.com/"):
        return "https://" + url
    if url.startswith("www."):
        return "https://" + url
    return url


def canonicalize_download_url(url: str, *, is_playlist: bool) -> str:
    """
    For single-video jobs, strip playlist/mix junk (list, index, pp, start_radio)
    so yt-dlp never enters youtube:tab and fails on auth-only mixes.
    """
    url = normalize_url(url)
    if is_playlist:
        return url

    video_id = extract_video_id(url)
    if video_id:
        return f"https://www.youtube.com/watch?v={video_id}"
    return url


def build_format_selector(choice: DownloadChoice) -> str:
    if choice.media_type == "mp3":
        return "bestaudio/best"

    height = choice.max_height
    if height is None:
        # Prefer merged progressive when available, then adaptive merge.
        return "bv*+ba/b"

    # Keep a progressive fallback — more reliable under SABR / proxy limits.
    return (
        f"best[height<={height}]/"
        f"bv*[height<={height}]+ba/"
        f"b[height<={height}]/"
        f"best"
    )


def detect_proxy() -> str | None:
    for key in (
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ALL_PROXY",
        "https_proxy",
        "http_proxy",
        "all_proxy",
    ):
        value = (os.environ.get(key) or "").strip()
        if value:
            return value

    # Local VPN / Clash / v2ray HTTP ports commonly used on this machine.
    for port in (10808, 10809, 7890, 2080, 8080):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return f"http://127.0.0.1:{port}"
        except OSError:
            continue
    return None


def base_ydl_options(
    *,
    is_playlist: bool,
    browser_cookies: str = "none",
    cookie_file: Path | None = None,
    logger: GuiLogger | None = None,
) -> dict[str, Any]:
    """
    Proven stack (verified with a real download on this machine):
    - Firefox cookies (or cookies.txt)
    - Node.js JS runtime + EJS from GitHub
    - yt-dlp default player clients
    - local HTTP proxy when available
    - single-fragment downloads
    """
    options: dict[str, Any] = {
        "ignoreerrors": is_playlist,
        "noplaylist": not is_playlist,
        "windowsfilenames": True,
        "retries": 20,
        "fragment_retries": 20,
        "file_access_retries": 8,
        "extractor_retries": 5,
        "concurrent_fragment_downloads": 1,
        "socket_timeout": 30,
        "quiet": True,
        "no_warnings": False,
        "geo_bypass": True,
        "remote_components": ["ejs:github"],
        "http_headers": {
            "Referer": "https://www.youtube.com/",
            "Origin": "https://www.youtube.com",
        },
        # Avoid hard-fail on mix/auth playlists when webpage gets 429.
        "extractor_args": {
            "youtubetab": {"skip": ["authcheck"]},
        },
    }

    node_path = get_node_path()
    if node_path:
        options["js_runtimes"] = {"node": {"path": node_path}}

    if cookie_file is not None:
        options["cookiefile"] = str(cookie_file)
    elif browser_cookies != "none":
        options["cookiesfrombrowser"] = (browser_cookies,)

    proxy = detect_proxy()
    if proxy:
        options["proxy"] = proxy

    if logger:
        options["logger"] = logger

    return options


def make_download_options(
    choice: DownloadChoice,
    is_playlist: bool,
    output_dir: Path,
    *,
    browser_cookies: str = "none",
    cookie_file: Path | None = None,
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

    options = base_ydl_options(
        is_playlist=is_playlist,
        browser_cookies=browser_cookies,
        cookie_file=cookie_file,
        logger=logger,
    )
    options.update(
        {
            "format": build_format_selector(choice),
            "outtmpl": output_template,
            "continuedl": True,
            "nopart": False,
            "ffmpeg_location": require_ffmpeg(),
        }
    )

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
    return float(
        format_info.get("tbr")
        or format_info.get("abr")
        or format_info.get("vbr")
        or 0
    )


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
            item.get("ext") in {"m4a", "mp4", "webm"},
            bitrate(item),
            int(item.get("filesize") or item.get("filesize_approx") or 0),
        ),
    )


def choose_mp4_links(
    formats: list[dict[str, Any]], max_height: int | None
) -> list[tuple[str, dict[str, Any]]]:
    def height_ok(item: dict[str, Any]) -> bool:
        height = format_height(item)
        if height <= 0:
            return False
        if max_height is None:
            return True
        return height <= max_height

    video_candidates = [
        item
        for item in formats
        if has_video(item) and not has_audio(item) and height_ok(item) and get_url(item)
    ]
    progressive_candidates = [
        item
        for item in formats
        if has_video(item) and has_audio(item) and height_ok(item) and get_url(item)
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


def choose_direct_links(
    entry: dict[str, Any], choice: DownloadChoice
) -> list[tuple[str, dict[str, Any]]]:
    formats = entry.get("formats") or []
    if not isinstance(formats, list):
        return []

    if choice.media_type == "mp3":
        audio = choose_audio_format(formats)
        return [("audio_source", audio)] if audio else []

    return choose_mp4_links(formats, choice.max_height)


def entry_title(entry: dict[str, Any]) -> str:
    return str(entry.get("title") or entry.get("id") or "untitled")


def normalize_entries(info: dict[str, Any], is_playlist: bool) -> list[dict[str, Any]]:
    if is_playlist and isinstance(info.get("entries"), list):
        return [item for item in info["entries"] if isinstance(item, dict)]
    return [info]


COOKIE_HELP_TEXT = (
    "YouTube cookie setup\n"
    "====================\n\n"
    "Recommended (Firefox):\n"
    "1. Open Firefox and sign in to youtube.com\n"
    "2. Keep Firefox open or closed — both usually work\n"
    "3. In this app set Cookies = firefox\n"
    "4. Paste the video URL and click Start\n\n"
    "Chrome / Edge:\n"
    "1. Sign in to youtube.com in that browser\n"
    "2. Fully quit Chrome/Edge (lock icon on cookies means it is still running)\n"
    "3. Set Cookies = chrome or edge, then Start\n\n"
    "cookies.txt file (most reliable):\n"
    "1. Install a browser extension such as \"Get cookies.txt LOCALLY\"\n"
    "2. While logged into YouTube, export cookies for youtube.com\n"
    "3. In this app choose that cookies.txt under Cookie file\n"
    "4. Cookies dropdown can stay on none when a file is selected\n\n"
    "Notes:\n"
    "- Guest cookies are not enough for bot-check blocked IPs\n"
    "- Prefer a spare Google account, not your main one\n"
    "- Keep yt-dlp updated: pip install -U yt-dlp\n"
    "- Node.js should stay installed for JS challenges\n"
)


def friendly_error(message: str) -> str:
    lower = message.lower()
    if "could not copy chrome cookie" in lower or "cookie database" in lower:
        return (
            "Could not read Chrome/Edge cookies because the browser is locking the database.\n\n"
            "Close Chrome/Edge completely (check the system tray), then try again.\n"
            "Or use Firefox, or export a cookies.txt file (see Cookie help).\n\n"
            f"Details: {message}"
        )
    if "sign in to confirm" in lower or "not a bot" in lower:
        return (
            "YouTube blocked the request (bot check).\n\n"
            "Cookies were requested, but YouTube still rejected the session.\n"
            "Usually this means the browser is not logged into YouTube, "
            "or the account/IP is flagged.\n\n"
            "Try:\n"
            "1) Sign in to youtube.com in Firefox, set Cookies = firefox\n"
            "2) Or export cookies.txt and select it in the app\n"
            "3) Fully close Chrome/Edge before using those browsers\n"
            "4) pip install -U yt-dlp\n"
            "5) Click Cookie help for step-by-step instructions\n\n"
            f"Details: {message}"
        )
    if "http error 403" in lower or "forbidden" in lower:
        return (
            "Download was rejected with HTTP 403.\n\n"
            "This usually means the stream URL expired, cookies are missing, "
            "or your proxy IP does not match the signed stream.\n"
            "Try again with a logged-in browser cookie / cookies.txt.\n\n"
            f"Details: {message}"
        )
    if "timed out" in lower or "timeout" in lower:
        return (
            "Network timeout while contacting YouTube.\n\n"
            "Check that your VPN/proxy is running, then retry.\n"
            "This app auto-detects a local proxy on ports like 10808.\n\n"
            f"Details: {message}"
        )
    if "playlists that require authentication" in lower or "youtubetab" in lower:
        return (
            "This looks like a Mix / auth playlist, not a normal playlist page.\n\n"
            "Switch mode to Single (recommended for watch?v=...&list=... links),\n"
            "or open the real playlist URL (youtube.com/playlist?list=...).\n\n"
            f"Details: {message}"
        )
    if "429" in lower or "too many requests" in lower:
        return (
            "YouTube rate-limited this IP (HTTP 429).\n\n"
            "Wait a minute and retry. Keep Cookies on Firefox.\n"
            "For watch links with &list=, use Single mode — the app now strips mix params.\n\n"
            f"Details: {message}"
        )
    if "ffmpeg" in lower:
        return (
            "FFmpeg was not found.\n\n"
            "Run: pip install -r requirements.txt\n\n"
            f"Details: {message}"
        )
    return message or "Unknown error"


def write_direct_links(
    url: str,
    choice: DownloadChoice,
    is_playlist: bool,
    *,
    browser_cookies: str = "none",
    cookie_file: Path | None = None,
    emit: Callable[[str], None] | None = None,
) -> tuple[Path, str]:
    if YoutubeDL is None:
        raise RuntimeError("yt-dlp is not installed. Run: pip install -r requirements.txt")

    LINKS_DIR.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    prefix = "playlist" if is_playlist else "single"
    output_file = LINKS_DIR / f"{prefix}_{timestamp}.txt"

    ydl_options = base_ydl_options(
        is_playlist=is_playlist,
        browser_cookies=browser_cookies,
        cookie_file=cookie_file,
        logger=GuiLogger(emit) if emit else None,
    )
    ydl_options["skip_download"] = True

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
    *,
    browser_cookies: str = "none",
    cookie_file: Path | None = None,
    progress_hook: Callable[[dict[str, Any]], None] | None = None,
    logger: GuiLogger | None = None,
) -> None:
    if YoutubeDL is None:
        raise RuntimeError("yt-dlp is not installed. Run: pip install -r requirements.txt")

    require_ffmpeg()

    if browser_cookies == "none" and cookie_file is None:
        raise RuntimeError(
            "Cookies are required for YouTube on this network.\n"
            "Set Browser to Firefox (recommended) or choose a cookies.txt file."
        )

    if get_node_path() is None:
        raise RuntimeError(
            "Node.js is required for YouTube downloads.\n"
            "Install Node.js 20+ from https://nodejs.org/ then restart the app."
        )

    options = make_download_options(
        choice,
        is_playlist,
        output_dir,
        browser_cookies=browser_cookies,
        cookie_file=cookie_file,
        progress_hook=progress_hook,
        logger=logger,
    )

    if logger:
        logger.info("Method: browser cookies + Node.js + yt-dlp defaults")
        if options.get("proxy"):
            logger.info(f"Proxy: {options['proxy']}")
        logger.info(f"Format: {options.get('format')}")

    with YoutubeDL(options) as ydl:
        error_code = ydl.download([url])
        if error_code:
            raise RuntimeError(
                "Download finished with errors. Check the Activity log for details."
            )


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
        self.theme_name = load_theme_name()
        self.colors = dict(THEMES[self.theme_name])
        self.panels: list[SurfacePanel] = []
        self.chip_buttons: dict[str, list[tk.Label]] = {}
        self.style = ttk.Style(self.root)
        self.ui_font = pick_ui_font(self.root)
        self.icon_font = pick_icon_font(self.root)
        self.log_panel_mode = tk.StringVar(value="activity")

        self.url_var = tk.StringVar()
        self.mode_var = tk.StringVar(value="single")
        self.format_var = tk.StringVar(value="mp4")
        self.quality_var = tk.StringVar(value="720p")
        self.output_dir_var = tk.StringVar(value=str(DEFAULT_DOWNLOADS_DIR))
        self.download_var = tk.BooleanVar(value=True)
        self.links_var = tk.BooleanVar(value=False)
        self.browser_var = tk.StringVar(value="firefox")
        self.browser_label_var = tk.StringVar(value=BROWSER_LABELS["firefox"])
        self.cookie_file_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="Ready")
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_text_var = tk.StringVar(value="0%")

        self.root.title("TubeDL")
        self.root.minsize(920, 580)
        self.root.geometry("1080x620")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        self.configure_style()
        self.build_ui()
        self.apply_runtime_colors()
        self.update_quality_state()
        self.sync_chips()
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
        elif get_node_path() is None:
            self.log(
                "Node.js was not found. Install Node.js for better YouTube compatibility."
            )

    def configure_style(self) -> None:
        c = self.colors
        try:
            self.style.theme_use("clam")
        except tk.TclError:
            pass

        font_ui = (self.ui_font, 10)
        font_title = (self.ui_font, 20)
        font_caption = (self.ui_font, 9)
        font_label = (self.ui_font, 8)
        font_button = (self.ui_font, 10)

        self.root.configure(bg=c["bg"])
        self.root.option_add("*Font", font_ui)

        self.style.configure(".", background=c["bg"], foreground=c["text"], font=font_ui)
        self.style.configure("TFrame", background=c["bg"])
        self.style.configure("Card.TFrame", background=c["surface"])
        self.style.configure("TLabel", background=c["bg"], foreground=c["text"])
        self.style.configure("Card.TLabel", background=c["surface"], foreground=c["text"])
        self.style.configure(
            "Title.TLabel",
            background=c["bg"],
            foreground=c["text"],
            font=font_title,
        )
        self.style.configure(
            "Brand.TLabel",
            background=c["bg"],
            foreground=c["primary"],
            font=(self.ui_font, 20),
        )
        self.style.configure(
            "Subtitle.TLabel",
            background=c["bg"],
            foreground=c["muted"],
            font=font_caption,
        )
        self.style.configure(
            "Overline.TLabel",
            background=c["surface"],
            foreground=c["muted"],
            font=font_label,
        )
        self.style.configure(
            "Muted.TLabel",
            background=c["surface"],
            foreground=c["muted"],
            font=font_caption,
        )
        self.style.configure(
            "Status.TLabel",
            background=c["bg"],
            foreground=c["muted"],
            font=font_caption,
        )
        self.style.configure(
            "Icon.TLabel",
            background=c["bg"],
            foreground=c["text"],
            font=(self.icon_font, 14),
        )
        self.style.configure(
            "IconCard.TLabel",
            background=c["surface"],
            foreground=c["muted"],
            font=(self.icon_font, 12),
        )
        self.style.configure(
            "TCheckbutton",
            background=c["surface"],
            foreground=c["text"],
            focuscolor=c["surface"],
        )
        self.style.map(
            "TCheckbutton",
            background=[("active", c["surface"])],
            foreground=[("active", c["text"])],
        )
        self.style.configure(
            "TEntry",
            fieldbackground=c["input_bg"],
            foreground=c["text"],
            insertcolor=c["text"],
            bordercolor=c["input_border"],
            lightcolor=c["input_border"],
            darkcolor=c["input_border"],
            padding=9,
        )
        self.style.map(
            "TEntry",
            bordercolor=[("focus", c["primary"])],
            lightcolor=[("focus", c["primary"])],
            darkcolor=[("focus", c["primary"])],
        )
        self.style.configure(
            "TCombobox",
            fieldbackground=c["input_bg"],
            foreground=c["text"],
            background=c["input_bg"],
            arrowcolor=c["muted"],
            bordercolor=c["input_border"],
            lightcolor=c["input_border"],
            darkcolor=c["input_border"],
            padding=7,
        )
        self.style.map(
            "TCombobox",
            fieldbackground=[("readonly", c["input_bg"])],
            foreground=[("readonly", c["text"])],
            selectbackground=[("readonly", c["primary_container"])],
            selectforeground=[("readonly", c["on_primary_container"])],
        )
        self.style.configure(
            "TButton",
            background=c["surface_alt"],
            foreground=c["text"],
            bordercolor=c["outline"],
            focuscolor=c["surface_alt"],
            padding=(12, 7),
            font=font_button,
        )
        self.style.map(
            "TButton",
            background=[("active", c["outline"]), ("disabled", c["surface_container"])],
            foreground=[("disabled", c["muted"])],
        )
        self.style.configure(
            "Ghost.TButton",
            background=c["bg"],
            foreground=c["muted"],
            bordercolor=c["bg"],
            focuscolor=c["bg"],
            padding=(10, 6),
            font=font_button,
        )
        self.style.map(
            "Ghost.TButton",
            background=[("active", c["surface_alt"])],
            foreground=[("active", c["text"])],
        )
        self.style.configure(
            "Icon.TButton",
            background=c["surface_alt"],
            foreground=c["text"],
            bordercolor=c["outline"],
            focuscolor=c["surface_alt"],
            padding=(8, 6),
            font=(self.icon_font, 11),
        )
        self.style.map(
            "Icon.TButton",
            background=[("active", c["outline"])],
        )
        self.style.configure(
            "Accent.TButton",
            background=c["primary"],
            foreground=c["on_primary"],
            bordercolor=c["primary"],
            focuscolor=c["primary"],
            padding=(16, 8),
            font=font_button,
        )
        self.style.map(
            "Accent.TButton",
            background=[("active", c["primary_hover"]), ("disabled", c["outline"])],
            foreground=[("disabled", c["muted"])],
        )
        self.style.configure(
            "Horizontal.TProgressbar",
            troughcolor=c["progress_trough"],
            background=c["primary"],
            bordercolor=c["progress_trough"],
            lightcolor=c["primary"],
            darkcolor=c["primary"],
            thickness=5,
        )

    def apply_runtime_colors(self) -> None:
        c = self.colors
        self.root.configure(bg=c["bg"])
        for panel in self.panels:
            panel.apply_colors(c)

        text_kwargs = {
            "background": c["surface_container"],
            "foreground": c["text"],
            "insertbackground": c["text"],
            "highlightbackground": c["outline"],
            "highlightcolor": c["primary"],
            "selectbackground": c["primary_container"],
            "selectforeground": c["on_primary_container"],
        }
        for attr in ("log_text", "links_text"):
            widget = getattr(self, attr, None)
            if widget is None:
                continue
            was_disabled = str(widget.cget("state")) == "disabled"
            widget.configure(state="normal", **text_kwargs)
            if was_disabled:
                widget.configure(state="disabled")

        if hasattr(self, "theme_icon"):
            glyph = ICON["sun"] if self.theme_name == "dark" else ICON["moon"]
            self.theme_icon.configure(text=glyph, foreground=c["muted"], background=c["bg"])

        self.sync_chips()
        self.sync_log_tabs()

    def toggle_theme(self) -> None:
        self.theme_name = "dark" if self.theme_name == "light" else "light"
        self.colors = dict(THEMES[self.theme_name])
        save_theme_name(self.theme_name)
        self.configure_style()
        self.apply_runtime_colors()

    def show_cookie_help(self) -> None:
        messagebox.showinfo("Cookie help", COOKIE_HELP_TEXT)

    def _panel(self, parent: tk.Misc, padding: int = 16, **grid_kwargs: Any) -> ttk.Frame:
        panel = SurfacePanel(parent, self.colors, padding=padding)
        panel.grid(**grid_kwargs)
        self.panels.append(panel)
        return panel.body

    def _section_label(self, parent: ttk.Frame, text: str, row: int) -> None:
        ttk.Label(parent, text=text.upper(), style="Overline.TLabel").grid(
            row=row, column=0, sticky="w"
        )

    def _make_chip(
        self,
        parent: tk.Misc,
        group: str,
        value: str,
        label: str,
    ) -> tk.Label:
        chip = tk.Label(
            parent,
            text=f"  {label}  ",
            font=(self.ui_font, 9),
            cursor="hand2",
            padx=3,
            pady=5,
        )
        chip.bind("<Button-1>", lambda _e, g=group, v=value: self._select_chip(g, v))
        self.chip_buttons.setdefault(group, []).append(chip)
        chip._chip_value = value  # type: ignore[attr-defined]
        return chip

    def _select_chip(self, group: str, value: str) -> None:
        if group == "mode":
            self.mode_var.set(value)
        elif group == "format":
            self.format_var.set(value)
            self.update_quality_state()
        elif group == "quality":
            self.quality_var.set(value)
        elif group == "log":
            self.log_panel_mode.set(value)
            self._show_log_panel()
        self.sync_chips()

    def sync_chips(self) -> None:
        c = self.colors
        selected = {
            "mode": self.mode_var.get(),
            "format": self.format_var.get(),
            "quality": self.quality_var.get(),
            "log": self.log_panel_mode.get(),
        }
        for group, chips in self.chip_buttons.items():
            current = selected.get(group)
            for chip in chips:
                active = getattr(chip, "_chip_value", None) == current
                chip.configure(
                    background=c["chip_active"] if active else c["chip"],
                    foreground=c["chip_active_text"] if active else c["text"],
                )

    def sync_log_tabs(self) -> None:
        self.sync_chips()

    def _show_log_panel(self) -> None:
        if not hasattr(self, "log_text"):
            return
        if self.log_panel_mode.get() == "links":
            self.log_text.grid_remove()
            self.links_text.grid(row=0, column=0, sticky="nsew")
        else:
            self.links_text.grid_remove()
            self.log_text.grid(row=0, column=0, sticky="nsew")

    def build_ui(self) -> None:
        root_frame = ttk.Frame(self.root, padding=(16, 12, 16, 12))
        root_frame.grid(row=0, column=0, sticky="nsew")
        root_frame.columnconfigure(0, weight=5, minsize=400)
        root_frame.columnconfigure(1, weight=6, minsize=400)
        root_frame.rowconfigure(1, weight=1)

        # Header
        header = ttk.Frame(root_frame)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        header.columnconfigure(1, weight=1)

        brand = ttk.Frame(header)
        brand.grid(row=0, column=0, sticky="w")
        ttk.Label(brand, text=ICON["download"], style="Icon.TLabel").grid(
            row=0, column=0, padx=(0, 8)
        )
        ttk.Label(brand, text="TubeDL", style="Brand.TLabel").grid(row=0, column=1, sticky="w")

        ttk.Label(header, textvariable=self.status_var, style="Status.TLabel").grid(
            row=0, column=1, sticky="e", padx=(0, 12)
        )

        self.theme_icon = tk.Label(
            header,
            text=ICON["moon"],
            font=(self.icon_font, 14),
            cursor="hand2",
            padx=8,
            pady=4,
        )
        self.theme_icon.grid(row=0, column=2, sticky="e")
        self.theme_icon.bind("<Button-1>", lambda _e: self.toggle_theme())

        # Left: controls
        left = self._panel(root_frame, padding=14, row=1, column=0, sticky="nsew", padx=(0, 8))
        left.columnconfigure(0, weight=1)

        self._section_label(left, "URL", 0)
        url_entry = ttk.Entry(left, textvariable=self.url_var)
        url_entry.grid(row=1, column=0, sticky="ew", pady=(4, 8))
        url_entry.bind("<KeyRelease>", self.on_url_changed)
        url_entry.bind("<<Paste>>", lambda _e: self.root.after(10, self.on_url_changed))

        mode_row = ttk.Frame(left, style="Card.TFrame")
        mode_row.grid(row=2, column=0, sticky="w", pady=(0, 8))
        self._make_chip(mode_row, "mode", "single", "Single").grid(row=0, column=0, padx=(0, 6))
        self._make_chip(mode_row, "mode", "playlist", "Playlist").grid(row=0, column=1)

        self._section_label(left, "Format", 3)
        fmt_row = ttk.Frame(left, style="Card.TFrame")
        fmt_row.grid(row=4, column=0, sticky="w", pady=(4, 8))
        self._make_chip(fmt_row, "format", "mp4", "MP4").grid(row=0, column=0, padx=(0, 6))
        self._make_chip(fmt_row, "format", "mp3", "MP3").grid(row=0, column=1)

        ttk.Label(left, text="QUALITY", style="Overline.TLabel").grid(row=5, column=0, sticky="w")
        quality_row = ttk.Frame(left, style="Card.TFrame")
        quality_row.grid(row=6, column=0, sticky="w", pady=(4, 8))
        quality_chips = (
            ("Best", "Best"),
            ("2160p (4K)", "4K"),
            ("1080p", "1080"),
            ("720p", "720"),
            ("480p", "480"),
            ("360p", "360"),
        )
        for i, (value, label) in enumerate(quality_chips):
            self._make_chip(quality_row, "quality", value, label).grid(
                row=0, column=i, padx=(0, 5)
            )

        self._section_label(left, "Cookies", 7)
        cookie_row = ttk.Frame(left, style="Card.TFrame")
        cookie_row.grid(row=8, column=0, sticky="ew", pady=(4, 6))
        cookie_row.columnconfigure(0, weight=1)
        self.browser_combo = ttk.Combobox(
            cookie_row,
            textvariable=self.browser_label_var,
            values=[BROWSER_LABELS[name] for name in BROWSER_OPTIONS],
            state="readonly",
        )
        self.browser_combo.grid(row=0, column=0, sticky="ew")
        self.browser_combo.bind("<<ComboboxSelected>>", self.on_browser_selected)
        ttk.Button(
            cookie_row,
            text=ICON["folder"],
            style="Icon.TButton",
            command=self.browse_cookie_file,
        ).grid(row=0, column=1, padx=(6, 0))
        ttk.Button(
            cookie_row,
            text=ICON["help"],
            style="Icon.TButton",
            command=self.show_cookie_help,
        ).grid(row=0, column=2, padx=(6, 0))
        ttk.Entry(left, textvariable=self.cookie_file_var).grid(
            row=9, column=0, sticky="ew", pady=(0, 8)
        )

        self._section_label(left, "Save to", 10)
        path_row = ttk.Frame(left, style="Card.TFrame")
        path_row.grid(row=11, column=0, sticky="ew", pady=(4, 8))
        path_row.columnconfigure(0, weight=1)
        ttk.Entry(path_row, textvariable=self.output_dir_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(
            path_row, text=ICON["folder"], style="Icon.TButton", command=self.browse_output_dir
        ).grid(row=0, column=1, padx=(6, 0))
        ttk.Button(
            path_row, text=ICON["open"], style="Icon.TButton", command=self.open_output_dir
        ).grid(row=0, column=2, padx=(6, 0))

        checks = ttk.Frame(left, style="Card.TFrame")
        checks.grid(row=12, column=0, sticky="w", pady=(0, 8))
        ttk.Checkbutton(checks, text="Download files", variable=self.download_var).grid(
            row=0, column=0, sticky="w", padx=(0, 16)
        )
        ttk.Checkbutton(checks, text="Direct links", variable=self.links_var).grid(
            row=0, column=1, sticky="w"
        )

        actions = ttk.Frame(left, style="Card.TFrame")
        actions.grid(row=13, column=0, sticky="ew")
        actions.columnconfigure(1, weight=1)
        self.start_button = ttk.Button(
            actions,
            text="Download",
            style="Accent.TButton",
            command=self.start_job,
        )
        self.start_button.grid(row=0, column=0, sticky="w")
        ttk.Label(actions, textvariable=self.progress_text_var, style="Muted.TLabel").grid(
            row=0, column=2, sticky="e", padx=(8, 0)
        )
        self.progress = ttk.Progressbar(
            left,
            mode="determinate",
            maximum=100,
            variable=self.progress_var,
        )
        self.progress.grid(row=14, column=0, sticky="ew", pady=(8, 0))

        # Right: activity / links
        right = self._panel(root_frame, padding=12, row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)

        right_header = ttk.Frame(right, style="Card.TFrame")
        right_header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        right_header.columnconfigure(2, weight=1)

        self._make_chip(right_header, "log", "activity", "Activity").grid(
            row=0, column=0, padx=(0, 6)
        )
        self._make_chip(right_header, "log", "links", "Links").grid(row=0, column=1)

        tools = ttk.Frame(right_header, style="Card.TFrame")
        tools.grid(row=0, column=3, sticky="e")
        ttk.Button(
            tools, text=ICON["copy"], style="Icon.TButton", command=self.copy_links
        ).grid(row=0, column=0, padx=(0, 4))
        ttk.Button(
            tools, text=ICON["clear"], style="Icon.TButton", command=self.clear_output
        ).grid(row=0, column=1)

        text_host = ttk.Frame(right, style="Card.TFrame")
        text_host.grid(row=2, column=0, sticky="nsew")
        text_host.columnconfigure(0, weight=1)
        text_host.rowconfigure(0, weight=1)

        text_opts = {
            "wrap": "word",
            "relief": "flat",
            "borderwidth": 0,
            "highlightthickness": 1,
            "font": ("Cascadia Code", 9),
            "padx": 10,
            "pady": 10,
        }
        self.log_text = scrolledtext.ScrolledText(text_host, **text_opts)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        self.log_text.configure(state="disabled")

        self.links_text = scrolledtext.ScrolledText(text_host, **text_opts)
        self.links_text.grid(row=0, column=0, sticky="nsew")
        self.links_text.grid_remove()

        self._show_log_panel()

    def on_url_changed(self, _event: tk.Event | None = None) -> None:
        url = self.url_var.get().strip()
        if looks_like_playlist(url):
            self.mode_var.set("playlist")
            self.sync_chips()
        elif extract_video_id(url):
            # watch?v=...&list=... is a single video with sidebar context, not a playlist job.
            if self.mode_var.get() != "single":
                self.mode_var.set("single")
                self.sync_chips()

    def update_quality_state(self) -> None:
        mp3 = self.format_var.get() == "mp3"
        c = self.colors
        for chip in self.chip_buttons.get("quality", []):
            if mp3:
                chip.configure(background=c["surface_alt"], foreground=c["muted"], cursor="arrow")
                chip.unbind("<Button-1>")
            else:
                value = getattr(chip, "_chip_value", "")
                chip.bind(
                    "<Button-1>",
                    lambda _e, v=value: self._select_chip("quality", v),
                )
                chip.configure(cursor="hand2")
        if not mp3:
            self.sync_chips()

    def on_browser_selected(self, _event: tk.Event | None = None) -> None:
        label = self.browser_label_var.get()
        self.browser_var.set(BROWSER_LABEL_TO_VALUE.get(label, "none"))
        if self.browser_var.get() != "none":
            self.cookie_file_var.set("")

    def browse_output_dir(self) -> None:
        selected = filedialog.askdirectory(
            initialdir=self.output_dir_var.get() or str(BASE_DIR)
        )
        if selected:
            self.output_dir_var.set(selected)

    def browse_cookie_file(self) -> None:
        selected = filedialog.askopenfilename(
            title="Select cookies.txt",
            filetypes=[("Cookie files", "*.txt"), ("All files", "*.*")],
        )
        if selected:
            self.cookie_file_var.set(selected)
            self.browser_var.set("none")
            self.browser_label_var.set(BROWSER_LABELS["none"])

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
        self.set_progress(0.0)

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
        self.log(f"Starting {config.choice.media_type.upper()} · {config.choice.quality_label}")
        self.log(f"URL: {config.url}")
        if not config.is_playlist and config.url != normalize_url(self.url_var.get()):
            self.log("Stripped playlist/mix parameters — downloading this video only.")

        if config.browser_cookies != "none":
            self.log(f"Using cookies from browser: {config.browser_cookies}")
        if config.cookie_file is not None:
            self.log(f"Using cookie file: {config.cookie_file}")
        if get_node_path():
            self.log(f"JS runtime: Node.js ({get_node_path()})")

        if config.generate_links:
            self.links_text.delete("1.0", tk.END)

        worker = threading.Thread(target=self.run_job, args=(config,), daemon=True)
        worker.start()

    def read_config(self) -> JobConfig | None:
        raw_url = normalize_url(self.url_var.get())
        if not raw_url:
            messagebox.showerror("Missing URL", "Please enter a YouTube video or playlist URL.")
            return None

        if not YOUTUBE_URL_RE.search(raw_url) and "youtu" not in raw_url.lower():
            if not messagebox.askyesno(
                "Unusual URL",
                "This does not look like a YouTube URL. Continue anyway?",
            ):
                return None

        download_files = self.download_var.get()
        generate_links = self.links_var.get()
        if not download_files and not generate_links:
            messagebox.showerror(
                "No action selected",
                "Select Download files, Generate direct links, or both.",
            )
            return None

        media_type = self.format_var.get()
        if media_type == "mp4":
            quality_label = self.quality_var.get()
            max_height = QUALITY_OPTIONS[quality_label]
        else:
            quality_label = "192 kbps audio"
            max_height = None

        cookie_path_raw = self.cookie_file_var.get().strip()
        cookie_file = Path(cookie_path_raw).expanduser() if cookie_path_raw else None
        if cookie_file is not None and not cookie_file.is_file():
            messagebox.showerror("Cookie file missing", f"File not found:\n{cookie_file}")
            return None

        browser_cookies = self.browser_var.get()
        if cookie_file is not None:
            browser_cookies = "none"

        is_playlist = self.mode_var.get() == "playlist"
        url = canonicalize_download_url(raw_url, is_playlist=is_playlist)

        output_dir = Path(self.output_dir_var.get()).expanduser()
        return JobConfig(
            url=url,
            is_playlist=is_playlist,
            choice=DownloadChoice(media_type, quality_label, max_height),
            output_dir=output_dir,
            download_files=download_files,
            generate_links=generate_links,
            browser_cookies=browser_cookies,
            cookie_file=cookie_file,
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
                    browser_cookies=config.browser_cookies,
                    cookie_file=config.cookie_file,
                    emit=lambda message: self.emit("log", message),
                )
                self.emit("links", link_text)
                self.emit("log", f"Direct links saved to: {link_file}")
                self.emit(
                    "log",
                    "Direct YouTube links are usually temporary and may expire.",
                )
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
                    browser_cookies=config.browser_cookies,
                    cookie_file=config.cookie_file,
                    progress_hook=self.progress_hook,
                    logger=GuiLogger(lambda message: self.emit("log", message)),
                )
                self.emit("progress", 100.0)
                self.emit("log", "Download finished.")

            self.emit("done", "Finished.")
        except Exception as exc:
            self.emit("error", friendly_error(str(exc)))

    def progress_hook(self, data: dict[str, Any]) -> None:
        status = data.get("status")
        filename = Path(str(data.get("filename") or "")).name

        if status == "downloading":
            downloaded = float(data.get("downloaded_bytes") or 0)
            total = float(
                data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            )
            if total > 0:
                self.emit(
                    "progress", min(100.0, max(0.0, downloaded / total * 100.0))
                )

            eta = str(data.get("_eta_str") or "").strip()
            speed = str(data.get("_speed_str") or "").strip()
            details = " ".join(
                part
                for part in [filename, speed, f"ETA {eta}" if eta else ""]
                if part
            )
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
