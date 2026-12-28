import importlib.util
import json
import os
import sys
import threading
import unittest
from unittest import mock
from urllib.request import Request, urlopen

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

spec = importlib.util.spec_from_file_location("service_zima_app_v148", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
TEMPLATE_PATH = os.path.join(APP_DIR, "templates", "index.html")
README_PATH = os.path.join(APP_DIR, "README.md")
NOTES_PATH = os.path.join(APP_DIR, "NOTE_REVISIONE.md")


class ReleaseV148Tests(unittest.TestCase):
    def test_version_is_148(self):
        self.assertEqual(app.APP_VERSION, "1.4.8")
        with open(TEMPLATE_PATH, "r", encoding="utf-8") as handle:
            html = handle.read()
        self.assertIn("v__APP_VERSION__", html)

    def test_template_links_to_chicohaager_projects(self):
        with open(TEMPLATE_PATH, "r", encoding="utf-8") as handle:
            html = handle.read()
        for url in (
            "https://github.com/chicohaager/cron",
            "https://github.com/chicohaager/zimaos-module-manager",
            "https://github.com/chicohaager/ZVM-Extra",
        ):
            self.assertIn(url, html)
            self.assertRegex(
                html,
                r'<a href="' + url.replace(".", r"\.") + r'"[^>]*target="_blank"[^>]*rel="noopener"',
            )
        self.assertIn(">2. ZVM-Extra (chicohaager)<", html)
        self.assertIn(">1. Module Manager (chicohaager)<", html)

    def test_template_setup_backup_path_is_configurable(self):
        with open(TEMPLATE_PATH, "r", encoding="utf-8") as handle:
            html = handle.read()
        for marker in (
            'id="setup-backup-path"',
            'id="setup-backup-path-label"',
            'id="setup-backup-path-options"',
            'oninput="updateSetupBackupPathLabel()"',
            "function updateSetupBackupPathLabel()",
            "function loadSetupBackupPath()",
            'api("/api/setup_info")',
            "payload.backup_path = backupPath;",
            "loadSetupBackupPath();",
        ):
            self.assertIn(marker, html)
        self.assertNotIn("Usb_1Tb/Backup", html)

    def test_default_backup_path_first_external_and_fallback(self):
        volumes = [
            {"path": "/DATA", "category": "system"},
            {"path": "/media/Cloud", "category": "network"},
            {"path": "/media/SEAGATE_2TB", "category": "external"},
            {"path": "/media/Usb_1Tb", "category": "external"},
        ]
        with mock.patch.object(app.storage, "discover_volumes", return_value=volumes):
            self.assertEqual(app.get_default_backup_path(), "/media/SEAGATE_2TB/Backup")
        with mock.patch.object(app.storage, "discover_volumes", return_value=[{"path": "/DATA", "category": "system"}]):
            self.assertEqual(app.get_default_backup_path(), "/media/Backup")
        with mock.patch.object(app.storage, "discover_volumes", side_effect=RuntimeError("boom")):
            self.assertEqual(app.get_default_backup_path(), "/media/Backup")

    def test_normalize_setup_backup_path_and_restore_command(self):
        with mock.patch.object(app.storage, "discover_volumes", return_value=[]):
            self.assertEqual(app.normalize_setup_backup_path(""), "/media/Backup")
            self.assertEqual(app.normalize_setup_backup_path("/media/MyDisk/Backup/"), "/media/MyDisk/Backup")
            self.assertEqual(app.normalize_setup_backup_path("media/MyDisk/Backup"), "/media/MyDisk/Backup")
            self.assertEqual(app.normalize_setup_backup_path("/DATA/Backup"), "/DATA/Backup")
            self.assertEqual(app.normalize_setup_backup_path("/etc/passwd"), "/media/Backup")
            self.assertEqual(app.normalize_setup_backup_path("/media/../etc"), "/media/Backup")
            self.assertEqual(app.normalize_setup_backup_path("/media/a\nb"), "/media/Backup")
            self.assertEqual(app.normalize_setup_backup_path("/media"), "/media/Backup")

        cmd = app.build_restore_env_command("/media/SEAGATE_2TB/Backup")
        self.assertIn("mkdir -p", cmd)
        for subdir in app.SETUP_BACKUP_SUBDIRS:
            self.assertIn(f"/media/SEAGATE_2TB/Backup/{subdir}", cmd)
        self.assertIn("/etc/profile.d/backup.sh", cmd)
        self.assertIn("export BACKUP_DIR=/media/SEAGATE_2TB/Backup", cmd)
        self.assertIn("/DATA/AppData/backup_interattivo.sh", cmd)
        self.assertNotIn("Usb_1Tb", cmd)
        self.assertNotIn("/DATA/Backup", cmd)

        unsafe = app.build_restore_env_command("/media/My Disk/Backup;rm -rf /")
        self.assertIn("'/media/My Disk/Backup;rm -rf /Report'", unsafe)

    def test_http_setup_info_and_restore_env_with_backup_path(self):
        volumes = [
            {"path": "/DATA", "category": "system"},
            {"path": "/media/Usb_1Tb", "category": "external"},
            {"path": "/media/SEAGATE_2TB", "category": "external"},
        ]
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        old_pass = app.PANEL_PASS
        app.PANEL_PASS = ""
        try:
            with mock.patch.object(app.storage, "discover_volumes", return_value=volumes):
                with urlopen(f"http://127.0.0.1:{port}/api/setup_info", timeout=5) as resp:
                    info = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(info["ok"])
            self.assertEqual(info["default_backup_path"], "/media/Usb_1Tb/Backup")
            self.assertEqual(info["backup_paths"], ["/media/Usb_1Tb/Backup", "/media/SEAGATE_2TB/Backup"])

            captured = {}

            def fake_run(cmd, timeout=300):
                captured["cmd"] = cmd
                captured["timeout"] = timeout
                return 0, "Alias e cartelle pronti"

            def post(payload):
                req = Request(
                    f"http://127.0.0.1:{port}/api/setup_action",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req, timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            with mock.patch.object(app, "run_on_host", side_effect=fake_run):
                result = post({"action": "restore_env", "backup_path": "/media/SEAGATE_2TB/Backup"})
            self.assertEqual(result["backup_path"], "/media/SEAGATE_2TB/Backup")
            self.assertIn("Alias e cartelle pronti", result["output"])
            self.assertIn("/media/SEAGATE_2TB/Backup/Report", captured["cmd"])
            self.assertIn("/etc/profile.d/backup.sh", captured["cmd"])

            with mock.patch.object(app.storage, "discover_volumes", return_value=volumes), \
                    mock.patch.object(app, "run_on_host", side_effect=fake_run):
                unsafe = post({"action": "restore_env", "backup_path": "/etc/passwd"})
            self.assertEqual(unsafe["backup_path"], "/media/Usb_1Tb/Backup")
            self.assertNotIn("/etc/passwd", captured["cmd"])
        finally:
            app.PANEL_PASS = old_pass
            server.shutdown()
            server.server_close()

    def test_readme_and_notes_v148_release(self):
        with open(README_PATH, "r", encoding="utf-8") as handle:
            readme = handle.read()
        self.assertIn("# Service Zima (v1.4.8)", readme)
        self.assertIn("## Novità della v1.4.8", readme)
        self.assertIn("**v1.4.8**", readme)
        for marker in (
            "80%", "25W / 35W", "70%", "15W / 25W", "Eco", "10W / 15W",
            "anti-flapping", "20 secondi", "Percorso di backup configurabile",
            "/media/Backup", "chicohaager",
            "https://github.com/chicohaager/cron",
            "https://github.com/chicohaager/ZVM-Extra",
            "https://github.com/chicohaager/zimaos-module-manager",
        ):
            self.assertIn(marker, readme)
        with open(NOTES_PATH, "r", encoding="utf-8") as handle:
            notes = handle.read()
        self.assertIn("v1.4.8", notes)
        self.assertIn("https://github.com/chicohaager/cron", notes)
        self.assertIn("https://github.com/chicohaager/ZVM-Extra", notes)
        self.assertIn("https://github.com/chicohaager/zimaos-module-manager", notes)


if __name__ == "__main__":
    unittest.main()
