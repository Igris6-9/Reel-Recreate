"""The whole app with a stand-in AI service: upload, plan, build, settings and safety."""
import http.client
import base64
import hashlib
import xml.etree.ElementTree as ET
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from reel_recreate import ai, app, cli, connect, download, fonts, jobs, media, planner
from tests import fake_ai
from tests.test_build import scene


def frame(n):
    """The test scene with a centred word from frame 10 to 49, over a changing background."""
    f = (scene(n) // 2).copy()
    if 10 <= n < 50:
        path, i, _ = fonts.installed()[fonts.choose("x", like="helvetica-bold")["used"]]
        im = Image.fromarray(f)
        ImageDraw.Draw(im).text((320, 200), "feel", font=ImageFont.truetype(path, 70, index=i), fill=(255, 255, 255), anchor="ms")
        f = np.asarray(im)
    return f


class AppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.reel = cls.dir / "r.mp4"
        media.write_video((frame(n) for n in range(60)), cls.reel, "30", (640, 360))
        cls.ai, cls.url, cls.seen = fake_ai.start([{"text": "feel", "start": 10, "end": 50, "box": [252, 148, 388, 203]}], (640, 360))
        cls.keys = {}
        cls.patch = mock.patch.multiple(app.keyring, get_password=lambda s, u: cls.keys.get(u), set_password=lambda s, u, p: cls.keys.__setitem__(u, p),
                                        delete_password=lambda s, u: cls.keys.pop(u))
        cls.patch.start()
        cls.server = app.serve(0, cls.dir / "data", show=False)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.token = cls.call("GET", "/")[1].split('data-token="')[1].split('"')[0]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.ai.shutdown()
        cls.ai.server_close()
        cls.patch.stop()
        cls.tmp.cleanup()

    @classmethod
    def call(cls, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=20)
        if method == "POST":
            headers.setdefault("X_Token", cls.token)
            body = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
        c.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
        r = c.getresponse()
        data = r.read()
        c.close()
        if "json" in r.headers["Content-Type"]:
            return r.status, json.loads(data)
        return r.status, data.decode("utf-8", "replace") if "text" in r.headers["Content-Type"] else data

    def wait(self):
        for _ in range(400):
            job = self.call("GET", "/api/state")[1]["job"]
            if job["state"] != "running":
                return job
            time.sleep(.05)
        self.fail("The job did not finish")

    def use_fake(self):
        self.assertEqual(self.call("POST", "/api/settings", {"provider": "custom", "model": "fake-vision", "key": "good-key", "url": self.url})[0], 200)

    def test_reel_to_xml(self):
        self.use_fake()
        status, r = self.call("POST", "/api/upload", self.reel.read_bytes(), X_Name="My%20%23reel.mp4")
        self.assertEqual(status, 200, r)
        job = self.wait()
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["result"], "My reel")
        r = self.call("GET", "/api/result/My%20reel")[1]
        self.assertEqual((r["shots"], r["text"]), (3, 1))
        self.assertEqual(list(r["steps"]), ["get", "sound", "cuts", "words", "measure", "effects", "text", "build"])
        made = json.loads((Path(r["folder"]) / "report.json").read_text("utf-8"))
        self.assertEqual([(t["text"], t["start"], t["end"]) for t in made["text"]], [("feel", 10, 50)])
        self.assertIn("White flash", made["notes"][0])
        self.assertTrue((Path(r["folder"]) / "OPEN IN PREMIERE.xml").is_file())
        self.assertEqual(self.call("GET", "/cover/My%20reel")[0], 200)
        status, part = self.call("GET", "/video/My%20reel", Range="bytes=0-99")
        self.assertEqual((status, len(part)), (206, 100))
        self.assertIn("My reel", [h["name"] for h in self.call("GET", "/api/state")[1]["history"]])
        with mock.patch.object(app.subprocess, "Popen") as ran:
            self.assertEqual(self.call("POST", "/api/open", {"name": "My reel"})[0], 200)
            self.assertIn("OPEN IN PREMIERE.xml", str(ran.call_args[0][0]))
        # "Check again" for a font updates the same template. No AI, no rendering, no copy.
        asked = len(self.seen)
        status, r = self.call("POST", "/api/rebuild", {"name": "My reel"})
        self.assertEqual(status, 400)
        self.assertIn("still not installed", r["error"])
        before = fonts.choose.__globals__["installed"]
        have = dict(before())
        have["HelveticaNeue-Bold"] = have[fonts.choose("x", like="helvetica-bold")["used"]]
        fake = mock.Mock(return_value=have)
        with mock.patch.object(fonts, "installed", fake):
            self.assertEqual(self.call("POST", "/api/rebuild", {"name": "My reel"})[0], 200)
        self.assertEqual(len(self.seen), asked)
        self.assertEqual(self.call("GET", "/api/result/My%20reel")[1]["fonts"], [])
        self.assertEqual(sorted(p.name for p in (self.dir / "data/output").iterdir()), ["My reel"])
        self.assertIn("HelveticaNeue-Bold", (self.dir / "data/output/My reel/report.json").read_text("utf-8"))

    def test_premiere_connection(self):
        extension, folder, xml = self.dir / "extension", self.dir / "post", self.dir / "a.xml"
        folder.mkdir()
        with mock.patch.object(connect, "extension", return_value=extension), mock.patch.object(connect, "post", return_value=folder), \
                mock.patch.object(connect, "find_premiere") as find, mock.patch.object(connect, "running") as on, mock.patch.object(connect.subprocess, "Popen") as ran:
            find.return_value = None
            self.assertRaisesRegex(ValueError, "not found", connect.send, xml, "A", ["A"])
            find.return_value, on.return_value = Path("Premiere.exe"), True
            self.assertRaisesRegex(ValueError, "close and reopen", connect.send, xml, "A", ["A"])
            self.assertTrue((extension / "CSXS/manifest.xml").is_file())
            on.return_value = False
            self.assertIn("starting", connect.send(xml, "A", ["A"]))
            self.assertEqual(json.loads((folder / "request.json").read_text("utf-8"))["file"], xml.as_posix())
            ran.assert_called_once()
            on.return_value = True
            for answer in ("ok:Imported.", "error:No."):
                (folder / "request.json").unlink()
                (folder / "alive.json").write_text(json.dumps({"version": connect.VERSION}))

                def premiere():
                    while not (folder / "request.json").is_file():
                        time.sleep(.02)
                    asked = json.loads((folder / "request.json").read_text("utf-8"))
                    (folder / "reply.json").write_text(json.dumps({"id": asked["id"], "answer": answer}))
                threading.Thread(target=premiere, daemon=True).start()
                if answer[0] == "o":
                    self.assertEqual(connect.send(xml, "A", ["A"]), "Imported.")
                else:
                    self.assertRaisesRegex(ValueError, "No.", connect.send, xml, "A", ["A"])

    def test_connector_signature_covers_every_file(self):
        """Premiere refuses the connector when one byte differs. After a change it must be signed again."""
        signed = {r.get("URI"): r.find("{*}DigestValue").text for r in ET.parse(connect.HERE / "META-INF/signatures.xml").iterfind(".//{*}Manifest/{*}Reference")}
        files = {p.relative_to(connect.HERE).as_posix(): p for p in connect.HERE.rglob("*") if p.is_file()}
        files.pop("META-INF/signatures.xml")
        files.pop("mimetype", None)
        self.assertEqual(set(signed) - {"mimetype"}, set(files))
        for name, p in files.items():
            self.assertEqual(signed[name], base64.b64encode(hashlib.sha256(p.read_bytes()).digest()).decode(), name)

    def test_own_library(self):
        data = self.dir / "data"
        self.assertEqual(self.call("GET", "/api/library"), (200, []))
        for name in ("a.prproj", "a.jpg", "a.mp4"):
            (self.dir / name).write_bytes(b"abc")
        entry = {"name": "Intro", "seconds": 3, "slots": 4, "poster": "a.jpg", "formats": [
            {"id": "intro-v", "label": "Vertical", "aspect": "9:16", "project": str(self.dir / "a.prproj"), "sequence": "S", "preview_asset": "a.mp4"},
            {"id": "gone", "label": "Horizontal", "project": str(self.dir / "gone.prproj"), "sequence": "S"}]}
        (self.dir / "cat.json").write_text(json.dumps({"categories": [{"name": "Intros", "templates": [entry]}]}))
        (data / "my-library.json").write_text(json.dumps({"catalogue": str(self.dir / "cat.json")}))
        group = self.call("GET", "/api/library")[1][0]
        self.assertEqual([f["id"] for f in group["templates"][0]["formats"]], ["intro-v"])
        self.assertNotIn(str(self.dir.name), json.dumps(group))
        self.assertEqual((self.call("GET", "/cover/intro-v")[0], self.call("GET", "/video/intro-v")[0]), (200, 200))
        with mock.patch.object(connect, "send", return_value="Opened.") as sent:
            self.assertEqual(self.call("POST", "/api/premiere", {"name": "intro-v"})[1]["message"], "Opened.")
            self.assertEqual(sent.call_args[0], (self.dir / "a.prproj", "S", ["S"]))

    def test_same_link_is_not_made_again(self):
        made = jobs.Jobs(self.dir / "w", self.dir / "o")
        folder = self.dir / "o/Old"
        folder.mkdir()
        for name, text in (("OPEN IN PREMIERE.xml", ""), ("plan.json", '{"output_size": [9, 16]}'), ("report.json", json.dumps({"link": "https://www.instagram.com/p/ABC/", "reel": {"frames": 30, "fps": "30"}, "shots": [1]}))):
            (folder / name).write_text(text)
        job = made.start(None, link="https://www.instagram.com/reel/ABC/?igsh=x")
        self.assertEqual((job["state"], job["result"]), ("done", "Old"))

    def test_key_is_private_and_stays_with_its_address(self):
        self.use_fake()
        everything = json.dumps(self.call("GET", "/api/state")[1]) + (self.dir / "data/settings.json").read_text()
        self.assertNotIn("good-key", everything)
        self.assertEqual(self.call("POST", "/api/models", {"provider": "custom"})[1]["models"], ["fake-vision"])
        self.assertEqual(self.call("POST", "/api/models", {"provider": "custom", "url": "http://127.0.0.1:9/v1"})[0], 400)
        self.call("POST", "/api/settings", {"provider": "custom", "model": "m", "url": "http://127.0.0.1:9/v1"})
        self.assertNotIn("custom", self.keys)

    def test_wrong_key_is_explained(self):
        status, r = self.call("POST", "/api/models", {"provider": "custom", "key": "bad", "url": self.url})
        self.assertEqual(status, 400)
        self.assertIn("not accepted", r["error"])

    def test_only_this_page_may_control_the_app(self):
        self.assertEqual(self.call("POST", "/api/stop", X_Token="wrong")[0], 403)
        self.assertEqual(self.call("GET", "/api/state", Host="evil.example")[0], 403)
        for path in ("/../settings.json", "/%2e%2e/settings.json", "/cover/..%2f..%2fwork", "/video/..", "/video/C%3A%5CWindows", "/api/result/..%5C..", "/api/result/%00"):
            with self.subTest(path):
                self.assertEqual(self.call("GET", path)[0], 404)

    def test_bad_input_is_refused(self):
        for path, body in (("/api/start", {"link": "https://example.com/x"}), ("/api/start", {"link": "file:///C:/x.mp4"}), ("/api/start", {"link": "https://instagram.com.evil.io/reel/1"}),
                           ("/api/start", {"link": 5}), ("/api/start", b"[1]"), ("/api/start", b"{"), ("/api/rebuild", {"name": ".."}), ("/api/settings", {"provider": "zz", "model": ""})):
            with self.subTest(body):
                status, r = self.call("POST", path, body)
                self.assertEqual(status, 400)
                self.assertTrue(r["error"])
        self.assertEqual(self.call("POST", "/api/upload", b"abc", X_Name="notes.txt")[0], 400)


