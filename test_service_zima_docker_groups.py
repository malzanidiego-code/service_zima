import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.request import Request, urlopen

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

spec = importlib.util.spec_from_file_location("service_zima_app_groups", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class DockerGroupsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.groups_file = os.path.join(self.tmp.name, "docker_groups.json")
        self.patchers = [
            mock.patch.object(app, "DOCKER_GROUPS_FILE", self.groups_file),
        ]
        for patcher in self.patchers:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patchers):
            patcher.stop()
        self.tmp.cleanup()

    def test_automatic_classification_main_and_support(self):
        icon = "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/x.png"
        self.assertEqual(app.classify_home_docker_group("plex", icon, {}), "main")
        self.assertEqual(app.classify_home_docker_group("immich-server", icon, {}), "main")
        self.assertEqual(app.classify_home_docker_group("worker-tool", icon, {}), "main")
        self.assertEqual(app.classify_home_docker_group("senza-icona", None, {}), "support")
        self.assertEqual(app.classify_home_docker_group("senza-icona", "", {}), "support")
        for name in (
            "immich-postgres",
            "immich-redis",
            "linkwarden-meilisearch",
            "immich-machine-learning",
            "beszel-agent",
            "mie-spese-db",
            "code-worker",
            "APP-POSTGRES",
        ):
            self.assertEqual(app.classify_home_docker_group(name, icon, {}), "support", name)
        # Il suffisso deve essere in coda al nome.
        self.assertEqual(app.classify_home_docker_group("postgres-admin", icon, {}), "main")

    def test_override_persistence_and_auto_reset(self):
        self.assertEqual(app.load_docker_group_overrides(), {})
        saved = app.save_docker_group_override("plex", "support")
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["groups"], {"plex": "support"})
        with open(self.groups_file, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"plex": "support"})
        icon = "https://example.invalid/plex.png"
        self.assertEqual(app.classify_home_docker_group("plex", icon), "support")

        saved = app.save_docker_group_override("immich-postgres", "main")
        self.assertTrue(saved["ok"])
        self.assertEqual(app.classify_home_docker_group("immich-postgres", None), "main")
        self.assertEqual(app.classify_home_docker_group("PLEX", icon), "support")

        saved = app.save_docker_group_override("plex", "auto")
        self.assertTrue(saved["ok"])
        self.assertNotIn("plex", saved["groups"])
        self.assertEqual(app.classify_home_docker_group("plex", icon), "main")
        self.assertEqual(app.classify_home_docker_group("immich-postgres", None), "main")
        self.assertEqual(app.load_docker_group_overrides(), {"immich-postgres": "main"})

    def test_override_validation_and_malformed_file(self):
        self.assertFalse(app.save_docker_group_override("", "main")["ok"])
        self.assertFalse(app.save_docker_group_override("plex", "altro")["ok"])
        self.assertFalse(os.path.exists(self.groups_file))
        with open(self.groups_file, "w", encoding="utf-8") as handle:
            json.dump({"plex": "support", "bad": "sconosciuto", "redis": "main"}, handle)
        self.assertEqual(app.load_docker_group_overrides(), {"plex": "support", "redis": "main"})
        with open(self.groups_file, "w", encoding="utf-8") as handle:
            handle.write("{non-json")
        self.assertEqual(app.load_docker_group_overrides(), {})

    def test_home_docker_payload_has_ui_group(self):
        containers = [
            {"id": "1", "name": "plex", "icon_url": "https://example.invalid/plex.png", "update_available": False},
            {"id": "2", "name": "immich-postgres", "icon_url": None, "update_available": False},
            {"id": "3", "name": "custom-tool", "icon_url": None, "update_available": False},
            {"id": "4", "name": "code-worker", "icon_url": "https://example.invalid/worker.png", "update_available": False},
        ]
        status = {
            "available": True, "running": 4, "total": 4, "containers": [dict(c) for c in containers],
            "health": {}, "error": "",
        }
        wud = {"available": False, "updates_by_id": {}, "updates_by_name": {}, "updates_count": None, "watched": None, "error": ""}
        with mock.patch.object(app, "get_container_status", return_value=status), \
             mock.patch.object(app, "get_wud_status", return_value=wud):
            payload = app.get_home_docker_telemetry()
            by_name = {c["name"]: c for c in payload["docker"]["containers"]}
            self.assertEqual(by_name["plex"]["ui_group"], "main")
            self.assertEqual(by_name["immich-postgres"]["ui_group"], "support")
            self.assertEqual(by_name["custom-tool"]["ui_group"], "support")
            self.assertEqual(by_name["code-worker"]["ui_group"], "support")
            # Il payload originale di /api/containers resta invariato.
            self.assertNotIn("ui_group", status["containers"][0])
            app.save_docker_group_override("plex", "support")
            app.save_docker_group_override("immich-postgres", "main")
            payload = app.get_home_docker_telemetry()
            by_name = {c["name"]: c for c in payload["docker"]["containers"]}
            self.assertEqual(by_name["plex"]["ui_group"], "support")
            self.assertEqual(by_name["immich-postgres"]["ui_group"], "main")

    def test_group_endpoint_get_post(self):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        old_pass = app.PANEL_PASS
        app.PANEL_PASS = ""
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/home/docker/group", timeout=5) as resp:
                initial = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(initial, {"ok": True, "groups": {}})
            body = json.dumps({"name": "plex", "group": "support"}).encode("utf-8")
            req = Request(f"http://127.0.0.1:{port}/api/home/docker/group", data=body,
                          headers={"Content-Type": "application/json"}, method="POST")
            with urlopen(req, timeout=5) as resp:
                posted = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(posted["ok"])
            self.assertEqual(posted["groups"], {"plex": "support"})
            with urlopen(f"http://127.0.0.1:{port}/api/home/docker/group", timeout=5) as resp:
                after = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(after["groups"], {"plex": "support"})
            body = json.dumps({"name": "plex", "group": "auto"}).encode("utf-8")
            req = Request(f"http://127.0.0.1:{port}/api/home/docker/group", data=body,
                          headers={"Content-Type": "application/json"}, method="POST")
            with urlopen(req, timeout=5) as resp:
                reset = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(reset["ok"])
            self.assertEqual(reset["groups"], {})
        finally:
            app.PANEL_PASS = old_pass
            server.shutdown()
            server.server_close()

    def test_template_home_groups_markers(self):
        with open(os.path.join(APP_DIR, "templates", "index.html"), "r", encoding="utf-8") as handle:
            html = handle.read()
        for marker in (
            "APPLICAZIONI PRINCIPALI (${mainList.length})",
            "SERVIZI DI SUPPORTO / INFRASTRUTTURA (${supportList.length})",
            'id="home-dk-main-head"',
            'id="home-dk-support"',
            'id="home-dk-support-toggle"',
            'id="home-dk-support-arrow"',
            'id="home-dk-support-cards"',
            "let homeDkSupportCollapsed = false;",
            "function toggleHomeDkSupport()",
            "function moveHomeDockerGroup(ev, btn)",
            'api("/api/home/docker/group"',
            "function getHomeDkUiGroup(c)",
            "SERVIZI DI SUPPORTO / INFRASTRUTTURA",
            "▾",
            "▸",
            "home-dk-support[hidden] { display: none !important; }",
            "home-dk-move",
        ):
            self.assertIn(marker, html)
        # Il sotto-riquadro di supporto parte nascosto e viene mostrato solo se M > 0.
        self.assertIn('id="home-dk-support" class="home-dk-support" hidden', html)
        self.assertIn("if (!supportList.length) {\n      supportWrap.hidden = true;", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
