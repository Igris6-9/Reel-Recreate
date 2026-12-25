"""Universal overlay-preserving & slot-detection engine (v2) for ANY reel.

Supports:
- Clean cut filtering & long-shot sub-cut splitting
- 3-mode multi-frame shot classification: KEEP_ORIGINAL, SLOT_REPLACE, BG_REPLACE
- Multi-panel grid/collage slots (2-up, 3-up, 2x2) + dark UI cards + polaroid/viewfinder frames
- Global & section-grouped pixel-exact RGBA overlay extraction (exact fonts, sizes, colors, icons)
- Animated bottom progress bar preservation
- Warm flash / light-leak screen blending & fade-to-black ramps
- Face-aware smart cropping & best-moment video trimming
- Subtle Reinhard LAB color grading transfer
"""
from __future__ import annotations

import json
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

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


def split_long_shots(video_path, shots, fps, max_dur_s=3.5):
    """Re-check long shots for missed hard cuts (e.g. dark UI -> hero -> first video clip)."""
    fps_f = float(fps)
    min_part = max(12, int(round(0.9 * fps_f)))
    max_f = int(round(max_dur_s * fps_f))
    step = max(2, int(round(fps_f / 6)))
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return shots
    out = []
    try:
        for a, b in shots:
            if (b - a) <= max_f:
                out.append([a, b])
                continue
            prev_h = None
            prev_idx = a
            splits = [a]
            for idx in range(a, b, step):
                f = read_frame_at(cap, idx)
                if f is None:
                    continue
                small = cv2.resize(f, (96, 96), interpolation=cv2.INTER_AREA)
                hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
                hist = cv2.calcHist([hsv], [0, 1, 2], None, [12, 4, 4], [0, 180, 0, 256, 0, 256])
                cv2.normalize(hist, hist)
                if prev_h is not None:
                    corr = float(cv2.compareHist(prev_h, hist, cv2.HISTCMP_CORREL))
                    if corr < 0.42 and (idx - splits[-1]) >= min_part and (b - idx) >= min_part:
                        best_f, best_diff = idx, -1.0
                        last_g = None
                        for j in range(max(a, prev_idx), min(b, idx + 1)):
                            fj = read_frame_at(cap, j)
                            if fj is None:
                                continue
                            g = cv2.resize(cv2.cvtColor(fj, cv2.COLOR_BGR2GRAY), (64, 64)).astype(np.float32)
                            if last_g is not None:
                                d = float(np.abs(g - last_g).mean())
                                if d > best_diff:
                                    best_diff = d
                                    best_f = j
                            last_g = g
                        splits.append(best_f)
                prev_h = hist
                prev_idx = idx
            splits.append(b)
            for s0, s1 in zip(splits[:-1], splits[1:]):
                out.append([s0, s1])
    finally:
        cap.release()
    return out


def read_frame_at(cap, frame_idx):
    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(frame_idx)))
    ok, f = cap.read()
    return f if ok else None