class Small(unittest.TestCase):
    def test_broken_video_fails_clearly(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d, "x.mp4")
            bad.write_bytes(b"not a video")
            j = jobs.Jobs(Path(d, "w"), Path(d, "o"))
            j.start(lambda: None, file=bad)
            while j.running():
                time.sleep(.02)
            self.assertEqual(j.job["state"], "failed")
            self.assertIn("cannot be read", j.job["error"])
            self.assertEqual(list(Path(d, "o").iterdir()), [])

    def test_key_from_the_terminal(self):
        server, url, _ = fake_ai.start([], (640, 360))
        keys = {}
        with tempfile.TemporaryDirectory() as d, mock.patch.multiple(app.keyring, get_password=lambda s, u: keys.get(u), set_password=lambda s, u, p: keys.__setitem__(u, p)):
            s = app.Settings(Path(d, "settings.json"))
            for secret, works in (("bad", False), ("good-key", True)):
                said = iter([str(list(ai.PROVIDERS).index("custom") + 1), url, "7", "1"])
                with mock.patch("builtins.input", lambda q: next(said)), mock.patch.object(cli.getpass, "getpass", lambda q: secret), mock.patch("builtins.print"):
                    if works:
                        cli.key(s)
                    else:
                        self.assertRaises(ai.AIError, cli.key, s)
            self.assertEqual(keys, {"custom": "good-key"})
            self.assertTrue(s.public()["ready"])
            self.assertNotIn("good-key", Path(d, "settings.json").read_text())
        server.shutdown()
        server.server_close()

    def test_ffmpeg_is_fetched_when_missing(self):
        media.own_tools.cache_clear()
        with mock.patch.object(media.shutil, "which", return_value=None),                 mock.patch("static_ffmpeg.run.get_or_fetch_platform_executables_else_raise", side_effect=[OSError("no net"), ("a/ffmpeg", "a/ffprobe")]):
            with self.assertRaisesRegex(RuntimeError, "internet"):
                media.tool("ffmpeg")
            self.assertEqual(media.tool("ffprobe"), "a/ffprobe")
        media.own_tools.cache_clear()

    def test_answers_are_checked(self):
        self.assertEqual(ai.read_json('<think>{no}</think>Sure! {"column": "B"} bye'), {"column": "B"})
        for bad in ({}, {"column": "E"}, {"column": 1}, []):
            with self.assertRaises(ValueError):
                ai.check(bad, planner.TURN)

    def test_names_are_safe_for_files_and_premiere(self):
        self.assertEqual(jobs.slug('A/B: "reel" #fyp 🔥'), "A B reel fyp")
        self.assertEqual(jobs.slug("🔥.."), "Reel")

    def test_links(self):
        self.assertEqual(download.check_link(" https://www.instagram.com/reel/abc/ "), "https://www.instagram.com/reel/abc/")

    def test_steady_frame_rates(self):
        from fractions import Fraction
        self.assertEqual(media.standard_rate(Fraction(30000, 1001)), Fraction(30000, 1001))
        self.assertEqual(media.standard_rate(Fraction(2987, 100)), Fraction(30000, 1001))


if __name__ == "__main__":
    unittest.main()
