"""Server lokal: UI, API rapat, arsip, pengaturan, dan token akses.

Server dijalankan **di dalam proses test** (thread), bukan subprocess: tidak ada
pipe/proses anak yang bisa menggantung di runner CI, dan shutdown-nya deterministik.
"""

import http.client
import http.server
import importlib.util
import json
import pathlib
import shutil
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import fixtures  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
MEETINGS = ROOT / ".data" / "meetings"
MID = "ci_meeting"


def load_server_module():
    spec = importlib.util.spec_from_file_location("dikte_server", ROOT / "scripts" / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SERVER_MODULE = load_server_module()


class RunningServer:
    """ThreadingHTTPServer pada port acak, hidup selama context manager."""

    def __init__(self, token: str = ""):
        SERVER_MODULE.Handler.TOKEN = token
        self.httpd = SERVER_MODULE.ThreadingHTTPServer(("127.0.0.1", 0), SERVER_MODULE.Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        SERVER_MODULE.Handler.TOKEN = ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def get(port: int, path: str, cookie: str = "") -> tuple[int, bytes, dict]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    if cookie:
        req.add_header("Cookie", cookie)
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, r.read(), dict(r.headers)


def post(port: int, path: str, payload: dict) -> tuple[int, bytes]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, r.read()


def seed_meeting(meeting_id: str = MID) -> pathlib.Path:
    base = MEETINGS / meeting_id
    base.mkdir(parents=True, exist_ok=True)
    (base / "meta.json").write_text(json.dumps(fixtures.meta(meeting_id)), encoding="utf-8")
    (base / "facts.json").write_text(json.dumps(fixtures.FACTS), encoding="utf-8")
    (base / "artifacts.json").write_text(json.dumps(fixtures.ARTIFACTS), encoding="utf-8")
    (base / "transcript.json").write_text(json.dumps(fixtures.transcript()), encoding="utf-8")
    (base / "speakers.json").write_text(json.dumps({"S1": "Indra"}), encoding="utf-8")
    return base


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = seed_meeting(MID)
        cls.server = RunningServer()
        cls.port = cls.server.port

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_index_served(self):
        status, body, headers = get(self.port, "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Dikte62", body)
        self.assertEqual(headers.get("Cache-Control"), "no-store")

    def test_static_assets(self):
        for path in ["/app.js", "/style.css", "/favicon.svg"]:
            with self.subTest(path=path):
                status, body, _ = get(self.port, path)
                self.assertEqual(status, 200)
                self.assertGreater(len(body), 100)

    def test_meetings_list(self):
        _, body, _ = get(self.port, "/api/meetings")
        data = json.loads(body)
        row = next((m for m in data if m["id"] == MID), None)
        self.assertIsNotNone(row, data)
        self.assertEqual(row["counts"]["decisions"], 1)
        self.assertFalse(row["archived"])
        self.assertIn("created_at", row)

    def test_meeting_detail(self):
        _, body, _ = get(self.port, f"/api/meeting/{MID}")
        data = json.loads(body)
        self.assertEqual(len(data["transcript"]["segments_data"]), 3)
        self.assertEqual(data["speaker_names"]["S1"], "Indra")
        self.assertFalse(data["has_audio"])
        self.assertIn("brd", data["artifacts"])

    def test_settings_never_leak_secret(self):
        _, body, _ = get(self.port, "/api/settings")
        gem = json.loads(body)["gemini_api_key"]
        self.assertIn("configured", gem)
        self.assertLessEqual(len(gem["tail"]), 4)

    def test_archive_roundtrip(self):
        post(self.port, "/api/archive", {"id": MID, "archived": True})
        _, body, _ = get(self.port, "/api/meetings")
        row = next(m for m in json.loads(body) if m["id"] == MID)
        self.assertTrue(row["archived"])
        post(self.port, "/api/archive", {"id": MID, "archived": False})

    def test_unknown_meeting_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            get(self.port, "/api/meeting/tidak-ada")
        self.assertEqual(ctx.exception.code, 404)

    def test_delete_removes_meeting(self):
        base = seed_meeting("ci_temp")
        status, _ = post(self.port, "/api/delete", {"id": "ci_temp"})
        self.assertEqual(status, 200)
        self.assertFalse(base.exists())


class TokenTest(unittest.TestCase):
    TOKEN = "rahasia-ci"

    @classmethod
    def setUpClass(cls):
        cls.base = seed_meeting(MID)
        cls.server = RunningServer(token=cls.TOKEN)
        cls.port = cls.server.port

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_token_required(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            get(self.port, "/api/meetings")
        self.assertEqual(ctx.exception.code, 401)

    def test_token_cookie_flow(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", f"/?token={self.TOKEN}")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 302)
        cookie = resp.getheader("Set-Cookie") or ""
        conn.close()
        self.assertIn("dikte_token=", cookie)

        status, body, _ = get(self.port, "/api/meetings", cookie="dikte_token=" + self.TOKEN)
        self.assertEqual(status, 200)
        self.assertIn(b"ci_meeting", body)

    def test_wrong_token_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            get(self.port, "/api/meetings", cookie="dikte_token=salah")
        self.assertEqual(ctx.exception.code, 401)


if __name__ == "__main__":
    unittest.main()
