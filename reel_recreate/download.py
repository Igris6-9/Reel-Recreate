"""Get a reel from an Instagram or YouTube link."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import yt_dlp

from . import gdrive, media

HOSTS = ("instagram.com", "youtube.com", "youtu.be", "drive.google.com", "drive.usercontent.google.com")
LONGEST = 180  # seconds


class LinkError(RuntimeError):
    def __init__(self, message, detail=""):
        super().__init__(message)
        self.detail = str(detail)[:1500]


def check_link(link):
    parts = urlsplit(link.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not any(host == h or host.endswith("." + h) for h in HOSTS):
        raise LinkError("Paste an Instagram, YouTube, or Google Drive link, or choose a video from your computer.")
    return link.strip()


def fetch(link, folder, tick):
    """Download the best version up to Full HD. Returns (file, title)."""
    link = check_link(link)
    host = (urlsplit(link).hostname or "").lower()
    if gdrive.is_drive_host(host):
        try:
            kind, file_id = gdrive.parse_drive_url(link)
            if kind == "folder":
                raise LinkError("For the Sample Reel, paste a single Google Drive video file link (folder links work inside Your Material).")
            path = gdrive.download_file(file_id, folder, allowed_exts=(".mp4", ".mkv", ".webm", ".mov", ".m4v"), tick=tick)
            return path, path.stem
        except gdrive.DriveError as e:
            raise LinkError(str(e), e) from e

    def progress(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        tick(min(1, d.get("downloaded_bytes", 0) / total) if total else 0)

    options = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True, "playlist_items": "1", "outtmpl": str(Path(folder) / "reel.%(ext)s"),
               "format": "bv*[vcodec^=avc1][height<=1920]+ba[ext=m4a]/bv*[height<=1920]+ba/b", "merge_output_format": "mp4",
               "ffmpeg_location": str(Path(media.tool("ffmpeg")).parent), "progress_hooks": [progress], "retries": 3, "socket_timeout": 30}
    try:
        with yt_dlp.YoutubeDL(options) as y:
            info = y.extract_info(link, download=False)
            if info.get("entries") is not None:
                info = next((e for e in info["entries"] if e), None) or {}
            if (info.get("duration") or 0) > LONGEST:
                raise LinkError(f"This video is longer than {LONGEST // 60} minutes. Use a short reel.")
            y.process_ie_result(info, download=True)
    except yt_dlp.utils.DownloadError as e:
        text = str(e).lower()
        if any(w in text for w in ("login", "log in", "sign in", "cookies", "rate-limit", "private")):
            raise LinkError("This site asks for a sign-in to open that video. Save it to your computer and use Choose a video.", e) from e
        if any(w in text for w in ("unavailable", "404", "not found", "no video")):
            raise LinkError("There is no video at that link. Check the link and try again.", e) from e
        raise LinkError("The video could not be downloaded. Check your internet, or save it and use Choose a video.", e) from e
    files = [p for p in Path(folder).glob("reel.*") if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]
    if not files:
        raise LinkError("The download finished without a video. Try again.")
    return files[0], (info.get("title") or info.get("uploader") or "Reel").strip()
