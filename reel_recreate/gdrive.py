"""Import public photos and videos from Google Drive (single files or multiple shared folders) with live progress, elapsed time, and ETA."""
from __future__ import annotations

import http.cookiejar
import inspect
import mimetypes
import re
import shutil
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import render

DRIVE_HOSTS = ("drive.google.com", "drive.usercontent.google.com")
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
MIME_EXTS = {
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "video/webm": ".webm",
    "video/x-msvideo": ".avi",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}


class DriveError(ValueError):
    """Plain-language error when a Google Drive link cannot be imported."""


def is_drive_host(host):
    h = (host or "").lower()
    return h in DRIVE_HOSTS


def parse_drive_url(link):
    """Return ('file'|'folder', id) for a valid Google Drive URL, or raise DriveError."""
    raw = (link or "").strip()
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not is_drive_host(parts.hostname):
        raise DriveError("Paste a valid Google Drive file or folder link (https://drive.google.com/...).")
    path = parts.path or ""
    if m := re.search(r"/folders/([A-Za-z0-9_-]{10,})", path):
        return "folder", m[1]
    if m := re.search(r"/file/d/([A-Za-z0-9_-]{10,})", path):
        return "file", m[1]
    qs = parse_qs(parts.query)
    if "id" in qs and re.fullmatch(r"[A-Za-z0-9_-]{10,}", qs["id"][0]):
        return "file", qs["id"][0]
    raise DriveError("Could not find a Google Drive file or folder ID in that link.")


def split_links(text):
    """Split one or more pasted Google Drive links separated by newlines, spaces, or commas."""
    if isinstance(text, (list, tuple)):
        parts = [p for item in text for p in re.split(r"[\s,]+", str(item or "")) if p.strip()]
    else:
        parts = [part.strip() for part in re.split(r"[\s,]+", text or "") if part.strip()]
    seen, out = set(), []
    for p in parts:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _filename_from_headers(headers, default_id):
    cd = headers.get("Content-Disposition") or ""
    if m := re.search(r"filename\*=(?:UTF-8''|utf-8'')([^;\r\n]+)", cd):
        return unquote(m[1].strip().strip('"'))
    if m := re.search(r'filename="?([^";\r\n]+)"?', cd):
        return m[1].strip()
    ctype = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    ext = MIME_EXTS.get(ctype) or mimetypes.guess_extension(ctype) or ".mp4"
    return f"drive_{default_id[:12]}{ext}"


def _extract_confirm_url(html_text, fallback_id):
    """Handle Google Drive's virus-scan warning page for larger files."""
    if m := re.search(r'action="(https://drive\.usercontent\.google\.com/download[^"]*)"', html_text):
        action = m[1].replace("&amp;", "&")
        pairs = re.findall(r'<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"', html_text)
        if pairs:
            q = urllib.parse.urlencode(pairs)
            return f"{action}{'&' if '?' in action else '?'}{q}"
        return action
    if m := re.search(r'confirm=([0-9A-Za-z_t-]+)', html_text):
        return f"https://drive.usercontent.google.com/download?id={fallback_id}&export=download&confirm={m[1]}"
    return None


def _stream_response(resp, target_path, tick=None, stop_event=None):
    total_raw = resp.headers.get("Content-Length")
    total = int(total_raw) if total_raw and total_raw.isdigit() else 0
    written = 0
    with open(target_path, "wb") as f:
        while chunk := resp.read(1 << 20):
            if stop_event and stop_event.is_set():
                raise InterruptedError("Stopped by user.")
            f.write(chunk)
            written += len(chunk)
            if tick and total:
                tick(min(1.0, written / total))
    return written


