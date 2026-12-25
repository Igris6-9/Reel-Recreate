"""Write Final Cut Pro 7 XML, which Premiere Pro opens with File > Import."""
from __future__ import annotations

import base64
import copy
import hashlib
import struct
import uuid
import xml.etree.ElementTree as E
from fractions import Fraction
from pathlib import Path

ASSETS = Path(__file__).parent / "assets"
TICKS = 254016000000
TEXT_START = 914457600000000  # Premiere graphics start at one hour.
BLENDS = {"normal", "difference", "overlay", "screen", "multiply"}


def add(parent, tag, value=None, **attrs):
    n = E.SubElement(parent, tag, attrs)
    if value is not None:
        n.text = str(value)
    return n


def put(parent, tag, value):
    n = parent.find(tag)
    (add(parent, tag) if n is None else n).text = str(value)


def source_text(text, font, size, tracking, color):
    """Premiere's own text record, changed to our words and style (placed by baseline start)."""
    b = bytearray((ASSETS / "source-text.bin").read_bytes())

    def target(p):
        return p + struct.unpack_from("<I", b, p)[0]

    def field(table, index):
        vt = table - struct.unpack_from("<i", b, table)[0]
        offset = struct.unpack_from("<H", b, vt + 4 + index * 2)[0]
        if not offset:
            raise ValueError("The Premiere text record is missing a field.")
        return table + offset

    def align():
        while len(b) % 4:
            b.append(0)

    def string(pointer, value):
        raw = value.encode("utf-8")
        align()
        start = len(b)
        b.extend(struct.pack("<I", len(raw)) + raw + b"\0")
        struct.pack_into("<I", b, pointer, start - pointer)

    doc = target(field(target(12), 0))
    run = target(target(field(doc, 0)) + 4)
    style = target(field(run, 1))
    string(target(field(doc, 1)) + 4, font)
    string(field(run, 0), text)
    struct.pack_into("<f", b, field(style, 1), size)
    struct.pack_into("<f", b, field(style, 8), tracking * 1000)
    b[field(doc, 11)] = 0
    b[field(style, 3)] = 1
    b[field(style, 5)] = 0
    align()
    start = len(b)
    b.extend(struct.pack("<HHHHH", 10, 8, 4, 5, 6) + b"\0\0")
    table = len(b)
    b.extend(struct.pack("<i", table - start) + bytes.fromhex(color.lstrip("#")) + b"\0")
    pointer = field(style, 2)
    struct.pack_into("<I", b, pointer, table - pointer)
    struct.pack_into("<I", b, field(style, 20), 0)
    # Without a paragraph box, Position means the start of the baseline.
    vt = doc - struct.unpack_from("<i", b, doc)[0]
    for k in (2, 3, 4, 5, 32):
        if 4 + k * 2 < struct.unpack_from("<H", b, vt)[0]:
            struct.pack_into("<H", b, vt + 4 + k * 2, 0)
    align()
    struct.pack_into("<I", b, 0, len(b) - 12)
    return bytes(b)


