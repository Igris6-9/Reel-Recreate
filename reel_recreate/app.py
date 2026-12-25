"""The local app, used in the browser.

It listens only on this computer. API keys are kept in the system's own password store.
"""
from __future__ import annotations

import html
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import keyring

from . import ai, capcut, connect, gdrive, library, overlay, render
from .jobs import XML, Jobs, cover

ROOT = Path(__file__).resolve().parents[1]
STATIC = Path(__file__).parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".jpg": "image/jpeg", ".png": "image/png", ".mp4": "video/mp4"}
VIDEOS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
SERVICE = "Reel Recreate"


class Settings:
    def __init__(self, path):
        self.path = Path(path)
        try:
            self.data = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def key(self, provider):
        return keyring.get_password(SERVICE, provider)

    def public(self):
        chosen = self.data.get("provider", "claude")
        rows = {k: {"label": p["label"], "url": self.data.get("urls", {}).get(k) or p["url"], "can_change_url": k in ("omniroute", "custom"), "needs_key": p["key"], "has_key": bool(self.key(k)),
                    "models": p["models"], "model": self.data.get("models", {}).get(k) or (p["models"] or [""])[0], "help": p["help"]} for k, p in ai.PROVIDERS.items()}
        now = rows[chosen]
        return {"provider": chosen, "providers": rows, "ready": bool(now["model"] and (now["has_key"] or not now["needs_key"]))}

    def save(self, provider, model, key=None, url=None):
        if provider not in ai.PROVIDERS:
            raise ValueError("Choose an AI service.")
        if url and urlsplit(url).scheme not in ("http", "https"):
            raise ValueError("The address must start with http:// or https://")
        if url and url.strip() != self.public()["providers"][provider]["url"] and not key:
            self.forget(provider)  # A saved key must not follow to a new address.
        if key:
            keyring.set_password(SERVICE, provider, key.strip())
        self.data["provider"] = provider
        self.data.setdefault("models", {})[provider] = model.strip()
        if url:
            self.data.setdefault("urls", {})[provider] = url.strip()
        self.path.write_text(json.dumps(self.data, indent=2), "utf-8")

    def forget(self, provider):
        if self.key(provider):
            keyring.delete_password(SERVICE, provider)

    def model(self, provider=None, key=None, url=None, model=None):
        provider = provider or self.data.get("provider", "claude")
        p = self.public()["providers"].get(provider)
        if not p:
            raise ValueError("Choose an AI service.")
        # A saved key only ever goes to the address it was saved for.
        moved = url and url != p["url"]
        return ai.Model(provider, model or p["model"], key or (None if moved else self.key(provider)), url if p["can_change_url"] and url else p["url"])


def show_file(path):
    """Open the folder with the file already selected."""
    if sys.platform == "win32":
        subprocess.Popen(f'explorer /select,"{path}"')
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])


