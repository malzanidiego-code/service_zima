import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

spec = importlib.util.spec_from_file_location("service_zima_app_review_20261228", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class _FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, limit=-1):
        return self.payload[:limit] if limit and limit > 0 else self.payload


class ReviewSecurityTests(unittest.TestCase):
    def test_json_for_html_script_escapes_dangerous_chars(self):
        payload = {
            "name": "</script><script>alert(1)</script>",
            "amp": "a&b",
            "sep": "x\u2028y\u2029z",
        }
        encoded = app._json_for_html_script(payload)
        self.assertNotIn("</script", encoded)
        self.assertNotIn("<", encoded)
        self.assertNotIn(">", encoded)
        self.assertNotIn("&", encoded)
        self.assertNotIn("\u2028", encoded)
        self.assertNotIn("\u2029", encoded)
        self.assertEqual(json.loads(encoded), payload)

    def test_root_page_does_not_embed_raw_script_from_home_links(self):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        malicious = {
            "groups": [{
                "group": "</script><script>alert(1)</script>",
                "items": [{"name": "<img src=x onerror=alert(1)>", "url": "http://127.0.0.1/", "icon": "", "ssh_enabled": False, "ssh_target": ""}],
            }],
            "icons": [],
        }
        old_pass = app.PANEL_PASS
        app.PANEL_PASS = ""
        try:
            with mock.patch.object(app, "get_home_links", return_value=malicious):
                with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                    html = response.read().decode("utf-8")
            self.assertNotIn("<script>alert(1)</script>", html)
            self.assertNotIn("<img src=x onerror=alert(1)>", html)
            self.assertIn("\\u003c/script\\u003e", html)
        finally:
            app.PANEL_PASS = old_pass
            server.shutdown()
            server.server_close()

    def test_build_cron_command_sanitizes_directory_name(self):
        with mock.patch.object(app.storage, "is_safe_path", return_value=True), \
                mock.patch.object(app.storage, "is_network_path", return_value=False), \
                mock.patch.object(app.storage, "get_disk_mount", return_value="/DATA"), \
                mock.patch.object(app.storage, "get_report_dir", return_value="/DATA/Backup/Report"):
            cmd = app.build_cron_command('/DATA/ca"rtella$(id)`x`', "/DATA/dst", "backup")
        self.assertIn("report_ca_rtella_id_x.txt", cmd)
        self.assertIn("INIZIO BACKUP (ca_rtella_id_x)", cmd)
        self.assertNotIn('(ca"rtella', cmd)

        with mock.patch.object(app.storage, "is_safe_path", return_value=True), \
                mock.patch.object(app.storage, "is_network_path", return_value=False), \
                mock.patch.object(app.storage, "get_disk_mount", return_value="/DATA"), \
                mock.patch.object(app.storage, "get_report_dir", return_value="/DATA/Backup/Report"):
            normal = app.build_cron_command("/DATA/My Backup", "/DATA/dst", "backup")
        self.assertIn("report_My_Backup.txt", normal)

    def test_run_on_host_handles_missing_nsenter_and_timeout(self):
        with mock.patch.object(app.subprocess, "run", side_effect=FileNotFoundError()):
            rc, out = app.run_on_host("echo ok", timeout=5)
        self.assertEqual(rc, 127)
        self.assertIn("nsenter", out)

        with mock.patch.object(
            app.subprocess, "run",
            side_effect=subprocess.TimeoutExpired(cmd="nsenter", timeout=5, output=b"parziale\n"),
        ):
            rc, out = app.run_on_host("sleep 99", timeout=5)
        self.assertEqual(rc, 124)
        self.assertIn("parziale", out)
        self.assertIn("Timeout", out)

    def test_same_origin_validation(self):
        self.assertTrue(app._is_same_origin("http://192.168.1.5:8095", "192.168.1.5:8095"))
        self.assertTrue(app._is_same_origin("https://panel.local", "PANEL.LOCAL"))
        self.assertFalse(app._is_same_origin("http://evil.example", "192.168.1.5:8095"))
        self.assertFalse(app._is_same_origin("http://evil.example/x://192.168.1.5:8095", "192.168.1.5:8095"))
        self.assertFalse(app._is_same_origin("null", "192.168.1.5:8095"))
        self.assertFalse(app._is_same_origin("javascript://192.168.1.5:8095", "192.168.1.5:8095"))
        self.assertFalse(app._is_same_origin("", "192.168.1.5:8095"))

    def test_post_rejects_cross_origin_and_accepts_same_origin(self):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        old_pass = app.PANEL_PASS
        app.PANEL_PASS = ""
        try:
            def post(origin):
                req = Request(
                    f"http://127.0.0.1:{port}/api/mkdir",
                    data=json.dumps({"base": "", "name": "x"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": origin},
                    method="POST",
                )
                try:
                    with urlopen(req, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except HTTPError as exc:
                    return exc.code, json.loads(exc.read().decode("utf-8"))

            status, body = post("http://evil.example")
            self.assertEqual(status, 403)
            self.assertEqual(body.get("error"), "CSRF")

            status, body = post(f"http://127.0.0.1:{port}")
            self.assertEqual(status, 200)
            self.assertFalse(body.get("ok"))
        finally:
            app.PANEL_PASS = old_pass
            server.shutdown()
            server.server_close()

    def test_api_mkdir_rejects_dot_names_and_missing_base(self):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        old_pass = app.PANEL_PASS
        app.PANEL_PASS = ""
        try:
            with tempfile.TemporaryDirectory() as tmp:
                def post(payload):
                    req = Request(
                        f"http://127.0.0.1:{port}/api/mkdir",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(req, timeout=5) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                with mock.patch.object(app.storage, "is_safe_path", return_value=True):
                    for bad in (".", "..", "", "   "):
                        result = post({"base": tmp, "name": bad})
                        self.assertFalse(result.get("ok"), bad)
                    missing = post({"base": os.path.join(tmp, "non_esiste"), "name": "sub"})
                    self.assertFalse(missing.get("ok"))
                    good = post({"base": tmp, "name": "nuova"})
                    self.assertTrue(good.get("ok"))
                    self.assertEqual(good.get("path"), os.path.join(os.path.realpath(tmp), "nuova"))
                    self.assertTrue(os.path.isdir(good["path"]))
        finally:
            app.PANEL_PASS = old_pass
            server.shutdown()
            server.server_close()

    def test_fetch_dashboard_icon_rejects_oversized_payload(self):
        oversized = b"x" * (2 * 1024 * 1024 + 10)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "ICON_DIR", tmp), \
                mock.patch.object(app, "get_home_links", return_value={"groups": [], "icons": []}), \
                mock.patch.object(app, "urlopen", return_value=_FakeResponse(oversized)):
            result = app.fetch_dashboard_icon("testicon")
        self.assertFalse(result["ok"])
        self.assertFalse(os.path.exists(os.path.join(tmp, "testicon.png")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
