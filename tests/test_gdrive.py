"""Tests for Google Drive file and folder import."""
import http.client
import io
import json
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from reel_recreate import app, download, gdrive


class FakeResponse(io.BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = headers

    def close(self):
        super().close()


class GDriveTest(unittest.TestCase):
    def test_parse_drive_urls(self):
        self.assertEqual(gdrive.parse_drive_url("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view?usp=sharing"), ("file", "1AbCdEfGhIjKlMnOp"))
        self.assertEqual(gdrive.parse_drive_url("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOp"), ("file", "1AbCdEfGhIjKlMnOp"))
        self.assertEqual(gdrive.parse_drive_url("https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOp&export=download"), ("file", "1AbCdEfGhIjKlMnOp"))
        self.assertEqual(gdrive.parse_drive_url("https://drive.google.com/drive/u/0/folders/1ZyXwVuTsRqPoNmLk"), ("folder", "1ZyXwVuTsRqPoNmLk"))
        for bad in ("https://drive.google.com.evil.io/file/d/1AbCdEfGhIjKlMnOp/view", "https://example.com/a", "file:///C:/x"):
            with self.subTest(bad), self.assertRaises(gdrive.DriveError):
                gdrive.parse_drive_url(bad)

    def test_download_link_allows_drive(self):
        url = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view"
        self.assertEqual(download.check_link(url), url)

    def test_download_file_streams_and_sanitizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            fake = mock.Mock()
            fake.open.return_value = FakeResponse(
                b"\xff\xd8\xff\xe0" + b"x" * 2048,
                {"Content-Type": "image/jpeg", "Content-Disposition": 'attachment; filename="my:photo?.jpg"', "Content-Length": "2052"},
            )
            with mock.patch.object(gdrive.urllib.request, "build_opener", return_value=fake):
                saved = gdrive.download_file("1AbCdEfGhIjKlMnOp", out)
            self.assertEqual(saved.parent, out)
            self.assertTrue(saved.name.endswith(".jpg"))
            self.assertEqual(saved.stat().st_size, 2052)

    def test_download_file_rejects_private_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = mock.Mock()
            fake.open.return_value = FakeResponse(b"<html>You need access to view this file. Sign in</html>", {"Content-Type": "text/html"})
            with mock.patch.object(gdrive.urllib.request, "build_opener", return_value=fake):
                with self.assertRaisesRegex(gdrive.DriveError, "private"):
                    gdrive.download_file("1AbCdEfGhIjKlMnOp", Path(tmp))

    def test_download_folder_filters_media_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_src = root / "src"
            fake_src.mkdir()
            (fake_src / "clip.mp4").write_bytes(b"mp4")
            (fake_src / "pic.png").write_bytes(b"png")
            (fake_src / "readme.txt").write_bytes(b"txt")

            def fake_dl(url, output, quiet=True, remaining_ok=True):
                return [str(fake_src / "clip.mp4"), str(fake_src / "pic.png"), str(fake_src / "readme.txt")]

            fake_gdown = types.SimpleNamespace(download_folder=fake_dl)
            out = root / "user_material"
            with mock.patch.dict("sys.modules", {"gdown": fake_gdown}):
                saved, skipped = gdrive.download_folder("1ZyXwVuTsRqPoNmLk", out)
            self.assertEqual(sorted(saved), ["clip.mp4", "pic.png"])
            self.assertEqual(skipped, ["readme.txt"])

    def test_api_material_drive_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            folder = data / "output/Sample"
            folder.mkdir(parents=True)
            (folder / "report.json").write_text("{}", "utf-8")
            server = app.serve(0, data, show=False)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                c.request("GET", "/")
                token = c.getresponse().read().decode().split('data-token="')[1].split('"')[0]
                c.close()

                with mock.patch.object(gdrive, "import_links", return_value={"saved": ["a.mp4"], "skipped": [], "errors": []}) as imp:
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    c.request("POST", "/api/material/drive", json.dumps({"template": "Sample", "links": "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view"}).encode(),
                              {"X-Token": token, "Content-Type": "application/json"})
                    resp = c.getresponse()
                    body = json.loads(resp.read())
                    c.close()
                self.assertEqual((resp.status, body["saved"]), (200, ["a.mp4"]))
                imp.assert_called_once()
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
