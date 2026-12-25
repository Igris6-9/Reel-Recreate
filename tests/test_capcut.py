"""Tests for CapCut Desktop draft export and registration."""
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from reel_recreate import app, capcut


def make_template(root):
    folder = root / "Sample Reel"
    media = folder / "media"
    media.mkdir(parents=True)
    (media / "guide-without-text.mp4").write_bytes(b"video")
    (media / "original-sound.wav").write_bytes(b"audio")
    (media / "fade.png").write_bytes(b"png")
    (media / "cover.jpg").write_bytes(b"jpg")
    plan = {
        "name": "Sample Reel",
        "output_size": [1080, 1920],
        "styles": {"s1": {"font": "Arial-BoldMT", "font_name": "Arial Bold", "like": "helvetica-bold", "align": "center"}},
        "text": [
            {"text": "First", "style": "s1", "start": 0, "end": 30, "box": [100, 200, 300, 260], "clear_frame": 10, "blend": "normal", "color": "#FF0000"},
            {"text": "Overlap", "style": "s1", "start": 15, "end": 45, "box": [270, 480, 540, 560], "clear_frame": 20, "blend": "normal", "color": "#FFFFFF"},
        ],
    }
    report = {
        "reel": {"width": 540, "height": 960, "fps": "30", "frames": 60, "audio": True},
        "shots": [[0, 20], [20, 60]],
        "text": [
            {"text": "First", "start": 0, "end": 30, "font": "Arial-BoldMT", "wanted_font": "Arial-BoldMT", "size": 90, "tracking": 0.0, "x": 200, "y": 460, "blend": "normal", "color": "#FF0000"},
            {"text": "Overlap", "start": 15, "end": 45, "font": "Arial-BoldMT", "wanted_font": "Arial-BoldMT", "size": 90, "tracking": 0.0, "x": 540, "y": 1040, "blend": "normal", "color": "#FFFFFF"},
        ],
        "effects": [{"kind": "fade", "start": 0, "end": 10, "keys": [[0, 100.0], [9, 0.0]]}],
        "messages": [],
    }
    (folder / "plan.json").write_text(json.dumps(plan), "utf-8")
    (folder / "report.json").write_text(json.dumps(report), "utf-8")
    return folder, plan, report


