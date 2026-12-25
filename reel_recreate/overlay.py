"""Universal overlay-preserving & slot-detection engine for ANY reel.

Keeps original fonts, text sizes, colors, icons, buttons, progress bars, borders,
polaroid/viewfinder frames, gradients, flashes, and static intro screens pixel-exact,
replacing ONLY the background video / photo slots with user media.
"""
from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np

from . import media

MODES = ("KEEP_ORIGINAL", "SLOT_REPLACE", "BG_REPLACE")


def clean_shots(shots, frames, fps, min_dur_s=0.35):
    """Merge tiny flash/transition noise cuts (< min_dur_s) into neighboring real shots."""
    if not shots:
        return [[0, frames]]
    fps_f = float(fps)
    min_f = max(4, round(min_dur_s * fps_f))
    merged = []
    for a, b in shots:
        if merged and (b - a) < min_f:
            merged[-1][1] = b
        elif not merged and (b - a) < min_f:
            merged.append([a, b])
        else:
            if merged and (merged[-1][1] - merged[-1][0]) < min_f:
                merged[-1][1] = b
            else:
                merged.append([a, b])
    if len(merged) > 1 and (merged[-1][1] - merged[-1][0]) < min_f:
        merged[-2][1] = merged[-1][1]
        merged.pop()
    merged[0][0] = 0
    merged[-1][1] = frames
    return merged


def read_frame_at(cap, frame_idx):
    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(frame_idx)))
    ok, f = cap.read()
    return f if ok else None


