"""Auto-Edit / Render Reel: universal overlay-preserving compositor, best-moment trimming, batched AI matching, and fast local FFmpeg rendering."""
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

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import ai, fonts, media, overlay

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
    """Extract 1-2 lightweight JPEG thumbnails from the best moments for AI matching."""
    if info["kind"] == "photo":
        return [_photo_thumb(path)]
    dur = info.get("duration") or 0.0
    best = overlay.pick_best_window(path, dur, min(2.0, max(0.5, dur * 0.4))) if dur >= 1.5 else 0.0
    points = [best + 0.3, min(dur * 0.85, best + dur * 0.35)] if count >= 2 and dur >= 2.5 else [best + dur * 0.15]
    thumbs = []
    for t in points:
        raw = _video_thumb(path, max(0.0, min(dur - 0.1, t)))
        if raw:
            thumbs.append(raw)
    if not thumbs:
        raw = _video_thumb(path, 0.0)
        if raw:
            thumbs.append(raw)
    return thumbs


def _build_scenes(plan, report, folder):
    """Build clean, classified scenes (removing fake 2-frame cuts & detecting slots/static intros)."""
    fps = Fraction(report["reel"]["fps"])
    frames = report["reel"]["frames"]
    raw_shots = report.get("shots") or [[0, frames]]
    cleaned = overlay.clean_shots(raw_shots, frames, fps)
    ref_video = Path(folder) / "media/original-reel.mp4"
    if ref_video.is_file():
        cleaned = overlay.split_long_shots(ref_video, cleaned, fps)
    overrides = overlay.load_shot_overrides(folder)
    classified = overlay.classify_shots(ref_video, cleaned, overrides) if ref_video.is_file() else [
        {"scene": i, "start_frame": a, "end_frame": b, "auto_mode": "BG_REPLACE", "mode": "BG_REPLACE", "slots": [], "color_stats": None, "moody": False}
        for i, (a, b) in enumerate(cleaned, 1)
    ]
    text_rows = report.get("text") or []
    scenes = []
    for c in classified:
        a, b = c["start_frame"], c["end_frame"]
        start_s = a / float(fps)
        end_s = b / float(fps)
        overlapping = [t["text"] for t in text_rows if t["start"] < b and t["end"] > a]
        ref_thumb = _video_thumb(ref_video, (start_s + end_s) / 2, max_side=320) if ref_video.is_file() else None
        scenes.append({
            **c,
            "start_s": round(start_s, 3),
            "end_s": round(end_s, 3),
            "duration_s": round(max(0.05, end_s - start_s), 3),
            "texts": overlapping,
            "ref_thumb": ref_thumb,
        })
    return scenes


def _fallback_match(scenes, clips, note):
    """Smart deterministic fallback when AI matching is unavailable or incomplete."""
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

    clip_lines = []
    for c in clips:
        info = summaries.get(c["index"], {})
        dur_txt = f"{c['duration']:.1f}s video" if c["kind"] == "video" else "photo"
        desc = info.get("summary") or c["name"]
        mood = f" | mood: {info['mood']}" if info.get("mood") else ""
        clip_lines.append(f"Clip {c['index']}: [{dur_txt}] {desc}{mood}")

    replaceable = [s for s in scenes if s.get("mode", "BG_REPLACE") != "KEEP_ORIGINAL"]
    scene_lines, ref_images = [], []
    for s in replaceable:
        ref_note = ""
        if s.get("ref_thumb") and len(ref_images) < 8:
            ref_images.append(s["ref_thumb"])
            ref_note = f" (ref image {len(ref_images)})"
        txt = f' | text: "{", ".join(s["texts"][:3])}"' if s["texts"] else ""
        mode_tag = f" [{s.get('mode', 'BG_REPLACE')}]"
        scene_lines.append(f"Scene {s['scene']}{mode_tag}: {s['start_s']:.2f}s–{s['end_s']:.2f}s ({s['duration_s']:.2f}s){ref_note}{txt}")

    if not replaceable:
        return _fallback_match(scenes, clips, "Original graphic kept")

    log(f"Matching {len(replaceable)} editable scenes to {len(clips)} user clips...")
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

    fallback = {m["scene"]: m for m in _fallback_match(scenes, clips, "Auto-filled locally")}
    return [by_scene.get(s["scene"], fallback[s["scene"]]) for s in scenes]


