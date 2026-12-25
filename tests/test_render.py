"""Tests for Auto-Edit / Render Reel: streaming uploads, thumbnails, batched AI matching, and fast FFmpeg render."""
import http.client
import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from reel_recreate import app, media, render


def make_photo(path, color, size=(320, 480)):
    Image.new("RGB", size, color).save(path, format="JPEG")
    return path


def make_video(path, color, frames=20, fps=20, size=(320, 240), with_audio=False):
    def gen():
        for _ in range(frames):
            yield np.full((size[1], size[0], 3), color[::-1], np.uint8)
    if with_audio:
        silent = path.with_name(path.stem + "_silent.mp4")
        media.write_video(gen(), silent, str(fps), size)
        subprocess.run(
            [media.tool("ffmpeg"), "-v", "error", "-y", "-i", str(silent), "-f", "lavfi", "-i", f"sine=d={frames / fps:.2f}", "-c:v", "copy", "-c:a", "aac", str(path)],
            check=True,
        )
        silent.unlink(missing_ok=True)
    else:
        media.write_video(gen(), path, str(fps), size)
    return path


def make_sample_template(root, with_audio=True):
    folder = root / "Sample"
    mdir = folder / "media"
    mdir.mkdir(parents=True)
    make_video(mdir / "original-reel.mp4", (30, 60, 120), frames=40, fps=20, size=(360, 640), with_audio=with_audio)
    if with_audio:
        media.extract_sound(mdir / "original-reel.mp4", mdir / "original-sound.wav", 2.0)
    plan = {
        "name": "Sample",
        "output_size": [360, 640],
        "styles": {"s1": {"font": "Arial-BoldMT", "font_name": "Arial Bold", "like": "helvetica-bold", "align": "center"}},
        "text": [{"text": "Hello IGR!S", "style": "s1", "start": 4, "end": 30, "box": [40, 200, 320, 260], "clear_frame": 10, "blend": "normal", "color": "#FFFFFF"}],
    }
    report = {
        "reel": {"width": 360, "height": 640, "fps": "20", "frames": 40, "audio": with_audio},
        "shots": [[0, 15], [15, 30], [30, 40]],
        "text": [{"text": "Hello IGR!S", "start": 4, "end": 30, "font": "Arial-BoldMT", "size": 36, "tracking": 0.0, "x": 80, "y": 250, "blend": "normal", "color": "#FFFFFF"}],
        "effects": [],
        "messages": [],
    }
    (folder / "plan.json").write_text(json.dumps(plan), "utf-8")
    (folder / "report.json").write_text(json.dumps(report), "utf-8")
    return folder, plan, report


