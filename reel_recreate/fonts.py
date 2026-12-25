"""Find fonts on Windows/macOS/Linux, pick a close substitute, and size words to fit."""
from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path

from fontTools.ttLib import TTCollection, TTFont
from PIL import Image, ImageDraw, ImageFont

# Close alternatives that are often already installed, best first.
CLOSE = {
    "helvetica-bold": ["HelveticaNeue-Bold", "Helvetica-Bold", "Arial-BoldMT", "LiberationSans-Bold"],
    "helvetica": ["HelveticaNeue", "Helvetica", "ArialMT", "LiberationSans"],
    "condensed": ["Impact", "Anton-Regular", "BebasNeue-Regular", "ArialNarrow-Bold"],
    "serif": ["TimesNewRomanPSMT", "Georgia", "Times-Roman"],
    "serif-bold": ["TimesNewRomanPS-BoldMT", "Georgia-Bold", "Times-Bold"],
    "script": ["SegoeScript", "SnellRoundhand", "InkFree"],
    "any": ["Arial-BoldMT", "ArialMT", "Helvetica"],
}


def folders():
    home = Path.home()
    if sys.platform == "win32":
        return [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
                Path(os.environ.get("LOCALAPPDATA", home)) / "Microsoft/Windows/Fonts"]
    if sys.platform == "darwin":
        return [Path("/System/Library/Fonts"), Path("/Library/Fonts"), home / "Library/Fonts"]
    return [Path("/usr/share/fonts"), home / ".fonts", home / ".local/share/fonts"]


@lru_cache(maxsize=1)
def installed():
    """PostScript name -> (file, index, full name)."""
    found = {}
    for path in (p for d in folders() if d.is_dir() for p in d.rglob("*")):
        ext = path.suffix.lower()
        if ext not in (".ttf", ".otf", ".ttc", ".otc"):
            continue
        try:
            faces = TTCollection(str(path), lazy=True).fonts if ext in (".ttc", ".otc") else [TTFont(str(path), lazy=True)]
            for i, face in enumerate(faces):
                ps = face["name"].getDebugName(6)
                if ps:
                    found.setdefault(ps, (str(path), i, face["name"].getDebugName(4) or ps))
                face.close()
        except Exception:
            continue  # One damaged font must not stop the scan.
    return found


def plain(name):
    return "".join(c for c in (name or "").lower() if c.isalnum())


def choose(wanted, wanted_name=None, like="any"):
    """The wanted font, or an installed substitute with a clear message."""
    have = installed()
    if wanted in have:
        return {"wanted": wanted, "used": wanted, "message": None}
    # "Helvetica Neue Bold", "HelveticaNeueBold" and "HelveticaNeue-Bold" are the same font.
    names = {plain(wanted), plain(wanted_name)} - {""}
    for ps, (_, _, full) in have.items():
        if plain(ps) in names or plain(full) in names:
            return {"wanted": wanted, "used": ps, "message": None}
    for name in CLOSE.get(like, []) + CLOSE["any"]:
        if name in have:
            return {"wanted": wanted, "used": name, "message": (
                f"The font {wanted_name or wanted} is not on this computer. Install it, then press Check again. "
                f"Until then, {have[name][2]} is used.")}
    raise ValueError("No usable font was found on this computer.")


def _letters(text, font, tracking):
    """(letter, x) for each letter, with kerning and letter spacing in pixels."""
    x = 0.0
    for i, ch in enumerate(text):
        yield ch, x
        after = text[i + 1] if i + 1 < len(text) else ""
        x += font.getlength(ch + after) - (font.getlength(after) if after else 0) + tracking


def _shape(ch, font):
    """The drawn part of a letter. Pillow's own getbbox also counts the empty side margins."""
    mask, (dx, dy) = font.getmask2(ch, mode="L", anchor="ls")
    a, b, c, d = mask.getbbox()
    return a + dx, b + dy, c + dx, d + dy


def ink(text, font_name, tracking=0.0):
    """Ink box from the start of the baseline, as fractions of the font size."""
    path, index, _ = installed()[font_name]
    font = ImageFont.truetype(path, 1000, index=index)
    b = [(x + q[0], q[1], x + q[2], q[3]) for ch, x in _letters(text, font, tracking * 1000) if ch.strip()
         for q in [_shape(ch, font)]]
    return min(q[0] for q in b) / 1000, min(q[1] for q in b) / 1000, max(q[2] for q in b) / 1000, max(q[3] for q in b) / 1000


def fit(rows, font_name):
    """One size and letter spacing for all words of a style. rows = [(text, measured box)]."""
    inks = [ink(t, font_name) for t, _ in rows]
    size = sum(b[3] - b[1] for _, b in rows) / sum(i[3] - i[1] for i in inks)
    text, box = max(rows, key=lambda r: len(r[0]))
    natural = ink(text, font_name)
    tracking = ((box[2] - box[0]) / size - (natural[2] - natural[0])) / max(1, len(text) - 1)
    return size, tracking


def place(text, box, font_name, size, tracking, align="center"):
    """Left start and baseline that put the new word over the measured word."""
    i = ink(text, font_name, tracking)
    x = {"left": box[0] - i[0] * size, "right": box[2] - i[2] * size,
         "center": (box[0] + box[2] - (i[0] + i[2]) * size) / 2}[align]
    return x, (box[1] + box[3] - (i[1] + i[3]) * size) / 2


def draw(text, font_name, size, tracking, x, y, canvas):
    """Grey letter mask, used only for our own preview check."""
    path, index, _ = installed()[font_name]
    s = 3
    font = ImageFont.truetype(path, size * s, index=index)
    im = Image.new("L", (canvas[0] * s, canvas[1] * s))
    d = ImageDraw.Draw(im)
    measure = ImageFont.truetype(path, 1000, index=index)  # Small sizes round their widths.
    for ch, dx in _letters(text, measure, tracking * 1000):
        d.text((x * s + dx * size * s / 1000, y * s), ch, font=font, fill=255, anchor="ls")
    return im.resize(canvas, Image.Resampling.LANCZOS)
