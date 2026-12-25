"""Run with: python -m unittest"""
import copy
import json
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as E
from pathlib import Path

import numpy as np

from reel_recreate import build, fonts, media
from reel_recreate.premiere_xml import Project, source_text

CUTS = [20, 45]


def scene(n):
    """Three clearly different textured shots."""
    i = sum(n >= c for c in CUTS)
    rng = np.random.default_rng(i)
    tiles = rng.integers(20 + 40 * i, 90 + 60 * i, (9, 16, 3), np.uint8)
    return np.kron(tiles, np.ones((40, 40, 1), np.uint8))


class Whole(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.reel = cls.dir / "my reel.mp4"
        silent = cls.dir / "silent.mp4"
        media.write_video((scene(n) for n in range(60)), silent, "30", (640, 360))
        subprocess.run([media.tool("ffmpeg"), "-v", "error", "-y", "-i", str(silent), "-f", "lavfi", "-i", "sine=d=2", "-c:v", "copy", str(cls.reel)], check=True)
        cls.plan = {"name": "Test", "rotate": 0, "output_size": [640, 360],
                    "styles": {"a": {"font": "Not-A-Font", "font_name": "Not A Font", "like": "helvetica-bold"}},
                    "text": [{"text": "Hé & <go>", "style": "a", "start": 5, "end": 30, "box": [200, 150, 400, 190], "clear_frame": 6, "blend": "difference"}]}
        cls.out = cls.dir / "out folder"
        cls.report = build.build(cls.plan, cls.reel, cls.out)
        cls.xml = E.parse(cls.out / "OPEN IN PREMIERE.xml").getroot()
        cls.main = cls.xml.findall("project/children/sequence")[1]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_cuts(self):
        self.assertEqual(self.report["reel"]["cuts"], CUTS)
        main = self.main.findall("media/video/track")
        self.assertEqual([(c.findtext("start"), c.findtext("end")) for c in main[0].findall("clipitem")], [("0", "20"), ("20", "45"), ("45", "60")])

    def test_only_two_timelines_at_the_top(self):
        self.assertEqual([x.tag for x in self.xml.find("project/children")], ["sequence", "sequence"])
        self.assertEqual([x.findtext("name") for x in self.xml.find("project/children")], ["COMPARE - original reel - by IGR!S", "Test - MAIN - by IGR!S"])

    def test_shot_nests(self):
        nests = self.main.findall("media/video/track/clipitem/sequence")
        self.assertEqual(len(nests), 3)
        for nest, (a, b) in zip(nests, self.report["shots"]):
            v1, v2 = nest.findall("media/video/track")
            self.assertEqual((v1.findtext("locked"), v1.findtext("clipitem/in"), v1.findtext("clipitem/out")), ("TRUE", str(a), str(b)))
            self.assertIsNone(v2.find("clipitem"))

    def test_links_resolve(self):
        sequences = {s.get("id") for s in self.xml.iter("sequence") if s.find("name") is not None}
        for c in self.xml.iter("clipitem"):
            if c.find("sequence") is not None:
                self.assertIn(c.find("sequence").get("id"), sequences)
        ids = [c.get("id") for c in self.xml.iter("clipitem")]
        self.assertEqual(len(ids), len(set(ids)))
        known = {f.get("id") for f in self.xml.iter("file") if len(f)}
        self.assertEqual({f.get("id") for f in self.xml.iter("file")}, known)

    def test_sound_once(self):
        tracks = self.main.findall("media/audio/track")
        self.assertEqual([t.findtext("clipitem/end") for t in tracks], ["60", "60"])

    def test_text_is_editable_with_fallback_font(self):
        clip = self.main.findall("media/video/track")[1].find("clipitem")
        self.assertEqual(clip.findtext("compositemode"), "difference")
        self.assertEqual(clip.findtext("name"), "Hé & <go>")
        self.assertIn("Not A Font is not on this computer", self.report["messages"][0])
        self.assertIn(self.report["text"][0]["font"], fonts.installed())

    def test_existing_folder_is_kept(self):
        with self.assertRaisesRegex(ValueError, "new folder"):
            build.build(self.plan, self.reel, self.out)

    def test_bad_plans_stop_before_writing(self):
        for change in ({"end": 99}, {"text": " "}, {"style": "zz"}, {"clear_frame": 60}, {"blend": "glow"}):
            plan = copy.deepcopy(self.plan)
            plan["text"][0].update(change)
            out = self.dir / "never"
            with self.subTest(change), self.assertRaises(ValueError):
                build.build(plan, self.reel, out)
            self.assertFalse(out.exists())


class Parts(unittest.TestCase):
    def test_text_record_holds_words_and_font(self):
        blob = source_text("नमस्ते", "Arial-BoldMT", 80, 0, "#FFFFFF")
        self.assertIn("नमस्ते".encode(), blob)
        self.assertIn(b"Arial-BoldMT", blob)

    def test_word_lands_on_its_box(self):
        name = fonts.choose("x", like="helvetica-bold")["used"]
        box = [100, 100, 300, 150]
        size, tracking = fonts.fit([("wanna", box)], name)
        x, y = fonts.place("wanna", box, name, size, tracking)
        m = np.asarray(fonts.draw("wanna", name, size, tracking, x, y, (640, 360)))
        ys, xs = np.where(m > 128)
        np.testing.assert_allclose([xs.min(), ys.min(), xs.max() + 1, ys.max() + 1], box, atol=1.5)

    def test_left_aligned_words_share_an_edge(self):
        name = fonts.choose("x", like="helvetica-bold")["used"]
        starts = []
        for text, right in (("I", 110), ("I just", 240)):
            x, _ = fonts.place(text, [100, 100, right, 150], name, 90, 0, "left")
            starts.append(x + fonts.ink(text, name)[0] * 90)
        np.testing.assert_allclose(starts, [100, 100])

    def test_one_line_shares_a_baseline_but_two_lines_do_not(self):
        rows = [{"y": y, "size": 100} for y in (500, 502, 620, 501)]
        build.level_baselines(rows, ["a", "a", "a", "b"])
        self.assertEqual([r["y"] for r in rows], [501, 501, 620, 501])

    def test_odd_frame_rate_is_refused(self):
        with self.assertRaises(ValueError):
            Project("x", 10, 10, "27/2")


class Light(unittest.TestCase):
    def test_fades(self):
        light = np.full(120, 80.)
        light[40:43] = 220  # a flash is left alone
        light[70:] = 140  # another shot
        light[110:] = np.linspace(140, 0, 10)  # fade to black
        found = media.find_light(light, [70], 24)
        self.assertEqual([(e["kind"], e["start"], e["end"]) for e in found], [("fade", 111, 120)])
        self.assertEqual(found[0]["keys"][-1], [8, 100.0])

    def test_changing_light_is_not_a_fade(self):
        self.assertEqual(media.find_light(80 + 30 * np.sin(np.arange(200) / 30), [], 24), [])

    def test_effect_clip(self):
        p = Project("T", 1920, 1080, 30)
        track = p.track(p.sequence("S", 60), "EFFECTS")
        p.still(track, "Fade", 10, 14, Path("fade.png"), [[0, 20], [3, 80]])
        c = track.find("clipitem")
        self.assertEqual((c.findtext("start"), c.findtext("end"), c.findtext("filter/effect/effectid")), ("10", "14", "opacity"))
        self.assertEqual([k.findtext("value") for k in c.iter("keyframe")], ["20", "80"])

if __name__ == "__main__":
    unittest.main()