def _detect_dark_ui_slots(frame):
    """Detect bright rectangular/rounded-rect photo cards sitting inside a dark UI screen."""
    h, w = frame.shape[:2]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    if float((gray < 28).mean()) < 0.50:
        return []
    bright = (gray > 35).astype(np.uint8) * 255
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    bright = cv2.morphologyEx(bright, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(bright, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    slots = []
    for c in contours:
        x, y, cw, ch = cv2.boundingRect(c)
        area = cw * ch
        if area < (w * h * 0.008) or area > (w * h * 0.30):
            continue
        aspect = cw / max(1, ch)
        if not (0.65 <= aspect <= 1.65):
            continue
        fill = cv2.contourArea(c) / max(1, area)
        if fill < 0.78:
            continue
        roi = gray[y:y + ch, x:x + cw]
        if roi.std() < 18 or (roi > 235).mean() > 0.65 or (roi < 20).mean() > 0.45:
            continue
        radius = int(max(0, min(cw, ch) * 0.08)) if fill < 0.96 else 0
        slots.append({"x": int(x), "y": int(y), "w": int(cw), "h": int(ch), "radius": radius, "quad": None})
    if len(slots) >= 2:
        med_h = float(np.median([s["h"] for s in slots]))
        med_y = float(np.median([s["y"] for s in slots]))
        aligned = [s for s in slots if abs(s["h"] - med_h) <= med_h * 0.35 and abs(s["y"] - med_y) <= h * 0.15]
        if len(aligned) >= 2:
            slots = aligned
    slots.sort(key=lambda s: (s["y"] // max(1, h // 10), s["x"]))
    return slots


def _detect_grid_slots(frame):
    """Detect clean split-screen / collage grids (2-panel vertical/horizontal or 2x2 / 3-panel layouts)."""
    h, w = frame.shape[:2]
    bgr = frame.astype(np.float32)

    def find_dividers(axis):
        # Use max BGR channel diff so even equal-brightness color seams (e.g. red|green) are caught cleanly.
        grad = np.abs(np.diff(bgr, axis=axis)).max(axis=-1)
        line_score = grad.mean(axis=1 - axis)
        length = bgr.shape[axis]
        baseline = float(np.median(line_score)) + 1e-3
        candidates = []
        for frac in (1 / 3, 1 / 2, 2 / 3):
            center = int(round(length * frac))
            band = max(4, int(round(length * 0.03)))
            lo, hi = max(1, center - band), min(len(line_score) - 1, center + band)
            if hi <= lo:
                continue
            local = line_score[lo:hi]
            peak_off = int(np.argmax(local))
            peak_val = float(local[peak_off])
            pos = lo + peak_off
            edge_frac = float((grad[pos, :] > 18).mean()) if axis == 0 else float((grad[:, pos] > 18).mean())
            if peak_val > max(14.0, baseline * 5.0) and edge_frac > 0.72:
                if not any(abs(pos - prev) < length * 0.12 for prev in candidates):
                    candidates.append(pos)
        return sorted(candidates)

    h_splits = find_dividers(axis=0)  # horizontal lines dividing rows
    v_splits = find_dividers(axis=1)  # vertical lines dividing cols
    if not h_splits and not v_splits:
        return []
    if len(h_splits) > 2 or len(v_splits) > 2:
        return []

    ys = [0, *h_splits, h]
    xs = [0, *v_splits, w]
    slots = []
    for y0, y1 in zip(ys[:-1], ys[1:]):
        for x0, x1 in zip(xs[:-1], xs[1:]):
            # Inset slightly to keep crisp divider border untouched.
            pad = 2
            sx, sy = x0 + pad, y0 + pad
            sw, sh = (x1 - pad) - sx, (y1 - pad) - sy
            if sw < w * 0.18 or sh < h * 0.18:
                return []
            slots.append({"x": int(sx), "y": int(sy), "w": int(sw), "h": int(sh), "radius": 0, "quad": None})

    if not (2 <= len(slots) <= 6):
        return []
    # Confirm panels actually differ in color/content (not an empty solid frame with a random line).
    means = [frame[s["y"]:s["y"] + s["h"], s["x"]:s["x"] + s["w"]].mean(axis=(0, 1)) for s in slots]
    max_pair_diff = max(float(np.abs(a - b).mean()) for i, a in enumerate(means) for b in means[i + 1:])
    if max_pair_diff < 12.0:
        return []
    return slots


def _detect_framed_slot(frame):
    """Detect a single framed photo/video window (polaroid border, camera viewfinder, or tilted vintage frame)."""
    h, w = frame.shape[:2]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    edge_band = np.concatenate([gray[:10].ravel(), gray[-10:].ravel(), gray[:, :10].ravel(), gray[:, -10:].ravel()])
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)

    # Case A: Dark camera viewfinder / black bezel housing a large bright rectangular window.
    if float((edge_band < 40).mean()) > 0.55 and float((gray < 40).mean()) > 0.16:
        mask = (gray > 45).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if contours:
            c = max(contours, key=cv2.contourArea)
            x, y, cw, ch = cv2.boundingRect(c)
            area = cw * ch
            if (w * h * 0.18) <= area <= (w * h * 0.85):
                fill = cv2.contourArea(c) / max(1, area)
                roi = gray[y:y + ch, x:x + cw]
                if fill > 0.72 and roi.std() > 20:
                    peri = cv2.arcLength(c, True)
                    approx = cv2.approxPolyDP(c, 0.025 * peri, True)
                    quad = _shrink_quad(_order_quad(approx.reshape(4, 2)), 2.5) if len(approx) == 4 else None
                    return [{"x": int(x), "y": int(y), "w": int(cw), "h": int(ch), "radius": 0, "quad": quad}]

    # Case B: White/cream polaroid border enclosing a colorful photo/video inside.
    white_border = (hsv[..., 1] < 45) & (hsv[..., 2] > 205)
    white_mask = white_border.astype(np.uint8) * 255
    white_mask = cv2.morphologyEx(white_mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    contours, _ = cv2.findContours(white_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:3]:
        area = cv2.contourArea(c)
        if not ((w * h * 0.25) <= area <= (w * h * 0.90)):
            continue
        x, y, cw, ch = cv2.boundingRect(c)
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


def _slots_consistent(slot_sets):
    """Verify detected slots persist consistently across multiple frames of a shot."""
    non_empty = [s for s in slot_sets if s]
    if len(non_empty) < max(2, len(slot_sets) - 1):
        return []
    counts = [len(s) for s in non_empty]
    target_n = max(set(counts), key=counts.count)
    matching = [s for s in non_empty if len(s) == target_n]
    if len(matching) < 2:
        return []
    ref = matching[0]
    for other in matching[1:]:
        for a, b in zip(ref, other):
            if abs(a["x"] - b["x"]) > max(25, a["w"] * 0.20) or abs(a["y"] - b["y"]) > max(25, a["h"] * 0.20):
                return []
    return ref


def classify_shots(video_path, shots, overrides=None):
    """Classify each clean shot into KEEP_ORIGINAL, SLOT_REPLACE, or BG_REPLACE using multi-frame verification."""
    overrides = overrides or {}
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f"Could not open reference video: {video_path}")
    results = []
    try:
        for i, (a, b) in enumerate(shots, 1):
            sample_idxs = [a + int((b - a) * p) for p in (0.25, 0.50, 0.75)]
            frames = [read_frame_at(cap, idx) for idx in sample_idxs]
            frames = [f for f in frames if f is not None]
            if not frames:
                results.append({"scene": i, "start_frame": a, "end_frame": b, "mode": "BG_REPLACE", "auto_mode": "BG_REPLACE", "slots": []})
                continue

            dark_sets = [_detect_dark_ui_slots(f) for f in frames]
            grid_sets = [_detect_grid_slots(f) for f in frames]
            framed_sets = [_detect_framed_slot(f) for f in frames]
            slots = _slots_consistent(dark_sets) or _slots_consistent(grid_sets) or _slots_consistent(framed_sets)

            mid_f = frames[len(frames) // 2]
            gray = cv2.cvtColor(mid_f, cv2.COLOR_BGR2GRAY)
            uniform_dark = float((gray < 24).mean()) > 0.72
            uniform_light = float((gray > 235).mean()) > 0.72
            low_texture = float(cv2.Laplacian(gray, cv2.CV_64F).var()) < 180
            is_static_graphic = (uniform_dark or uniform_light) and not slots
            if not is_static_graphic and uniform_dark and low_texture:
                is_static_graphic = True

            if is_static_graphic:
                auto_mode = "KEEP_ORIGINAL"
            elif slots:
                auto_mode = "SLOT_REPLACE"
            else:
                auto_mode = "BG_REPLACE"

            chosen = overrides.get(str(i)) or overrides.get(i) or "AUTO"
            mode = chosen if chosen in MODES else auto_mode

            lab = cv2.cvtColor(mid_f, cv2.COLOR_BGR2LAB).astype(np.float32)
            color_stats = {
                "mean": [round(float(lab[..., c].mean()), 2) for c in range(3)],
                "std": [round(float(lab[..., c].std()), 2) for c in range(3)],
            }
            results.append({
                "scene": i,
                "start_frame": a,
                "end_frame": b,
                "auto_mode": auto_mode,
                "mode": mode,
                "slots": slots if mode == "SLOT_REPLACE" else [],
                "color_stats": color_stats,
                "moody": float(gray.mean()) < 95,
                "median_luma": round(float(gray.mean()), 2),
            })
    finally:
        cap.release()
    return results


def _remove_tiny_specks(mask_u8, min_area=14):
    """Drop tiny isolated noise specks while keeping real punctuation/dots near letters."""
    num, labels, stats, _ = cv2.connectedComponentsWithStats((mask_u8 > 0).astype(np.uint8))
    big = np.zeros(mask_u8.shape, dtype=np.uint8)
    for i in range(1, num):
        if stats[i, cv2.CC_STAT_AREA] >= min_area:
            big[labels == i] = 255
    near_big = cv2.dilate(big, np.ones((25, 25), np.uint8)) > 0
    keep = np.zeros(mask_u8.shape, dtype=np.uint8)
    for i in range(1, num):
        area = stats[i, cv2.CC_STAT_AREA]
        if area >= min_area:
            keep[labels == i] = 255
        elif area >= 4 and near_big[labels == i].any():
            keep[labels == i] = 255
    return keep


def _extract_overlay_from_frames(frames, out_png=None, spread_thr=50):
    """Core IQR temporal RGBA overlay extractor from a list of diverse BGR frames."""
    if len(frames) < 2:
        return None
    stack = np.stack([f.astype(np.float32) for f in frames], axis=0)
    h, w = stack.shape[1:3]
    med = np.median(stack, axis=0)
    if len(frames) == 2:
        spread = np.abs(stack[1] - stack[0]).max(axis=-1)
        thr = min(spread_thr, 28)
    else:
        p25 = np.percentile(stack, 25, axis=0)
        p75 = np.percentile(stack, 75, axis=0)
        spread = (p75 - p25).max(axis=-1)
        thr = spread_thr

    med_u8 = np.clip(med, 0, 255).astype(np.uint8)
    gray = cv2.cvtColor(med_u8, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 35, 110)
    near_edge = cv2.dilate((edges > 0).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    hsv = cv2.cvtColor(med_u8, cv2.COLOR_BGR2HSV)
    accent = (hsv[..., 1] > 110) & (hsv[..., 2] > 90)
    bright_ui = gray > 175

    hud_band = np.zeros((h, w), bool)
    hud_band[: int(h * 0.24), :] = True
    hud_band[int(h * 0.78) :, :] = True

    tight_static = spread < min(thr, 30)
    bright_static = (spread < thr) & bright_ui
    # Capture top/bottom HUD elements AND any strictly-stable bright/edged text or logo anywhere in the frame (e.g. centered "Thank YOU", "2026", watermarks)!
    center_static = (spread < min(thr, 26)) & (gray > 195) & near_edge
    raw_mask = (hud_band & ((tight_static & (near_edge | accent)) | bright_static)) | center_static
    raw_u8 = _remove_tiny_specks((raw_mask.astype(np.uint8)) * 255, min_area=12)

    coverage = float((raw_u8 > 0).mean())
    if coverage < 0.0005 or coverage > 0.35:
        return None

    alpha = cv2.GaussianBlur(raw_u8.astype(np.float32), (3, 3), 0.65)
    alpha = np.clip(alpha * 1.15, 0, 255).astype(np.uint8)
    rgba = np.dstack([med_u8, alpha])
    if out_png is not None:
        cv2.imwrite(str(out_png), rgba)
    return rgba


def extract_persistent_overlay(video_path, bg_shots, out_png):
    """Extract a single global pixel-exact RGBA overlay across BG_REPLACE shots."""
    if len(bg_shots) < 3:
        return None
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None
    try:
        step = max(1, len(bg_shots) // 12)
        picked = bg_shots[::step][:12]
        frames = [read_frame_at(cap, s["start_frame"] + (s["end_frame"] - s["start_frame"]) // 2) for s in picked]
        frames = [f for f in frames if f is not None]
        rgba = _extract_overlay_from_frames(frames, out_png=out_png)
        return Path(out_png) if rgba is not None else None
    finally:
        cap.release()


def _hud_signature(frame):
    """Compact signature of top + bottom HUD regions to cluster shots sharing the same UI layout."""
    h, w = frame.shape[:2]
    top = cv2.resize(frame[: int(h * 0.24)], (64, 18), interpolation=cv2.INTER_AREA)
    bot = cv2.resize(frame[int(h * 0.78) :], (64, 18), interpolation=cv2.INTER_AREA)
    band = np.vstack([top, bot])
    gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    return (cv2.Canny(gray, 40, 120) > 0).astype(np.float32)


def extract_grouped_overlays(video_path, bg_shots, out_dir):
    """Extract section-specific RGBA overlays so reels with multiple HUD layouts preserve EVERY section accurately.

    Returns a list of RGBA numpy arrays (global overlay first if found, then distinct group overlays).
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if len(bg_shots) < 2:
        return []
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return []
    try:
        # Load one representative mid-frame per BG_REPLACE shot (capped at 16 evenly spaced shots).
        step = max(1, len(bg_shots) // 16)
        sampled = bg_shots[::step][:16]
        items = []
        for s in sampled:
            f = read_frame_at(cap, s["start_frame"] + (s["end_frame"] - s["start_frame"]) // 2)
            if f is not None:
                items.append((f, _hud_signature(f)))
        if len(items) < 2:
            return []

        overlays = []
        # 1) Global overlay across all sampled shots (when >= 3 shots).
        if len(items) >= 3:
            glob = _extract_overlay_from_frames([f for f, _ in items], out_png=out_dir / "overlay_global.png")
            if glob is not None:
                overlays.append(glob)

        # 2) Cluster shots by HUD edge similarity (handles multi-chapter / multi-UI reels!).
        clusters: list[list[tuple[np.ndarray, np.ndarray]]] = []
        for frame, sig in items:
            placed = False
            for cl in clusters:
                ref_sig = cl[0][1]
                denom = max(1.0, float(np.linalg.norm(ref_sig) * np.linalg.norm(sig)))
                sim = float((ref_sig * sig).sum() / denom)
                if sim > 0.42:
                    cl.append((frame, sig))
                    placed = True
                    break
            if not placed:
                clusters.append([(frame, sig)])

        for idx, cl in enumerate(clusters):
            if len(cl) < 2:
                continue
            ov = _extract_overlay_from_frames([f for f, _ in cl], out_png=out_dir / f"overlay_grp_{idx}.png")
            if ov is None:
                continue
            # Skip group overlay if nearly identical to global overlay.
            if overlays:
                m_new = ov[..., 3] > 140
                m_glob = overlays[0][..., 3] > 140
                inter = float((m_new & m_glob).sum())
                union = max(1.0, float((m_new | m_glob).sum()))
                if inter / union > 0.72:
                    continue
            overlays.append(ov)
        return overlays
    finally:
        cap.release()


def best_overlay_for_shot(video_path, start_frame, end_frame, overlays, max_diff=45.0):
    """Return the single best-matching RGBA overlay visible on this shot, or None."""
    if not overlays:
        return None
    cap = cv2.VideoCapture(str(video_path))
    try:
        frame = read_frame_at(cap, (start_frame + end_frame) // 2)
        if frame is None:
            return None
        best_ov, best_score = None, max_diff
        for ov in overlays:
            mask = ov[..., 3] > 140
            if int(mask.sum()) < 50:
                continue
            f = cover_crop(frame, ov.shape[1], ov.shape[0], smart=False) if frame.shape[:2] != ov.shape[:2] else frame
            diff = float(np.abs(f[mask].astype(np.float32) - ov[..., :3][mask].astype(np.float32)).mean())
            if diff < best_score:
                best_score = diff
                best_ov = ov
        return best_ov
    finally:
        cap.release()


def shot_has_overlay(video_path, start_frame, end_frame, overlay_rgba):
    """Return True when the given persistent overlay is actually visible on this shot."""
    return best_overlay_for_shot(video_path, start_frame, end_frame, [overlay_rgba]) is not None


def blend_flash_from_original(user_frame, orig_frame, baseline_luma):
    """Screen-blend sudden bright white/orange flash spikes or light leaks from original reel onto user footage."""
    if orig_frame is None or baseline_luma is None:
        return user_frame
    orig_luma = float(cv2.cvtColor(orig_frame, cv2.COLOR_BGR2GRAY).mean())
    jump = orig_luma - float(baseline_luma)
    if jump < 42.0:
        return user_frame
    # Smooth intensity in [0, 0.72] scaled by brightness spike above shot baseline.
    strength = min(0.72, (jump - 38.0) / 110.0)
    tint = orig_frame.mean(axis=(0, 1)).astype(np.float32)  # BGR average glow color (white or warm orange!)
    a = user_frame.astype(np.float32) / 255.0
    b = (tint[None, None, :] / 255.0) * strength
    screened = 1.0 - (1.0 - a) * (1.0 - b)
    return np.clip(screened * 255.0, 0, 255).astype(np.uint8)


def find_progress_bar_rows(video_path, bg_shots):
    """Detect a thin animated horizontal progress-bar row inside bottom HUD so it animates per frame."""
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


@lru_cache(maxsize=1)
def _face_cascade():
    xml = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    if not xml.is_file():
        return None
    cas = cv2.CascadeClassifier(str(xml))
    return cas if not cas.empty() else None


def _smart_anchor(frame):
    """Return normalized (ax, ay) focal point using face detection, with gentle upper-third bias."""
    cas = _face_cascade()
    if cas is None:
        return 0.5, 0.36
    h, w = frame.shape[:2]
    scale = min(1.0, 320.0 / max(1, max(w, h)))
    small = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))))
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    faces = cas.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4, minSize=(18, 18))
    if len(faces) == 0:
        return 0.5, 0.36
    xs = [(x + fw / 2) / small.shape[1] for x, y, fw, fh in faces]
    ys = [(y + fh * 0.45) / small.shape[0] for x, y, fw, fh in faces]
    return float(np.clip(np.mean(xs), 0.15, 0.85)), float(np.clip(np.mean(ys), 0.15, 0.85))


def cover_crop(frame, target_w, target_h, smart=True):
    """Scale and face-aware crop frame to exactly (target_w, target_h) preserving aspect ratio."""
    sh, sw = frame.shape[:2]
    scale = max(target_w / max(1, sw), target_h / max(1, sh))
    nw, nh = max(target_w, int(round(sw * scale))), max(target_h, int(round(sh * scale)))
    resized = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    if nw == target_w and nh == target_h:
        return resized
    if smart and (nh > target_h * 1.08 or nw > target_w * 1.08):
        ax, ay = _smart_anchor(frame)
    else:
        ax, ay = 0.5, 0.5
    x0 = int(round(max(0, min(nw - target_w, ax * nw - target_w / 2))))
    y0 = int(round(max(0, min(nh - target_h, ay * nh - target_h / 2))))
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
            sw, sh = max(2, slot["w"]), max(2, slot["h"])
            cropped = cover_crop(src, sw, sh, smart=True)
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
            cropped = cover_crop(src, x1 - x, y1 - y, smart=True)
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
        n_samples = min(8, max(3, int(duration_s // 1.5)))
        lo = min(max_start, duration_s * 0.05)
        hi = max(lo, min(max_start, duration_s * 0.90))
        candidates = np.linspace(lo, hi, n_samples) if hi > lo else [0.0]

        best_start, best_score = 0.0, -1e9
        for st in candidates:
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
            exposure_penalty = abs(luma - 125.0) * 1.2
            score = min(sharp, 1200.0) * 0.4 + contrast * 2.5 - exposure_penalty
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
    """Build clean shot list (with sub-cut splitting) and preview thumbnails for the Shot Review UI strip."""
    folder = Path(folder)
    report = json.loads((folder / "report.json").read_text("utf-8"))
    orig = folder / "media/original-reel.mp4"
    fps = Fraction(report["reel"]["fps"])
    shots = clean_shots(report.get("shots") or [[0, report["reel"]["frames"]]], report["reel"]["frames"], fps)
    shots = split_long_shots(orig, shots, fps)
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
