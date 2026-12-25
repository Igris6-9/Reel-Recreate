"""Opens a finished template in Premiere Pro through a small connector that Premiere loads when it starts."""
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent / "premiere"
VERSION = 3  # The same number as in premiere/connect.js.
WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"


def extension():
    base = Path(os.environ["APPDATA"]) if WINDOWS else Path.home() / "Library/Application Support"
    return base / "Adobe/CEP/extensions/Reel Recreate by IGR!S"


def post():
    """Where the app and the connector leave each other small messages."""
    folder = Path.home() / ".reel-recreate"
    folder.mkdir(exist_ok=True)
    return folder


def find_premiere():
    """The newest Premiere Pro on this computer, or None."""
    if WINDOWS:
        roots = {os.environ.get(k) for k in ("ProgramFiles", "ProgramW6432")} - {None}
        found = [p for r in roots for p in Path(r, "Adobe").glob("Adobe Premiere Pro*/Adobe Premiere Pro.exe") if "Beta" not in p.parent.name]
        return max(found, key=lambda p: p.parent.name, default=None)
    return max(Path("/Applications").glob("Adobe Premiere Pro*/Adobe Premiere Pro*.app"), key=lambda p: p.name, default=None)


def running():
    if WINDOWS:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Adobe Premiere Pro.exe", "/NH"], capture_output=True, text=True, creationflags=0x08000000)
        return "Adobe Premiere Pro.exe" in r.stdout
    return subprocess.run(["pgrep", "-f", "Adobe Premiere Pro"], capture_output=True).returncode == 0


def install():
    """Put the connector where Premiere looks for extensions. Needs no admin rights."""
    folder = extension()
    for old in ("alive.json", "request.json", "reply.json"):
        (folder / old).unlink(missing_ok=True)  # Left by the first version.
    for p in HERE.rglob("*"):
        if p.is_file():
            to = folder / p.relative_to(HERE)
            if not to.is_file() or to.read_bytes() != p.read_bytes():
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, to)


def connected(folder):
    """The version of the connector that is running inside Premiere, or 0."""
    try:
        if time.time() - (folder / "alive.json").stat().st_mtime < 6:
            return json.loads((folder / "alive.json").read_text("utf-8")).get("version", 1)
    except (OSError, ValueError):
        pass
    return 0


def send(file, name, timelines, wait=90):
    """Brings an XML or a project into the open Premiere project. Returns a short message or raises ValueError."""
    program = find_premiere()
    if not program:
        raise ValueError("Premiere Pro was not found on this computer.")
    install()
    folder = post()
    live, open_now = connected(folder), running()
    if open_now and live != VERSION:
        raise ValueError("The Premiere connector is installed. Save your work, close and reopen Premiere Pro once, then click again. "
                         "Still seeing this? Click Open folder and import OPEN IN PREMIERE.xml.")
    request = {"file": Path(file).as_posix(), "name": name, "timelines": timelines, "id": uuid.uuid4().hex, "time": time.time() * 1000}
    part = folder / "request.part"
    part.write_text(json.dumps(request), "utf-8")
    part.replace(folder / "request.json")
    if not open_now:
        subprocess.Popen(["open", "-a", str(program)] if MAC else [str(program)])
        return "Premiere Pro is starting. Open your project and the template comes in by itself."
    end = time.time() + wait
    while time.time() < end:
        try:
            reply = json.loads((folder / "reply.json").read_text("utf-8"))
        except (OSError, ValueError):
            reply = {}
        if reply.get("id") == request["id"]:
            kind, _, message = reply["answer"].partition(":")
            if kind == "ok":
                return message
            raise ValueError(message or "Premiere could not open the template.")
        time.sleep(.3)
    return "Waiting for Premiere Pro. Open a project there and the template comes in by itself."
