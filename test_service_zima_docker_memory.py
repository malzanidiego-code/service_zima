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

spec = importlib.util.spec_from_file_location("service_zima_app_docker_mem", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

MIB = 1024 * 1024


class DockerMemoryTests(unittest.TestCase):
    def setUp(self):
        self.patches = [
            mock.patch.object(app, "_get_host_cpu_count", return_value=8),
            mock.patch.object(app, "_get_container_host_ip", return_value="192.168.1.132"),
        ]
        for patcher in self.patches:
            patcher.start()
        app._DOCKER_STATS_CACHE["ts"] = 0.0
        app._DOCKER_STATS_CACHE["data"] = None
        app._DOCKER_CONTAINER_META_CACHE["signature"] = None
        app._DOCKER_CONTAINER_META_CACHE["items"] = {}
        with app._DOCKER_CPU_SAMPLE_LOCK:
            app._DOCKER_CPU_SAMPLES.clear()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()

    def test_compute_container_memory_cgroup_v2_inactive_file(self):
        stats = {"usage": 300 * MIB, "stats": {"inactive_file": 120 * MIB, "cache": 250 * MIB}}
        self.assertEqual(app._compute_container_memory_bytes(stats), 180 * MIB)

    def test_compute_container_memory_cgroup_v1_cache(self):
        stats = {"usage": 300 * MIB, "stats": {"cache": 100 * MIB}}
        self.assertEqual(app._compute_container_memory_bytes(stats), 200 * MIB)

    def test_compute_container_memory_fallback_and_clamp(self):
        self.assertEqual(app._compute_container_memory_bytes({"usage": 250 * MIB, "stats": {}}), 250 * MIB)
        self.assertEqual(app._compute_container_memory_bytes({"usage": 250 * MIB}), 250 * MIB)
        self.assertEqual(
            app._compute_container_memory_bytes({"usage": 100 * MIB, "stats": {"inactive_file": 500 * MIB}}),
            0,
        )
        self.assertEqual(
            app._compute_container_memory_bytes({"usage": 100 * MIB, "stats": {"cache": 500 * MIB}}),
            0,
        )
        # inactive_file presente ma None -> usa cache; valori non validi -> 0.
        self.assertEqual(
            app._compute_container_memory_bytes({"usage": 100 * MIB, "stats": {"inactive_file": None, "cache": 40 * MIB}}),
            60 * MIB,
        )
        self.assertEqual(app._compute_container_memory_bytes(None), 0)
        self.assertEqual(app._compute_container_memory_bytes({"usage": "bad"}), 0)

    def test_status_uses_net_memory_for_total_containers_and_top(self):
        ids = {"a": "a" * 64, "b": "b" * 64, "c": "c" * 64, "d": "d" * 64}
        containers = [
            {"Id": ids["a"], "Names": ["/service_zima"], "State": "running", "Status": "Up 1 hour", "Ports": []},
            {"Id": ids["b"], "Names": ["/immich-server"], "State": "running", "Status": "Up 1 hour", "Ports": []},
            {"Id": ids["c"], "Names": ["/app-nocache"], "State": "running", "Status": "Up 1 hour", "Ports": []},
            {"Id": ids["d"], "Names": ["/app-clamped"], "State": "running", "Status": "Up 1 hour", "Ports": []},
        ]
        memory_by_id = {
            ids["a"]: {"usage": 300 * MIB, "stats": {"inactive_file": 100 * MIB, "cache": 250 * MIB}},
            ids["b"]: {"usage": 450 * MIB, "stats": {"cache": 300 * MIB}},
            ids["c"]: {"usage": 120 * MIB, "stats": {}},
            ids["d"]: {"usage": 50 * MIB, "stats": {"inactive_file": 80 * MIB}},
        }

        def fake_docker_get_json(path):
            if path == "/version":
                return {"ApiVersion": "1.45"}
            if path.startswith("/v1.45/containers/json"):
                return containers
            if "/stats?" in path:
                cid = path.split("/containers/")[1].split("/")[0]
                return {
                    "cpu_stats": {"cpu_usage": {"total_usage": 1_000_000}, "system_cpu_usage": 8_000_000, "online_cpus": 8},
                    "precpu_stats": {"cpu_usage": {"total_usage": 0}, "system_cpu_usage": 4_000_000},
                    "memory_stats": memory_by_id[cid],
                }
            if path.startswith("/v1.45/containers/") and path.endswith("/json"):
                return {"HostConfig": {}, "Config": {}}
            raise AssertionError(path)

        with mock.patch.object(app, "docker_get_json", side_effect=fake_docker_get_json):
            result = app._fetch_container_status_uncached()

        by_name = {item["name"]: item for item in result["containers"]}
        self.assertEqual(by_name["service_zima"]["memory_bytes"], 200 * MIB)
        self.assertEqual(by_name["immich-server"]["memory_bytes"], 150 * MIB)
        self.assertEqual(by_name["app-nocache"]["memory_bytes"], 120 * MIB)
        self.assertEqual(by_name["app-clamped"]["memory_bytes"], 0)
        self.assertEqual(result["memory_bytes"], (200 + 150 + 120) * MIB)
        self.assertEqual(result["top_name"], "service_zima")
        self.assertEqual(result["top_memory_bytes"], 200 * MIB)
        self.assertEqual(result["host_memory_bytes"], app._get_host_memory_total_bytes())


class HomeLinksSshFlagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home_links_path = os.path.join(self.tmp.name, "home_links.json")
        self.patches = [
            mock.patch.object(app, "HOME_LINKS_FILE", self.home_links_path),
            mock.patch.object(app, "PANEL_PASS", ""),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmp.cleanup()

    def test_legacy_records_backward_compatibility(self):
        legacy = [{
            "group": "ZimaOS Server",
            "items": [
                {"name": "Yoga 7", "url": "http://192.168.1.132/", "icon": "zima-os.png"},
                {"name": "Cron", "url": "http://192.168.1.132/modules/cron/index.html", "icon": "cron.svg"},
                {"name": "HomeAssistant", "url": "http://192.168.1.134/home/overview", "icon": "home-assistant.png"},
                {"name": "Dashboardicons", "url": "https://dashboardicons.com/", "icon": "dashboard-icons.png"},
                {"name": "LegacySSH", "url": "http://192.168.1.50/app", "icon": "", "ssh_target": "192.168.1.50:7681"},
                {"name": "ExplicitOff", "url": "http://192.168.1.132/", "icon": "", "ssh_enabled": False},
                {"name": "ExplicitOn", "url": "https://example.com/web", "icon": "", "ssh_enabled": True, "ssh_target": "https://example.com:7681/"},
            ],
        }]
        cleaned = app._normalize_home_groups(legacy)
        items = {item["name"]: item for item in cleaned[0]["items"]}
        self.assertIs(items["Yoga 7"]["ssh_enabled"], True)
        self.assertEqual(items["Yoga 7"]["ssh_target"], "")
        self.assertIs(items["Cron"]["ssh_enabled"], False)
        self.assertIs(items["HomeAssistant"]["ssh_enabled"], False)
        self.assertIs(items["Dashboardicons"]["ssh_enabled"], False)
        self.assertIs(items["LegacySSH"]["ssh_enabled"], True)
        self.assertEqual(items["LegacySSH"]["ssh_target"], "192.168.1.50:7681")
        self.assertIs(items["ExplicitOff"]["ssh_enabled"], False)
        self.assertIs(items["ExplicitOn"]["ssh_enabled"], True)
        self.assertEqual(items["ExplicitOn"]["ssh_target"], "https://example.com:7681/")

    def test_api_home_links_save_and_read_ssh_enabled(self):
        payload = {
            "groups": [{
                "group": "ZimaOS Server",
                "items": [
                    {"name": "Yoga 7", "url": "http://192.168.1.132/", "icon": "", "ssh_enabled": True, "ssh_target": ""},
                    {"name": "Cron", "url": "http://192.168.1.132/modules/cron/index.html", "icon": "cron.svg", "ssh_enabled": False, "ssh_target": ""},
                    {"name": "CustomSSH", "url": "http://192.168.1.132:8095/", "icon": "", "ssh_enabled": True, "ssh_target": "192.168.1.132:7681"},
                ],
            }]
        }
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = Request(
                f"http://127.0.0.1:{port}/api/home-links",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=5) as response:
                result = json.loads(response.read().decode("utf-8"))
            self.assertEqual(result, {"ok": True})
            with open(self.home_links_path, "r", encoding="utf-8") as handle:
                saved = json.load(handle)
            saved_items = {item["name"]: item for item in saved[0]["items"]}
            self.assertIs(saved_items["Yoga 7"]["ssh_enabled"], True)
            self.assertIs(saved_items["Cron"]["ssh_enabled"], False)
            self.assertIs(saved_items["CustomSSH"]["ssh_enabled"], True)
            self.assertEqual(saved_items["CustomSSH"]["ssh_target"], "192.168.1.132:7681")

            # Lettura backend e iniezione nella pagina HTML (__HOME_INIT__).
            loaded = app.get_home_links()
            loaded_items = {item["name"]: item for item in loaded["groups"][0]["items"]}
            self.assertIs(loaded_items["Yoga 7"]["ssh_enabled"], True)
            self.assertIs(loaded_items["Cron"]["ssh_enabled"], False)
            self.assertEqual(loaded_items["CustomSSH"]["ssh_target"], "192.168.1.132:7681")
            with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                html = response.read().decode("utf-8")
            self.assertIn('"ssh_enabled": true', html)
            self.assertIn('"ssh_target": "192.168.1.132:7681"', html)
        finally:
            server.shutdown()
            server.server_close()

    def test_template_ssh_checkbox_and_per_item_flag(self):
        with open(os.path.join(APP_DIR, "templates", "index.html"), "r", encoding="utf-8") as handle:
            html = handle.read()
        self.assertIn('id="hm-ssh-enabled"', html)
        self.assertIn("Mostra pulsante SSH", html)
        self.assertIn('id="hm-ssh-target"', html)
        self.assertIn("function updateHmSshFields()", html)
        self.assertIn("isHomeItemSshEnabled(it)", html)
        self.assertNotIn("const withSsh = isZimaServerGroup(g.group);", html)
        self.assertIn("RAM attiva dei container (Page Cache esclusa, come docker stats)", html)
        self.assertIn('title="RAM attiva (Page Cache esclusa)"', html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