def _detect_dark_ui_slots(frame):
    """Detect bright rectangular/rounded-rect photo cards sitting inside a dark UI screen (e.g. 'Who's watching?')."""
    h, w = frame.shape[:2]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    dark_ratio = float((gray < 28).mean())
    if dark_ratio < 0.45:
        return []
    # Find bright regions that are non-text cards (substantial area & roughly square/rectangular).
    bright = (gray > 38).astype(np.uint8) * 255
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    contours, _ = cv2.findContours(bright, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    slots = []
    for c in contours:
        x, y, cw, ch = cv2.boundingRect(c)
        area = cw * ch
        if area < (w * h * 0.008) or area > (w * h * 0.55):
            continue
        aspect = cw / max(1, ch)
        if not (0.55 <= aspect <= 2.2):
            continue
        fill = cv2.contourArea(c) / max(1, area)
        if fill < 0.72:
            continue
        # Ensure interior has photo/video detail (not a flat white pill button).
        roi = gray[y:y + ch, x:x + cw]
        if roi.std() < 16 or (roi > 235).mean() > 0.75:
            continue
        # Estimate rounded corner radius from border area ratio.
        radius = int(max(0, min(cw, ch) * 0.08)) if fill < 0.96 else 0
        slots.append({"x": int(x), "y": int(y), "w": int(cw), "h": int(ch), "radius": radius, "quad": None})
    # Sort left-to-right, top-to-bottom.
    slots.sort(key=lambda s: (s["y"] // max(1, h // 10), s["x"]))
    return slots


def _detect_framed_slot(frame):
    """Detect a single framed photo/video window (polaroid border, camera viewfinder, or tilted vintage frame)."""
    h, w = frame.shape[:2]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    edge_band = np.concatenate([gray[:10].ravel(), gray[-10:].ravel(), gray[:, :10].ravel(), gray[:, -10:].ravel()])
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)

    # Case A: Dark camera viewfinder / black bezel housing a large bright rectangular window.
    if float((edge_band < 35).mean()) > 0.65 and float((gray < 35).mean()) > 0.18:
        mask = (gray > 42).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if contours:
            c = max(contours, key=cv2.contourArea)
            x, y, cw, ch = cv2.boundingRect(c)
            area = cw * ch
            if (w * h * 0.18) <= area <= (w * h * 0.85):
                fill = cv2.contourArea(c) / max(1, area)
                roi = gray[y:y + ch, x:x + cw]
                if fill > 0.80 and roi.std() > 22:
                    # Try perspective quad for slightly tilted frames.
                    peri = cv2.arcLength(c, True)
                    approx = cv2.approxPolyDP(c, 0.025 * peri, True)
                    quad = _order_quad(approx.reshape(4, 2)) if len(approx) == 4 else None
                    if quad is not None:
                        # Shrink 2px inside border to avoid dark fringe.
                        quad = _shrink_quad(quad, 2.0)
                    return [{"x": int(x), "y": int(y), "w": int(cw), "h": int(ch), "radius": 0, "quad": quad}]

    # Case B: White/cream polaroid border enclosing a colorful photo/video inside.
    white_border = (hsv[..., 1] < 45) & (hsv[..., 2] > 210)
    white_mask = white_border.astype(np.uint8) * 255
    white_mask = cv2.morphologyEx(white_mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    contours, _ = cv2.findContours(white_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:3]:
        area = cv2.contourArea(c)
        if not ((w * h * 0.25) <= area <= (w * h * 0.90)):
            continue
        x, y, cw, ch = cv2.boundingRect(c)
        # Look for the biggest non-white hole strictly inside this polaroid frame.
        inner = 255 - white_mask[y:y + ch, x:x + cw]
        inner = cv2.morphologyEx(inner, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        holes, _ = cv2.findContours(inner, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if holes:
            hc = max(holes, key=cv2.contourArea)
            hx, hy, hw, hh = cv2.boundingRect(hc)
            if hw * hh >= (w * h * 0.16) and (hw / max(1, cw)) < 0.98 and (hh / max(1, ch)) < 0.98:
                return [{"x": int(x + hx), "y": int(y + hy), "w": int(hw), "h": int(hh), "radius": 0, "quad": None}]
    return []


def _order_quad(pts):
    """Order 4 polygon points as top-left, top-right, bottom-right, bottom-left."""
    pts = np.asarray(pts, dtype=np.float32)
    s = pts.sum(axis=1)
    diff = np.diff(pts, axis=1).ravel()
    ordered = np.array([
        pts[np.argmin(s)],
        pts[np.argmin(diff)],
        pts[np.argmax(s)],
        pts[np.argmax(diff)],
    ], dtype=np.float32)
    return [[round(float(px), 1), round(float(py), 1)] for px, py in ordered]


def _shrink_quad(quad, px):
    pts = np.asarray(quad, dtype=np.float32)
    center = pts.mean(axis=0)
    out = []
    for p in pts:
        vec = p - center
        dist = float(np.linalg.norm(vec))
        out.append(p - vec * (px / max(1.0, dist)))
    return [[round(float(x), 1), round(float(y), 1)] for x, y in out]


def classify_shots(video_path, shots, overrides=None):
    """Classify each clean shot into KEEP_ORIGINAL, SLOT_REPLACE, or BG_REPLACE."""
    overrides = overrides or {}
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f"Could not open reference video: {video_path}")
    results = []
    try:
        for i, (a, b) in enumerate(shots, 1):
            mid = (a + b) // 2
            frame = read_frame_at(cap, mid)
            if frame is None:
                results.append({"scene": i, "start_frame": a, "end_frame": b, "mode": "BG_REPLACE", "auto_mode": "BG_REPLACE", "slots": []})
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            h, w = gray.shape
            # Sample 3 frames to judge whether it's a static graphic/logo intro.
            f_start = read_frame_at(cap, a + min(2, max(0, (b - a) // 4)))
            f_end = read_frame_at(cap, max(a, b - 1 - min(2, max(0, (b - a) // 4))))

            dark_ui = _detect_dark_ui_slots(frame)
            framed = [] if dark_ui else _detect_framed_slot(frame)
            slots = dark_ui or framed

            # Pure logo/title screen on uniform black/dark/white background (e.g., Netflix 'N' intro).
            uniform_dark = float((gray < 24).mean()) > 0.72
            uniform_light = float((gray > 235).mean()) > 0.72
            low_texture = float((cv2.Laplacian(gray, cv2.CV_64F).var())) < 180
            is_static_graphic = (uniform_dark or uniform_light) and not slots
            # Also treat shots with very dark flat background & tiny text/logo as KEEP_ORIGINAL.
            if not is_static_graphic and uniform_dark and len(slots) == 0 and low_texture:
                is_static_graphic = True

            if is_static_graphic:
                auto_mode = "KEEP_ORIGINAL"
            elif slots:
                auto_mode = "SLOT_REPLACE"
            else:
                auto_mode = "BG_REPLACE"

            chosen = overrides.get(str(i)) or overrides.get(i) or "AUTO"
            mode = chosen if chosen in MODES else auto_mode

            # Simple LAB color target for natural grading on BG_REPLACE shots.
            lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB).astype(np.float32)
            color_stats = {
                "mean": [round(float(lab[..., c].mean()), 2) for c in range(3)],
                "std": [round(float(lab[..., c].std()), 2) for c in range(3)],
            }
            # Detect hero/scrim dark gradient (e.g., dark left half or bottom edge for readable white UI).
            mean_l = float(gray.mean())
            is_moody = mean_l < 95 and f_start is not None and f_end is not None
            results.append({
                "scene": i,
                "start_frame": a,
                "end_frame": b,
                "auto_mode": auto_mode,
                "mode": mode,
                "slots": slots if mode == "SLOT_REPLACE" else [],
                "color_stats": color_stats,
                "moody": is_moody,
            })
    finally:
        cap.release()
    return results


def _remove_tiny_specks(mask_u8, min_area=12):
    """Drop tiny isolated noise specks while keeping real punctuation/dots near letters."""
    num, labels, stats, _ = cv2.connectedComponentsWithStats((mask_u8 > 0).astype(np.uint8))
    big = np.zeros(mask_u8.shape, dtype=np.uint8)
    for i in range(1, num):
        if stats[i, cv2.CC_STAT_AREA] >= min_area:
            big[labels == i] = 255
    # Keep smaller pieces (like the dot on 'i' or quotes) only when close to a real UI component.
    near_big = cv2.dilate(big, np.ones((25, 25), np.uint8)) > 0
    keep = np.zeros(mask_u8.shape, dtype=np.uint8)
    for i in range(1, num):
        area = stats[i, cv2.CC_STAT_AREA]
        if area >= min_area:
            keep[labels == i] = 255
        elif area >= 4 and near_big[labels == i].any():
            keep[labels == i] = 255
    return keep


def extract_persistent_overlay(video_path, bg_shots, out_png):
    """Extract a pixel-exact RGBA overlay of static UI elements (exact original fonts, sizes, colors, icons, bars).

    Uses robust IQR (p75 - p25) across diverse BG_REPLACE shots so outlier shots (like
    flashes, light leaks, or pre-HUD intros) never break extraction.
    """
    if len(bg_shots) < 3:
        return None
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None
    try:
        step = max(1, len(bg_shots) // 12)
        picked = bg_shots[::step][:12]
        shot_meds = []
        for s in picked:
            a, b = s["start_frame"], s["end_frame"]
            mid = a + (b - a) // 2
            f = read_frame_at(cap, mid)
            if f is not None:
                shot_meds.append(f.astype(np.float32))
        if len(shot_meds) < 3:
            return None

        stack = np.stack(shot_meds, axis=0)  # (N, H, W, 3)
        h, w = stack.shape[1:3]
        med = np.median(stack, axis=0)
        p25 = np.percentile(stack, 25, axis=0)
        p75 = np.percentile(stack, 75, axis=0)
        # IQR automatically ignores outlier shots (e.g., flashes or intro shots without the HUD).
        spread = (p75 - p25).max(axis=-1)

        med_u8 = np.clip(med, 0, 255).astype(np.uint8)
        gray = cv2.cvtColor(med_u8, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, 35, 110)
        near_edge = cv2.dilate((edges > 0).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0

        hsv = cv2.cvtColor(med_u8, cv2.COLOR_BGR2HSV)
        accent = (hsv[..., 1] > 110) & (hsv[..., 2] > 90)
        bright_ui = gray > 150

        hud_band = np.zeros((h, w), bool)
        hud_band[: int(h * 0.24), :] = True
        hud_band[int(h * 0.78) :, :] = True

        # Keep pixels that are temporally stable AND look like crisp UI graphics/text/accent bars.
        raw_mask = (spread < 50) & (near_edge & hud_band | (bright_ui & hud_band) | (accent & hud_band))
        raw_u8 = _remove_tiny_specks((raw_mask.astype(np.uint8)) * 255, min_area=14)

        coverage = float((raw_u8 > 0).mean())
        if coverage < 0.0005 or coverage > 0.35:
            return None

        # Soft anti-aliased edge feather so original text/icons composite cleanly without jagged edges.
        alpha = cv2.GaussianBlur(raw_u8.astype(np.float32), (3, 3), 0.65)
        alpha = np.clip(alpha * 1.15, 0, 255).astype(np.uint8)
        rgba = np.dstack([med_u8, alpha])
        cv2.imwrite(str(out_png), rgba)
        return Path(out_png)
    finally:
        cap.release()


def shot_has_overlay(video_path, start_frame, end_frame, overlay_rgba):
    """Return True when the persistent overlay is actually visible on this shot (prevents stamping HUD onto non-HUD intros)."""
    if overlay_rgba is None:
        return False
    mask = overlay_rgba[..., 3] > 140
    if int(mask.sum()) < 50:
        return False
    cap = cv2.VideoCapture(str(video_path))
    try:
        frame = read_frame_at(cap, (start_frame + end_frame) // 2)
        if frame is None:
            return False
        if frame.shape[:2] != overlay_rgba.shape[:2]:
            frame = cover_crop(frame, overlay_rgba.shape[1], overlay_rgba.shape[0])
        diff = np.abs(frame[mask].astype(np.float32) - overlay_rgba[..., :3][mask].astype(np.float32)).mean()
        return bool(diff < 45.0)
    finally:
        cap.release()


def find_progress_bar_rows(video_path, bg_shots):
    """Detect a thin animated horizontal progress-bar row (e.g. red growing bar) inside bottom HUD so it animates per frame."""
    if len(bg_shots) < 3:
        return None
    cap = cv2.VideoCapture(str(video_path))
    try:
        f_a = read_frame_at(cap, (bg_shots[0]["start_frame"] + bg_shots[0]["end_frame"]) // 2)
        f_b = read_frame_at(cap, (bg_shots[-1]["start_frame"] + bg_shots[-1]["end_frame"]) // 2)
        if f_a is None or f_b is None:
            return None
        h, w = f_a.shape[:2]
        y0 = int(h * 0.78)
        best_y, best_gain = None, 0
        for y in range(y0, h - 4):
            hsv_a = cv2.cvtColor(f_a[y:y + 3], cv2.COLOR_BGR2HSV)
            hsv_b = cv2.cvtColor(f_b[y:y + 3], cv2.COLOR_BGR2HSV)
            sat_a = ((hsv_a[..., 1] > 130) & (hsv_a[..., 2] > 110)).mean()
            sat_b = ((hsv_b[..., 1] > 130) & (hsv_b[..., 2] > 110)).mean()
            gain = sat_b - sat_a
            if sat_b > 0.35 and gain > 0.15 and gain > best_gain:
                best_gain = gain
                best_y = y
        if best_y is None:
            return None
        return [max(y0, best_y - 4), min(h, best_y + 7)]
    finally:
        cap.release()


def compute_bottom_scrim(w, h, top_alpha=0.22, bottom_alpha=0.45):
    """Build a subtle transparent dark gradient PNG so white UI overlays pop cleanly on bright user videos."""
    alpha = np.zeros((h, w), dtype=np.float32)
    top_h = int(h * 0.20)
    bot_h = int(h * 0.22)
    if top_h > 0:
        alpha[:top_h, :] = np.linspace(top_alpha * 255, 0, top_h)[:, None]
    if bot_h > 0:
        alpha[-bot_h:, :] = np.linspace(0, bottom_alpha * 255, bot_h)[:, None]
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., 3] = np.clip(alpha, 0, 255).astype(np.uint8)
    return rgba


def build_rounded_mask(w, h, radius):
    mask = np.zeros((h, w), dtype=np.uint8)
    r = max(0, min(radius, w // 2, h // 2))
    if r == 0:
        mask[:, :] = 255
        return mask
    cv2.rectangle(mask, (r, 0), (w - r, h), 255, -1)
    cv2.rectangle(mask, (0, r), (w, h - r), 255, -1)
    for cx, cy in ((r, r), (w - r, r), (r, h - r), (w - r, h - r)):
        cv2.circle(mask, (cx, cy), r, 255, -1)
    return mask


def cover_crop(frame, target_w, target_h):
    """Scale and center-crop frame to exactly (target_w, target_h) preserving aspect ratio."""
    sh, sw = frame.shape[:2]
    scale = max(target_w / max(1, sw), target_h / max(1, sh))
    nw, nh = max(target_w, int(round(sw * scale))), max(target_h, int(round(sh * scale)))
    resized = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    x0 = (nw - target_w) // 2
    y0 = (nh - target_h) // 2
    return resized[y0:y0 + target_h, x0:x0 + target_w]


def composite_into_slots(orig_frame, slot_frames, slots):
    """Keep orig_frame pixel-exact and paste user frames strictly inside each detected slot."""
    out = orig_frame.copy()
    h, w = out.shape[:2]
    for slot, src in zip(slots, slot_frames):
        if src is None:
            continue
        quad = slot.get("quad")
        if quad and len(quad) == 4:
            dst_pts = np.asarray(quad, dtype=np.float32)
            # Crop src to slot's bounding aspect ratio first.
            sw, sh = max(2, slot["w"]), max(2, slot["h"])
            cropped = cover_crop(src, sw, sh)
            src_pts = np.array([[0, 0], [sw, 0], [sw, sh], [0, sh]], dtype=np.float32)
            matrix = cv2.getPerspectiveTransform(src_pts, dst_pts)
            warped = cv2.warpPerspective(cropped, matrix, (w, h))
            mask = np.zeros((h, w), dtype=np.uint8)
            cv2.fillConvexPoly(mask, dst_pts.astype(np.int32), 255)
            alpha = (cv2.GaussianBlur(mask, (3, 3), 0).astype(np.float32) / 255.0)[..., None]
            out = (warped.astype(np.float32) * alpha + out.astype(np.float32) * (1 - alpha)).astype(np.uint8)
        else:
            x, y, sw, sh = slot["x"], slot["y"], slot["w"], slot["h"]
            x1, y1 = min(w, x + sw), min(h, y + sh)
            if x1 <= x or y1 <= y:
                continue
            cropped = cover_crop(src, x1 - x, y1 - y)
            radius = int(slot.get("radius") or 0)
            if radius > 0:
                rmask = build_rounded_mask(x1 - x, y1 - y, radius)
                alpha = (cv2.GaussianBlur(rmask, (3, 3), 0).astype(np.float32) / 255.0)[..., None]
                roi = out[y:y1, x:x1].astype(np.float32)
                out[y:y1, x:x1] = (cropped.astype(np.float32) * alpha + roi * (1 - alpha)).astype(np.uint8)
            else:
                out[y:y1, x:x1] = cropped
    return out


def apply_color_grade(frame, target_stats, strength=0.35):
    """Subtle Reinhard LAB color-tone transfer so raw phone clips match the original reel's mood."""
    if not target_stats or strength <= 0:
        return frame
    t_mean = target_stats["mean"]
    t_std = target_stats["std"]
    lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB).astype(np.float32)
    out = lab.copy()
    for c in range(3):
        s_mean = float(lab[..., c].mean())
        s_std = max(1.0, float(lab[..., c].std()))
        ratio = max(0.65, min(1.45, t_std[c] / s_std))
        transferred = (lab[..., c] - s_mean) * ratio + t_mean[c]
        out[..., c] = lab[..., c] * (1.0 - strength) + transferred * strength
    return cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)


def pick_best_window(video_path, duration_s, target_dur_s, avoid_starts=()):
    """Score multiple moments inside a user video to skip blurry/dark/blank start frames."""
    if not duration_s or duration_s <= target_dur_s + 0.15:
        return 0.0
    max_start = max(0.0, duration_s - target_dur_s)
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return 0.0
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        # Test up to 8 evenly distributed start positions across the video.
        n_samples = min(8, max(3, int(duration_s // 1.5)))
        lo = min(max_start, duration_s * 0.05)
        hi = max(lo, min(max_start, duration_s * 0.90))
        candidates = np.linspace(lo, hi, n_samples) if hi > lo else [0.0]

        best_start, best_score = 0.0, -1e9
        for st in candidates:
            # Check midpoint frame for sharpness, exposure, and contrast.
            mid_t = float(st) + target_dur_s * 0.5
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(mid_t * fps))
            ok, f = cap.read()
            if not ok or f is None:
                continue
            small = cv2.resize(f, (240, int(round(240 * f.shape[0] / max(1, f.shape[1])))))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            luma = float(gray.mean())
            contrast = float(gray.std())
            # Prefer well-exposed, sharp, textured frames.
            exposure_penalty = abs(luma - 125.0) * 1.2
            score = min(sharp, 1200.0) * 0.4 + contrast * 2.5 - exposure_penalty
            # Penalize very close reuse if the same clip was already used elsewhere.
            for prev in avoid_starts:
                if abs(float(st) - float(prev)) < max(1.0, target_dur_s * 0.8):
                    score -= 350.0
            if score > best_score:
                best_score = score
                best_start = float(st)
        return round(max(0.0, min(max_start, best_start)), 3)
    finally:
        cap.release()


def save_shot_overrides(folder, overrides):
    path = Path(folder) / "shot_overrides.json"
    clean = {str(k): v for k, v in (overrides or {}).items() if v in (*MODES, "AUTO")}
    path.write_text(json.dumps(clean, indent=2), "utf-8")
    return clean


def load_shot_overrides(folder):
    path = Path(folder) / "shot_overrides.json"
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def export_shot_previews(folder):
    """Build clean shot list with base-level preview thumbnails for the Shot Review UI strip."""
    folder = Path(folder)
    report = json.loads((folder / "report.json").read_text("utf-8"))
    orig = folder / "media/original-reel.mp4"
    fps = Fraction(report["reel"]["fps"])
    shots = clean_shots(report.get("shots") or [[0, report["reel"]["frames"]]], report["reel"]["frames"], fps)
    overrides = load_shot_overrides(folder)
    classified = classify_shots(orig, shots, overrides)

    thumbs_dir = folder / "media/shot_thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(orig))
    out = []
    try:
        for s in classified:
            mid = (s["start_frame"] + s["end_frame"]) // 2
            frame = read_frame_at(cap, mid)
            thumb_name = f"shot_{s['scene']:02d}.jpg"
            if frame is not None:
                h, w = frame.shape[:2]
                z = 220 / max(w, h)
                cv2.imwrite(str(thumbs_dir / thumb_name), cv2.resize(frame, (max(1, round(w * z)), max(1, round(h * z)))), [cv2.IMWRITE_JPEG_QUALITY, 78])
            out.append({
                "scene": s["scene"],
                "start_s": round(s["start_frame"] / float(fps), 2),
                "end_s": round(s["end_frame"] / float(fps), 2),
                "duration_s": round((s["end_frame"] - s["start_frame"]) / float(fps), 2),
                "auto_mode": s["auto_mode"],
                "mode": s["mode"],
                "override": overrides.get(str(s["scene"]), "AUTO"),
                "slots": len(s["slots"]),
                "thumb": f"/shot-thumb/{folder.name}/{thumb_name}",
            })
    finally:
        cap.release()
    return out
