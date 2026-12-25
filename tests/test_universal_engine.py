"""5-archetype universal benchmark tests for overlay.py and render.py (v2)."""
import json
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

from reel_recreate import media, overlay, render


def _write_frames(path, frames, fps=20):
    h, w = frames[0].shape[:2]
    media.write_video(iter(frames), path, str(fps), (w, h))
    return path


class UniversalEngineTests(unittest.TestCase):
    def test_type_a_persistent_hud_accuracy(self):
        """Type A: Persistent top/bottom HUD + animated red progress bar across diverse backgrounds."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = root / "hud_reel.mp4"
            frames = []
            rng = np.random.default_rng(1)
            for i in range(60):
                shot = i // 20
                bg_color = [(35, 70, 120), (140, 60, 50), (50, 130, 80)][shot]
                f = np.full((640, 360, 3), bg_color, np.uint8)
                # Add texture so background varies strongly across shots.
                noise = rng.integers(-25, 25, (640, 360, 3), np.int16)
                f = np.clip(f.astype(np.int16) + noise, 0, 255).astype(np.uint8)
                # Crisp white top title + bottom HUD bar.
                cv2.putText(f, "EPISODE 01", (95, 75), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 3)
                cv2.putText(f, "NEXT CLIP", (105, 600), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
                # Growing red progress bar.
                bar_w = int(320 * (i + 1) / 60)
                cv2.rectangle(f, (20, 560), (20 + bar_w, 566), (30, 30, 230), -1)
                frames.append(f)
            _write_frames(orig, frames)
            shots = [[0, 20], [20, 40], [40, 60]]
            cls = overlay.classify_shots(orig, shots)
            self.assertEqual([c["mode"] for c in cls], ["BG_REPLACE"] * 3)
            ov_path = overlay.extract_persistent_overlay(orig, cls, root / "ov.png")
            self.assertIsNotNone(ov_path)
            ov = cv2.imread(str(ov_path), cv2.IMREAD_UNCHANGED)
            # Check exact HUD accuracy inside extracted mask.
            mask = ov[..., 3] > 140
            self.assertGreater(int(mask.sum()), 500)
            diff = float(np.abs(frames[30][mask].astype(float) - ov[..., :3][mask].astype(float)).mean())
            acc = (1.0 - diff / 255.0) * 100.0
            self.assertGreater(acc, 95.0, f"Expected >95% HUD accuracy, got {acc:.2f}%")
            bar = overlay.find_progress_bar_rows(orig, cls)
            self.assertIsNotNone(bar)

    def test_type_b_multi_section_grouped_overlays(self):
        """Type B: Two different HUD sections inside ONE reel get separate extracted overlays."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = root / "multi_hud.mp4"
            rng = np.random.default_rng(7)
            frames = []
            # Section 1 (shots 0,1): top-left white header "PART ONE".
            # Section 2 (shots 2,3): bottom-center yellow banner "PART TWO".
            bgs = [(20, 60, 140), (140, 90, 20), (40, 140, 60), (110, 30, 130)]
            for s in range(4):
                for _ in range(15):
                    f = np.clip(np.full((640, 360, 3), bgs[s], np.int16) + rng.integers(-20, 20, (640, 360, 3)), 0, 255).astype(np.uint8)
                    if s < 2:
                        cv2.putText(f, "PART ONE", (20, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3)
                    else:
                        cv2.putText(f, "PART TWO", (90, 590), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 240, 255), 3)
                    frames.append(f)
            _write_frames(orig, frames)
            cls = overlay.classify_shots(orig, [[0, 15], [15, 30], [30, 45], [45, 60]])
            ovs = overlay.extract_grouped_overlays(orig, cls, root / "ovs")
            self.assertGreaterEqual(len(ovs), 2, "Expected distinct overlays for Section 1 and Section 2")
            ov1 = overlay.best_overlay_for_shot(orig, 0, 15, ovs)
            ov2 = overlay.best_overlay_for_shot(orig, 30, 45, ovs)
            self.assertIsNotNone(ov1)
            self.assertIsNotNone(ov2)

    def test_type_c_grid_collage_4_slots(self):
        """Type C: 2x2 split-screen collage detects all 4 panel slots and fills each with a distinct frame."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            frame = np.zeros((640, 360, 3), np.uint8)
            frame[:320, :180] = (30, 60, 200)
            frame[:320, 180:] = (40, 190, 70)
            frame[320:, :180] = (200, 120, 40)
            frame[320:, 180:] = (180, 180, 230)
            slots = overlay._detect_grid_slots(frame)
            self.assertEqual(len(slots), 4)
            users = [np.full((100, 100, 3), c, np.uint8) for c in ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0))]
            out = overlay.composite_into_slots(frame, users, slots)
            # Confirm each quadrant received its distinct user color.
            self.assertEqual(tuple(int(v) for v in out[100, 80]), (255, 0, 0))
            self.assertEqual(tuple(int(v) for v in out[100, 260]), (0, 255, 0))
            self.assertEqual(tuple(int(v) for v in out[450, 80]), (0, 0, 255))
            self.assertEqual(tuple(int(v) for v in out[450, 260]), (255, 255, 0))

    def test_type_d_wrapped_captions_never_clip(self):
        """Type D: Long multi-word lyric/quote caption wraps cleanly into multiple lines inside frame width."""
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "cap.png"
            long_text = "Memories are the beautiful moments we hold close to our hearts forever and ever"
            render._make_caption_png({"text": long_text, "font": "Arial-BoldMT", "size": 52, "x": 100, "y": 500, "color": "#FFFFFF"}, (720, 1280), png)
            arr = np.asarray(Image.open(png))
            ys, xs = np.where(arr[..., 3] > 20)
            self.assertGreater(len(xs), 100)
            self.assertGreaterEqual(int(xs.min()), 10)
            self.assertLessEqual(int(xs.max()), 710)
            # Multi-line wrapping means height is significantly taller than a single 52px line.
            self.assertGreater(int(ys.max() - ys.min()), 95)

    def test_type_e_flash_blend_preserves_spike(self):
        """Type E: Bright warm flash spike from original reel screen-blends onto user clip without washing out normal frames."""
        user = np.full((240, 240, 3), (40, 80, 120), np.uint8)
        normal_orig = np.full((240, 240, 3), (90, 90, 90), np.uint8)
        flash_orig = np.full((240, 240, 3), (180, 220, 255), np.uint8)  # warm orange-white flash
        no_flash = overlay.blend_flash_from_original(user, normal_orig, baseline_luma=90.0)
        with_flash = overlay.blend_flash_from_original(user, flash_orig, baseline_luma=90.0)
        np.testing.assert_array_equal(no_flash, user)
        self.assertGreater(float(with_flash.mean()), float(user.mean()) + 35.0)


if __name__ == "__main__":
    unittest.main()