def handler(jobs, settings, token, port, renderer=None, driver=None):
    root = jobs.output.parent
    renderer = renderer or render.RenderJobs()
    driver = driver or gdrive.DriveImportJobs()
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def send(self, code, body, kind="application/json; charset=utf-8", extra=()):
            self.send_response(code)
            for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                         ("Content-Security-Policy", "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; frame-ancestors 'none'"), *extra):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def json(self, value, code=200):
            self.send(code, json.dumps(value, ensure_ascii=False).encode())

        def allowed(self):
            """Allow localhost and private Wi-Fi/LAN addresses on this server's port."""
            header = self.headers.get("Host") or ""
            try:
                parsed = urlsplit("//" + header)
                hostname = (parsed.hostname or "").lower()
                if parsed.port not in (None, port):
                    return False
            except ValueError:
                return False
            if hostname == "localhost":
                return True
            try:
                addr = ipaddress.ip_address(hostname)
                return addr.is_loopback or addr.is_private or addr.is_link_local
            except ValueError:
                return False

        def do_GET(self):
            if not self.allowed():
                return self.json({"error": "Not allowed."}, 403)
            path = unquote(urlsplit(self.path).path)
            try:
                if path == "/":
                    return self.send(200, (STATIC / "index.html").read_bytes().replace(b"__TOKEN__", token.encode()), TYPES[".html"])
                if path == "/api/state":
                    return self.json({"settings": settings.public(), "job": jobs.job, "history": jobs.history(), "output": str(jobs.output), "render": renderer.status(), "drive": driver.status()})
                if path == "/api/render/status":
                    return self.json({"render": renderer.status()})
                if path == "/api/material/drive/status":
                    return self.json({"drive": driver.status()})
                if path.startswith("/api/render/shots/"):
                    folder = jobs.folder(path[18:])
                    return self.json({"shots": overlay.export_shot_previews(folder)})
                if m := re.fullmatch(r"/shot-thumb/([^/]+)/(shot_\d+\.jpg)", path):
                    folder = jobs.folder(m[1])
                    return self.file(folder / "media/shot_thumbs" / m[2])
                if path.startswith("/api/material/list/"):
                    folder = jobs.folder(path[19:])
                    return self.json({"files": render.list_material(folder), "has_final": (folder / "final_reel.mp4").is_file()})
                if path.startswith("/api/result/"):
                    return self.json(jobs.result(path[12:]))
                if path == "/api/library":
                    return self.json([{"name": g["name"], "templates": [{**t, "cover": None, "formats": [{k: f[k] for k in ("id", "label", "aspect")} | {"preview": bool(f["preview"])}
                                                                                                        for f in t["formats"]]} for t in g["templates"]]} for g in library.groups(root)])
                if m := re.fullmatch(r"/(cover|video|final)/([^/]+)", path):
                    if mine := library.find(root, m[2]):
                        if m[1] == "final":
                            return self.json({"error": "Not found."}, 404)
                        return self.file(mine[0]["cover"] if m[1] == "cover" else mine[1]["preview"] or Path("-"))
                    folder = jobs.folder(m[2])
                    if m[1] == "final":
                        extra = [("Content-Disposition", 'attachment; filename="final_reel.mp4"')] if "download=1" in urlsplit(self.path).query else ()
                        return self.file(folder / "final_reel.mp4", extra=extra)
                    if m[1] == "video":
                        return self.file(folder / "media/original-reel.mp4")
                    if not (folder / "media/cover.jpg").is_file():
                        cover(folder)
                    return self.file(folder / "media/cover.jpg")
                if m := re.fullmatch(r"/((?:apps/)?[a-z-]+\.(?:css|js|svg|png))", path):
                    return self.file(STATIC / m[1])
                self.json({"error": "Not found."}, 404)
            except ValueError as e:
                self.json({"error": str(e)}, 404)

        def file(self, path, extra=()):
            if not path.is_file():
                return self.json({"error": "Not found."}, 404)
            size, kind = path.stat().st_size, TYPES.get(path.suffix, "application/octet-stream")
            start, end = 0, size - 1
            m = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
            if m:
                start, end = int(m[1]), min(size - 1, int(m[2]) if m[2] else start + size)
                if start > end:
                    return self.send(416, b"", kind, [("Content-Range", f"bytes */{size}")])
            self.send_response(206 if m else 200)
            for k, v in (("Content-Type", kind), ("Content-Length", str(end - start + 1)), ("Accept-Ranges", "bytes"), ("X-Content-Type-Options", "nosniff"),
                         ("Cache-Control", "no-store" if kind.startswith("text") else "private, max-age=3600"), *extra):
                self.send_header(k, v)
            if m:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            try:
                with open(path, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0 and (part := f.read(min(left, 1 << 18))):
                        self.wfile.write(part)
                        left -= len(part)
            except ConnectionError:
                pass  # The browser stopped playing the video.

        def do_POST(self):
            self.close_connection = True  # An unread body must never be taken for the next request.
            if not self.allowed() or not secrets.compare_digest(self.headers.get("X-Token", ""), token):
                return self.json({"error": "Reload this page and try again.", "reload": True}, 403)
            path = urlsplit(self.path).path
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if path == "/api/upload":
                    return self.upload(length)
                if path == "/api/material/upload":
                    return self.upload_material(length)
                if length > 100_000:
                    return self.json({"error": "That request is too large."}, 413)
                data = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(data, dict) or not all(isinstance(v, (str, list, dict, type(None))) for v in data.values()):
                    raise ValueError("That request could not be read.")
                self.act(path, data)
            except ai.AIError as e:
                self.json({"error": str(e), "detail": e.detail}, 400)
            except (ValueError, RuntimeError) as e:
                self.json({"error": str(e), "detail": getattr(e, "detail", "")}, 400)
            except keyring.errors.KeyringError as e:
                self.json({"error": "Your computer's password store could not be used.", "detail": str(e)}, 500)

        def act(self, path, d):
            if path == "/api/start":
                from .download import check_link
                jobs.start(settings.model, link=check_link(d.get("link") or ""))
            elif path == "/api/retry":
                jobs.retry(settings.model)
            elif path == "/api/rebuild":
                jobs.rebuild(d.get("name") or "")
            elif path == "/api/stop":
                jobs.cancel()
            elif path == "/api/open":
                mine = library.find(root, d.get("name"))
                show_file(mine[1]["project"] if mine else jobs.folder(d.get("name") or "") / XML)
            elif path == "/api/premiere":
                if mine := library.find(root, d.get("name")):
                    return self.json({"message": connect.send(mine[1]["project"], mine[1]["timeline"], [mine[1]["timeline"]])})
                folder = jobs.folder(d.get("name") or "")
                names = re.findall(r"<name>([^<]+ - MAIN[^<]*|COMPARE[^<]*)</name>", (folder / XML).read_text("utf-8"))
                return self.json({"message": connect.send(folder / XML, folder.name, sorted((html.unescape(n) for n in names), key=lambda n: n.startswith("COMPARE")))})
            elif path == "/api/capcut":
                if library.find(root, d.get("name")):
                    raise ValueError("CapCut import is available for recreated reels.")
                folder = jobs.folder(d.get("name") or "")
                return self.json({"message": capcut.send(folder, folder.name)})
            elif path == "/api/material/delete":
                folder = jobs.folder(d.get("template") or "")
                render.delete_material(folder, d.get("file") or "")
                return self.json({"files": render.list_material(folder)})
            elif path == "/api/material/drive":
                folder = jobs.folder(d.get("template") or "")
                mat_dir = folder / "user_material"
                mat_dir.mkdir(parents=True, exist_ok=True)
                info = gdrive.import_links(d.get("links") or "", mat_dir)
                return self.json({**info, "files": render.list_material(folder)})
            elif path == "/api/material/drive/start":
                folder = jobs.folder(d.get("template") or "")
                return self.json({"drive": driver.start(folder, d.get("links") or "")})
            elif path == "/api/material/drive/stop":
                driver.cancel()
                return self.json({"drive": driver.status()})
            elif path == "/api/render/overrides":
                folder = jobs.folder(d.get("template") or "")
                saved = overlay.save_shot_overrides(folder, d.get("overrides") or {})
                return self.json({"overrides": saved})
            elif path == "/api/render/start":
                folder = jobs.folder(d.get("name") or "")
                return self.json({"render": renderer.start(folder, settings.model)})
            elif path == "/api/render/stop":
                renderer.cancel()
                return self.json({"render": renderer.status()})
            elif path == "/api/settings":
                settings.save(d.get("provider") or "", d.get("model") or "", d.get("key"), d.get("url"))
            elif path == "/api/forget":
                settings.forget(d.get("provider") or "")
            elif path == "/api/models":
                return self.json({"models": settings.model(d.get("provider"), d.get("key"), d.get("url"), "list").models()})
            else:
                return self.json({"error": "Not found."}, 404)
            self.json({"settings": settings.public(), "job": jobs.job})

        def _stream_to_disk(self, target, length):
            """Write request body directly to disk in 1 MB chunks without buffering the full file in RAM."""
            with open(target, "wb") as f:
                left = length
                while left > 0 and (part := self.rfile.read(min(left, 1 << 20))):
                    f.write(part)
                    left -= len(part)
            return left

        def upload(self, length):
            name = unquote(self.headers.get("X-Name") or "Reel.mp4")
            kind = Path(name).suffix.lower()
            if kind not in VIDEOS:
                raise ValueError("Choose a video file (MP4, MOV, WEBM or MKV).")
            if length <= 0:
                raise ValueError("This video is empty.")
            if jobs.running():
                raise ValueError("A reel is already being made. Stop it first or wait.")
            folder = jobs.work / uuid.uuid4().hex[:12]
            folder.mkdir()
            path = folder / ("reel" + kind)
            if self._stream_to_disk(path, length):
                shutil.rmtree(folder, ignore_errors=True)
                raise ValueError("The video did not arrive completely. Try again.")
            jobs.start(settings.model, file=path, title=Path(name).stem)
            self.json({"settings": settings.public(), "job": jobs.job})

        def upload_material(self, length):
            """Stream a user photo/video of any size into <template_folder>/user_material/."""
            template = unquote(self.headers.get("X-Template") or "")
            name = unquote(self.headers.get("X-Name") or "clip.mp4")
            if length <= 0:
                raise ValueError("This file is empty.")
            folder = jobs.folder(template)
            mat_dir = folder / "user_material"
            mat_dir.mkdir(parents=True, exist_ok=True)
            target = render.safe_filename(name, mat_dir)
            try:
                if self._stream_to_disk(target, length):
                    target.unlink(missing_ok=True)
                    raise ValueError("The file did not arrive completely. Try again.")
            except OSError:
                target.unlink(missing_ok=True)
                raise
            self.json({"saved": target.name, "files": render.list_material(folder)})

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"  # On Windows this would let two copies share one port.

    def handle_error(self, request, client_address):
        """A browser that closes a video early is normal, so it prints nothing."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def _lan_ip():
    """Best-effort local Wi-Fi/LAN IPv4 address for printing the phone URL."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def serve(port=8990, data=ROOT, show=True, host="0.0.0.0"):
    data = Path(data)
    token = secrets.token_urlsafe(24)
    (data / "work").mkdir(parents=True, exist_ok=True)
    jobs, settings, renderer, driver = Jobs(data / "work", data / "output"), Settings(data / "settings.json"), render.RenderJobs(), gdrive.DriveImportJobs()
    server = Server((host, port), BaseHTTPRequestHandler)
    port = server.server_address[1]
    server.RequestHandlerClass = handler(jobs, settings, token, port, renderer, driver)
    msg = f"Reel Recreate by IGR!S is running at http://127.0.0.1:{port}"
    if host == "0.0.0.0":
        lan = _lan_ip()
        if lan != "127.0.0.1":
            msg += f"\nOpen on your phone (same Wi-Fi): http://{lan}:{port}"
    print(f"{msg}\nKeep this window open. Close it to stop.", flush=True)
    if show:
        webbrowser.open(f"http://127.0.0.1:{port}")
    return server
