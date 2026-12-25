"""Run one reel at a time from link to Premiere folder, and remember the result."""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
import traceback
import uuid
from fractions import Fraction
from pathlib import Path

import cv2

from . import ai, build, download, fonts, media, planner

XML = "OPEN IN PREMIERE.xml"


class Stopped(Exception):
    pass


def slug(title):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f#%&{}$!\'@+`=]', " ", title)
    name = "".join(c for c in name if c.isprintable() and ord(c) < 0x2000)
    return " ".join(name.split())[:40].strip(" .") or "Reel"


def post(link):
    """The part of a link that names the reel, without tracking extras."""
    m = re.search(r"(?:/(?:p|reel|reels|tv|shorts)/|[?&]v=|youtu\.be/)([\w-]+)", link)
    return m[1] if m else link


def free_folder(root, name):
    for n in range(1, 1000):
        out = root / (name if n == 1 else f"{name} {n}")
        if not out.exists():
            return out
    raise RuntimeError("Too many templates with this name.")


class Jobs:
    def __init__(self, work, output):
        self.work, self.output = Path(work), Path(output)
        self.work.mkdir(parents=True, exist_ok=True)
        self.output.mkdir(parents=True, exist_ok=True)
        self.lock, self.job, self.stop = threading.RLock(), None, threading.Event()

    def running(self):
        return bool(self.job and self.job["state"] == "running")

    def start(self, make_model, link=None, file=None, title=None):
        with self.lock:
            if self.running():
                raise ValueError("A reel is already being made. Stop it first or wait.")
            self.stop = threading.Event()
            self.job = {"id": uuid.uuid4().hex[:12], "state": "running", "stage": "get", "share": 0, "steps": {}, "started": time.time(),
                        "title": title or "Reel", "link": link, "file": str(file) if file else None}
            before = self.made_before(link) if link else None
            if before:
                self.job.update(state="done", result=before)
                return self.job
            threading.Thread(target=self._run, args=(self.job, self.stop, make_model), daemon=True).start()
            return self.job

    def retry(self, make_model):
        j = self.job
        if not j or j["state"] == "running":
            raise ValueError("There is nothing to try again.")
        return self.start(make_model, j["link"], j["file"], j["title"])

    def rebuild(self, name):
        """Use a font that was installed after the template was made. Only the Premiere file changes."""
        folder = self.folder(name)
        fonts.installed.cache_clear()
        plan, old = (json.loads((folder / f).read_text("utf-8")) for f in ("plan.json", "report.json"))
        now = [fonts.choose(s["font"], s.get("font_name"), s.get("like", "any"))["message"] for s in plan["styles"].values()]
        if set(old["messages"]) <= set(now):
            raise ValueError("The font is still not installed. Install it, then press Check again.")
        report = {**old, **build.write_xml(plan, old["reel"], folder)}
        (folder / "report.json").write_text(json.dumps(report, indent=2), "utf-8")

    def made_before(self, link):
        """The finished template of this link, so the same reel is never made twice."""
        for h in self.history():
            before = json.loads((self.output / h["name"] / "report.json").read_text("utf-8")).get("link")
            if before and post(before) == post(link):
                return h["name"]
        return None

    def cancel(self):
        self.stop.set()
        if self.running():
            self.job["stopping"] = True

    def _run(self, job, stop, make_model):
        began = [time.time()]

        def stage(name, share):
            if stop.is_set():
                raise Stopped
            if name != job["stage"]:
                now = time.time()
                job["steps"] = {**job["steps"], job["stage"]: round(now - began[0], 1)}
                began[0] = now
            job.update(stage=name, share=round(min(1, max(0, share)), 3))

        def making(share):
            if share < .2:
                stage("cuts", share * 5)
            else:
                stage("effects", .5) if share == .2 else stage("text", (share - .2) / .38) if share < .58 else stage("build", (share - .58) / .42)

        out = None
        try:
            model = make_model()  # Check the key before spending time on the download.
            stage("get", 0)
            if not job["file"]:
                folder = self.work / job["id"]
                folder.mkdir()
                file, title = download.fetch(job["link"], folder, lambda share: stage("get", share))
                job.update(file=str(file), title=title)
            reel = Path(job["file"])
            if not reel.is_file():
                raise ValueError("The video is no longer there. Add it again.")
            info = media.probe(reel)
            if info["frames"] / float(info["fps"]) > download.LONGEST + 1:
                raise ValueError(f"This video is longer than {download.LONGEST // 60} minutes. Use a short reel.")
            reel = media.make_standard(reel, reel.with_name(reel.stem + "-steady.mp4"))
            info = media.probe(reel)
            stage("sound", 0)
            name = slug(job["title"])
            sound = reel.with_name("sound.wav")
            if info["audio"]:
                media.extract_sound(reel, sound, float(info["frames"] / info["fps"]))
            plan, found = planner.make_plan(reel, name, model, build.analyse, stage)
            tokens = model.tokens
            out = free_folder(self.output, name)
            plan["name"] = out.name
            report = build.build(plan, reel, out, making, found, sound)
            source = "source" + reel.suffix.lower()
            shutil.copy2(reel, out / "media" / source)
            cover(out)
            report.update(notes=list(dict.fromkeys(plan.get("notes", []))), tokens=tokens, source=source, name=out.name, base=name, link=job["link"], made=time.time(), seconds=round(time.time() - job["started"]))
            stage("build", 1)
            report["steps"] = {**job["steps"], "build": round(time.time() - began[0], 1)}
            (out / "report.json").write_text(json.dumps(report, indent=2), "utf-8")
            job.update(state="done", share=1, steps=report["steps"], seconds=report["seconds"], result=out.name)
        except Stopped:
            job.update(state="stopped")
        except Exception as e:
            known = isinstance(e, (ai.AIError, download.LinkError, ValueError)) and not isinstance(e, (json.JSONDecodeError, UnicodeError))
            job.update(state="failed", error=str(e) if known else "Something went wrong while making the template. Try again.",
                       detail=getattr(e, "detail", "") or ("" if known else traceback.format_exc()[-1500:]))
        finally:
            if out and job["state"] != "done":
                shutil.rmtree(out, ignore_errors=True)

    def result(self, name):
        folder = self.folder(name)
        r = json.loads((folder / "report.json").read_text("utf-8"))
        return {"name": name, "folder": str(folder), "shots": len(r["shots"]), "text": len(r["text"]), "fonts": re.findall(r"The font (.+?) is not on", " ".join(r["messages"])), "steps": r.get("steps", {}),
                "seconds": r.get("seconds"), "length": r["reel"]["frames"] / float(Fraction(r["reel"]["fps"]))}

    def folder(self, name):
        folder = self.output / name
        if folder.parent != self.output or not (folder / "report.json").is_file():
            raise ValueError("That template is no longer there.")
        return folder

    def history(self):
        """Every finished template, newest first."""
        rows = [p.parent for p in self.output.glob("*/report.json") if (p.parent / XML).is_file() and (p.parent / "plan.json").is_file()]
        out = []
        for f in sorted(rows, key=lambda f: (f / "report.json").stat().st_mtime, reverse=True):
            r = json.loads((f / "report.json").read_text("utf-8"))
            w, h = json.loads((f / "plan.json").read_text("utf-8"))["output_size"]
            out.append({"name": f.name, "seconds": r["reel"]["frames"] / float(Fraction(r["reel"]["fps"])), "clips": len(r["shots"]), "wide": w > h})
        return out


def cover(out):
    """A small picture for the history list."""
    video = out / "media" / "original-reel.mp4"
    want = media.probe(video)["frames"] // 3
    frame = next(f for n, f in enumerate(media.read_frames(video)) if n == want)
    cv2.imwrite(str(out / "media" / "cover.jpg"), planner.shrink(frame, 240), [cv2.IMWRITE_JPEG_QUALITY, 82])