def download_file(file_id, out_dir, allowed_exts=None, tick=None, stop_event=None, preferred_name=None):
    """Stream one public Google Drive file into out_dir. Returns the saved Path."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    allowed = allowed_exts if allowed_exts is not None else render.MEDIA_EXTS

    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", USER_AGENT)]
    url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"

    try:
        resp = opener.open(url, timeout=60)
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            page = resp.read(200_000).decode("utf-8", "replace")
            resp.close()
            if any(w in page.lower() for w in ("sign in", "request access", "you need access")):
                raise DriveError("This Google Drive file is private. Set sharing to 'Anyone with the link can view' and try again.")
            next_url = _extract_confirm_url(page, file_id)
            if not next_url:
                raise DriveError("Google Drive did not return a downloadable file. Check that the link is public ('Anyone with the link').")
            resp = opener.open(next_url, timeout=60)
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                resp.close()
                raise DriveError("Google Drive blocked or denied this file. Check sharing permissions or try again later.")

        raw_name = preferred_name or _filename_from_headers(resp.headers, file_id)
        ext = Path(raw_name).suffix.lower()
        if ext not in allowed:
            guessed = MIME_EXTS.get(ctype.split(";", 1)[0].strip())
            if guessed and guessed in allowed:
                raw_name = f"{Path(raw_name).stem}{guessed}"
            else:
                resp.close()
                raise DriveError(f"Unsupported file type '{ext or ctype}' from Google Drive ({raw_name}).")

        target = render.safe_filename(raw_name, out_dir)
        try:
            written = _stream_response(resp, target, tick=tick, stop_event=stop_event)
            resp.close()
        except Exception:
            resp.close()
            target.unlink(missing_ok=True)
            raise
        if written <= 0:
            target.unlink(missing_ok=True)
            raise DriveError("Downloaded file from Google Drive was empty.")
        return target
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise DriveError("This Google Drive file is private. Set sharing to 'Anyone with the link can view'.") from e
        if e.code == 404:
            raise DriveError("Google Drive file not found. Check the link.") from e
        raise DriveError(f"Google Drive returned HTTP {e.code}. Try again later.") from e
    except urllib.error.URLError as e:
        raise DriveError("Could not reach Google Drive. Check your internet connection.") from e


def _gdown_call(gdown, **kwargs):
    params = inspect.signature(gdown.download_folder).parameters
    clean = {k: v for k, v in kwargs.items() if k in params}
    return gdown.download_folder(**clean)


def list_folder_entries(folder_id):
    """Return list of {'id', 'name'} inside a shared Drive folder using gdown skip_download, or None."""
    try:
        import gdown
    except ImportError as e:
        raise DriveError("Folder downloads need the 'gdown' package. Install it with: uv pip install gdown (or paste individual file links).") from e

    params = inspect.signature(gdown.download_folder).parameters
    if "skip_download" not in params:
        return None
    url = f"https://drive.google.com/drive/folders/{folder_id}"
    try:
        items = _gdown_call(gdown, url=url, quiet=True, skip_download=True, remaining_ok=True)
    except Exception as e:
        raise DriveError(f"Could not read Drive folder. Make sure sharing is 'Anyone with the link can view'. ({e})") from e
    if not items:
        return None
    entries = []
    for item in items:
        fid = getattr(item, "id", None)
        fname = getattr(item, "path", None) or getattr(item, "local_path", None)
        if fid and fname:
            entries.append({"id": fid, "name": Path(fname).name})
    return entries or None


def download_folder(folder_id, out_dir):
    """Download all public photos and videos inside a shared Google Drive folder using gdown."""
    try:
        import gdown
    except ImportError as e:
        raise DriveError("Folder downloads need the 'gdown' package. Install it with: uv pip install gdown (or paste individual file links).") from e

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    url = f"https://drive.google.com/drive/folders/{folder_id}"
    tmp_dir = Path(tempfile.mkdtemp(prefix="gdrive_import_"))
    saved, skipped = [], []
    try:
        result = _gdown_call(gdown, url=url, output=str(tmp_dir), quiet=True, remaining_ok=True)
        if not result:
            raise DriveError("No files could be downloaded. Make sure the Drive folder is set to 'Anyone with the link can view'.")
        for raw_path in result:
            p = Path(raw_path)
            if not p.is_file():
                continue
            if p.suffix.lower() not in render.MEDIA_EXTS:
                skipped.append(p.name)
                continue
            target = render.safe_filename(p.name, out_dir)
            shutil.move(str(p), str(target))
            saved.append(target.name)
    except DriveError:
        raise
    except Exception as e:
        raise DriveError(f"Could not download Drive folder. Make sure sharing is 'Anyone with the link can view'. ({e})") from e
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    if not saved:
        raise DriveError("No supported photos or videos were found inside that Google Drive folder.")
    return saved, skipped


def import_links(raw_text, target_dir):
    """Synchronous import of one or more Google Drive file/folder links into target_dir."""
    links = split_links(raw_text)
    if not links:
        raise DriveError("Paste a Google Drive file or folder link first.")
    saved, skipped, errors = [], [], []
    for link in links:
        try:
            kind, item_id = parse_drive_url(link)
            if kind == "folder":
                f_saved, f_skipped = download_folder(item_id, target_dir)
                saved.extend(f_saved)
                skipped.extend(f_skipped)
            else:
                path = download_file(item_id, target_dir)
                saved.append(path.name)
        except DriveError as e:
            errors.append(str(e))
    if not saved:
        raise DriveError(errors[0] if errors else "Nothing was imported from Google Drive.")
    return {"saved": saved, "skipped": skipped, "errors": errors}


class DriveImportJobs:
    """Asynchronous Google Drive importer reporting %, elapsed seconds, approx ETA, and live log."""

    def __init__(self):
        self.lock = threading.RLock()
        self.state = None
        self.stop = threading.Event()

    def running(self):
        return bool(self.state and self.state["state"] == "running")

    def status(self):
        with self.lock:
            if not self.state:
                return None
            out = dict(self.state)
            if out["state"] == "running":
                elapsed = max(0.0, time.time() - out["started"])
                out["elapsed"] = round(elapsed, 1)
                if out["share"] > 0.02:
                    total_est = elapsed / out["share"]
                    out["eta"] = round(max(0.0, total_est - elapsed), 1)
                else:
                    out["eta"] = None
            return out

    def cancel(self):
        self.stop.set()

    def start(self, folder, raw_links):
        links = split_links(raw_links)
        if not links:
            raise DriveError("Paste at least one Google Drive file or folder link.")
        folder = Path(folder).resolve()
        with self.lock:
            if self.running():
                raise ValueError("A Google Drive import is already running. Wait or stop it first.")
            self.stop = threading.Event()
            self.state = {
                "state": "running",
                "stage": "scanning",
                "share": 0.0,
                "percent": 0,
                "done_items": 0,
                "total_items": 0,
                "elapsed": 0.0,
                "eta": None,
                "started": time.time(),
                "template": folder.name,
                "message": f"Scanning {len(links)} Drive link(s)...",
                "saved": [],
                "skipped": [],
                "errors": [],
                "logs": [],
                "error": None,
                "files": [],
            }
            threading.Thread(target=self._run, args=(folder, links, self.stop), daemon=True).start()
            return self.status()

    def _update(self, stage=None, share=None, message=None, log=None, done=None, total=None):
        with self.lock:
            if stage:
                self.state["stage"] = stage
            if share is not None:
                s = round(max(0.0, min(1.0, share)), 4)
                self.state["share"] = s
                self.state["percent"] = int(round(s * 100))
            if done is not None:
                self.state["done_items"] = done
            if total is not None:
                self.state["total_items"] = total
            if message:
                self.state["message"] = message
            if log:
                self.state["logs"] = (self.state["logs"] + [log])[-40:]

    def _run(self, folder, links, stop):
        def check_stop():
            if stop.is_set():
                raise InterruptedError("Stopped by user.")

        mat_dir = folder / "user_material"
        mat_dir.mkdir(parents=True, exist_ok=True)
        saved, skipped, errors = [], [], []
        queue: list[tuple[str, str, str | None]] = []  # ('file', id, name) or ('folder_fallback', id, None)

        try:
            # Phase 1: Expand all folders up front so we have an exact total count for % and ETA.
            for idx, link in enumerate(links, 1):
                check_stop()
                self._update("scanning", 0.0, f"Scanning link {idx}/{len(links)}...")
                try:
                    kind, item_id = parse_drive_url(link)
                    if kind == "folder":
                        entries = list_folder_entries(item_id)
                        if entries:
                            media_entries = [e for e in entries if Path(e["name"]).suffix.lower() in render.MEDIA_EXTS]
                            non_media = [e["name"] for e in entries if Path(e["name"]).suffix.lower() not in render.MEDIA_EXTS]
                            skipped.extend(non_media)
                            for e in media_entries:
                                queue.append(("file", e["id"], e["name"]))
                            self._update(log=f"Folder {idx}: found {len(media_entries)} media file(s)" + (f" (skipping {len(non_media)} non-media)" if non_media else ""))
                        else:
                            queue.append(("folder_fallback", item_id, None))
                            self._update(log=f"Folder {idx}: will download with gdown")
                    else:
                        queue.append(("file", item_id, None))
                except DriveError as e:
                    errors.append(str(e))
                    self._update(log=f"Link {idx} error: {e}")

            total = len(queue)
            if total == 0:
                raise DriveError(errors[0] if errors else "No supported photos or videos were found in those Google Drive links.")

            self._update("downloading", 0.0, f"Starting download of {total} item(s)...", done=0, total=total)

            # Phase 2: Download every queued item with byte-level progress & ETA.
            for i, (kind, item_id, name) in enumerate(queue):
                check_stop()
                label = name or f"item {i + 1}"
                self._update("downloading", i / total, f"Downloading {i + 1}/{total}: {label}", done=i, total=total)
                try:
                    if kind == "folder_fallback":
                        f_saved, f_skipped = download_folder(item_id, mat_dir)
                        saved.extend(f_saved)
                        skipped.extend(f_skipped)
                        self._update(log=f"Downloaded folder ({len(f_saved)} files)")
                    else:
                        def on_byte(frac, base=i, tot=total, lbl=label):
                            self._update("downloading", (base + frac) / tot, f"Downloading {base + 1}/{tot} ({int(frac * 100)}%): {lbl}")
                        saved_path = download_file(item_id, mat_dir, tick=on_byte, stop_event=stop, preferred_name=name)
                        saved.append(saved_path.name)
                        self._update(log=f"Saved {saved_path.name}")
                except InterruptedError:
                    raise
                except DriveError as e:
                    errors.append(str(e))
                    self._update(log=f"Failed {label}: {e}")
                self._update("downloading", (i + 1) / total, done=i + 1, total=total)

            if not saved:
                raise DriveError(errors[0] if errors else "Nothing was imported from Google Drive.")

            with self.lock:
                elapsed = round(max(0.0, time.time() - self.state["started"]), 1)
                self.state.update(
                    state="done",
                    stage="done",
                    share=1.0,
                    percent=100,
                    elapsed=elapsed,
                    eta=0.0,
                    saved=saved,
                    skipped=skipped,
                    errors=errors,
                    files=render.list_material(folder),
                    message=f"Imported {len(saved)} file(s) from Google Drive in {int(elapsed)}s.",
                )
        except InterruptedError:
            with self.lock:
                self.state.update(
                    state="stopped",
                    elapsed=round(max(0.0, time.time() - self.state["started"]), 1),
                    eta=None,
                    saved=saved,
                    skipped=skipped,
                    errors=errors,
                    files=render.list_material(folder),
                    message="Stopped.",
                )
        except Exception as e:
            known = isinstance(e, (DriveError, ValueError, RuntimeError))
            with self.lock:
                self.state.update(
                    state="failed",
                    elapsed=round(max(0.0, time.time() - self.state["started"]), 1),
                    eta=None,
                    saved=saved,
                    skipped=skipped,
                    errors=errors,
                    files=render.list_material(folder),
                    error=str(e) if known else "Google Drive import failed.",
                    detail="" if known else traceback.format_exc()[-1000:],
                    message="Failed",
                )
