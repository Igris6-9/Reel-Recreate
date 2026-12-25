"""Auto-Edit / Render Reel: lightweight thumbnails, batched AI scene matching, and fast local FFmpeg rendering."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
import traceback
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import ai, fonts, media

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
MEDIA_EXTS = PHOTO_EXTS | VIDEO_EXTS
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BATCH_SIZE = 6
THUMB_MAX = 384

DESCRIBE_SCHEMA = ai.obj(
    clips={
        "type": "array",
        "items": ai.obj(
            index={"type": "integer"},
            summary={"type": "string"},
            mood={"type": "string"},
            subjects={"type": "string"},
        ),
    }
)

MATCH_SCHEMA = ai.obj(
    matches={
        "type": "array",
        "items": ai.obj(
            scene={"type": "integer"},
            clip={"type": "integer"},
            reason={"type": "string"},
        ),
    }
)

MATCH_SYSTEM = (
    "You are an expert short-form video editor matching a user's photos and videos to scenes in a reference reel. "
    "Return only JSON matching the requested schema. Never invent clip numbers or scene numbers."
)


def safe_filename(raw_name, folder):
    """Sanitize an uploaded filename while preserving its extension and avoiding collisions inside folder."""
    base = Path(str(raw_name or "clip")).name
    suffix = Path(base).suffix.lower()
    if suffix not in MEDIA_EXTS:
        raise ValueError(f"Unsupported file type '{suffix or 'unknown'}'. Upload photos (JPG, PNG, WEBP, BMP) or videos (MP4, MOV, M4V, WEBM, MKV, AVI).")
    stem = Path(base).stem
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem)
    stem = " ".join(stem.split()).strip(" .")[:80] or "clip"
    folder = Path(folder)
    candidate = folder / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = folder / f"{stem}_{n}{suffix}"
        n += 1
    return candidate


def list_material(folder):
    """List saved user media files inside <template_folder>/user_material/."""
    mat_dir = Path(folder) / "user_material"
    if not mat_dir.is_dir():
        return []
    items = []
    for p in sorted(mat_dir.iterdir(), key=lambda x: x.name.lower()):
        if p.is_file() and p.suffix.lower() in MEDIA_EXTS:
            items.append({
                "name": p.name,
                "kind": "photo" if p.suffix.lower() in PHOTO_EXTS else "video",
                "size": p.stat().st_size,
            })
    return items


def delete_material(folder, filename):
    """Safely remove one file from <template_folder>/user_material/."""
    mat_dir = (Path(folder) / "user_material").resolve()
    target = (mat_dir / Path(filename).name).resolve()
    if target.parent != mat_dir or not target.is_file():
        raise ValueError("That file was not found.")
    target.unlink()


def probe_media(path):
    """Fast metadata lookup (width, height, duration) without counting every packet."""
    path = Path(path)
    if path.suffix.lower() in PHOTO_EXTS:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            return {"kind": "photo", "width": im.width, "height": im.height, "duration": None, "has_audio": False}
    r = subprocess.run(
        [
            media.tool("ffprobe"), "-v", "error", "-of", "json",
            "-show_entries", "format=duration:stream=codec_type,width,height,side_data_list",
            str(path),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
    )
    if r.returncode:
        raise ValueError(f"Could not read {path.name}: {r.stderr.strip()[-200:]}")
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not v:
        raise ValueError(f"{path.name} has no video stream.")
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    turn = next((int(s["rotation"]) for s in v.get("side_data_list") or [] if "rotation" in s), 0)
    if (-turn % 360) in (90, 270):
        w, h = h, w
    dur_raw = (data.get("format") or {}).get("duration")
    try:
        duration = max(0.0, float(dur_raw)) if dur_raw not in (None, "N/A") else 0.0
    except ValueError:
        duration = 0.0
    return {
        "kind": "video",
        "width": w,
        "height": h,
        "duration": round(duration, 3),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
    }


def _photo_thumb(path, max_side=THUMB_MAX):
    import io
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=78)
        return buf.getvalue()


def _video_thumb(path, at_seconds, max_side=THUMB_MAX):
    r = subprocess.run(
        [
            media.tool("ffmpeg"), "-v", "error", "-nostdin",
            "-ss", f"{max(0.0, at_seconds):.3f}", "-i", str(path),
            "-frames:v", "1",
            "-vf", f"scale='min({max_side},iw)':'min({max_side},ih)':force_original_aspect_ratio=decrease",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "6", "-",
        ],
        capture_output=True, creationflags=NO_WINDOW,
    )
    if r.returncode or not r.stdout:
        return None
    return r.stdout


def extract_thumbnails(path, info, count=2):
    """Extract 1-2 lightweight JPEG thumbnails for AI matching (never raw videos)."""
    if info["kind"] == "photo":
        return [_photo_thumb(path)]
    dur = info.get("duration") or 0.0
    points = [dur * 0.25, dur * 0.7] if count >= 2 and dur >= 1.5 else [dur * 0.35]
    thumbs = []
    for t in points:
        raw = _video_thumb(path, t)
        if raw:
            thumbs.append(raw)
    if not thumbs:
        raw = _video_thumb(path, 0.0)
        if raw:
            thumbs.append(raw)
    return thumbs


def _build_scenes(plan, report, folder):
    fps = Fraction(report["reel"]["fps"])
    shots = report.get("shots") or [[0, report["reel"]["frames"]]]
    text_rows = report.get("text") or []
    scenes = []
    ref_video = Path(folder) / "media/original-reel.mp4"
    for i, (a, b) in enumerate(shots, 1):
        start_s = a / float(fps)
        end_s = b / float(fps)
        overlapping = [t["text"] for t in text_rows if t["start"] < b and t["end"] > a]
        ref_thumb = _video_thumb(ref_video, (start_s + end_s) / 2, max_side=320) if ref_video.is_file() else None
        scenes.append({
            "scene": i,
            "start_frame": a,
            "end_frame": b,
            "start_s": round(start_s, 3),
            "end_s": round(end_s, 3),
            "duration_s": round(max(0.05, end_s - start_s), 3),
            "texts": overlapping,
            "ref_thumb": ref_thumb,
        })
    return scenes


def _fallback_match(scenes, clips, note):
    """Smart deterministic fallback when AI matching is unavailable or incomplete."""
    # Prefer videos for longer scenes and photos for shorter ones; cycle cleanly if fewer clips than scenes.
    videos = [c for c in clips if c["kind"] == "video"]
    photos = [c for c in clips if c["kind"] == "photo"]
    used = set()
    matches = []
    for i, s in enumerate(scenes):
        pool = (videos if s["duration_s"] >= 2.2 and videos else photos if s["duration_s"] < 2.2 and photos else clips) or clips
        unused = [c for c in pool if c["index"] not in used]
        if not unused:
            unused = [c for c in clips if c["index"] not in used]
        pick = unused[0] if unused else pool[i % len(pool)]
        used.add(pick["index"])
        matches.append({"scene": s["scene"], "clip": pick["index"], "reason": note})
    return matches


def match_scenes(scenes, clips, model_factory, log=lambda msg: None):
    """Batch user thumbnails to the AI (free-tier friendly) and return a scene -> clip mapping."""
    if not clips:
        raise ValueError("Add at least one photo or video to Your Material first.")
    try:
        model = model_factory()
    except Exception as e:
        log(f"AI unavailable ({e}); using smart auto-matching.")
        return _fallback_match(scenes, clips, "Auto-matched locally (no AI key configured)")

    # Step 1: Describe clips in small batches (never send raw videos or huge payloads).
    summaries = {}
    batches = [clips[i:i + BATCH_SIZE] for i in range(0, len(clips), BATCH_SIZE)]
    for b_idx, batch in enumerate(batches, 1):
        images, lines = [], []
        for c in batch:
            thumbs = c["thumbs"][:2]
            if not thumbs:
                continue
            start_img = len(images) + 1
            images.extend(thumbs)
            end_img = len(images)
            orient = "vertical" if c["height"] > c["width"] else "horizontal" if c["width"] > c["height"] else "square"
            dur_txt = f"{c['duration']:.1f}s video" if c["kind"] == "video" else "photo"
            img_ref = f"image {start_img}" if start_img == end_img else f"images {start_img}-{end_img}"
            lines.append(f"Clip {c['index']} ({img_ref}): {dur_txt}, {c['width']}x{c['height']} ({orient}), filename={c['name']}")
        if not images:
            continue
        log(f"Analyzing batch {b_idx}/{len(batches)} ({len(batch)} clips) with {model.model}...")
        prompt = (
            "Briefly describe each user media clip shown in the images so they can be matched to scenes in a reel.\n"
            + "\n".join(lines)
        )
        try:
            ans = model.ask(MATCH_SYSTEM, prompt, images, DESCRIBE_SCHEMA)
            for item in ans.get("clips") or []:
                idx = int(item["index"])
                summaries[idx] = {
                    "summary": str(item.get("summary", ""))[:160],
                    "mood": str(item.get("mood", ""))[:60],
                    "subjects": str(item.get("subjects", ""))[:120],
                }
        except ai.AIError as e:
            log(f"AI batch {b_idx} skipped ({e}); continuing with remaining info.")
            time.sleep(1.0)

    # Step 2: Match all scenes to the compact clip catalog (+ up to 8 sample scene reference frames).
    clip_lines = []
    for c in clips:
        info = summaries.get(c["index"], {})
        dur_txt = f"{c['duration']:.1f}s video" if c["kind"] == "video" else "photo"
        desc = info.get("summary") or c["name"]
        mood = f" | mood: {info['mood']}" if info.get("mood") else ""
        clip_lines.append(f"Clip {c['index']}: [{dur_txt}] {desc}{mood}")

    scene_lines = []
    ref_images = []
    for s in scenes:
        ref_note = ""
        if s.get("ref_thumb") and len(ref_images) < 8:
            ref_images.append(s["ref_thumb"])
            ref_note = f" (ref image {len(ref_images)})"
        txt = f' | text: "{", ".join(s["texts"])}"' if s["texts"] else ""
        scene_lines.append(f"Scene {s['scene']}: {s['start_s']:.2f}s–{s['end_s']:.2f}s ({s['duration_s']:.2f}s){ref_note}{txt}")

    log(f"Matching {len(scenes)} scenes to {len(clips)} user clips...")
    prompt = (
        "Match each scene from the reference reel to the single best user clip.\n"
        "Prefer unused clips when possible; if there are fewer clips than scenes, reuse the best-fitting clips smartly.\n"
        "Prefer videos whose duration fits the scene and photos for short/still scenes.\n\n"
        "SCENES:\n" + "\n".join(scene_lines) + "\n\n"
        "USER CLIPS:\n" + "\n".join(clip_lines)
    )
    by_scene = {}
    try:
        ans = model.ask(MATCH_SYSTEM, prompt, ref_images, MATCH_SCHEMA)
        valid_ids = {c["index"] for c in clips}
        for m in ans.get("matches") or []:
            sc, cl = int(m["scene"]), int(m["clip"])
            if cl in valid_ids and sc not in by_scene:
                by_scene[sc] = {"scene": sc, "clip": cl, "reason": str(m.get("reason", ""))[:180]}
    except ai.AIError as e:
        log(f"AI matching failed ({e}); using smart auto-matching.")
        return _fallback_match(scenes, clips, f"Auto-matched locally ({e})")

    # Fill any scene the model missed cleanly.
    fallback = {m["scene"]: m for m in _fallback_match(scenes, clips, "Auto-filled locally")}
    return [by_scene.get(s["scene"], fallback[s["scene"]]) for s in scenes]


def _concat_line(path):
    escaped = str(Path(path).resolve().as_posix()).replace("'", "'\\''")
    return f"file '{escaped}'\n"


def _prepare_photo_file(src, dst):
    """Save an EXIF-oriented RGB copy so phone photos never render sideways."""
    with Image.open(src) as im:
        ImageOps.exif_transpose(im).convert("RGB").save(dst, format="PNG")
    return dst


def _render_segment(clip, duration_s, size, fps_str, out_path, tmp_dir, idx):
    w, h = size
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps={fps_str},format=yuv420p"
    src = Path(clip["path"])
    cmd = [media.tool("ffmpeg"), "-y", "-v", "error", "-nostdin"]

    if clip["kind"] == "photo":
        fixed = _prepare_photo_file(src, tmp_dir / f"photo_{idx:03d}.png")
        cmd += ["-loop", "1", "-t", f"{duration_s:.6f}", "-i", str(fixed), "-vf", vf]
    else:
        clip_dur = float(clip.get("duration") or 0.0)
        if clip_dur > 0 and clip_dur < duration_s:
            ratio = duration_s / clip_dur
            if ratio <= 1.5:
                cmd += ["-i", str(src), "-t", f"{duration_s:.6f}", "-vf", f"setpts={ratio:.5f}*PTS,{vf}"]
            else:
                cmd += ["-stream_loop", "-1", "-i", str(src), "-t", f"{duration_s:.6f}", "-vf", vf]
        else:
            cmd += ["-i", str(src), "-t", f"{duration_s:.6f}", "-vf", vf]

    cmd += [
        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-g", "30", "-movflags", "+faststart", str(out_path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    if r.returncode:
        raise RuntimeError(f"FFmpeg failed on {src.name}: {r.stderr.strip()[-250:]}")


def _make_caption_png(row, size, out_path):
    """Render one caption as a transparent PNG using Pillow (handles Unicode & special chars safely)."""
    w, h = size
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    font_name = row.get("font")
    installed = fonts.installed()
    if font_name not in installed:
        font_name = fonts.choose(font_name or "", like="helvetica-bold")["used"]
    path, index, _ = installed[font_name]
    px_size = max(16, int(round(float(row.get("size") or 56))))
    font = ImageFont.truetype(path, px_size, index=index)
    color = (row.get("color") or "#FFFFFF").lstrip("#")
    if len(color) != 6:
        color = "FFFFFF"
    rgb = tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))
    x = float(row.get("x") or w / 2)
    y = float(row.get("y") or h / 2)
    text = row["text"]
    stroke = max(1, px_size // 20)
    # Soft dark outline/shadow for readability over arbitrary user footage.
    draw.text((x + 2, y + 2), text, font=font, fill=(0, 0, 0, 175), anchor="ls", stroke_width=stroke, stroke_fill=(0, 0, 0, 175))
    draw.text((x, y), text, font=font, fill=(*rgb, 255), anchor="ls")
    im.save(out_path, format="PNG")


def _find_audio(folder):
    media_dir = Path(folder) / "media"
    wav = media_dir / "original-sound.wav"
    if wav.is_file() and wav.stat().st_size > 44:
        return wav
    for candidate in (media_dir / "original-reel.mp4", *sorted(media_dir.glob("source.*"))):
        if not candidate.is_file():
            continue
        try:
            if probe_media(candidate)["has_audio"]:
                return candidate
        except ValueError:
            continue
    return None


def render_final_reel(folder, match_plan, model_progress=lambda stage, share, msg: None):
    """Assemble final_reel.mp4 with fast local FFmpeg (scale/crop, captions, original audio)."""
    folder = Path(folder).resolve()
    plan = json.loads((folder / "plan.json").read_text("utf-8"))
    report = json.loads((folder / "report.json").read_text("utf-8"))
    w, h = [int(v) // 2 * 2 for v in plan["output_size"]]
    fps_frac = Fraction(report["reel"]["fps"])
    fps_str = str(fps_frac)
    total_dur = report["reel"]["frames"] / float(fps_frac)

    tmp_dir = folder / ".render_tmp"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        entries = match_plan["scenes"]
        seg_paths = []
        for idx, entry in enumerate(entries, 1):
            model_progress("rendering", 0.05 + 0.55 * ((idx - 1) / max(1, len(entries))), f"Rendering scene {idx}/{len(entries)}: {entry['clip_name']}")
            seg_path = tmp_dir / f"seg_{idx:03d}.mp4"
            _render_segment(
                {"path": folder / "user_material" / entry["clip_name"], "kind": entry["clip_kind"], "duration": entry.get("clip_duration")},
                entry["duration_s"],
                (w, h),
                fps_str,
                seg_path,
                tmp_dir,
                idx,
            )
            seg_paths.append(seg_path)

        concat_file = tmp_dir / "concat.txt"
        concat_file.write_text("".join(_concat_line(p) for p in seg_paths), "utf-8")
        joined = tmp_dir / "joined.mp4"
        model_progress("rendering", 0.65, "Joining scenes...")
        r = subprocess.run(
            [media.tool("ffmpeg"), "-y", "-v", "error", "-nostdin", "-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", str(joined)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
        )
        if r.returncode:
            raise RuntimeError(f"FFmpeg concat failed: {r.stderr.strip()[-250:]}")

        # Overlay planned captions via transparent PNGs + mix original audio (if available).
        text_rows = report.get("text") or []
        audio_path = _find_audio(folder)
        overlays = []
        if text_rows:
            model_progress("rendering", 0.72, f"Adding {len(text_rows)} text captions...")
            for i, row in enumerate(text_rows):
                png = tmp_dir / f"cap_{i:03d}.png"
                try:
                    _make_caption_png(row, (w, h), png)
                    start_s = row["start"] / float(fps_frac)
                    end_s = row["end"] / float(fps_frac)
                    overlays.append((png, start_s, end_s))
                except Exception:
                    continue

        out_path = folder / "final_reel.mp4"
        cmd = [media.tool("ffmpeg"), "-y", "-v", "error", "-nostdin", "-i", str(joined)]
        for png, _, _ in overlays:
            cmd += ["-i", str(png)]
        audio_idx = 1 + len(overlays) if audio_path else None
        if audio_path:
            cmd += ["-i", str(audio_path)]

        if overlays:
            chain = []
            prev = "[0:v]"
            for i, (_, s, e) in enumerate(overlays):
                nxt = "[vout]" if i == len(overlays) - 1 else f"[v{i}]"
                chain.append(f"{prev}[{i + 1}:v]overlay=0:0:enable='between(t,{s:.4f},{e:.4f})'{nxt}")
                prev = nxt
            cmd += ["-filter_complex", ";".join(chain), "-map", "[vout]"]
        else:
            cmd += ["-map", "0:v:0"]

        if audio_idx is not None:
            cmd += ["-map", f"{audio_idx}:a:0", "-c:a", "aac", "-b:a", "192k", "-shortest"]
        else:
            cmd += ["-an"]

        cmd += [
            "-t", f"{total_dur:.6f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_path),
        ]
        model_progress("rendering", 0.82, "Encoding final_reel.mp4...")
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        if r.returncode:
            raise RuntimeError(f"FFmpeg final encode failed: {r.stderr.strip()[-300:]}")
        model_progress("done", 1.0, "Final reel ready!")
        return out_path
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


class RenderJobs:
    """Runs one Auto-Edit / Render Reel job at a time and tracks live status."""

    def __init__(self):
        self.lock = threading.RLock()
        self.state = None
        self.stop = threading.Event()

    def running(self):
        return bool(self.state and self.state["state"] == "running")

    def status(self, template_name=None):
        with self.lock:
            return dict(self.state) if self.state else None

    def cancel(self):
        self.stop.set()

    def start(self, folder, model_factory):
        folder = Path(folder).resolve()
        with self.lock:
            if self.running():
                raise ValueError("An auto-edit render is already running. Wait for it to finish or stop it.")
            self.stop = threading.Event()
            self.state = {
                "state": "running",
                "stage": "analyzing",
                "share": 0.0,
                "message": "Preparing media...",
                "logs": [],
                "template": folder.name,
                "error": None,
                "detail": "",
                "result": None,
                "started": time.time(),
            }
            threading.Thread(target=self._run, args=(folder, model_factory, self.stop), daemon=True).start()
            return dict(self.state)

    def _update(self, stage=None, share=None, message=None, log=None):
        with self.lock:
            if stage:
                self.state["stage"] = stage
            if share is not None:
                self.state["share"] = round(max(0.0, min(1.0, share)), 3)
            if message:
                self.state["message"] = message
            if log:
                self.state["logs"] = (self.state["logs"] + [log])[-30:]

    def _run(self, folder, model_factory, stop):
        def check_stop():
            if stop.is_set():
                raise InterruptedError("Stopped by user.")

        def log_fn(msg):
            self._update(message=msg, log=msg)

        try:
            plan = json.loads((folder / "plan.json").read_text("utf-8"))
            report = json.loads((folder / "report.json").read_text("utf-8"))
            mat_dir = folder / "user_material"
            files = [p for p in sorted(mat_dir.iterdir(), key=lambda x: x.name.lower()) if p.is_file() and p.suffix.lower() in MEDIA_EXTS] if mat_dir.is_dir() else []
            if not files:
                raise ValueError("Upload at least one photo or video to Your Material first.")

            # Stage 1: Analyze uploaded media (lightweight metadata + 1-2 thumbnails per file).
            self._update("analyzing", 0.0, f"Analyzing {len(files)} uploaded files...", f"Scanning {len(files)} media files...")
            clips = []
            for i, p in enumerate(files, 1):
                check_stop()
                self._update("analyzing", i / max(1, len(files)), f"Analyzing {i}/{len(files)}: {p.name}")
                try:
                    info = probe_media(p)
                    thumbs = extract_thumbnails(p, info, count=2)
                    clips.append({"index": len(clips) + 1, "name": p.name, "path": str(p), **info, "thumbs": thumbs})
                except Exception as e:
                    log_fn(f"Skipped {p.name}: {e}")
            if not clips:
                raise ValueError("None of the uploaded media files could be read.")
            log_fn(f"Ready: {len(clips)} usable clips.")

            # Stage 2: AI scene matching (batched thumbnails -> match_plan.json).
            check_stop()
            self._update("matching", 0.1, "Extracting reference scenes...")
            scenes = _build_scenes(plan, report, folder)
            raw_matches = match_scenes(scenes, clips, model_factory, log=log_fn)
            clip_map = {c["index"]: c for c in clips}
            plan_scenes = []
            for s, m in zip(scenes, raw_matches):
                c = clip_map[m["clip"]]
                plan_scenes.append({
                    "scene": s["scene"],
                    "start_frame": s["start_frame"],
                    "end_frame": s["end_frame"],
                    "start_s": s["start_s"],
                    "end_s": s["end_s"],
                    "duration_s": s["duration_s"],
                    "texts": s["texts"],
                    "clip_index": c["index"],
                    "clip_name": c["name"],
                    "clip_kind": c["kind"],
                    "clip_duration": c.get("duration"),
                    "reason": m.get("reason", ""),
                })
            match_plan = {
                "template": folder.name,
                "output_size": plan["output_size"],
                "fps": report["reel"]["fps"],
                "scenes": plan_scenes,
                "clips": [{"index": c["index"], "name": c["name"], "kind": c["kind"], "width": c["width"], "height": c["height"], "duration": c["duration"]} for c in clips],
                "created": time.time(),
            }
            (folder / "match_plan.json").write_text(json.dumps(match_plan, indent=2, ensure_ascii=False), "utf-8")
            log_fn("Saved match_plan.json.")

            # Stage 3: Fast local FFmpeg rendering -> final_reel.mp4.
            check_stop()
            def render_tick(stage, share, msg):
                check_stop()
                self._update(stage, share, msg, log=msg if stage == "done" or share in (0.65, 0.72, 0.82) else None)

            out_path = render_final_reel(folder, match_plan, render_tick)
            with self.lock:
                self.state.update(
                    state="done",
                    stage="done",
                    share=1.0,
                    message="Final reel ready!",
                    result=folder.name,
                    file=out_path.name,
                    seconds=round(time.time() - self.state["started"]),
                )
        except InterruptedError:
            with self.lock:
                self.state.update(state="stopped", message="Stopped.")
        except Exception as e:
            known = isinstance(e, (ValueError, RuntimeError, ai.AIError))
            with self.lock:
                self.state.update(
                    state="failed",
                    error=str(e) if known else "Could not render the final reel. Try again.",
                    detail=getattr(e, "detail", "") or ("" if known else traceback.format_exc()[-1500:]),
                    message="Failed",
                )