def _concat_line(path):
    escaped = str(Path(path).resolve().as_posix()).replace("'", "'\\''")
    return f"file '{escaped}'\n"


def _open_clip_reader(clip, start_s=0.0):
    """Return a fast frame reader function get_frame(i, total_n, fps) for either photo or video."""
    src = Path(clip["path"])
    if clip["kind"] == "photo":
        with Image.open(src) as im:
            rgb = np.asarray(ImageOps.exif_transpose(im).convert("RGB"))
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        return lambda i, n, fps: bgr, lambda: None

    cap = cv2.VideoCapture(str(src))
    v_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    v_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    start_f = max(0, int(round(float(start_s) * v_fps)))

    def get(i, n, out_fps):
        if v_frames <= 0:
            ok, f = cap.read()
            return f if ok else None
        out_dur = n / max(1.0, float(out_fps))
        avail_s = max(0.05, (v_frames - start_f) / max(1.0, v_fps))
        if avail_s < out_dur and (out_dur / avail_s) <= 1.5:
            # Smooth gentle slow-motion when clip is slightly shorter.
            src_idx = start_f + min(v_frames - start_f - 1, int(i * (v_fps / out_fps) * (avail_s / out_dur)))
        else:
            src_idx = start_f + int(i * (v_fps / out_fps)) % max(1, v_frames - start_f)
        cap.set(cv2.CAP_PROP_POS_FRAMES, src_idx)
        ok, f = cap.read()
        return f if ok else None

    return get, cap.release


def _render_raw_segment(frames_iter, fps_str, size, out_path):
    """Write BGR numpy frames straight into FFmpeg using fast libx264 veryfast."""
    w, h = size
    p = subprocess.Popen(
        [
            media.tool("ffmpeg"), "-y", "-v", "error", "-nostdin",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", fps_str, "-i", "-",
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-g", "30", "-movflags", "+faststart", str(out_path),
        ],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW,
    )
    try:
        for f in frames_iter:
            p.stdin.write(f.tobytes())
        p.stdin.close()
        err = p.stderr.read().decode("utf-8", "replace")
        if p.wait():
            raise RuntimeError(f"FFmpeg encode failed: {err.strip()[-250:]}")
    except Exception:
        p.kill()
        p.wait()
        raise


def _blend_rgba(bgr, rgba):
    """Alpha-composite an RGBA uint8 overlay over a BGR uint8 frame."""
    alpha = (rgba[..., 3:4].astype(np.float32) / 255.0)
    return (rgba[..., :3].astype(np.float32) * alpha + bgr.astype(np.float32) * (1.0 - alpha)).astype(np.uint8)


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