class Project:
    def __init__(self, name, width, height, fps):
        self.w, self.h, self.fps = width, height, Fraction(fps)
        self.base = round(self.fps)
        if self.fps not in (self.base, Fraction(self.base * 1000, 1001)):
            raise ValueError(f"Frame rate {self.fps} must be converted to a standard one first.")
        self.root = E.Element("xmeml", version="5")
        p = add(self.root, "project")
        add(p, "name", name)
        self.items, self.count, self.files = add(p, "children"), 0, set()

    def uid(self, kind):
        self.count += 1
        return f"{kind}-{self.count}"

    def rate(self, parent):
        r = add(parent, "rate")
        add(r, "timebase", self.base)
        add(r, "ntsc", "FALSE" if self.fps.denominator == 1 else "TRUE")

    def picture(self, parent):
        s = add(parent, "samplecharacteristics")
        self.rate(s)
        for k, v in (("width", self.w), ("height", self.h), ("anamorphic", "FALSE"),
                     ("pixelaspectratio", "square"), ("fielddominance", "none")):
            add(s, k, v)

    def sequence(self, name, frames, parent=None):
        s = add(self.items if parent is None else parent, "sequence", id=self.uid("sequence"))
        add(s, "name", name)
        add(s, "duration", frames)
        self.rate(s)
        tc = add(s, "timecode")
        self.rate(tc)
        for k, v in (("string", "00:00:00:00"), ("frame", 0), ("displayformat", "NDF")):
            add(tc, k, v)
        m = add(s, "media")
        self.picture(add(add(m, "video"), "format"))
        add(m, "audio")
        return s

    def track(self, sequence, name):
        return add(sequence.find("media/video"), "track", **{"MZ.TrackName": name})

    @staticmethod
    def close(track, locked=False):
        add(track, "enabled", "TRUE")
        add(track, "locked", "TRUE" if locked else "FALSE")

    def clip(self, track, name, start, end, source_in=0):
        c = add(track, "clipitem", id=self.uid("clip"))
        add(c, "name", name)
        add(c, "enabled", "TRUE")
        add(c, "duration", source_in + end - start)
        self.rate(c)
        for k, v in (("start", start), ("end", end), ("in", source_in), ("out", source_in + end - start)):
            add(c, k, v)
        return c

    def file(self, clip, path, frames, kind):
        path = Path(path).resolve()
        key = "file-" + path.stem.lower()
        f = add(clip, "file", id=key)
        if key in self.files:
            return
        self.files.add(key)
        add(f, "name", path.name)
        add(f, "pathurl", path.as_uri().replace("file:///", "file://localhost/"))
        self.rate(f)
        add(f, "duration", frames)
        m = add(f, "media")
        if kind == "video":
            self.picture(add(m, "video"))
        else:
            a = add(m, "audio")
            self.sound_format(a)
            add(a, "channelcount", 2)

    def still(self, track, name, start, end, path, keys):
        """A picture clip whose opacity follows keys: [[frame in the clip, percent]]."""
        c = self.clip(track, name, start, end)
        self.file(c, path, end - start, "video")
        e = add(add(c, "filter"), "effect")
        for k, v in (("name", "Opacity"), ("effectid", "opacity"), ("effectcategory", "motion"), ("effecttype", "motion"), ("mediatype", "video")):
            add(e, k, v)
        q = add(e, "parameter", authoringApp="PremierePro")
        for k, v in (("parameterid", "opacity"), ("name", "opacity"), ("valuemin", 0), ("valuemax", 100), ("value", keys[0][1])):
            add(q, k, v)
        for when, value in keys if len(keys) > 1 else []:
            key = add(q, "keyframe")
            add(key, "when", when)
            add(key, "value", value)

    @staticmethod
    def sound_format(parent):
        s = add(parent, "samplecharacteristics")
        add(s, "depth", 16)
        add(s, "samplerate", 48000)

    def sound(self, sequence, path, frames):
        audio = sequence.find("media/audio")
        add(audio, "numOutputChannels", 2)
        self.sound_format(add(audio, "format"))
        ids = [self.uid("sound"), self.uid("sound")]
        for ch in (1, 2):
            t = add(audio, "track", premiereTrackType="Stereo", currentExplodedTrackIndex=str(ch - 1), totalExplodedTrackCount="2")
            c = self.clip(t, "Original sound", 0, frames)
            c.set("id", ids[ch - 1])
            c.set("premiereChannelType", "stereo")
            self.file(c, path, frames, "audio")
            st = add(c, "sourcetrack")
            add(st, "mediatype", "audio")
            add(st, "trackindex", ch)
            for i, other in enumerate(ids, 1):
                link = add(c, "link")
                for k, v in (("linkclipref", other), ("mediatype", "audio"), ("trackindex", i), ("clipindex", 1), ("groupindex", 1)):
                    add(link, k, v)
            add(t, "enabled", "TRUE")
            add(t, "locked", "FALSE")
            add(t, "outputchannelindex", ch)

    def text(self, track, row):
        """One editable Premiere text clip."""
        start, end, blend = row["start"], row["end"], row.get("blend", "normal")
        if blend not in BLENDS:
            raise ValueError(f"Unsupported blend mode: {blend}")
        c = self.clip(track, row["text"], start, end, 3600 * self.base)
        add(c, "pproTicksIn", TEXT_START)
        add(c, "pproTicksOut", TEXT_START + round((end - start) * TICKS / self.fps))
        add(c, "compositemode", blend)
        f = add(c, "file", id=self.uid("graphic"))
        add(f, "name", "Graphic")
        add(f, "mediaSource", "GraphicAndType")
        self.rate(f)
        self.picture(add(add(f, "media"), "video"))
        effect = copy.deepcopy(E.parse(ASSETS / "native-text-effect.xml").getroot())
        add(c, "filter").append(effect)
        put(effect, "name", row["text"])
        params = {p.findtext("parameterid"): p for p in effect.findall("parameter")}
        blob = source_text(row["text"], row["font"], row["size"], row["tracking"], row.get("color", "#FFFFFF"))
        put(params["1"], "value", base64.b64encode(blob).decode())
        put(params["1"], "hash", str(uuid.UUID(hex=hashlib.md5(blob).hexdigest()[:24] + f"{len(blob) + 12:08x}")))
        values = {"2": "false", "3": f"{row['x'] / self.w:.10g}:{row['y'] / self.h:.10g}", "4": "100.", "5": "100.",
                  "6": "true", "7": "0.", "8": "100.", "9": "0:0", "19": self.w, "20": self.h}
        for k, v in values.items():
            tail = ",0,0,0,0,0,0" + (",5,4,0,0,0,0" if k in ("3", "9") else "")
            put(params[k], "value", f"-91445760000000000,{v}{tail}")

    def save(self, path):
        E.indent(self.root)
        Path(path).write_bytes(b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + E.tostring(self.root, encoding="utf-8"))
