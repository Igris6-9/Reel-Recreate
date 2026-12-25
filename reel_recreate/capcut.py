"""Exports a finished template as a CapCut Desktop draft and registers it in CapCut's project list."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from fractions import Fraction
from pathlib import Path

WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MICROS = 1_000_000
PLATFORM = {
    "app_id": 359289,
    "app_source": "cc",
    "app_version": "5.9.0",
    "os": "mac" if MAC else "windows",
}


def uid():
    return str(uuid.uuid4()).upper()


def drafts_folder():
    """Default CapCut Desktop drafts directory, or None when unsupported/missing."""
    if WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        return base / "CapCut/User Data/Projects/com.lveditor.draft"
    if MAC:
        return Path.home() / "Movies/CapCut/User Data/Projects/com.lveditor.draft"
    return None


def find_capcut():
    """Path to the installed CapCut Desktop executable/app, or None."""
    if WINDOWS:
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "CapCut/Apps/CapCut.exe",
            Path(os.environ.get("ProgramFiles", "")) / "CapCut/CapCut.exe",
            Path(os.environ.get("ProgramW6432", "")) / "CapCut/CapCut.exe",
        ]
        return next((p for p in candidates if str(p) and p.is_file()), None)
    if MAC:
        app = Path("/Applications/CapCut.app")
        return app if app.is_dir() else None
    return None


def running():
    """True when CapCut Desktop is currently open."""
    if WINDOWS:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq CapCut.exe", "/NH"], capture_output=True, text=True, creationflags=NO_WINDOW)
        return "CapCut.exe" in r.stdout
    if MAC:
        return subprocess.run(["pgrep", "-x", "CapCut"], capture_output=True).returncode == 0
    return False


def to_us(frame, fps):
    return round(frame * MICROS / float(fps))


def hex_rgb(color):
    raw = (color or "#FFFFFF").lstrip("#")
    if len(raw) != 6:
        raw = "FFFFFF"
    try:
        return [round(int(raw[i:i + 2], 16) / 255, 6) for i in (0, 2, 4)]
    except ValueError:
        return [1.0, 1.0, 1.0]


def free_folder(root, name):
    for n in range(1, 1000):
        out = root / (name if n == 1 else f"{name} {n}")
        if not out.exists():
            return out
    raise RuntimeError("Too many CapCut drafts with this name.")


def _empty_materials():
    return {
        "ai_translates": [],
        "audio_balances": [],
        "audio_effects": [],
        "audio_fades": [],
        "audio_track_indexes": [],
        "audios": [],
        "beats": [],
        "canvases": [],
        "chromas": [],
        "color_curves": [],
        "digital_humans": [],
        "drafts": [],
        "effects": [],
        "flowers": [],
        "green_screens": [],
        "handwrites": [],
        "hsl": [],
        "images": [],
        "log_color_wheels": [],
        "loudnesses": [],
        "manual_deformations": [],
        "masks": [],
        "material_animations": [],
        "material_colors": [],
        "multi_language_refs": [],
        "placeholders": [],
        "plugin_effects": [],
        "primary_color_wheels": [],
        "realtime_denoises": [],
        "shapes": [],
        "smart_crops": [],
        "smart_relights": [],
        "sound_channel_mappings": [],
        "speeds": [],
        "stickers": [],
        "tail_leaders": [],
        "text_templates": [],
        "texts": [],
        "time_marks": [],
        "transitions": [],
        "video_effects": [],
        "video_trackings": [],
        "videos": [],
        "vocal_beautifys": [],
        "vocal_separations": [],
    }


def _track(kind, flag=0):
    return {"attribute": 0, "flag": flag, "id": uid(), "is_default_name": True, "name": "", "segments": [], "type": kind}


def _base_segment(material_id, target_start, target_dur, source_start, source_dur, extra_refs, render_index=0, volume=1.0, transform=(0.0, 0.0)):
    return {
        "caption_info": None,
        "cartoon": False,
        "clip": {
            "alpha": 1.0,
            "flip": {"horizontal": False, "vertical": False},
            "rotation": 0.0,
            "scale": {"x": 1.0, "y": 1.0},
            "transform": {"x": round(transform[0], 6), "y": round(transform[1], 6)},
        },
        "common_keyframes": [],
        "enable_adjust": True,
        "enable_color_correct_adjust": False,
        "enable_color_curves": True,
        "enable_color_match_adjust": False,
        "enable_color_wheels": True,
        "enable_lut": True,
        "enable_smart_color_adjust": False,
        "extra_material_refs": list(extra_refs),
        "group_id": "",
        "hdr_settings": {"intensity": 1.0, "mode": 1, "nits": 1000},
        "id": uid(),
        "intensifies_audio": False,
        "is_placeholder": False,
        "is_tone_modify": False,
        "keyframe_refs": [],
        "last_nonzero_volume": 1.0,
        "material_id": material_id,
        "render_index": render_index,
        "responsive_layout": {"enable": False, "horizontal_pos_layout": 0, "size_layout": 0, "target_follow": "", "vertical_pos_layout": 0},
        "reverse": False,
        "source_timerange": {"duration": source_dur, "start": source_start},
        "speed": 1.0,
        "target_timerange": {"duration": target_dur, "start": target_start},
        "template_id": "",
        "template_scene": "default",
        "track_attribute": 0,
        "track_render_index": 0,
        "uniform_scale": {"on": True, "value": 1.0},
        "visible": True,
        "volume": volume,
    }


def _add_extras(materials, with_canvas=True):
    speed_id, chan_id, vocal_id = uid(), uid(), uid()
    materials["speeds"].append({"curve_speed": None, "id": speed_id, "mode": 0, "speed": 1.0, "type": "speed"})
    materials["sound_channel_mappings"].append({"audio_channel_mapping": 0, "id": chan_id, "is_config_open": False, "type": ""})
    materials["vocal_separations"].append({"choice": 0, "id": vocal_id, "production_path": "", "time_range": None, "type": "vocal_separation"})
    refs = [speed_id, chan_id, vocal_id]
    if with_canvas:
        canvas_id = uid()
        materials["canvases"].append({
            "album_image": "",
            "blur": 0.0,
            "color": "",
            "id": canvas_id,
            "image": "",
            "image_id": "",
            "image_name": "",
            "source_platform": 0,
            "team_id": "",
            "type": "canvas_color",
        })
        refs.insert(1, canvas_id)
    return refs


def _video_material(mat_id, path, duration_us, width, height, kind="video"):
    return {
        "aigc_type": "none",
        "audio_fade": None,
        "cartoon_path": "",
        "category_id": "",
        "category_name": "local",
        "check_flag": 63487,
        "crop": {"lower_left_x": 0.0, "lower_left_y": 1.0, "lower_right_x": 1.0, "lower_right_y": 1.0,
                 "upper_left_x": 0.0, "upper_left_y": 0.0, "upper_right_x": 1.0, "upper_right_y": 0.0},
        "crop_ratio": "free",
        "crop_scale": 1.0,
        "duration": duration_us,
        "extra_type_option": 0,
        "formula_id": "",
        "freeze": None,
        "has_audio": False,
        "height": height,
        "id": mat_id,
        "intensifies_audio_path": "",
        "intensifies_path": "",
        "is_ai_generate_content": False,
        "is_copyright": False,
        "is_text_edit_overdub": False,
        "is_unified_beauty_mode": False,
        "local_id": "",
        "local_material_id": "",
        "material_id": "",
        "material_name": path.name,
        "material_url": "",
        "matting": {"flag": 0, "has_use_quick_brush": False, "has_use_quick_eraser": False, "interactiveTime": [], "path": "", "strokes": []},
        "media_path": "",
        "object_locked": None,
        "origin_material_id": "",
        "path": path.resolve().as_posix(),
        "picture_from": "none",
        "picture_set_category_id": "",
        "picture_set_category_name": "",
        "request_id": "",
        "reverse_intensifies_path": "",
        "reverse_path": "",
        "smart_motion": None,
        "source": 0,
        "source_platform": 0,
        "stable": {"matrix_path": "", "stable_level": 0, "time_range": {"duration": 0, "start": 0}},
        "team_id": "",
        "type": kind,
        "video_algorithm": {"algorithms": [], "deflicker": None, "motion_blur_config": None, "noise_reduction": None, "path": "", "quality_enhance": None, "time_range": None},
        "width": width,
    }


def _audio_material(mat_id, path, duration_us):
    return {
        "app_id": 0,
        "category_id": "",
        "category_name": "local",
        "check_flag": 1,
        "duration": duration_us,
        "effect_id": "",
        "formula_id": "",
        "id": mat_id,
        "intensifies_path": "",
        "is_ai_clone_tone": False,
        "is_ugc": False,
        "local_material_id": mat_id,
        "music_id": "",
        "name": path.name,
        "path": path.resolve().as_posix(),
        "query": "",
        "request_id": "",
        "resource_id": "",
        "search_id": "",
        "source_from": "",
        "source_platform": 0,
        "team_id": "",
        "text_id": "",
        "tone_category_id": "",
        "tone_category_name": "",
        "tone_effect_id": "",
        "tone_effect_name": "",
        "tone_platform": "",
        "tone_second_category_id": "",
        "tone_second_category_name": "",
        "tone_speaker": "",
        "tone_type": "",
        "type": "extract_music",
        "video_id": "",
        "wave_points": [],
    }


def _text_material(mat_id, row, output_h):
    text = row["text"]
    color = row.get("color", "#FFFFFF")
    rgb = hex_rgb(color)
    # Approximate CapCut's resolution-relative font scale from the fitted pixel size.
    size = round(max(2.0, min(40.0, row["size"] / max(1, output_h) * 150)), 2)
    style_doc = {
        "text": text,
        "styles": [{
            "fill": {"alpha": 1.0, "content": {"render_type": "solid", "solid": {"alpha": 1.0, "color": rgb}}},
            "font": {"id": "", "path": ""},
            "range": [0, len(text)],
            "size": size,
            "useLetterColor": True,
        }],
    }
    return {
        "alignment": 1,
        "background_alpha": 1.0,
        "background_color": "",
        "background_fill": "",
        "background_height": 0.14,
        "background_horizontal_offset": 0.0,
        "background_round_radius": 0.0,
        "background_style": 0,
        "background_vertical_offset": 0.0,
        "background_width": 0.14,
        "bold_width": 0.0,
        "border_alpha": 1.0,
        "border_color": "",
        "border_width": 0.08,
        "check_flag": 7,
        "combo_info": {"text_templates": []},
        "content": json.dumps(style_doc, ensure_ascii=False),
        "font_category_id": "",
        "font_category_name": "",
        "font_id": "",
        "font_name": "",
        "font_path": "",
        "font_resource_id": "",
        "font_size": size,
        "font_source_platform": 0,
        "font_team_id": "",
        "font_title": row.get("wanted_font") or row.get("font") or "none",
        "font_url": "",
        "fonts": [],
        "global_alpha": 1.0,
        "group_id": "",
        "has_shadow": False,
        "id": mat_id,
        "initial_scale": 1.0,
        "inner_padding": -1.0,
        "is_rich_text": False,
        "italic_degree": 0,
        "ktv_color": "",
        "language": "",
        "layer_weight": 1,
        "letter_spacing": round(float(row.get("tracking", 0.0)), 4),
        "line_feed": 1,
        "line_max_width": 0.82,
        "line_spacing": 0.02,
        "multi_language_current": "none",
        "name": text,
        "original_size": [],
        "preset_category": "",
        "preset_category_id": "",
        "preset_has_set_alignment": False,
        "preset_id": "",
        "preset_index": 0,
        "preset_name": "",
        "recognize_task_id": "",
        "recognize_text": "",
        "recognize_type": 0,
        "relevance_segment": [],
        "shadow_alpha": 0.9,
        "shadow_angle": -45.0,
        "shadow_color": "",
        "shadow_distance": 5.0,
        "shadow_point": {"x": 0.6363961030678928, "y": -0.6363961030678928},
        "shadow_smoothing": 0.45,
        "shape_clip_x": False,
        "shape_clip_y": False,
        "source_from": "",
        "style_name": "",
        "sub_type": 0,
        "subtitle_keywords": None,
        "subtitle_template_original_fontsize": 0.0,
        "text_alpha": 1.0,
        "text_color": color if len(color) == 7 else "#FFFFFF",
        "text_curve": None,
        "text_preset_resource_id": "",
        "text_size": 30,
        "text_to_audio_ids": [],
        "tts_auto_update": False,
        "type": "text",
        "typesetting": 0,
        "underline": False,
        "underline_offset": 0.22,
        "underline_width": 0.05,
        "use_effect_default_color": True,
        "words": {"end_time": [], "start_time": [], "text": []},
    }


def _fade_keyframes(keys, fps):
    if len(keys) < 2:
        return []
    return [{
        "id": uid(),
        "keyframe_list": [{
            "curveType": "Line",
            "graphID": "",
            "id": uid(),
            "left_control": {"x": 0.0, "y": 0.0},
            "right_control": {"x": 0.0, "y": 0.0},
            "time_offset": to_us(frame, fps),
            "values": [round(float(opacity) / 100, 4)],
        } for frame, opacity in keys],
        "material_id": "",
        "property_type": "KFTypeAlpha",
    }]


def _text_transform(plan, report, index, row):
    w, h = plan["output_size"]
    boxes = plan.get("text") or []
    if index < len(boxes) and boxes[index].get("box"):
        rw, rh = report["reel"]["width"], report["reel"]["height"]
        x0, y0, x1, y1 = boxes[index]["box"]
        cx = (x0 + x1) / 2 / max(1, rw)
        cy = (y0 + y1) / 2 / max(1, rh)
    else:
        cx = row["x"] / max(1, w)
        cy = (row["y"] - row["size"] / 2) / max(1, h)
    return max(-1.0, min(1.0, cx * 2 - 1)), max(-1.0, min(1.0, 1 - cy * 2))


def write_draft(plan, report, folder, out, name=None, draft_root=None):
    """Build a CapCut Desktop draft directory from a completed Reel Recreate template folder."""
    folder, out = Path(folder).resolve(), Path(out).resolve()
    media_dir = folder / "media"
    guide = media_dir / "guide-without-text.mp4"
    sound = media_dir / "original-sound.wav"
    fade_png = media_dir / "fade.png"
    cover_src = media_dir / "cover.jpg"
    if not guide.is_file():
        raise ValueError("Template video media/guide-without-text.mp4 is missing.")

    fps = Fraction(report["reel"]["fps"])
    frames = report["reel"]["frames"]
    duration_us = to_us(frames, fps)
    w, h = plan["output_size"]
    draft_id = uid()
    draft_name = name or plan.get("name") or folder.name
    now_us = int(time.time() * MICROS)
    now_s = int(now_us // MICROS)

    materials = _empty_materials()
    tracks = []
    meta_videos, meta_audios = [], []

    # 1. Main video track: each shot is a separate segment referencing the clean guide video.
    video_mat_id = uid()
    materials["videos"].append(_video_material(video_mat_id, guide, duration_us, w, h, "video"))
    meta_videos.append({"extra_info": guide.name, "file_Path": guide.resolve().as_posix(), "height": h, "id": uid(),
                        "metetype": "video", "roughcut_time_range": {"duration": duration_us, "start": 0}, "sub_time_range": {"duration": -1, "start": -1}, "type": 0, "width": w})
    video_track = _track("video")
    for a, b in report["shots"]:
        start_us = to_us(a, fps)
        dur_us = max(1, to_us(b, fps) - start_us)
        refs = _add_extras(materials, with_canvas=True)
        video_track["segments"].append(_base_segment(video_mat_id, start_us, dur_us, start_us, dur_us, refs, render_index=0, volume=0.0))
    tracks.append(video_track)

    # 2. Optional fade-from/to-black overlay track.
    effects = report.get("effects") or []
    if effects and fade_png.is_file():
        fade_mat_id = uid()
        materials["videos"].append(_video_material(fade_mat_id, fade_png, duration_us, w, h, "photo"))
        meta_videos.append({"extra_info": fade_png.name, "file_Path": fade_png.resolve().as_posix(), "height": h, "id": uid(),
                            "metetype": "photo", "roughcut_time_range": {"duration": duration_us, "start": 0}, "sub_time_range": {"duration": -1, "start": -1}, "type": 0, "width": w})
        fade_track = _track("video", flag=2)
        for e in effects:
            start_us = to_us(e["start"], fps)
            dur_us = max(1, to_us(e["end"], fps) - start_us)
            refs = _add_extras(materials, with_canvas=True)
            seg = _base_segment(fade_mat_id, start_us, dur_us, 0, dur_us, refs, render_index=1, volume=0.0)
            seg["common_keyframes"] = _fade_keyframes(e.get("keys") or [], fps)
            fade_track["segments"].append(seg)
        tracks.append(fade_track)

    # 3. Editable text tracks (pack overlapping clips onto separate lanes so none collide).
    text_lanes: list[tuple[int, dict]] = []
    for i, row in enumerate(report.get("text") or []):
        start_us = to_us(row["start"], fps)
        end_us = to_us(row["end"], fps)
        dur_us = max(1, end_us - start_us)
        text_mat_id = uid()
        materials["texts"].append(_text_material(text_mat_id, row, h))
        speed_id = uid()
        materials["speeds"].append({"curve_speed": None, "id": speed_id, "mode": 0, "speed": 1.0, "type": "speed"})
        tx, ty = _text_transform(plan, report, i, row)
        seg = _base_segment(text_mat_id, start_us, dur_us, 0, dur_us, [speed_id], render_index=14000, volume=1.0, transform=(tx, ty))
        lane = next((idx for idx, (last_end, _) in enumerate(text_lanes) if last_end <= start_us), None)
        if lane is None:
            track = _track("text")
            text_lanes.append((end_us, track))
            lane = len(text_lanes) - 1
        else:
            _, track = text_lanes[lane]
            text_lanes[lane] = (end_us, track)
        track["segments"].append(seg)
    tracks.extend(track for _, track in text_lanes)

    # 4. Original soundtrack audio track.
    if report["reel"].get("audio") and sound.is_file():
        audio_mat_id = uid()
        materials["audios"].append(_audio_material(audio_mat_id, sound, duration_us))
        meta_audios.append({"extra_info": sound.name, "file_Path": sound.resolve().as_posix(), "height": 0, "id": uid(),
                            "metetype": "music", "roughcut_time_range": {"duration": duration_us, "start": 0}, "sub_time_range": {"duration": -1, "start": -1}, "type": 1, "width": 0})
        audio_track = _track("audio")
        refs = _add_extras(materials, with_canvas=False)
        audio_track["segments"].append(_base_segment(audio_mat_id, 0, duration_us, 0, duration_us, refs, render_index=0, volume=1.0))
        tracks.append(audio_track)

    content = {
        "canvas_config": {"height": h, "ratio": "original", "width": w},
        "color_space": 0,
        "config": {
            "adjust_max_index": 1,
            "attachment_info": [],
            "combination_max_index": 1,
            "export_range": None,
            "extract_audio_last_index": 1,
            "lyrics_recognition_id": "",
            "lyrics_sync": True,
            "lyrics_taskinfo": [],
            "maintrack_adsorb": True,
            "material_save_mode": 0,
            "multi_language_current": "none",
            "multi_language_list": [],
            "multi_language_main": "none",
            "multi_language_mode": "none",
            "original_sound_last_index": 1,
            "record_audio_last_index": 1,
            "sticker_max_index": 1,
            "subtitle_keywords_config": None,
            "subtitle_recognition_id": "",
            "subtitle_sync": True,
            "subtitle_taskinfo": [],
            "system_font_list": [],
            "video_mute": False,
            "zoom_info_params": None,
        },
        "cover": None,
        "create_time": now_s,
        "duration": duration_us,
        "extra_info": None,
        "fps": round(float(fps), 3),
        "free_render_index_mode_on": False,
        "group_container": None,
        "id": draft_id,
        "keyframe_graph_list": [],
        "keyframes": {"adjusts": [], "audios": [], "effects": [], "filters": [], "handwrites": [], "stickers": [], "texts": [], "videos": []},
        "last_modified_platform": PLATFORM,
        "materials": materials,
        "mutable_config": None,
        "name": draft_name,
        "new_version": "110.0.0",
        "platform": PLATFORM,
        "relationships": [],
        "render_index_track_mode_on": True,
        "retouch_cover": None,
        "source": "default",
        "static_cover_image_path": "",
        "tracks": tracks,
        "update_time": now_s,
        "version": 360000,
    }

    root_path = Path(draft_root).resolve().as_posix() if draft_root else out.parent.as_posix()
    meta = {
        "cloud_package_completed_time": "",
        "draft_cloud_capcut_purchase_info": "",
        "draft_cloud_last_action_download": False,
        "draft_cloud_materials": [],
        "draft_cloud_purchase_info": "",
        "draft_cloud_template_id": "",
        "draft_cloud_tutorial_info": "",
        "draft_cloud_videocut_purchase_info": "",
        "draft_cover": "draft_cover.jpg" if cover_src.is_file() else "",
        "draft_deeplink_url": "",
        "draft_enterprise_info": {"draft_enterprise_extra": "", "draft_enterprise_id": "", "draft_enterprise_name": "", "enterprise_material": []},
        "draft_fold_path": out.as_posix(),
        "draft_id": draft_id,
        "draft_is_ai_packaging_used": False,
        "draft_is_ai_shorts": False,
        "draft_is_ai_translate": False,
        "draft_is_article_video_draft": False,
        "draft_is_from_deeplink": "false",
        "draft_is_invisible": False,
        "draft_materials": [
            {"type": 0, "value": meta_videos},
            {"type": 1, "value": meta_audios},
            {"type": 2, "value": []},
            {"type": 3, "value": []},
            {"type": 6, "value": []},
            {"type": 7, "value": []},
            {"type": 8, "value": []},
        ],
        "draft_materials_copied_info": [],
        "draft_name": out.name,
        "draft_new_version": "",
        "draft_removable_storage_device": "",
        "draft_root_path": root_path,
        "draft_segment_extra_info": [],
        "draft_timeline_materials_size_": guide.stat().st_size + (sound.stat().st_size if sound.is_file() else 0),
        "draft_type": "",
        "tm_draft_cloud_completed": "",
        "tm_draft_cloud_modified": 0,
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_draft_removed": 0,
        "tm_duration": duration_us,
    }

    out.mkdir(parents=True, exist_ok=True)
    text_content = json.dumps(content, ensure_ascii=False, indent=2)
    (out / "draft_content.json").write_text(text_content, "utf-8")
    if MAC:
        (out / "draft_info.json").write_text(text_content, "utf-8")
    (out / "draft_meta_info.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    cover_out = out / "draft_cover.jpg"
    if cover_src.is_file():
        shutil.copy2(cover_src, cover_out)
    return {"id": draft_id, "name": out.name, "path": out, "duration": duration_us, "cover": cover_out if cover_out.is_file() else None, "time": now_us}


def register_draft(draft_root, info):
    """Add or refresh this draft at the top of CapCut's root_meta_info.json without losing existing drafts."""
    draft_root = Path(draft_root).resolve()
    registry = draft_root / "root_meta_info.json"
    try:
        data = json.loads(registry.read_text("utf-8"))
    except (OSError, ValueError):
        data = {"all_draft_store": [], "draft_ids": 0, "root_path": draft_root.as_posix()}

    fold_path = info["path"].resolve().as_posix()
    json_file = str(info["path"].resolve() / "draft_content.json")
    entry = {
        "cloud_draft_cover": False,
        "cloud_draft_sync": False,
        "draft_cloud_last_action_download": False,
        "draft_cloud_purchase_info": "",
        "draft_cloud_template_id": "",
        "draft_cloud_tutorial_info": "",
        "draft_cloud_videocut_purchase_info": "",
        "draft_cover": info["cover"].resolve().as_posix() if info["cover"] else "",
        "draft_fold_path": fold_path,
        "draft_id": info["id"],
        "draft_is_ai_shorts": False,
        "draft_is_cloud_temp_draft": False,
        "draft_is_infinite_canvas_draft": False,
        "draft_is_invisible": False,
        "draft_is_pippit_draft": False,
        "draft_is_web_article_video": False,
        "draft_json_file": json_file,
        "draft_name": info["name"],
        "draft_new_version": "",
        "draft_root_path": draft_root.as_posix(),
        "draft_timeline_materials_size": 0,
        "draft_type": "",
        "draft_web_article_video_enter_from": "",
        "pippit_avatar_url": "",
        "pippit_extra_info": "",
        "pippit_id": "",
        "pippit_user_name": "",
        "streaming_edit_draft_ready": True,
        "tm_draft_cloud_completed": "",
        "tm_draft_cloud_entry_id": -1,
        "tm_draft_cloud_modified": 0,
        "tm_draft_cloud_parent_entry_id": -1,
        "tm_draft_cloud_space_id": -1,
        "tm_draft_cloud_user_id": -1,
        "tm_draft_create": info["time"],
        "tm_draft_modified": info["time"],
        "tm_draft_removed": 0,
        "tm_duration": info["duration"],
    }
    store = [item for item in data.get("all_draft_store", []) if item.get("draft_fold_path") != fold_path and item.get("draft_id") != info["id"]]
    store.insert(0, entry)
    data["all_draft_store"] = store
    data["draft_ids"] = max(int(data.get("draft_ids") or 0) + 1, len(store))
    data["root_path"] = draft_root.as_posix()

    part = registry.with_suffix(".json.part")
    part.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    part.replace(registry)


def send(folder, name=None):
    """Export a template to CapCut Desktop's drafts folder (or save locally inside the template folder if CapCut isn't installed)."""
    folder = Path(folder).resolve()
    plan = json.loads((folder / "plan.json").read_text("utf-8"))
    report = json.loads((folder / "report.json").read_text("utf-8"))
    label = name or plan.get("name") or folder.name

    draft_root = drafts_folder()
    if draft_root and draft_root.is_dir():
        if running():
            raise ValueError("Close CapCut Desktop first, then click the CapCut logo again so the draft can be added safely.")
        target = free_folder(draft_root, label)
        info = write_draft(plan, report, folder, target, name=target.name, draft_root=draft_root)
        register_draft(draft_root, info)
        program = find_capcut()
        if program:
            subprocess.Popen(["open", "-a", str(program)] if MAC else [str(program)])
            return f"Added to CapCut as \"{target.name}\". CapCut is opening."
        return f"Added to CapCut as \"{target.name}\". Open CapCut Desktop to edit it."

    local_out = folder / "capcut" / label
    write_draft(plan, report, folder, local_out, name=label)
    return "CapCut Desktop drafts folder was not found. Saved draft files inside the template's capcut folder — click Open folder to view them."
