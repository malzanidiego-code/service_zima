import importlib.util
import os
import sys
import unittest
from unittest import mock

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

spec = importlib.util.spec_from_file_location("service_zima_app_cpu_percent", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

ONLINE_CPUS = 8
SYSTEM_STEP = 8_000_000_000  # 8 core-secondi per finestra
CPU_STEP = 1_000_000_000     # 1.0 core per finestra con 8 CPU online
BASE_TOTAL = 50_000_000_000
BASE_SYSTEM = 900_000_000_000


def reset_state():
    app._DOCKER_STATS_CACHE["ts"] = 0.0
    app._DOCKER_STATS_CACHE["data"] = None
    app._DOCKER_CONTAINER_META_CACHE["signature"] = None
    app._DOCKER_CONTAINER_META_CACHE["items"] = {}
    with app._DOCKER_CPU_SAMPLE_LOCK:
        app._DOCKER_CPU_SAMPLES.clear()


class HomeCpuPercentTests(unittest.TestCase):
    def setUp(self):
        reset_state()
        self.patches = [
            mock.patch.object(app, "_get_host_cpu_count", return_value=ONLINE_CPUS),
            mock.patch.object(app, "_get_container_host_ip", return_value="192.168.1.132"),
            mock.patch.object(app, "_DOCKER_CPU_MICRO_READ_DELAY", 0),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        reset_state()

    def _make_fixture(self, specs):
        """specs: list of (id_char, name, nano_cpus_or_0, cores_used)."""
        containers = []
        inspect_conf = {}
        cores = {}
        for ch, name, nano_cpus, cores_used in specs:
            cid = ch * 64
            containers.append({
                "Id": cid, "Names": ["/" + name], "State": "running",
                "Status": "Up 2 hours", "Ports": [],
            })
            host_config = {"NanoCpus": nano_cpus} if nano_cpus else {}
            inspect_conf[cid] = {"HostConfig": host_config, "Config": {}}
            cores[cid] = cores_used

        calls = {}

        def fake_docker_get_json(path):
            if path == "/version":
                return {"ApiVersion": "1.45"}
            if path.startswith("/v1.45/containers/json"):
                return containers
            if "/stats?" in path:
                cid = path.split("/containers/")[1].split("/")[0]
                idx = calls.get(cid, 0)
                calls[cid] = idx + 1
                total = BASE_TOTAL + int(idx * cores[cid] * CPU_STEP)
                system = BASE_SYSTEM + idx * SYSTEM_STEP
                return {
                    "cpu_stats": {
                        "cpu_usage": {"total_usage": total},
                        "system_cpu_usage": system,
                        "online_cpus": ONLINE_CPUS,
                    },
                    # Docker Engine con stream=false/one-shot puo' restituire precpu_stats vuoto/zerato.
                    "precpu_stats": {},
                    "memory_stats": {"usage": 100 * 1024 * 1024, "stats": {"inactive_file": 0}},
                }
            if path.startswith("/v1.45/containers/") and path.endswith("/json"):
                cid = path.split("/containers/")[1].split("/")[0]
                return inspect_conf[cid]
            raise AssertionError("Percorso Docker inatteso: " + path)

        return containers, cores, calls, fake_docker_get_json

    def test_multi_poll_precpu_empty_quota_relative_percent(self):
        specs = [
            ("a", "quota-2-core-1", 2_000_000_000, 1.0),
            ("b", "quota-1-core-1", 1_000_000_000, 1.0),
            ("c", "over-quota", 2_000_000_000, 3.0),
            ("d", "unlimited-core-2", 0, 2.0),
            ("e", "idle", 1_000_000_000, 0.0),
        ]
        containers, cores, calls, fake = self._make_fixture(specs)
        with mock.patch.object(app, "docker_get_json", side_effect=fake):
            poll1 = app._fetch_container_status_uncached()
            by_name1 = {item["name"]: item for item in poll1["containers"]}
            self.assertAlmostEqual(by_name1["quota-2-core-1"]["cpu_percent"], 50.0)
            self.assertEqual(by_name1["quota-2-core-1"]["cpu_quota"], 2.0)
            self.assertAlmostEqual(by_name1["quota-1-core-1"]["cpu_percent"], 100.0)
            self.assertEqual(by_name1["quota-1-core-1"]["cpu_quota"], 1.0)
            self.assertAlmostEqual(by_name1["over-quota"]["cpu_percent"], 100.0)
            self.assertEqual(by_name1["over-quota"]["cpu_quota"], 2.0)
            self.assertAlmostEqual(by_name1["unlimited-core-2"]["cpu_percent"], 25.0)
            self.assertEqual(by_name1["unlimited-core-2"]["cpu_quota"], 8.0)
            self.assertAlmostEqual(by_name1["idle"]["cpu_percent"], 0.0)
            # Riepilogo host-relative: (1 + 1 + 3 + 2 + 0) / 8 * 100 = 87.5.
            self.assertAlmostEqual(poll1["cpu_percent"], 87.5)
            # Primo giro senza precpu: una micro-lettura per container (2 chiamate stats).
            for cid in cores:
                self.assertEqual(calls[cid], 2, cid)
            for cid in cores:
                sample = app._DOCKER_CPU_SAMPLES[cid]
                self.assertIn("total_usage", sample)
                self.assertIn("system_cpu_usage", sample)
                self.assertIn("monotonic_ts", sample)

            # Secondo polling (8 s dopo): usa il campione in memoria, nessuna micro-lettura.
            poll2 = app._fetch_container_status_uncached()
            by_name2 = {item["name"]: item for item in poll2["containers"]}
            for cid in cores:
                self.assertEqual(calls[cid], 3, cid)
            self.assertAlmostEqual(by_name2["quota-2-core-1"]["cpu_percent"], 50.0)
            self.assertAlmostEqual(by_name2["quota-1-core-1"]["cpu_percent"], 100.0)
            self.assertAlmostEqual(by_name2["over-quota"]["cpu_percent"], 100.0)
            self.assertAlmostEqual(by_name2["unlimited-core-2"]["cpu_percent"], 25.0)
            self.assertAlmostEqual(by_name2["idle"]["cpu_percent"], 0.0)
            self.assertAlmostEqual(poll2["cpu_percent"], 87.5)

    def test_first_poll_precpu_populated_skips_micro_read(self):
        reset_state()
        cid = "a" * 64
        calls = {"n": 0}

        def fake(path):
            if path == "/version":
                return {"ApiVersion": "1.45"}
            if path.startswith("/v1.45/containers/json"):
                return [{"Id": cid, "Names": ["/quota-2"], "State": "running", "Status": "Up", "Ports": []}]
            if "/stats?" in path:
                calls["n"] += 1
                return {
                    "cpu_stats": {
                        "cpu_usage": {"total_usage": BASE_TOTAL + CPU_STEP},
                        "system_cpu_usage": BASE_SYSTEM + SYSTEM_STEP,
                        "online_cpus": ONLINE_CPUS,
                    },
                    "precpu_stats": {
                        "cpu_usage": {"total_usage": BASE_TOTAL},
                        "system_cpu_usage": BASE_SYSTEM,
                    },
                    "memory_stats": {"usage": 10 * 1024 * 1024, "stats": {}},
                }
            if path.endswith("/json"):
                return {"HostConfig": {"NanoCpus": 2_000_000_000}, "Config": {}}
            raise AssertionError(path)

        with mock.patch.object(app, "docker_get_json", side_effect=fake):
            result = app._fetch_container_status_uncached()
        self.assertEqual(calls["n"], 1)
        self.assertAlmostEqual(result["containers"][0]["cpu_percent"], 50.0)
        self.assertAlmostEqual(result["cpu_percent"], 12.5)

    def test_precpu_equal_to_cpu_uses_micro_read(self):
        reset_state()
        cid = "b" * 64
        calls = {"n": 0}

        def fake(path):
            if path == "/version":
                return {"ApiVersion": "1.45"}
            if path.startswith("/v1.45/containers/json"):
                return [{"Id": cid, "Names": ["/quota-1"], "State": "running", "Status": "Up", "Ports": []}]
            if "/stats?" in path:
                idx = calls["n"]
                calls["n"] += 1
                total = BASE_TOTAL + idx * CPU_STEP
                system = BASE_SYSTEM + idx * SYSTEM_STEP
                return {
                    "cpu_stats": {
                        "cpu_usage": {"total_usage": total},
                        "system_cpu_usage": system,
                        "online_cpus": ONLINE_CPUS,
                    },
                    # precpu_stats uguale a cpu_stats: delta interno nullo.
                    "precpu_stats": {
                        "cpu_usage": {"total_usage": total},
                        "system_cpu_usage": system,
                    },
                    "memory_stats": {"usage": 10 * 1024 * 1024, "stats": {}},
                }
            if path.endswith("/json"):
                return {"HostConfig": {"NanoCpus": 1_000_000_000}, "Config": {}}
            raise AssertionError(path)

        with mock.patch.object(app, "docker_get_json", side_effect=fake):
            result = app._fetch_container_status_uncached()
        self.assertEqual(calls["n"], 2)
        self.assertAlmostEqual(result["containers"][0]["cpu_percent"], 100.0)
        self.assertAlmostEqual(result["cpu_percent"], 12.5)

    def test_first_poll_same_sample_recovers_on_next_poll(self):
        reset_state()
        cid = "c" * 64
        state = {"value": BASE_TOTAL}

        def fake(path):
            if path == "/version":
                return {"ApiVersion": "1.45"}
            if path.startswith("/v1.45/containers/json"):
                return [{"Id": cid, "Names": ["/quota-2"], "State": "running", "Status": "Up", "Ports": []}]
            if "/stats?" in path:
                total = state["value"]
                return {
                    "cpu_stats": {
                        "cpu_usage": {"total_usage": total},
                        "system_cpu_usage": BASE_SYSTEM,
                        "online_cpus": ONLINE_CPUS,
                    },
                    "precpu_stats": {"cpu_usage": {"total_usage": 0}, "system_cpu_usage": 0},
                    "memory_stats": {"usage": 10 * 1024 * 1024, "stats": {}},
                }
            if path.endswith("/json"):
                return {"HostConfig": {"NanoCpus": 2_000_000_000}, "Config": {}}
            raise AssertionError(path)

        with mock.patch.object(app, "docker_get_json", side_effect=fake):
            first = app._fetch_container_status_uncached()
            self.assertAlmostEqual(first["containers"][0]["cpu_percent"], 0.0)
            # Poll successivo dopo 8 s: 1.0 core consumato.
            state["value"] = BASE_TOTAL + CPU_STEP
            # Nel frattempo anche system_cpu_usage avanza.
            orig_fake = fake

            def fake2(path):
                if "/stats?" in path:
                    return {
                        "cpu_stats": {
                            "cpu_usage": {"total_usage": state["value"]},
                            "system_cpu_usage": BASE_SYSTEM + SYSTEM_STEP,
                            "online_cpus": ONLINE_CPUS,
                        },
                        "precpu_stats": {},
                        "memory_stats": {"usage": 10 * 1024 * 1024, "stats": {}},
                    }
                return orig_fake(path)

            with mock.patch.object(app, "docker_get_json", side_effect=fake2):
                second = app._fetch_container_status_uncached()
            self.assertAlmostEqual(second["containers"][0]["cpu_percent"], 50.0)
            self.assertAlmostEqual(second["cpu_percent"], 12.5)

    def test_stale_samples_pruned(self):
        specs = [
            ("d", "keep", 2_000_000_000, 1.0),
            ("e", "gone", 1_000_000_000, 1.0),
        ]
        containers, cores, calls, fake = self._make_fixture(specs)
        with mock.patch.object(app, "docker_get_json", side_effect=fake):
            app._fetch_container_status_uncached()
            self.assertIn("e" * 64, app._DOCKER_CPU_SAMPLES)
            remaining = [c for c in containers if c["Id"] != "e" * 64]
            fake2_holder = {"calls": 0}

            def fake_without_gone(path):
                if path.startswith("/v1.45/containers/json"):
                    return remaining
                return fake(path)

            with mock.patch.object(app, "docker_get_json", side_effect=fake_without_gone):
                app._fetch_container_status_uncached()
            self.assertIn("d" * 64, app._DOCKER_CPU_SAMPLES)
            self.assertNotIn("e" * 64, app._DOCKER_CPU_SAMPLES)


if __name__ == "__main__":
    unittest.main(verbosity=2)
