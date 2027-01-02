import importlib.util
import os
import sys
import tempfile
import unittest
from unittest import mock

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

spec = importlib.util.spec_from_file_location("service_zima_app_casaos_meta", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class CasaosDockerMetaTests(unittest.TestCase):
    ICON = "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/proxmox.png"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.compose_path = os.path.join(self.tmp.name, "docker-compose.yml")
        with open(self.compose_path, "w", encoding="utf-8") as handle:
            handle.write(
                "services:\n"
                "  zima-vm-ui:\n"
                "    image: example\n"
                "  matter-server:\n"
                "    image: example\n"
                "x-casaos:\n"
                "  architectures:\n"
                "    - amd64\n"
                f"  icon: {self.ICON}\n"
                "  index: /\n"
                "  main: zima-vm-ui\n"
                "  port_map: \"5055\"\n"
                "  scheme: http\n"
                "  title:\n"
                "    en_us: Zima VM UI\n"
            )
        app._CASAOS_COMPOSE_META_CACHE.clear()
        app._DOCKER_STATS_CACHE["ts"] = 0.0
        app._DOCKER_STATS_CACHE["data"] = None
        app._DOCKER_CONTAINER_META_CACHE["signature"] = None
        app._DOCKER_CONTAINER_META_CACHE["items"] = {}

    def tearDown(self):
        app._CASAOS_COMPOSE_META_CACHE.clear()
        self.tmp.cleanup()

    def _labels(self):
        return {
            "com.docker.compose.project.config_files": self.compose_path,
            "com.docker.compose.project": "zima-vm-ui",
            "com.docker.compose.service": "zima-vm-ui",
        }

    def test_extract_casaos_compose_meta_from_compose_and_labels(self):
        meta = app.extract_casaos_compose_meta(self._labels())
        self.assertEqual(meta, {
            "icon": self.ICON,
            "port_map": "5055",
            "scheme": "http",
            "index": "/",
            "main": "zima-vm-ui",
        })

        # Le label x-casaos.* del container hanno priorità sul file compose.
        labels = self._labels()
        labels["x-casaos.icon"] = "https://example.invalid/override.png"
        labels["x-casaos.port_map"] = "5056"
        meta = app.extract_casaos_compose_meta(labels)
        self.assertEqual(meta["icon"], "https://example.invalid/override.png")
        self.assertEqual(meta["port_map"], "5056")

        # Container dict in stile lista Docker (Labels annidate) e lista k=v.
        container = {"Names": ["/zima-vm-ui"], "Labels": self._labels()}
        self.assertEqual(app.extract_casaos_compose_meta(container)["port_map"], "5055")
        label_list = [f"{key}={value}" for key, value in self._labels().items()]
        self.assertEqual(app.extract_casaos_compose_meta(label_list)["main"], "zima-vm-ui")
        self.assertIsNone(app.extract_casaos_compose_meta({"com.docker.compose.service": "x"}))

    def test_extract_casaos_compose_meta_cache_by_path_and_mtime(self):
        with mock.patch.object(app, "_parse_casaos_compose_text", wraps=app._parse_casaos_compose_text) as parser:
            first = app.extract_casaos_compose_meta(self._labels())
            second = app.extract_casaos_compose_meta(self._labels())
            self.assertEqual(first, second)
            self.assertEqual(parser.call_count, 1)
        with open(self.compose_path, "r", encoding="utf-8") as handle:
            content = handle.read().replace('"5055"', '"5057"')
        with open(self.compose_path, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.utime(self.compose_path, (os.path.getatime(self.compose_path), os.path.getmtime(self.compose_path) + 2))
        self.assertEqual(app.extract_casaos_compose_meta(self._labels())["port_map"], "5057")

    def test_resolve_web_url_and_icon_from_casaos_host_network(self):
        meta = app.extract_casaos_compose_meta(self._labels())
        container = {"Id": "a" * 64, "Names": ["/zima-vm-ui"], "Ports": [], "Labels": self._labels()}
        meta_inspect = {"network_mode": "host", "exposed_ports": []}
        web_url = app.resolve_container_web_url(
            "zima-vm-ui", container, meta_inspect, "192.168.1.132", meta,
            compose_service="zima-vm-ui", compose_project="zima-vm-ui",
        )
        self.assertEqual(web_url, "http://192.168.1.132:5055")
        self.assertEqual(app.resolve_container_icon_url("zima-vm-ui", web_url, meta), self.ICON)
        self.assertEqual(
            app.classify_home_docker_group(
                "zima-vm-ui", self.ICON, {}, casaos_meta=meta,
                compose_service="zima-vm-ui", compose_project="zima-vm-ui",
            ),
            "main",
        )
        # Un servizio secondario dello stesso stack resta nel supporto.
        self.assertEqual(
            app.classify_home_docker_group(
                "matter-server", None, {}, casaos_meta=meta,
                compose_service="matter-server", compose_project="zima-vm-ui",
            ),
            "support",
        )

    def test_resolve_web_url_scheme_and_index(self):
        meta = {"icon": None, "port_map": "8123", "scheme": "https", "index": "/lovelace/", "main": "homeassistant"}
        web_url = app.resolve_container_web_url(
            "homeassistant", {"Ports": []}, {"network_mode": "host"}, "192.168.1.132",
            meta, compose_service="homeassistant",
        )
        self.assertEqual(web_url, "https://192.168.1.132:8123/lovelace")
        # Con main valorizzato un altro container non eredita il port_map dello stack.
        other_url = app.resolve_container_web_url(
            "matter-server", {"Ports": []}, {"network_mode": "host"}, "192.168.1.132",
            meta, compose_service="matter-server",
        )
        self.assertIsNone(other_url)

    def test_icon_slug_aliases_and_icon_priority(self):
        self.assertEqual(app._normalize_dashboard_icon_slug("homeassistant"), "home-assistant")
        self.assertEqual(app._normalize_dashboard_icon_slug("uptimekuma"), "uptime-kuma")
        self.assertEqual(app._normalize_dashboard_icon_slug("librephotosproxy"), "librephotos")
        self.assertEqual(app._normalize_dashboard_icon_slug("librephotos-proxy"), "librephotos")
        self.assertEqual(
            app.resolve_container_icon_url("homeassistant", "http://192.168.1.132:8123"),
            "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/home-assistant.png",
        )
        self.assertEqual(
            app.resolve_container_icon_url("uptimekuma", "http://192.168.1.132:3001"),
            "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/uptime-kuma.png",
        )
        # L'icona x-casaos valida ha priorità assoluta sulle altre fonti.
        self.assertEqual(
            app.resolve_container_icon_url(
                "service-zima", "http://192.168.1.132:8095",
                {"icon": "https://example.invalid/casaos.png"},
            ),
            "https://example.invalid/casaos.png",
        )
        # Icona x-casaos non valida: fallback alla risoluzione normale.
        self.assertEqual(
            app.resolve_container_icon_url(
                "homeassistant", "http://192.168.1.132:8123",
                {"icon": "ftp://example.invalid/icon.png"},
            ),
            "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/home-assistant.png",
        )

    def test_backend_frontend_suffixes_support_and_override_priority(self):
        icon = "https://example.invalid/icon.png"
        for name in ("librephotos-backend", "librephotos-frontend", "myworker-worker"):
            self.assertTrue(app._is_backend_only_container(name), name)
            self.assertIsNone(app.resolve_container_web_url(
                name,
                {"Ports": [{"PrivatePort": 80, "PublicPort": 18080, "Type": "tcp"}]},
                {}, "192.168.1.132",
            ), name)
            self.assertEqual(app.classify_home_docker_group(name, icon, {}), "support", name)
        meta = {"icon": self.ICON, "port_map": "5055", "scheme": "http", "index": "/", "main": "zima-vm-ui"}
        self.assertEqual(
            app.classify_home_docker_group(
                "zima-vm-ui", self.ICON, {"zima-vm-ui": "support"}, casaos_meta=meta,
            ),
            "support",
        )

    def test_container_status_builds_casaos_web_icon_and_group(self):
        zima_id = "a" * 64
        containers = [{
            "Id": zima_id,
            "Names": ["/zima-vm-ui"],
            "State": "running",
            "Status": "Up 1 hour",
            "Ports": [],
            "Labels": self._labels(),
        }]
        inspect_conf = {
            zima_id: {
                "HostConfig": {"NetworkMode": "host"},
                "Config": {"ExposedPorts": {}, "Labels": self._labels()},
            },
        }

        def fake_docker_get_json(path):
            if path == "/version":
                return {"ApiVersion": "1.45"}
            if path.startswith("/v1.45/containers/json"):
                return containers
            if "/stats?" in path:
                return {
                    "cpu_stats": {
                        "cpu_usage": {"total_usage": 1_000_000},
                        "system_cpu_usage": 8_000_000,
                        "online_cpus": 8,
                    },
                    "precpu_stats": {"cpu_usage": {"total_usage": 0}, "system_cpu_usage": 4_000_000},
                    "memory_stats": {"usage": 100 * 1024 * 1024, "stats": {"inactive_file": 0}},
                }
            if path.startswith("/v1.45/containers/") and path.endswith("/json"):
                return inspect_conf[zima_id]
            raise AssertionError("Percorso Docker inatteso: " + path)

        with mock.patch.object(app, "docker_get_json", side_effect=fake_docker_get_json), \
             mock.patch.object(app, "_get_host_cpu_count", return_value=8), \
             mock.patch.object(app, "_get_container_host_ip", return_value="192.168.1.132"):
            result = app._fetch_container_status_uncached()
        item = result["containers"][0]
        self.assertEqual(item["web_url"], "http://192.168.1.132:5055")
        self.assertEqual(item["icon_url"], self.ICON)
        self.assertEqual(item["casaos_meta"]["main"], "zima-vm-ui")
        self.assertEqual(item["compose_service"], "zima-vm-ui")
        with mock.patch.object(app, "get_container_status", return_value=result), \
             mock.patch.object(app, "get_wud_status", return_value={
                 "available": False, "updates_by_id": {}, "updates_by_name": {},
                 "updates_count": None, "watched": None, "error": "",
             }), \
             mock.patch.object(app, "load_docker_group_overrides", return_value={}):
            home = app.get_home_docker_telemetry()
        self.assertEqual(home["docker"]["containers"][0]["ui_group"], "main")


if __name__ == "__main__":
    unittest.main(verbosity=2)
