"""Analyse a reel, or build its Premiere template folder from a plan.

python -m reel_recreate.build analyse REEL [--rotate 270]
python -m reel_recreate.build build PLAN REEL OUTPUT_FOLDER
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import cv2
import numpy as np

from . import fonts, media
from .premiere_xml import BLENDS, Project


def analyse(reel, rotate=None, tick=lambda share: None):
    info = media.probe(reel)
    rotate = info["rotate"] if rotate is None else rotate
    w, h = media.upright(info, rotate)
    small = 240 / max(w, h)  # The size the cut rules were tested at.
    light = []

    def pictures():
        for f in media.watch(media.read_frames(reel, rotate), info["frames"], tick):
            f = cv2.resize(f, (round(w * small), round(h * small)), interpolation=cv2.INTER_AREA)
            light.append(float(f.mean()))
            yield f

    cuts = media.find_cuts(pictures(), float(info["fps"]))
    return {"file": Path(reel).name, "sha256": media.digest(reel), "rotate": rotate, "width": w, "height": h,
            "fps": str(info["fps"]), "frames": info["frames"], "audio": info["audio"], "cuts": cuts, "effects": media.find_light(light, cuts, info["fps"])}


def prepare_text(plan, scale):
    """Turn measured word boxes into Premiere text, with one size per style."""
    styles, rows, messages = {}, [], []
    for name, s in plan["styles"].items():
        font = fonts.choose(s["font"], s.get("font_name"), s.get("like", "any"))
        if font["message"] and font["message"] not in messages:
            messages.append(font["message"])
        words = [(t["text"], [v * scale for v in t["box"]]) for t in plan["text"] if t["style"] == name]
        styles[name] = font, *fonts.fit(words, font["used"])
    for t in plan["text"]:
        font, size, tracking = styles[t["style"]]
        x, y = fonts.place(t["text"], [v * scale for v in t["box"]], font["used"], size, tracking, plan["styles"][t["style"]].get("align", "center"))
        rows.append({"text": t["text"], "start": t["start"], "end": t["end"], "font": font["used"], "wanted_font": font["wanted"],
                     "size": round(size, 2), "tracking": round(tracking, 5), "x": round(x, 2), "y": round(y, 2),
                     "blend": t.get("blend", "normal"), "color": t.get("color", "#FFFFFF")})
    level_baselines(rows, [t["style"] for t in plan["text"]])
    return rows, messages


def level_baselines(rows, styles):
    """Words of one style on the same line share one baseline; measuring leaves them 1-2 px apart."""
    left = list(range(len(rows)))
    while left:
        first = left[0]
        line = [i for i in left if styles[i] == styles[first] and abs(rows[i]["y"] - rows[first]["y"]) < rows[first]["size"] * .06]
        y = round(sum(rows[i]["y"] for i in line) / len(line), 2)
        for i in line:
            rows[i]["y"] = y
        left = [i for i in left if i not in line]


def clean_guide(reel, plan, size, scale):
    """The reference picture without its baked-in words, so editable words are not doubled."""
    masks = {}
    for n, f in enumerate(media.read_frames(reel, plan["rotate"], size)):
        for i, t in enumerate(plan["text"]):
            if t["clear_frame"] == n:
                masks[i] = media.word_mask(f, [v * scale for v in t["box"]], 5, t.get("color", "#FFFFFF"))
    for n, f in enumerate(media.read_frames(reel, plan["rotate"], size)):
        for i, t in enumerate(plan["text"]):
            if t["start"] <= n < t["end"]:
                f = media.clean_frame(f, masks[i], t.get("blend", "normal"))
        yield f


def check_plan(plan, found):
    if plan.get("sha256") and plan["sha256"] != found["sha256"]:
        raise ValueError("This plan was made for a different video.")
    w, h = plan["output_size"]
    if abs(w / found["width"] - h / found["height"]) > .01:
        raise ValueError("The output shape must match the reel.")
    for t in plan["text"]:
        if not t["text"].strip() or not 0 <= t["start"] < t["end"] <= found["frames"]:
            raise ValueError(f"Text '{t['text']}' is empty or outside the video.")
        if t["style"] not in plan["styles"]:
            raise ValueError(f"Text '{t['text']}' uses an unknown style.")
        if t.get("blend", "normal") not in BLENDS:
            raise ValueError(f"Text '{t['text']}' uses an unsupported blend mode.")
        if not 0 <= t["clear_frame"] < found["frames"]:
            raise ValueError(f"Text '{t['text']}' has no usable clear frame.")


def build(plan, reel, out, tick=lambda share: None, found=None, sound_file=None):
    reel, out = Path(reel).resolve(strict=True), Path(out).resolve()
    if out.exists() and any(out.iterdir()):
        raise ValueError("Choose a new folder. The existing template was kept.")
    found = found or analyse(reel, plan["rotate"], lambda share: tick(share * .2))
    check_plan(plan, found)
    size, frames = tuple(plan["output_size"]), found["frames"]
    scale = size[0] / found["width"]
    prepare_text(plan, scale)  # Stop before the long work if the text cannot be built.
    folder = out / "media"
    folder.mkdir(parents=True)
    tick(.2)
    effects = found.get("effects", [])
    if effects:
        cv2.imwrite(str(folder / "fade.png"), np.zeros((size[1], size[0], 3), np.uint8))
    guide, original, sound = folder / "guide-without-text.mp4", folder / "original-reel.mp4", folder / "original-sound.wav"
    for step, (frames_in, path) in enumerate(((clean_guide(reel, plan, size, scale), guide), (media.read_frames(reel, plan["rotate"], size), original))):
        written = media.write_video(media.watch(frames_in, frames, lambda share: tick(.2 + .38 * (step + share))), path, found["fps"], size)
        if written != frames:
            raise RuntimeError(f"{path.name} has {written} frames, expected {frames}.")
    if found["audio"]:
        if sound_file and Path(sound_file).is_file():
            shutil.copy2(sound_file, sound)
        else:
            media.extract_sound(reel, sound, float(frames / media.probe(reel)["fps"]))
    report = write_xml(plan, found, out)
    tick(1)
    return report


def write_xml(plan, found, out):
    """The timeline alone, from media that is already there. Takes a moment, so nothing is rendered again."""
    out = Path(out).resolve()
    size, frames, name = tuple(plan["output_size"]), found["frames"], plan["name"]
    scale, folder = size[0] / found["width"], out / "media"
    guide, original, sound = folder / "guide-without-text.mp4", folder / "original-reel.mp4", folder / "original-sound.wav"
    cuts = (set(found["cuts"]) | set(plan.get("add_cuts", []))) - set(plan.get("ignore_cuts", []))
    edges = [0, *sorted(c for c in cuts if 0 < c < frames), frames]
    shots = list(zip(edges[:-1], edges[1:]))
    text, messages = prepare_text(plan, scale)
    p = Project(name, *size, found["fps"])

    effects = found.get("effects", [])
    compare = p.sequence("COMPARE - original reel - by IGR!S", frames)
    main = p.sequence(f"{name} - MAIN - by IGR!S", frames)
    picture = p.track(main, "SHOTS")
    for i, (a, b) in enumerate(shots, 1):
        # Written inside the main timeline, as Premiere does itself, so it is not a timeline of its own.
        nest = p.sequence(f"Shot {i:02}", b - a, p.clip(picture, f"Shot {i:02}", a, b))
        v1 = p.track(nest, "V1 Reference")
        p.file(p.clip(v1, "Reference", 0, b - a, a), guide, frames, "video")
        p.close(v1, locked=True)
        p.close(p.track(nest, "V2 YOUR VIDEO"))
    p.close(picture)
    if effects:
        light = p.track(main, "EFFECTS")
        for e in effects:
            p.still(light, "Fade", e["start"], e["end"], folder / "fade.png", e["keys"])
        p.close(light)
    words = p.track(main, "TEXT - editable")
    for row in text:
        p.text(words, row)
    p.close(words)
    whole = p.track(compare, "Original")
    p.file(p.clip(whole, "Original reel", 0, frames), original, frames, "video")
    p.close(whole)
    if found["audio"]:
        p.sound(main, sound, frames)
    p.save(out / "OPEN IN PREMIERE.xml")
    report = {"reel": found, "shots": shots, "text": text, "messages": messages, "effects": effects}
    (out / "plan.json").write_text(json.dumps(plan, indent=2, ensure_ascii=False), "utf-8")
    (out / "report.json").write_text(json.dumps(report, indent=2), "utf-8")
    return report


def preview(folder, wanted, sheet):
    """Our own estimate beside the original (original, ours, guide). Not a Premiere render."""
    folder = Path(folder)
    text = json.loads((folder / "report.json").read_text("utf-8"))["text"]
    rows, scores, masks = [], {}, {}
    pairs = zip(media.read_frames(folder / "media/guide-without-text.mp4"), media.read_frames(folder / "media/original-reel.mp4"))
    for n, (guide, original) in enumerate(pairs):
        if n not in wanted:
            continue
        h, w = guide.shape[:2]
        out = guide.astype(np.float32)
        for i, t in enumerate(text):
            if t["start"] <= n < t["end"]:
                if i not in masks:
                    m = fonts.draw(t["text"], t["font"], t["size"], t["tracking"], t["x"], t["y"], (w, h))
                    masks[i] = np.asarray(m, np.float32)[..., None] / 255
                top = 255 - out if t["blend"] == "difference" else 255
                out = out * (1 - masks[i]) + top * masks[i]
        out = out.round().astype(np.uint8)
        band = slice(h // 2 - 90, h // 2 + 90)
        scores[n] = round(float(np.abs(out[band].astype(int) - original[band]).mean()), 2)
        rows.append(np.hstack([x[band, :1100] for x in (original, out, guide)]))
    cv2.imwrite(str(sheet), cv2.resize(np.vstack(rows), None, fx=.55, fy=.55, interpolation=cv2.INTER_AREA))
    return scores


def main():
    ap = argparse.ArgumentParser(prog="reel_recreate")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyse")
    a.add_argument("reel")
    a.add_argument("--rotate", type=int, choices=[0, 90, 180, 270])
    b = sub.add_parser("build")
    for k in ("plan", "reel", "out"):
        b.add_argument(k)
    x = ap.parse_args()
    if x.cmd == "analyse":
        print(json.dumps(analyse(x.reel, x.rotate)))
        return
    r = build(json.loads(Path(x.plan).read_text("utf-8")), x.reel, x.out)
    print(f"{len(r['shots'])} shots, {len(r['text'])} editable text clips", *r["messages"], sep="\n")


if __name__ == "__main__":
    main()
