"""Read a reference reel, find its cuts, and remove baked-in words from the guide."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

ROTATE = {0: None, 90: "transpose=1", 180: "hflip,vflip", 270: "transpose=2"}
SAME_PLACE = .6  # Colour match on both sides of a full flash.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def tool(name):
    return shutil.which(name) or own_tools()[name]


@lru_cache(1)
def own_tools():
    """FFmpeg for computers that do not have it. It is downloaded once."""
    import static_ffmpeg.run
    try:
        return dict(zip(("ffmpeg", "ffprobe"), static_ffmpeg.run.get_or_fetch_platform_executables_else_raise()))
    except Exception as e:
        raise RuntimeError("FFmpeg could not be downloaded. Check your internet and try again.") from e


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def probe(path):
    r = subprocess.run(
        [tool("ffprobe"), "-v", "error", "-count_packets", "-show_streams", "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", creationflags=NO_WINDOW)
    if r.returncode:
        raise ValueError("This video cannot be read: " + r.stderr.strip()[-300:])
    streams = json.loads(r.stdout)["streams"]
    v = next((s for s in streams if s["codec_type"] == "video"), None)
    if v is None:
        raise ValueError("This file has no video.")
    average = v.get("avg_frame_rate", "0/0")
    turn = next((int(s["rotation"]) for s in v.get("side_data_list", []) if "rotation" in s), 0)
    return {"width": v["width"], "height": v["height"],
            "fps": Fraction(average if average != "0/0" else v["r_frame_rate"]),
            "frames": int(v["nb_read_packets"]), "rotate": -turn % 360,
            "audio": any(s["codec_type"] == "audio" for s in streams)}


def upright(info, rotate):
    size = info["width"], info["height"]
    return size[::-1] if rotate in (90, 270) else size


def read_frames(path, rotate=0, size=None):
    """Yield BGR frames, upright and optionally resized."""
    w, h = size or upright(probe(path), rotate)
    # Strip/override invalid 'reserved' color tags that make FFmpeg swscaler fail with error -129.
    filters = [f for f in [ROTATE[rotate]] if f] + [
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709",
        f"scale={w}:{h}:flags=lanczos:in_color_matrix=bt709",
    ]
    p = subprocess.Popen(
        [tool("ffmpeg"), "-v", "error", "-nostdin", "-noautorotate", "-i", str(path), "-map", "0:v:0",
         "-vf", ",".join(filters), "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
        stdout=subprocess.PIPE, creationflags=NO_WINDOW)
    n = w * h * 3
    try:
        while len(b := p.stdout.read(n)) == n:
            yield np.frombuffer(b, np.uint8).reshape(h, w, 3)
    finally:
        p.kill()  # Nothing is lost: either every frame was read or the rest is not wanted.
        p.stdout.close()
        p.wait()


def goes_on(a, b):
    """True when a large part of the picture became lighter or darker but still shows the same shapes."""
    size, reach, total, light, same = 24, 3, 0, [], []
    for y in range(8, a.shape[0] - size - 7, size):
        for x in range(8, a.shape[1] - size - 7, size):
            total += 1
            t = a[y:y + size, x:x + size]
            jump = float(b[y:y + size, x:x + size].mean()) - float(t.mean())
            if abs(jump) >= 12 and t.std() >= 5:
                light.append(jump > 0)
                same.append(cv2.matchTemplate(b[y - reach:y + size + reach, x - reach:x + size + reach], t, cv2.TM_CCOEFF_NORMED).max() > .8)
    # Small areas are ignored: in a screen recording they cannot tell a flash from a cut.
    return len(same) >= total * .35 and np.mean(same) > .57 and not .3 < np.mean(light) < .7


def same_colors(a, b):
    """How alike two small HSV pictures are in colour, from 0 to 1."""
    ha, hb = (cv2.calcHist([np.clip(p, 0, 255).astype(np.uint8)], [0, 1, 2], None, [12, 4, 4], [0, 180, 0, 256, 0, 256]) for p in (a, b))
    return float(np.minimum(ha, hb).sum() / ha.sum())


def without_flashes(cuts, pictures, colors, white, fps):
    """Drop cuts where the same shot goes on behind a flash, and shots too short to be real."""
    kept, far, close = [], round(fps / 2), max(1, round(fps / 15))
    for c in cuts:
        if goes_on(pictures[c - 1], pictures[c]):
            continue
        near = range(max(0, c - close), min(len(white), c + close))
        burn = max(near, key=lambda n: white[n])
        if white[burn] > .5:  # A full flash hides the shot, so compare the pictures on both sides of it.
            before = next((n for n in range(burn, max(-1, burn - far), -1) if white[n] < .1), None)
            after = next((n for n in range(burn, min(len(white), burn + far)) if white[n] < .1), None)
            if before is not None and after is not None and same_colors(colors[before], colors[after]) > SAME_PLACE:
                continue
        if kept and c - kept[-1] < fps * .05:
            continue
        kept.append(c)
    return kept


def find_cuts(frames, fps=24):
    """Frame numbers where a new shot starts. Fast montages still need a visual check."""
    hsv, gray, pictures, white = [], [], [], []
    for f in frames:
        pictures.append(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY))
        white.append(float((f.min(-1) > 225).mean()))
        small = cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2HSV), (48, 48), interpolation=cv2.INTER_AREA)
        hsv.append(small.astype(np.float32))
        g = cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (64, 64), interpolation=cv2.INTER_AREA)
        gray.append(cv2.GaussianBlur(g, (5, 5), 0).astype(np.float32))
    change, shape = [], []
    for a, b, x, y in zip(hsv[:-1], hsv[1:], gray[:-1], gray[1:]):
        hue = np.abs(b[..., 0] - a[..., 0])
        hue = np.minimum(hue, 180 - hue).mean()
        change.append((hue + np.abs(b[..., 1:] - a[..., 1:]).mean((0, 1)).sum()) / 3)
        same = 1.0
        if x.std() > 4 and y.std() > 4:
            wide = cv2.copyMakeBorder(y, 6, 6, 6, 6, cv2.BORDER_REPLICATE)
            same = float(cv2.matchTemplate(wide, x, cv2.TM_CCOEFF_NORMED).max())
        shape.append(1 - same)
    d, e, cuts = np.array(change), np.array(shape), []
    for i in range(len(d)):
        near = np.r_[d[max(0, i - 4):i], d[i + 1:i + 5]]
        if not len(near):
            continue
        normal = d[i] > 9 and d[i] >= near.max() and d[i] > 2.2 * np.median(near) + 3 and e[i] > .08
        beside = np.r_[e[max(0, i - 1):i], e[i + 1:i + 2]]
        fast = e[i] > .38 and d[i] > 10 and e[i] >= beside.max()
        if normal or fast:
            cuts.append(i + 1)
    return without_flashes(cuts, pictures, hsv, white, fps)


def find_light(light, cuts, fps):
    """Fades from and to black, from the average brightness of each frame (0 to 255).
    Returns [{"kind", "start", "end", "keys": [[frame in the clip, opacity]]}]."""
    light, out, fps = np.asarray(light, float), [], float(fps)

    def keep(kind, start, values):
        out.append({"kind": kind, "start": start, "end": start + len(values), "keys": key_points(values)})

    edges = [0, *cuts, len(light)]
    for shot, at_end in ((light[:edges[1]], False), (light[edges[-2]:][::-1], True)):  # Fade in at the start, fade out at the end.
        full = float(np.median(shot)) if len(shot) else 0
        if full > 30 and shot[0] < 12:
            n = int(np.argmax(shot >= full * .95))
            if 3 <= n <= fps * 2:
                dark = 1 - np.minimum(1, shot[:n] / full)
                keep("fade", *((len(light) - n, dark[::-1]) if at_end else (0, dark)))
    return sorted(out, key=lambda e: e["start"])


def key_points(values, slack=.03):
    """Opacity key frames in percent, without the ones a straight line already covers."""
    keys, last = [0], 0
    for i in range(1, len(values)):
        line = np.interp(range(last, i + 1), [last, i], [values[last], values[i]])
        if np.abs(line - values[last:i + 1]).max() > slack:
            last = i - 1
            keys.append(last)
    return [[int(k), round(float(min(1, max(0, values[k]))) * 100, 1)] for k in dict.fromkeys([*keys, len(values) - 1])]


def watch(frames, total, tick):
    """Report progress while frames pass through. tick may raise to stop the work."""
    for n, f in enumerate(frames):
        if n % 12 == 0:
            tick(min(1, n / max(1, total)))
        yield f


def standard_rate(fps):
    """The nearest frame rate Premiere uses."""
    return min((Fraction(n * 1000, d) for n in (24, 25, 30, 50, 60) for d in (1000, 1001)), key=lambda r: abs(r - fps))


def make_standard(path, out):
    """Phone and web videos often have an uneven frame rate. Return a steady copy only when needed."""
    info = probe(path)
    rate = standard_rate(info["fps"])
    if info["fps"] == rate:
        return Path(path)
    r = subprocess.run(
        [tool("ffmpeg"), "-y", "-v", "error", "-nostdin", "-noautorotate", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0?", "-r", str(rate),
         "-fps_mode", "cfr", "-pix_fmt", "yuv420p", *encoder(), "-c:a", "aac", "-b:a", "256k", "-metadata:s:v:0", "rotate=0", str(out)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    if r.returncode:
        raise RuntimeError("The video could not be prepared: " + r.stderr[-300:])
    return Path(out)


def word_mask(frame, box, pad, color="#FFFFFF"):
    """Soft letter mask, from a frame where the word stands out from its background."""
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    bgr = np.array(list(bytes.fromhex(color.lstrip("#")))[::-1], np.float32)
    away = np.abs(frame[y0:y1 + pad, x0:x1 + pad] - bgr).max(-1)
    mask = np.zeros(frame.shape[:2], np.float32)
    mask[y0:y1 + pad, x0:x1 + pad] = np.clip((145 - away) / 100, 0, 1)
    return mask


def clean_frame(frame, mask, blend):
    """Remove a word from one frame."""
    ys, xs = np.where(mask > .02)
    if not len(ys):
        return frame
    m = 16
    y0, y1, x0, x1 = max(0, ys.min() - m), ys.max() + m, max(0, xs.min() - m), xs.max() + m
    part, a = frame[y0:y1, x0:x1].copy(), mask[y0:y1, x0:x1]
    touched = cv2.dilate((a > .02).astype(np.uint8), np.ones((7, 7), np.uint8))
    if blend == "difference":
        # White Difference text shows 255 - picture, so inside each letter the picture can be restored.
        inside = cv2.erode((a > .97).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
        part[inside] = 255 - part[inside]
        touched[inside] = 0
    out = frame.copy()
    out[y0:y1, x0:x1] = cv2.inpaint(part, touched, 4, cv2.INPAINT_TELEA)
    return out


def encoder():
    """NVIDIA encoder when it works, otherwise the normal one (for example on a Mac)."""
    r = subprocess.run(
        [tool("ffmpeg"), "-v", "error", "-nostdin", "-f", "lavfi", "-i", "color=s=256x256:d=0.1",
         "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True, creationflags=NO_WINDOW)
    if r.returncode == 0:
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "16", "-b:v", "0"]
    return ["-c:v", "libx264", "-crf", "15", "-preset", "fast"]


def write_video(frames, path, fps, size):
    w, h = size
    p = subprocess.Popen(
        [tool("ffmpeg"), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}",
         "-r", str(fps), "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
         *encoder(), "-g", "6", "-bf", "0", "-color_primaries", "bt709", "-color_trc", "bt709",
         "-colorspace", "bt709", "-movflags", "+faststart", str(path)],
        stdin=subprocess.PIPE, creationflags=NO_WINDOW)
    count = 0
    for f in frames:
        p.stdin.write(f.tobytes())
        count += 1
    p.stdin.close()
    if p.wait():
        raise RuntimeError("FFmpeg could not write " + Path(path).name)
    return count


def extract_sound(source, path, seconds):
    r = subprocess.run(
        [tool("ffmpeg"), "-y", "-v", "error", "-nostdin", "-i", str(source), "-vn", "-af", "apad",
         "-t", f"{seconds:.6f}", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(path)],
        capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode:
        raise RuntimeError("The soundtrack could not be saved: " + r.stderr[-300:])
