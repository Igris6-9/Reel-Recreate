"""Terminal commands: reel-recreate, reel-recreate key, reel-recreate setup."""
from __future__ import annotations

import argparse
import getpass
import sys
import webbrowser
from pathlib import Path

from . import ai, app, media


def home():
    """A copy of the project keeps its files beside it. An installed app uses your home folder."""
    return app.ROOT if (app.ROOT / "pyproject.toml").is_file() else Path.home() / "Reel Recreate"


def setup():
    print("Checking FFmpeg...")
    for name in ("ffmpeg", "ffprobe"):
        media.tool(name)
    print("Everything is ready.")


def pick(question, names, start=""):
    for i, n in enumerate(names, 1):
        print(f"  {i}. {n}")
    while True:
        said = input(f"{question}{f' [{start}]' if start else ''}: ").strip() or start
        if said.isdigit() and 1 <= int(said) <= len(names):
            return names[int(said) - 1]
        if said in names:
            return said
        print("Type one of the numbers.")


def key(settings, provider=None):
    """Choose the AI service, key and model without opening the browser."""
    labels = {p["label"]: k for k, p in ai.PROVIDERS.items()}
    if provider not in ai.PROVIDERS:
        provider = labels[pick("AI service", list(labels))]
    now = settings.public()["providers"][provider]
    url = None
    if now["can_change_url"]:
        url = input(f"Address{' [' + now['url'] + ']' if now['url'] else ''}: ").strip() or now["url"]
    if now["help"]:
        print("Get a key:", now["help"])
    secret = getpass.getpass("API key (hidden while you paste" + (", Enter keeps the saved one): " if now["has_key"] else "): ")).strip() or None
    names = settings.model(provider, secret, url, "list").models()
    print(f"The key works. {len(names)} models found.")
    model = pick("Model that can read pictures", names, now["model"] if now["model"] in names else "") if names else input("Model name: ").strip()
    settings.save(provider, model, secret, url)
    print(f"Saved. Reel Recreate will use {model}.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="reel-recreate", description="Reel Recreate by IGR!S: turn a reel into an editable Premiere Pro template.")
    ap.add_argument("command", nargs="?", choices=["start", "key", "setup"], default="start", help="start opens the app, key saves your API key, setup checks FFmpeg")
    ap.add_argument("service", nargs="?", choices=list(ai.PROVIDERS), help="AI service for the key command")
    ap.add_argument("--host", default="0.0.0.0", help="network interface to bind to (default: 0.0.0.0 for LAN/mobile access)")
    ap.add_argument("--port", type=int, default=8990)
    ap.add_argument("--no-open", action="store_true", help="do not open the browser")
    x = ap.parse_args(argv)
    data = home()
    data.mkdir(parents=True, exist_ok=True)
    try:
        if x.command == "setup":
            return setup()
        if x.command == "key":
            return key(app.Settings(data / "settings.json"), x.service)
        media.tool("ffprobe")
        try:
            server = app.serve(x.port, data, show=not x.no_open, host=x.host)
        except OSError:
            print("Reel Recreate is already running. Opening it.")
            return None if x.no_open else webbrowser.open(f"http://127.0.0.1:{x.port}")
        server.serve_forever()
    except (ai.AIError, ValueError, RuntimeError) as e:
        sys.exit(str(e))
    except (KeyboardInterrupt, EOFError):
        print()


if __name__ == "__main__":
    main()