def _wrap_text(draw, text, font, max_width):
    """Word-wrap long captions cleanly so text never clips past the frame edges."""
    words = text.split()
    if not words:
        return [text]
    lines, cur = [], words[0]
    for word in words[1:]:
        trial = f"{cur} {word}"
        bbox = draw.textbbox((0, 0), trial, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines


def _make_caption_png(row, size, out_path):
    """Render one caption as a transparent PNG using Pillow with safe word-wrapping and shadow."""
    w, h = size
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    font_name = row.get("font")
    installed = fonts.installed()
    if font_name not in installed:
        font_name = fonts.choose(font_name or "", like="helvetica-bold")["used"]
    path, index, _ = installed[font_name]
    px_size = max(16, int(round(float(row.get("size") or 56))))
    max_width = int(w * 0.86)
    font = ImageFont.truetype(path, px_size, index=index)
    lines = _wrap_text(draw, row["text"], font, max_width)
    # If even wrapping creates > 4 lines, shrink font cleanly to fit.
    while len(lines) > 4 and px_size > 20:
        px_size = int(px_size * 0.85)
        font = ImageFont.truetype(path, px_size, index=index)
        lines = _wrap_text(draw, row["text"], font, max_width)
    color = (row.get("color") or "#FFFFFF").lstrip("#")
    if len(color) != 6:
        color = "FFFFFF"
    rgb = tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))
    y = float(row.get("y") or h / 2)
    stroke = max(1, px_size // 20)
    line_h = px_size * 1.22
    start_y = y - (len(lines) - 1) * line_h / 2
    for i, line in enumerate(lines):
        bbox = draw.textbbox((0, 0), line, font=font)
        lw = bbox[2] - bbox[0]
        raw_x = float(row.get("x") or (w - lw) / 2)
        if len(lines) > 1 or raw_x + lw > w * 0.95 or raw_x < w * 0.03:
            lx = (w - lw) / 2
        else:
            lx = raw_x
        ly = start_y + i * line_h
        draw.text((lx + 2, ly + 2), line, font=font, fill=(0, 0, 0, 185), anchor="ls", stroke_width=stroke, stroke_fill=(0, 0, 0, 185))
        draw.text((lx, ly), line, font=font, fill=(*rgb, 255), anchor="ls")
    im.save(out_path, format="PNG")


def _caption_covered_by_overlay(row, size, overlay_rgba):
    """Return True when a preserved RGBA overlay already contains pixel-exact text/UI at this caption's region."""
    if overlay_rgba is None:
        return False
    w, h = size
    x = int(max(0, min(w - 1, float(row.get("x") or w / 2))))
    y = int(max(0, min(h - 1, float(row.get("y") or h / 2))))
    sz = max(20, int(round(float(row.get("size") or 40))))
    x0, x1 = max(0, x - 20), min(w, x + max(120, sz * len(row.get("text") or "") // 2))
    y0, y1 = max(0, y - sz - 10), min(h, y + 18)
    if x1 <= x0 or y1 <= y0:
        return False
    alpha_hit = float((overlay_rgba[y0:y1, x0:x1, 3] > 140).mean())
    return alpha_hit > 0.035


def _render_segment(clip, duration_s, size, fps_str, out_path, tmp_dir, idx):
    """Legacy fast single-clip FFmpeg helper kept for unit tests."""
    w, h = size
    start_s = float(clip.get("start_s") or 0.0)
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps={fps_str},format=yuv420p"
    src = Path(clip["path"])
    cmd = [media.tool("ffmpeg"), "-y", "-v", "error", "-nostdin"]

    if clip["kind"] == "photo":
        fixed = tmp_dir / f"photo_{idx:03d}.png"
        with Image.open(src) as im:
            ImageOps.exif_transpose(im).convert("RGB").save(fixed, format="PNG")
        cmd += ["-loop", "1", "-t", f"{duration_s:.6f}", "-i", str(fixed), "-vf", vf]
    else:
        clip_dur = float(clip.get("duration") or 0.0)
        if start_s > 0 and clip_dur - start_s >= duration_s * 0.9:
            cmd += ["-ss", f"{start_s:.3f}"]
            clip_dur = clip_dur - start_s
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


def render_final_reel(folder, match_plan, model_progress=lambda stage, share, msg: None):
    """Assemble final_reel.mp4 preserving original overlays, slots, static intros, color grade, and fades."""
    folder = Path(folder).resolve()
    plan = json.loads((folder / "plan.json").read_text("utf-8"))
    report = json.loads((folder / "report.json").read_text("utf-8"))
    orig_video = folder / "media/original-reel.mp4"
    w, h = [int(v) // 2 * 2 for v in plan["output_size"]]
    fps_frac = Fraction(report["reel"]["fps"])
    fps_f = float(fps_frac)
    fps_str = str(fps_frac)
    total_dur = report["reel"]["frames"] / fps_f

    tmp_dir = folder / ".render_tmp"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        entries = match_plan["scenes"]
        bg_entries = [e for e in entries if e.get("mode", "BG_REPLACE") == "BG_REPLACE" and "start_frame" in e]
        has_frame_modes = any("mode" in e for e in entries) and orig_video.is_file()

        # Extract global + section-grouped pixel-exact RGBA overlays across BG_REPLACE shots!
        group_overlays = []
        scrim_rgba = None
        bar_band = None
        if has_frame_modes and len(bg_entries) >= 2:
            model_progress("rendering", 0.04, "Extracting original overlays (global & section-wise)...")
            raw_list = overlay.extract_grouped_overlays(orig_video, bg_entries, tmp_dir / "overlays")
            for raw_ov in raw_list:
                if raw_ov is not None and raw_ov.shape[2] == 4:
                    if raw_ov.shape[:2] != (h, w):
                        raw_ov = cv2.resize(raw_ov, (w, h), interpolation=cv2.INTER_AREA)
                    group_overlays.append(raw_ov)
            if group_overlays:
                scrim_rgba = overlay.compute_bottom_scrim(w, h, top_alpha=0.18, bottom_alpha=0.40)
                bar_band = overlay.find_progress_bar_rows(orig_video, bg_entries)

        # Track per-frame end-fade opacity from report["effects"] so fades-to/from-black stay exact.
        fade_map: dict[int, float] = {}
        for eff in report.get("effects") or []:
            keys = eff.get("keys") or []
            if len(keys) >= 2:
                xs = [k[0] for k in keys]
                ys = [float(k[1]) / 100.0 for k in keys]
                st_f, en_f = int(eff["start"]), int(eff["end"])
                for local_f in range(max(0, en_f - st_f)):
                    fade_map[st_f + local_f] = float(np.interp(local_f, xs, ys))

        seg_paths = []
        uncovered_captions = []
        orig_cap = cv2.VideoCapture(str(orig_video)) if has_frame_modes else None
        try:
            for idx, entry in enumerate(entries, 1):
                mode = entry.get("mode", "BG_REPLACE")
                seg_path = tmp_dir / f"seg_{idx:03d}.mp4"
                share = 0.08 + 0.62 * ((idx - 1) / max(1, len(entries)))

                if not has_frame_modes:
                    model_progress("rendering", share, f"Rendering scene {idx}/{len(entries)}: {entry['clip_name']}")
                    _render_segment(
                        {"path": folder / "user_material" / entry["clip_name"], "kind": entry["clip_kind"], "duration": entry.get("clip_duration"), "start_s": entry.get("start_s_trim", 0.0)},
                        entry["duration_s"], (w, h), fps_str, seg_path, tmp_dir, idx,
                    )
                    seg_paths.append(seg_path)
                    continue

                a, b = int(entry["start_frame"]), int(entry["end_frame"])
                n_frames = max(1, b - a)

                if mode == "KEEP_ORIGINAL":
                    model_progress("rendering", share, f"Scene {idx}/{len(entries)}: keeping original graphic/intro")
                    def keep_gen(start_f=a, count=n_frames):
                        orig_cap.set(cv2.CAP_PROP_POS_FRAMES, start_f)
                        for _ in range(count):
                            ok, f = orig_cap.read()
                            if not ok or f is None:
                                f = np.zeros((h, w, 3), np.uint8)
                            yield overlay.cover_crop(f, w, h, smart=False) if f.shape[:2] != (h, w) else f
                    _render_raw_segment(keep_gen(), fps_str, (w, h), seg_path)

                elif mode == "SLOT_REPLACE" and entry.get("slots"):
                    slots = entry["slots"]
                    slot_clip_names = entry.get("slot_clips") or [entry["clip_name"]] * len(slots)
                    model_progress("rendering", share, f"Scene {idx}/{len(entries)}: filling {len(slots)} template slot(s)")
                    readers, closers = [], []
                    for s_i, cname in enumerate(slot_clip_names):
                        cmeta = next((c for c in match_plan.get("clips") or [] if c["name"] == cname), None)
                        ckind = cmeta["kind"] if cmeta else ("photo" if Path(cname).suffix.lower() in PHOTO_EXTS else "video")
                        st_s = (entry.get("slot_starts") or [0.0] * len(slots))[s_i]
                        rd, cl = _open_clip_reader({"path": folder / "user_material" / cname, "kind": ckind}, st_s)
                        readers.append(rd)
                        closers.append(cl)
                    slot_ov = overlay.best_overlay_for_shot(orig_video, a, b, group_overlays)
                    try:
                        def slot_gen(start_f=a, count=n_frames, sl=slots, rds=readers, ov_img=slot_ov):
                            orig_cap.set(cv2.CAP_PROP_POS_FRAMES, start_f)
                            for i in range(count):
                                ok, of = orig_cap.read()
                                if not ok or of is None:
                                    of = np.zeros((h, w, 3), np.uint8)
                                if of.shape[:2] != (h, w):
                                    of = overlay.cover_crop(of, w, h, smart=False)
                                user_frames = [rd(i, count, fps_f) for rd in rds]
                                frame = overlay.composite_into_slots(of, user_frames, sl)
                                if ov_img is not None:
                                    frame = _blend_rgba(frame, ov_img)
                                yield frame
                        _render_raw_segment(slot_gen(), fps_str, (w, h), seg_path)
                    finally:
                        for cl in closers:
                            cl()

                else:
                    # BG_REPLACE: best-moment clip + LAB grade + best group overlay + flash/light-leak blend + fade!
                    chosen_ov = overlay.best_overlay_for_shot(orig_video, a, b, group_overlays)
                    use_ov = chosen_ov is not None
                    # Queue non-covered single-shot captions (lyric/quote reels!) without double-drawing HUD text.
                    for row in report.get("text") or []:
                        if row["start"] < b and row["end"] > a:
                            if not _caption_covered_by_overlay(row, (w, h), chosen_ov):
                                uncovered_captions.append({**row, "start": max(a, row["start"]), "end": min(b, row["end"])})
                    model_progress("rendering", share, f"Scene {idx}/{len(entries)}: {entry['clip_name']}" + (" (overlay preserved)" if use_ov else ""))
                    rd, cl = _open_clip_reader(
                        {"path": folder / "user_material" / entry["clip_name"], "kind": entry["clip_kind"]},
                        entry.get("start_s_trim", 0.0),
                    )
                    cstats = entry.get("color_stats")
                    base_luma = entry.get("median_luma")
                    try:
                        def bg_gen(start_f=a, count=n_frames, r_fn=rd, stats=cstats, ov_img=chosen_ov, b_band=bar_band, bl=base_luma):
                            orig_cap.set(cv2.CAP_PROP_POS_FRAMES, start_f)
                            for i in range(count):
                                uf = r_fn(i, count, fps_f)
                                if uf is None:
                                    uf = np.zeros((h, w, 3), np.uint8)
                                frame = overlay.cover_crop(uf, w, h, smart=True)
                                if stats:
                                    frame = overlay.apply_color_grade(frame, stats, strength=0.35)
                                ok, of = orig_cap.read()
                                if ok and of is not None:
                                    if of.shape[:2] != (h, w):
                                        of = overlay.cover_crop(of, w, h, smart=False)
                                    # Preserve bright white/warm flash spikes & light leaks dynamically!
                                    frame = overlay.blend_flash_from_original(frame, of, bl)
                                if ov_img is not None:
                                    frame = _blend_rgba(frame, scrim_rgba)
                                    frame = _blend_rgba(frame, ov_img)
                                    if b_band and ok and of is not None:
                                        y0, y1 = b_band
                                        strip = of[y0:y1]
                                        shsv = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
                                        acc = (shsv[..., 1] > 110) & (shsv[..., 2] > 90)
                                        frame[y0:y1][acc] = strip[acc]
                                fade_a = fade_map.get(start_f + i, 0.0)
                                if fade_a > 0.01:
                                    frame = (frame.astype(np.float32) * (1.0 - min(1.0, fade_a))).astype(np.uint8)
                                yield frame
                        _render_raw_segment(bg_gen(), fps_str, (w, h), seg_path)
                    finally:
                        cl()

                seg_paths.append(seg_path)
        finally:
            if orig_cap is not None:
                orig_cap.release()

        concat_file = tmp_dir / "concat.txt"
        concat_file.write_text("".join(_concat_line(p) for p in seg_paths), "utf-8")
        joined = tmp_dir / "joined.mp4"
        model_progress("rendering", 0.74, "Joining scenes...")
        r = subprocess.run(
            [media.tool("ffmpeg"), "-y", "-v", "error", "-nostdin", "-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", str(joined)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
        )
        if r.returncode:
            raise RuntimeError(f"FFmpeg concat failed: {r.stderr.strip()[-250:]}")

        # Draw wrapped Pillow captions ONLY for captions not already preserved inside a pixel-exact RGBA overlay!
        overlays = []
        cap_rows = (report.get("text") or []) if not has_frame_modes else uncovered_captions
        if cap_rows:
            model_progress("rendering", 0.80, f"Adding {len(cap_rows)} wrapped text caption(s)...")
            for i, row in enumerate(cap_rows):
                png = tmp_dir / f"cap_{i:03d}.png"
                try:
                    _make_caption_png(row, (w, h), png)
                    overlays.append((png, row["start"] / fps_f, row["end"] / fps_f))
                except Exception:
                    continue

        audio_path = _find_audio(folder)
        out_path = folder / "final_reel.mp4"
        cmd = [media.tool("ffmpeg"), "-y", "-v", "error", "-nostdin", "-i", str(joined)]
        for png, _, _ in overlays:
            cmd += ["-i", str(png)]
        audio_idx = 1 + len(overlays) if audio_path else None
        if audio_path:
            cmd += ["-i", str(audio_path)]

        if overlays:
            chain, prev = [], "[0:v]"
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
        model_progress("rendering", 0.86, "Encoding final_reel.mp4...")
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

            check_stop()
            self._update("matching", 0.1, "Cleaning cuts & classifying shots (Keep / Slot / BG)...")
            scenes = _build_scenes(plan, report, folder)
            kept = sum(1 for s in scenes if s["mode"] == "KEEP_ORIGINAL")
            slotted = sum(1 for s in scenes if s["mode"] == "SLOT_REPLACE")
            bgs = sum(1 for s in scenes if s["mode"] == "BG_REPLACE")
            log_fn(f"Detected {len(scenes)} clean scenes ({kept} keep-original, {slotted} slot-replace, {bgs} bg-replace).")

            raw_matches = match_scenes(scenes, clips, model_factory, log=log_fn)
            clip_map = {c["index"]: c for c in clips}
            used_starts: dict[str, list[float]] = {}
            plan_scenes = []
            for s, m in zip(scenes, raw_matches):
                c = clip_map[m["clip"]]
                # Pick sharpest, best-exposed moment inside the video (avoiding blurry/0s frames & repeat offsets).
                start_trim = 0.0
                if c["kind"] == "video" and s["mode"] != "KEEP_ORIGINAL":
                    start_trim = overlay.pick_best_window(c["path"], c.get("duration") or 0.0, s["duration_s"], used_starts.get(c["name"], ()))
                    used_starts.setdefault(c["name"], []).append(start_trim)
                # For multi-slot screens (e.g. 4 profile cards), assign distinct user clips to each slot.
                slot_clips, slot_starts = [], []
                if s["mode"] == "SLOT_REPLACE" and s.get("slots"):
                    for sl_i in range(len(s["slots"])):
                        pick = clips[(m["clip"] - 1 + sl_i) % len(clips)]
                        slot_clips.append(pick["name"])
                        st = overlay.pick_best_window(pick["path"], pick.get("duration") or 0.0, s["duration_s"], used_starts.get(pick["name"], ())) if pick["kind"] == "video" else 0.0
                        slot_starts.append(st)
                        if pick["kind"] == "video":
                            used_starts.setdefault(pick["name"], []).append(st)
                plan_scenes.append({
                    "scene": s["scene"],
                    "start_frame": s["start_frame"],
                    "end_frame": s["end_frame"],
                    "start_s": s["start_s"],
                    "end_s": s["end_s"],
                    "duration_s": s["duration_s"],
                    "mode": s["mode"],
                    "auto_mode": s["auto_mode"],
                    "slots": s["slots"],
                    "slot_clips": slot_clips,
                    "slot_starts": slot_starts,
                    "color_stats": s.get("color_stats"),
                    "median_luma": s.get("median_luma"),
                    "texts": s["texts"],
                    "clip_index": c["index"],
                    "clip_name": c["name"],
                    "clip_kind": c["kind"],
                    "clip_duration": c.get("duration"),
                    "start_s_trim": start_trim,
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

            check_stop()
            def render_tick(stage, share, msg):
                check_stop()
                self._update(stage, share, msg, log=msg if stage == "done" or share in (0.04, 0.74, 0.86) else None)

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