class CapCutTest(unittest.TestCase):
    def test_write_draft_structure_and_refs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, plan, report = make_template(root)
            out = root / "drafts/Sample Reel"
            info = capcut.write_draft(plan, report, folder, out, name="Sample Reel", draft_root=root / "drafts")
            content = json.loads((out / "draft_content.json").read_text("utf-8"))
            meta = json.loads((out / "draft_meta_info.json").read_text("utf-8"))

            self.assertEqual(content["canvas_config"], {"height": 1920, "ratio": "original", "width": 1080})
            self.assertEqual(content["duration"], 2_000_000)
            self.assertTrue((out / "draft_cover.jpg").is_file())
            self.assertEqual(meta["draft_id"], info["id"])
            self.assertEqual(len(meta["draft_materials"][0]["value"]), 2)  # video + fade photo
            self.assertEqual(len(meta["draft_materials"][1]["value"]), 1)  # audio

            video_tracks = [t for t in content["tracks"] if t["type"] == "video"]
            text_tracks = [t for t in content["tracks"] if t["type"] == "text"]
            audio_tracks = [t for t in content["tracks"] if t["type"] == "audio"]
            self.assertEqual(len(video_tracks), 2)  # shots + fade overlay
            self.assertEqual(len(video_tracks[0]["segments"]), 2)
            self.assertEqual(len(video_tracks[1]["segments"][0]["common_keyframes"][0]["keyframe_list"]), 2)
            self.assertEqual(len(text_tracks), 2)  # overlapping texts split onto separate tracks
            self.assertEqual(len(audio_tracks), 1)

            # Verify every material_id and extra_material_refs points to an existing material.
            all_ids = {item["id"] for items in content["materials"].values() for item in items if isinstance(item, dict) and "id" in item}
            for track in content["tracks"]:
                for seg in track["segments"]:
                    self.assertIn(seg["material_id"], all_ids)
                    for ref in seg["extra_material_refs"]:
                        self.assertIn(ref, all_ids)

            # First text color and normalized center position (-1..1).
            first_text = content["materials"]["texts"][0]
            parsed = json.loads(first_text["content"])
            self.assertEqual(parsed["text"], "First")
            self.assertEqual(parsed["styles"][0]["fill"]["content"]["solid"]["color"], [1.0, 0.0, 0.0])
            tx = text_tracks[0]["segments"][0]["clip"]["transform"]["x"]
            ty = text_tracks[0]["segments"][0]["clip"]["transform"]["y"]
            self.assertTrue(-1.0 <= tx <= 1.0 and -1.0 <= ty <= 1.0)
            self.assertLess(tx, 0.0)
            self.assertGreater(ty, 0.0)

    def test_register_draft_preserves_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft_root = root / "drafts"
            draft_root.mkdir()
            (draft_root / "root_meta_info.json").write_text(json.dumps({
                "all_draft_store": [{"draft_id": "OLD", "draft_fold_path": "/old", "draft_name": "Old"}],
                "draft_ids": 3,
                "root_path": draft_root.as_posix(),
            }), "utf-8")
            folder, plan, report = make_template(root)
            info = capcut.write_draft(plan, report, folder, draft_root / "New", draft_root=draft_root)
            capcut.register_draft(draft_root, info)
            reg = json.loads((draft_root / "root_meta_info.json").read_text("utf-8"))
            self.assertEqual([d["draft_id"] for d in reg["all_draft_store"]], [info["id"], "OLD"])
            self.assertEqual(reg["draft_ids"], 4)

    def test_send_handles_installed_running_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, _, _ = make_template(root)
            draft_root = root / "drafts"
            draft_root.mkdir()

            with mock.patch.object(capcut, "drafts_folder", return_value=draft_root), \
                    mock.patch.object(capcut, "running", return_value=True):
                with self.assertRaisesRegex(ValueError, "Close CapCut"):
                    capcut.send(folder, "Sample Reel")

            with mock.patch.object(capcut, "drafts_folder", return_value=draft_root), \
                    mock.patch.object(capcut, "running", return_value=False), \
                    mock.patch.object(capcut, "find_capcut", return_value=Path("CapCut.exe")), \
                    mock.patch.object(capcut.subprocess, "Popen") as popen:
                msg = capcut.send(folder, "Sample Reel")
                self.assertIn("Added to CapCut", msg)
                popen.assert_called_once()
                self.assertTrue((draft_root / "Sample Reel/draft_content.json").is_file())
                self.assertTrue((draft_root / "root_meta_info.json").is_file())

            with mock.patch.object(capcut, "drafts_folder", return_value=root / "missing"):
                msg = capcut.send(folder, "Sample Reel")
                self.assertIn("capcut folder", msg)
                self.assertTrue((folder / "capcut/Sample Reel/draft_content.json").is_file())

    def test_api_capcut_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            template, _, _ = make_template(data / "output")
            server = app.serve(0, data, show=False)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("GET", "/")
                token = conn.getresponse().read().decode().split('data-token="')[1].split('"')[0]
                with mock.patch.object(capcut, "send", return_value="Added to CapCut.") as sent:
                    conn.request("POST", "/api/capcut", json.dumps({"name": template.name}).encode(), {"X-Token": token, "Content-Type": "application/json"})
                    resp = conn.getresponse()
                    body = json.loads(resp.read())
                self.assertEqual((resp.status, body["message"]), (200, "Added to CapCut."))
                self.assertEqual(sent.call_args[0], (template.resolve(), template.name))
                conn.close()
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
