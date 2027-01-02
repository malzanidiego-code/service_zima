import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

spec = importlib.util.spec_from_file_location("service_zima_app_autonomy", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class HomeDockerAutonomyTests(unittest.TestCase):
    def setUp(self):
        self.real_get_container_host_ip = app._get_container_host_ip
        self.tmp = tempfile.TemporaryDirectory()
        self.home_links_path = os.path.join(self.tmp.name, "home_links.json")
        with open(self.home_links_path, "w", encoding="utf-8") as handle:
            json.dump([
                {"group": "Docker", "items": [
                    {"name": "Dockhand", "url": "http://10.9.9.9:9999/da-home-links", "icon": ""},
                    {"name": "Glances", "url": "http://10.9.9.9:1111/da-home-links", "icon": ""},
                ]},
            ], handle)
        self.patches = [
            mock.patch.object(app, "HOME_LINKS_FILE", self.home_links_path),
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
        self.tmp.cleanup()

    def test_icon_slug_and_url(self):
        examples = {
            "immich-server": "immich",
            "big-bear-dockhand": "dockhand",
            "big-bear-beszel": "beszel",
            "uptime-kuma": "uptime-kuma",
            "org-icewhale-linkwarden-server": "linkwarden",
            "my_custom_app_web": "my-custom-app",
            "big-bear-big-bear-demo-app": "demo",
            "  Uptime_Kuma  ": "uptime-kuma",
            "---": None,
            "": None,
        }
        for name, expected in examples.items():
            self.assertEqual(app._normalize_dashboard_icon_slug(name), expected, name)
        self.assertEqual(
            app._build_container_icon_url("immich-server", "http://192.168.1.132:2283"),
            "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/immich.png",
        )
        self.assertEqual(
            app._build_container_icon_url("big-bear-dockhand", "http://192.168.1.132:3003"),
            "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/dockhand.png",
        )
        self.assertIsNone(app._build_container_icon_url("immich-postgres", None))

    def test_host_ip_helpers(self):
        route_path = os.path.join(self.tmp.name, "route")
        with open(route_path, "w", encoding="utf-8") as handle:
            handle.write(
                "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
                "eth0\t00000000\t0101A8C0\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
            )
        self.assertEqual(app._read_ipv4_default_gateway(route_path), "192.168.1.1")

        fib_path = os.path.join(self.tmp.name, "fib_trie")
        with open(fib_path, "w", encoding="utf-8") as handle:
            handle.write(
                "Main:\n"
                "  +-- 0.0.0.0/0 3 0 5\n"
                "     |-- 0.0.0.0\n"
                "        /0 universe UNICAST\n"
                "     |-- 127.0.0.1\n"
                "        /32 host LOCAL\n"
                "     |-- 172.17.0.1\n"
                "        /32 host LOCAL\n"
                "     |-- 192.168.1.132\n"
                "        /32 host LOCAL\n"
                "     |-- 192.168.1.0\n"
                "        /24 link UNICAST\n"
            )
        self.assertEqual(app._read_local_ipv4_addresses(fib_path), ["172.17.0.1", "192.168.1.132"])

        with mock.patch.object(app, "_read_ipv4_default_gateway", return_value="192.168.1.1"), \
             mock.patch.object(app, "_read_local_ipv4_addresses", return_value=["172.17.0.1", "192.168.1.132"]):
            self.assertEqual(self.real_get_container_host_ip(), "192.168.1.132")
        with mock.patch.object(app, "_read_ipv4_default_gateway", return_value="172.20.0.1"), \
             mock.patch.object(app, "_read_local_ipv4_addresses", return_value=["172.17.0.1", "172.20.1.5"]):
            self.assertEqual(self.real_get_container_host_ip(), "172.20.1.5")
        with mock.patch.object(app, "_read_ipv4_default_gateway", return_value=None), \
             mock.patch.object(app, "_read_local_ipv4_addresses", return_value=["172.17.0.1", "10.0.0.25"]):
            self.assertEqual(self.real_get_container_host_ip(), "10.0.0.25")
        with mock.patch.object(app, "_read_ipv4_default_gateway", return_value=None), \
             mock.patch.object(app, "_read_local_ipv4_addresses", return_value=[]), \
             mock.patch.object(app, "_get_docker_host_ip", return_value="172.17.0.1"):
            self.assertEqual(self.real_get_container_host_ip(), "172.17.0.1")

    def test_docker_payload_autonomy_web_url_and_icon_url(self):
        ids = {
            "dockhand": "a" * 64,
            "immich": "b" * 64,
            "beszel": "c" * 64,
            "postgres": "d" * 64,
            "redis": "e" * 64,
            "foo_db": "f" * 64,
            "glances": "1" * 64,
            "plex": "2" * 64,
            "silent": "3" * 64,
        }
        containers = [
            {"Id": ids["dockhand"], "Names": ["/big-bear-dockhand"], "State": "running", "Status": "Up 2 hours",
             "Ports": [{"PrivatePort": 3000, "PublicPort": 3003, "Type": "tcp"}]},
            {"Id": ids["immich"], "Names": ["/immich-server"], "State": "running", "Status": "Up 2 hours (healthy)",
             "Ports": [{"PrivatePort": 2283, "PublicPort": 2283, "Type": "tcp"}]},
            {"Id": ids["beszel"], "Names": ["/big-bear-beszel"], "State": "running", "Status": "Up 2 hours",
             "Ports": [{"PrivatePort": 8090, "PublicPort": 8090, "Type": "tcp"}]},
            {"Id": ids["postgres"], "Names": ["/immich-postgres"], "State": "running", "Status": "Up 2 hours",
             "Ports": [{"PrivatePort": 5432, "PublicPort": 15432, "Type": "tcp"}]},
            {"Id": ids["redis"], "Names": ["/immich-redis"], "State": "running", "Status": "Up 2 hours",
             "Ports": [{"PrivatePort": 6379, "PublicPort": 16379, "Type": "tcp"}]},
            {"Id": ids["foo_db"], "Names": ["/mie-spese-db"], "State": "running", "Status": "Up 2 hours",
             "Ports": [{"PrivatePort": 80, "PublicPort": 18080, "Type": "tcp"}]},
            {"Id": ids["glances"], "Names": ["/glances"], "State": "running", "Status": "Up 2 hours", "Ports": []},
            {"Id": ids["plex"], "Names": ["/plex"], "State": "running", "Status": "Up 2 hours", "Ports": []},
            {"Id": ids["silent"], "Names": ["/no-web"], "State": "running", "Status": "Up 2 hours", "Ports": []},
            {"Id": "9" * 64, "Names": ["/old"], "State": "exited", "Status": "Exited (0)", "Ports": []},
        ]
        inspect_conf = {
            ids["dockhand"]: {"HostConfig": {}, "Config": {}},
            ids["immich"]: {"HostConfig": {"NanoCpus": 2_000_000_000}, "Config": {}},
            ids["beszel"]: {"HostConfig": {"NanoCpus": 1_000_000_000}, "Config": {}},
            ids["postgres"]: {"HostConfig": {"NanoCpus": 3_000_000_000}, "Config": {}},
            ids["redis"]: {"HostConfig": {}, "Config": {}},
            ids["foo_db"]: {"HostConfig": {}, "Config": {}},
            ids["glances"]: {"HostConfig": {"NetworkMode": "host"}, "Config": {"ExposedPorts": {"61208/tcp": {}}}},
            ids["plex"]: {"HostConfig": {"NetworkMode": "host"},
                          "Config": {"ExposedPorts": {"1900/tcp": {}, "32400/tcp": {}, "5353/udp": {}}}},
            ids["silent"]: {"HostConfig": {}, "Config": {}},
        }
        cores = {
            ids["dockhand"]: 2.0, ids["immich"]: 1.0, ids["beszel"]: 0.5,
            ids["postgres"]: 1.5, ids["redis"]: 0.0, ids["foo_db"]: 0.0,
            ids["glances"]: 1.0, ids["plex"]: 2.0, ids["silent"]: 0.25,
        }

        def fake_docker_get_json(path):
            if path == "/version":
                return {"ApiVersion": "1.45"}
            if path.startswith("/v1.45/containers/json"):
                return containers
            if "/stats?" in path:
                cid = path.split("/containers/")[1].split("/")[0]
                return {
                    "cpu_stats": {
                        "cpu_usage": {"total_usage": int(cores[cid] * 500_000)},
                        "system_cpu_usage": 8_000_000,
                        "online_cpus": 8,
                    },
                    "precpu_stats": {"cpu_usage": {"total_usage": 0}, "system_cpu_usage": 4_000_000},
                    "memory_stats": {"usage": 200 * 1024 * 1024, "stats": {"inactive_file": 0}},
                }
            if path.startswith("/v1.45/containers/") and path.endswith("/json"):
                cid = path.split("/containers/")[1].split("/")[0]
                return inspect_conf[cid]
            raise AssertionError("Percorso Docker inatteso: " + path)

        with mock.patch.object(app, "docker_get_json", side_effect=fake_docker_get_json):
            result = app._fetch_container_status_uncached()
        by_name = {item["name"]: item for item in result["containers"]}

        # web_url e icon_url derivano solo da Docker, ignorando home_links.json.
        self.assertEqual(by_name["big-bear-dockhand"]["web_url"], "http://192.168.1.132:3003")
        self.assertEqual(by_name["big-bear-dockhand"]["icon_url"],
                         "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/dockhand.png")
        self.assertEqual(by_name["immich-server"]["web_url"], "http://192.168.1.132:2283")
        self.assertEqual(by_name["immich-server"]["icon_url"],
                         "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/immich.png")
        self.assertEqual(by_name["big-bear-beszel"]["web_url"], "http://192.168.1.132:8090")
        self.assertEqual(by_name["big-bear-beszel"]["icon_url"],
                         "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/beszel.png")
        self.assertEqual(by_name["glances"]["web_url"], "http://192.168.1.132:61208")
        self.assertEqual(by_name["glances"]["icon_url"],
                         "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/glances.png")
        self.assertEqual(by_name["plex"]["web_url"], "http://192.168.1.132:32400")
        self.assertEqual(by_name["plex"]["icon_url"],
                         "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/plex.png")

        for backend in ("immich-postgres", "immich-redis", "mie-spese-db", "no-web"):
            self.assertIsNone(by_name[backend]["web_url"], backend)
            self.assertIsNone(by_name[backend]["icon_url"], backend)
        self.assertNotIn("old", by_name)

        # La quota CPU resta per-container; il riepilogo e' host-relative (core usati / core host * 100).
        self.assertAlmostEqual(by_name["immich-server"]["cpu_percent"], 50.0)
        self.assertEqual(by_name["immich-server"]["cpu_quota"], 2.0)
        self.assertIs(by_name["immich-server"]["has_cpu_limit"], True)
        self.assertAlmostEqual(
            result["cpu_percent"],
            (2.0 + 1.0 + 0.5 + 1.5 + 0 + 0 + 1.0 + 2.0 + 0.25) / 8.0 * 100.0,
        )

    def test_template_home_docker_cards_have_side_by_side_cpu_ram_bars(self):
        template_path = os.path.join(APP_DIR, "templates", "index.html")
        with open(template_path, "r", encoding="utf-8") as handle:
            html = handle.read()
        for marker in (
            ".home-dk-card-bars { position: absolute; left: 0; right: 0; bottom: 0; display: flex; gap: 3px;",
            ".home-dk-card-rail { position: relative; flex: 1 1 50%; width: 50%;",
            ".home-dk-card-rail-cpu > span { background: #10b981; }",
            ".home-dk-card-rail-cpu.is-mid > span { background: #f59e0b; }",
            ".home-dk-card-rail-cpu.is-hot > span { background: #ef4444; }",
            ".home-dk-card-rail-ram > span { background: #38bdf8; }",
            'class="home-dk-card-rail home-dk-card-rail-cpu${cpuRailClass}" title="CPU: ${escapeHtml(cpuLabel)}"',
            'class="home-dk-card-rail home-dk-card-rail-ram" title="RAM: ${escapeHtml(memLabel)}"',
            "function getHomeDkHostMemTotal(docker)",
            "const memLimitValue = Number(c.memory_limit);",
            "cpu >= 85 ? \" is-hot\" : (cpu !== null && cpu >= 50 ? \" is-mid\" : \"\")",
            "renderHomeDockerCards(docker.containers || [], hostMemTotal);",
        ):
            self.assertIn(marker, html)
        for old_marker in (
            ".home-dk-card::after",
            "cpu-edge-hot",
            "--cpu-bar",
            'class="home-dk-card-bar"',
        ):
            self.assertNotIn(old_marker, html)

    def test_no_home_links_dependency_in_docker_helpers(self):
        source_file = os.path.join(APP_DIR, "app.py")
        with open(source_file, "r", encoding="utf-8") as handle:
            source = handle.read()
        start = source.index("_DASHBOARD_ICONS_BASE_URL")
        end = source.index("_DOCKER_STATS_TTL")
        docker_helpers = source[start:end]
        self.assertNotIn("home_links", docker_helpers.lower())
        self.assertNotIn("_nightly_read_json", docker_helpers)
        self.assertNotIn("_read_home_link_entries", docker_helpers)
        self.assertNotIn("_build_link_port_map", docker_helpers)
        # La gestione Home links resta disponibile per la sezione collegamenti.
        self.assertIn("def get_home_links", source)
        self.assertIn("HOME_LINKS_FILE", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