class RenderTest(unittest.TestCase):
    def test_safe_filename_and_material_ops(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mat = root / "user_material"
            mat.mkdir()
            p1 = render.safe_filename("../../weird:name?.jpg", mat)
            self.assertEqual(p1.parent, mat)
            self.assertTrue(p1.name.endswith(".jpg"))
            p1.write_bytes(b"a")
            p2 = render.safe_filename("../../weird:name?.jpg", mat)
            self.assertNotEqual(p1.name, p2.name)
            with self.assertRaises(ValueError):
                render.safe_filename("virus.exe", mat)
            self.assertEqual(len(render.list_material(root)), 1)
            render.delete_material(root, p1.name)
            self.assertEqual(render.list_material(root), [])

    def test_thumbnails_and_batched_matching_with_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, plan, report = make_sample_template(root, with_audio=False)
            mat = folder / "user_material"
            mat.mkdir()
            photo = make_photo(mat / "sunset's #1.jpg", (240, 120, 40))
            vid = make_video(mat / "clip 'short'.mp4", (40, 180, 220), frames=12, fps=20)

            p_info = render.probe_media(photo)
            v_info = render.probe_media(vid)
            self.assertEqual(p_info["kind"], "photo")
            self.assertEqual(v_info["kind"], "video")
            self.assertAlmostEqual(v_info["duration"], 0.6, delta=0.15)
            self.assertEqual(len(render.extract_thumbnails(photo, p_info)), 1)
            self.assertGreaterEqual(len(render.extract_thumbnails(vid, v_info)), 1)

            calls = []
            class FakeModel:
                model = "gemini-2.5-flash"
                def ask(self, system, text, images, schema):
                    calls.append(len(images))
                    if "clips" in schema["properties"]:
                        return {"clips": [{"index": 1, "summary": "Warm sunset photo", "mood": "calm", "subjects": "sky"},
                                          {"index": 2, "summary": "Blue motion clip", "mood": "fast", "subjects": "water"}]}
                    return {"matches": [{"scene": 1, "clip": 2, "reason": "motion opener"}, {"scene": 2, "clip": 1, "reason": "calm middle"}]}

            clips = [
                {"index": 1, "name": photo.name, "path": str(photo), **p_info, "thumbs": render.extract_thumbnails(photo, p_info)},
                {"index": 2, "name": vid.name, "path": str(vid), **v_info, "thumbs": render.extract_thumbnails(vid, v_info)},
            ]
            scenes = render._build_scenes(plan, report, folder)
            matches = render.match_scenes(scenes, clips, lambda: FakeModel())
            self.assertEqual(len(matches), 3)  # Scene 3 auto-filled by smart reuse!
            self.assertEqual([m["clip"] for m in matches[:2]], [2, 1])
            self.assertTrue(len(calls) >= 2)
            self.assertTrue(all(n <= 12 for n in calls))

    def test_render_final_reel_with_and_without_audio(self):
        for with_audio in (True, False):
            with self.subTest(with_audio=with_audio), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                folder, plan, report = make_sample_template(root, with_audio=with_audio)
                mat = folder / "user_material"
                mat.mkdir()
                make_photo(mat / "photo '1'.jpg", (200, 80, 50), size=(640, 360))
                make_video(mat / "clip #2.mp4", (50, 180, 90), frames=12, fps=20, size=(480, 360))  # shorter than 15 frames -> slowed/looped
                match_plan = {
                    "scenes": [
                        {"scene": 1, "start_s": 0.0, "end_s": 0.75, "duration_s": 0.75, "clip_name": "clip #2.mp4", "clip_kind": "video", "clip_duration": 0.6},
                        {"scene": 2, "start_s": 0.75, "end_s": 1.5, "duration_s": 0.75, "clip_name": "photo '1'.jpg", "clip_kind": "photo", "clip_duration": None},
                        {"scene": 3, "start_s": 1.5, "end_s": 2.0, "duration_s": 0.5, "clip_name": "clip #2.mp4", "clip_kind": "video", "clip_duration": 0.6},
                    ]
                }
                out = render.render_final_reel(folder, match_plan)
                self.assertTrue(out.is_file())
                info = render.probe_media(out)
                self.assertEqual((info["width"], info["height"]), (360, 640))
                self.assertEqual(info["has_audio"], with_audio)
                self.assertAlmostEqual(info["duration"], 2.0, delta=0.25)

    def test_streaming_upload_and_final_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            folder, _, _ = make_sample_template(data / "output", with_audio=False)
            server = app.serve(0, data, show=False)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            def req(method, path, body=None, headers=None):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                try:
                    c.request(method, path, body, headers or {})
                    resp = c.getresponse()
                    return resp.status, dict(resp.getheaders()), resp.read()
                finally:
                    c.close()

            try:
                _, _, home = req("GET", "/")
                token = home.decode().split('data-token="')[1].split('"')[0]

                # Upload multiple batches with special chars; confirm nothing gets cleared.
                for fname in ("batch1 'a'.jpg", "batch2 #b.png"):
                    payload = b"\xff\xd8\xff\xe0" + b"0" * 4096
                    status, _, raw = req("POST", "/api/material/upload", payload, {
                        "X-Token": token,
                        "X-Template": folder.name,
                        "X-Name": fname,
                    })
                    body = json.loads(raw)
                    self.assertEqual(status, 200, body)

                _, _, raw = req("GET", f"/api/material/list/{folder.name}")
                listed = json.loads(raw)
                self.assertEqual(len(listed["files"]), 2)

                # Serve final_reel.mp4 with download header.
                (folder / "final_reel.mp4").write_bytes(b"fake-mp4-data")
                status, headers, raw = req("GET", f"/final/{folder.name}?download=1")
                self.assertEqual(status, 200)
                self.assertIn("attachment", headers.get("Content-Disposition") or "")
                self.assertEqual(raw, b"fake-mp4-data")
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
