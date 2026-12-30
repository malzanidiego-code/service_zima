import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.request import Request, urlopen

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

spec = importlib.util.spec_from_file_location("service_zima_app_thermal", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
REAL_COLLECT_THERMAL_SNAPSHOT = app.collect_thermal_snapshot
REAL_COLLECT_THERMAL_ZONES = app.collect_thermal_zones
REAL_SET_CPU_PROFILE = app.set_cpu_profile
TEMPLATE_PATH = os.path.join(APP_DIR, "templates", "index.html")


def make_snapshot(package_temp, nvme_temp=61.0, extra_sensors=None):
    sensors = {
        "nvme_sensor_2": {
            "id": "nvme_sensor_2",
            "temp": nvme_temp,
            "chip": "nvme",
            "label": "Sensor 2",
            "path": "/sys/class/hwmon/hwmon9/temp2_input",
        },
    }
    package = None
    if package_temp is not None:
        package = {
            "id": "coretemp_package_id_0",
            "temp": float(package_temp),
            "chip": "coretemp",
            "label": "Package id 0",
            "path": "/sys/class/hwmon/hwmon0/temp1_input",
        }
        sensors["coretemp_package_id_0"] = package
    if extra_sensors:
        sensors.update(extra_sensors)
    return {"ts": time.time(), "sensors": sensors, "cpu_package": package}


def make_tz_tree(base, zones):
    import pathlib
    root = pathlib.Path(base)
    for i, (ztype, millideg) in enumerate(zones):
        tz = root / f"thermal_zone{i}"
        tz.mkdir(parents=True, exist_ok=True)
        (tz / "type").write_text(ztype + "\n", encoding="utf-8")
        (tz / "temp").write_text(str(millideg) + "\n", encoding="utf-8")
    return str(root / "thermal_zone*")


class ThermalPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.policy_path = os.path.join(self.tmp.name, "thermal_policy.json")
        self.history_path = os.path.join(self.tmp.name, "storico_profili_cpu.log")
        with app.thermal_policy_lock:
            app._thermal_runtime.update({
                "band": 0,
                "last_temp": None,
                "last_eval_ts": None,
                "last_apply_ts": None,
                "last_action": "",
                "last_error": "",
            })
        self.temp_state = {"package": 39.0, "nvme": 61.0}
        self.active = {"profile": "balance", "calls": []}

        def fake_snapshot(hwmon_glob=None):
            return make_snapshot(self.temp_state["package"], self.temp_state["nvme"])

        def fake_set(profile):
            self.active["calls"].append(profile)
            self.active["profile"] = profile
            return {"ok": True, "output": "Profilo " + profile}

        def fake_active():
            return self.active["profile"]

        self.patches = [
            mock.patch.object(app, "THERMAL_POLICY_FILE", self.policy_path),
            mock.patch.object(app, "THERMAL_HISTORY_FILE", self.history_path),
            mock.patch.object(app, "collect_thermal_snapshot", side_effect=fake_snapshot),
            mock.patch.object(app, "collect_thermal_zones", return_value={}),
            mock.patch.object(app, "set_cpu_profile", side_effect=fake_set),
            mock.patch.object(app, "_get_active_cpu_profile", side_effect=fake_active),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmp.cleanup()

    def _read_policy_file(self):
        with open(self.policy_path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def test_collect_thermal_snapshot_keys_and_nvme_ignored(self):
        base = self.tmp.name
        hw0 = os.path.join(base, "hwmon0")
        hw1 = os.path.join(base, "hwmon1")
        os.makedirs(hw0)
        os.makedirs(hw1)
        with open(os.path.join(hw0, "name"), "w", encoding="utf-8") as f:
            f.write("coretemp\n")
        with open(os.path.join(hw0, "temp1_label"), "w", encoding="utf-8") as f:
            f.write("Package id 0\n")
        with open(os.path.join(hw0, "temp1_input"), "w", encoding="utf-8") as f:
            f.write("45000\n")
        with open(os.path.join(hw0, "temp2_label"), "w", encoding="utf-8") as f:
            f.write("Core 0\n")
        with open(os.path.join(hw0, "temp2_input"), "w", encoding="utf-8") as f:
            f.write("44000\n")
        with open(os.path.join(hw1, "name"), "w", encoding="utf-8") as f:
            f.write("nvme\n")
        with open(os.path.join(hw1, "temp2_label"), "w", encoding="utf-8") as f:
            f.write("Sensor 2\n")
        with open(os.path.join(hw1, "temp2_input"), "w", encoding="utf-8") as f:
            f.write("61000\n")

        snap = REAL_COLLECT_THERMAL_SNAPSHOT(os.path.join(base, "hwmon*"))
        self.assertIn("coretemp_package_id_0", snap["sensors"])
        self.assertIn("nvme_sensor_2", snap["sensors"])
        self.assertEqual(snap["sensors"]["coretemp_package_id_0"]["temp"], 45.0)
        self.assertEqual(snap["sensors"]["nvme_sensor_2"]["temp"], 61.0)
        self.assertEqual(snap["cpu_package"]["id"], "coretemp_package_id_0")
        self.assertEqual(app.get_thermal_package_temp(snap), 45.0)

        # Senza package coretemp, lo snapshot puo' contenere solo NVMe: il regolatore non lo usa.
        os.remove(os.path.join(hw0, "name"))
        snap2 = REAL_COLLECT_THERMAL_SNAPSHOT(os.path.join(base, "hwmon*"))
        self.assertNotIn("coretemp_package_id_0", snap2["sensors"])
        self.assertIsNone(snap2["cpu_package"])
        self.assertIsNone(app.get_thermal_package_temp(snap2))

    def test_poll_interval_is_3s_and_loop_uses_it(self):
        self.assertEqual(app.THERMAL_POLL_INTERVAL, 3.0)

        waits = []
        ticks = []

        class FakeStop:
            calls = 0

            def wait(self, timeout):
                waits.append(timeout)
                self.calls += 1
                return self.calls >= 2

        with mock.patch.object(app, "thermal_controller_tick", side_effect=lambda: ticks.append(1)):
            app.thermal_controller_loop(FakeStop())
        self.assertEqual(waits, [3.0, 3.0])
        self.assertEqual(len(ticks), 1)

        with open(TEMPLATE_PATH, "r", encoding="utf-8") as handle:
            html = handle.read()
        self.assertIn("ogni 3 s la temperatura CPU", html)
        self.assertNotIn("ogni 15 s", html)

    def test_fallback_hwmon_k10temp_and_cpu_status_display(self):
        self.temp_state["package"] = None
        sensors = {
            "k10temp_tctl": {
                "id": "k10temp_tctl",
                "temp": 62.0,
                "chip": "k10temp",
                "label": "Tctl",
                "path": "/sys/class/hwmon/hwmon3/temp1_input",
            },
        }
        snap = make_snapshot(None, nvme_temp=77.0, extra_sensors=sensors)
        self.assertIsNone(snap["cpu_package"])

        # NVMe a 77 C ignorato: il fallback usa il sensore CPU k10temp (Tctl) a 62 C.
        self.assertEqual(app.get_thermal_package_temp(snap), 62.0)
        resolved = app._thermal_resolve_cpu_temp(snap)
        self.assertEqual(resolved["sensor"], "k10temp_tctl")
        self.assertEqual(resolved["source"], "fallback_hwmon")

        with mock.patch.object(app, "collect_thermal_snapshot", return_value=snap):
            cpu_status = app.get_cpu_status()
            self.assertEqual(cpu_status["temp"], "62.0 C")
            self.assertTrue(cpu_status["thermal"]["sensor_available"])
            self.assertEqual(cpu_status["thermal"]["sensor"], "k10temp_tctl")
            self.assertEqual(cpu_status["thermal"]["sensor_source"], "fallback_hwmon")
            self.assertEqual(cpu_status["thermal"]["temp"], 62.0)

            result = app.save_thermal_policy({"enabled": True})
            self.assertTrue(result["ok"], result)
            # 62 C -> Fascia 1 (sotto la soglia Carico di 78 C): profilo predefinito Performance.
            self.assertEqual(app._thermal_runtime["band"], 1)
            self.assertEqual(result["thermal"]["sensor"], "k10temp_tctl")
            self.assertEqual(result["thermal"]["sensor_source"], "fallback_hwmon")
            self.assertIn("AUTO TERMICO: ATTIVO (62.0°C -> Performance)", result["thermal"]["auto_text"])
            self.assertEqual(self.active["calls"], ["performance"])

    def test_fallback_thermal_zone_acpitz_x86_priority_and_nvme_excluded(self):
        base = os.path.join(self.tmp.name, "tz")
        pattern = make_tz_tree(base, [
            ("acpitz", 47500),
            ("nvme", 70000),
            ("x86_pkg_temp", 51000),
            ("cpu-thermal", 52000),
        ])
        zones = REAL_COLLECT_THERMAL_ZONES(pattern)
        self.assertIn("acpitz", zones)
        self.assertIn("nvme", zones)
        self.assertIn("x86_pkg_temp", zones)
        self.assertEqual(zones["acpitz"]["temp"], 47.5)
        self.assertEqual(zones["x86_pkg_temp"]["temp"], 51.0)

        # Priorita': x86_pkg_temp > acpitz > cpu/soc > altre zone; NVMe sempre escluso.
        picked = app._thermal_pick_thermal_zone(zones)
        self.assertEqual(picked["sensor"], "x86_pkg_temp")
        self.assertEqual(picked["temp"], 51.0)
        self.assertEqual(picked["source"], "fallback_thermal_zone")

        only_acpitz = {k: v for k, v in zones.items() if k in ("acpitz", "nvme")}
        picked_acpi = app._thermal_pick_thermal_zone(only_acpitz)
        self.assertEqual(picked_acpi["sensor"], "acpitz")
        self.assertEqual(picked_acpi["temp"], 47.5)

        only_nvme_zone = {k: v for k, v in zones.items() if k == "nvme"}
        self.assertIsNone(app._thermal_pick_thermal_zone(only_nvme_zone))

        nvme_snap = make_snapshot(None, nvme_temp=80.0)
        self.assertIsNone(app._thermal_resolve_cpu_temp(nvme_snap, zones=only_nvme_zone)["temp"])
        # Sensore package assente, nodo acpi-cpufreq: fallback su thermal_zone acpitz.
        acpi_resolved = app._thermal_resolve_cpu_temp(nvme_snap, zones=only_acpitz)
        self.assertEqual(acpi_resolved["temp"], 47.5)
        self.assertEqual(acpi_resolved["sensor"], "acpitz")
        self.assertEqual(acpi_resolved["source"], "fallback_thermal_zone")

        self.active["profile"] = "eco"
        with mock.patch.object(app, "collect_thermal_snapshot", return_value=nvme_snap), \
             mock.patch.object(app, "collect_thermal_zones", return_value=only_acpitz):
            result = app.save_thermal_policy({"enabled": True})
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["thermal"]["sensor"], "acpitz")
            self.assertEqual(result["thermal"]["sensor_source"], "fallback_thermal_zone")
            self.assertEqual(result["thermal"]["temp"], 47.5)
            self.assertTrue(result["thermal"]["sensor_available"])
            self.assertIn("AUTO TERMICO: ATTIVO (47.5°C -> Performance)", result["thermal"]["auto_text"])
            self.assertEqual(app._thermal_runtime["band"], 1)
            self.assertEqual(self.active["profile"], "performance")
            self.assertEqual(app.get_cpu_status()["temp"], "47.5 C")

    def test_fallback_average_hwmon_cpu_sensors(self):
        sensors = {
            "k10temp_tctl": {"id": "k10temp_tctl", "temp": 60.0, "chip": "k10temp", "label": "Tctl"},
            "k10temp_tdie": {"id": "k10temp_tdie", "temp": 58.0, "chip": "k10temp", "label": "Tdie"},
        }
        snap = make_snapshot(None, nvme_temp=73.0, extra_sensors=sensors)
        self.assertEqual(app.get_thermal_package_temp(snap), 59.0)
        resolved = app._thermal_resolve_cpu_temp(snap)
        self.assertEqual(resolved["sensor"], "cpu_hwmon_avg")
        self.assertEqual(resolved["source"], "fallback_hwmon")
        self.assertEqual(resolved["temp"], 59.0)

    def test_bands_hysteresis_and_profiles(self):
        result = app.save_thermal_policy({
            "enabled": True,
            "thresholds": {"warm_enter": 58, "warm_exit": 54, "hot_enter": 70, "hot_exit": 64},
            "profiles": {"cool": "balance", "warm": "balance", "hot": "eco"},
        })
        self.assertTrue(result["ok"], result)
        self.assertEqual(app._thermal_runtime["band"], 1)
        self.assertEqual(self.active["calls"], [])
        self.assertIn("AUTO TERMICO: ATTIVO (39.0°C -> Bilanciato)", result["thermal"]["auto_text"])

        def tick(temp):
            self.temp_state["package"] = temp
            return app.thermal_controller_tick()

        # Fascia 1 fino a 57.9; a 58.0 passa in Fascia 2 (stesso profilo Bilanciato).
        self.assertEqual(tick(57.9)["band"], 1)
        self.assertEqual(tick(58.0)["band"], 2)
        self.assertEqual(self.active["calls"], [])
        # Isteresi Fascia 2: a 54.0 resta in Fascia 2, sotto 54 rientra in Fascia 1.
        self.assertEqual(tick(54.0)["band"], 2)
        self.assertEqual(tick(53.9)["band"], 1)
        # Fascia 3 a >= 70: applica Eco (power, turbo OFF).
        r3 = tick(70.0)
        self.assertEqual(r3["band"], 3)
        self.assertEqual(r3["profile"], "eco")
        self.assertEqual(self.active["calls"], ["eco"])
        self.assertEqual(self.active["profile"], "eco")
        # Isteresi Fascia 3: a 64.0 resta in Fascia 3, sotto 64 rientra in Fascia 2.
        self.assertEqual(tick(64.0)["band"], 3)
        self.assertEqual(self.active["calls"], ["eco"])
        self.assertEqual(tick(63.9)["band"], 2)
        self.assertEqual(self.active["calls"], ["eco", "balance"])
        self.assertEqual(self.active["profile"], "balance")
        # Rientro completo in Fascia 1.
        self.assertEqual(tick(54.0)["band"], 2)
        self.assertEqual(tick(53.9)["band"], 1)
        self.assertEqual(self.active["calls"], ["eco", "balance"])

        saved = self._read_policy_file()
        self.assertTrue(saved["enabled"])
        self.assertEqual(saved["thresholds"], {"warm_enter": 58.0, "warm_exit": 54.0, "hot_enter": 70.0, "hot_exit": 64.0})
        self.assertEqual(saved["profiles"], {"cool": "balance", "warm": "balance", "hot": "eco"})
        self.assertEqual(saved["last_change"]["to_band"], 1)
        self.assertEqual(saved["last_change"]["to_profile"], "balance")
        self.assertEqual(saved["last_change"]["temp"], 53.9)
        self.assertIn("Fascia 2", saved["last_change"]["reason"])

    def test_custom_preferred_profile_thresholds_and_validation(self):
        self.active["profile"] = "eco"
        result = app.save_thermal_policy({
            "enabled": True,
            "thresholds": {"warm_enter": 60, "warm_exit": 56, "hot_enter": 72, "hot_exit": 66},
            "profiles": {"cool": "performance", "warm": "balance", "hot": "eco"},
        })
        self.assertTrue(result["ok"], result)
        # Profilo preferito Performance applicato subito nella Fascia 1.
        self.assertEqual(self.active["profile"], "performance")
        self.assertEqual(self.active["calls"], ["performance"])
        self.assertEqual(app._thermal_runtime["band"], 1)
        saved = self._read_policy_file()
        self.assertEqual(saved["thresholds"]["warm_enter"], 60.0)
        self.assertEqual(saved["profiles"]["cool"], "performance")
        self.assertEqual(saved["last_change"]["to_profile"], "performance")

        # Isteresi insufficiente (< 4°C) rifiutata.
        bad = app.save_thermal_policy({
            "enabled": True,
            "thresholds": {"warm_enter": 58, "warm_exit": 55, "hot_enter": 70, "hot_exit": 64},
            "profiles": {"cool": "balance", "warm": "balance", "hot": "eco"},
        })
        self.assertFalse(bad["ok"])
        self.assertIn("almeno 4", bad["error"])
        # Profilo non valido rifiutato.
        bad2 = app.save_thermal_policy({
            "enabled": True,
            "thresholds": {"warm_enter": 58, "warm_exit": 54, "hot_enter": 70, "hot_exit": 64},
            "profiles": {"cool": "turbo", "warm": "balance", "hot": "eco"},
        })
        self.assertFalse(bad2["ok"])
        self.assertIn("Profilo non valido", bad2["error"])
        # Ingresso Protezione non maggiore dell'ingresso Carico rifiutato.
        bad3 = app.save_thermal_policy({
            "enabled": True,
            "thresholds": {"warm_enter": 60, "warm_exit": 55, "hot_enter": 59, "hot_exit": 54},
            "profiles": {"cool": "balance", "warm": "balance", "hot": "eco"},
        })
        self.assertFalse(bad3["ok"])
        # Configurazione precedente rimasta invariata.
        self.assertEqual(self._read_policy_file()["thresholds"]["warm_enter"], 60.0)

    def test_cpu_profiles_match_spec_and_set_cpu_profile_writes_sysfs(self):
        expected = {
            "performance": {
                "max_perf_pct": "80",
                "no_turbo": "0",
                "epp": "performance",
                "pl1": "25000000",
                "pl2": "35000000",
                "label": "Turbo 80% · 25W / 35W",
            },
            "balance": {
                "max_perf_pct": "70",
                "no_turbo": "0",
                "epp": "balance_power",
                "pl1": "15000000",
                "pl2": "25000000",
                "label": "Turbo 70% · 15W / 25W",
            },
            "eco": {
                "max_perf_pct": "100",
                "no_turbo": "1",
                "epp": "power",
                "pl1": "10000000",
                "pl2": "15000000",
                "label": "Turbo OFF · 10W / 15W",
            },
        }
        self.assertEqual(set(app.CPU_PROFILES), set(expected))
        for name, cfg in expected.items():
            for key, value in cfg.items():
                self.assertEqual(app.CPU_PROFILES[name][key], value, f"{name}.{key}")

        epp_path = "/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference"
        max_perf_path = "/sys/devices/system/cpu/intel_pstate/max_perf_pct"
        no_turbo_path = "/sys/devices/system/cpu/intel_pstate/no_turbo"
        pl1_path = "/sys/class/powercap/intel-rapl:0/constraint_0_power_limit_uw"
        pl2_path = "/sys/class/powercap/intel-rapl:0/constraint_1_power_limit_uw"

        for name, cfg in expected.items():
            writes = []

            def fake_write(path, content):
                writes.append((path, content))
                return True

            with mock.patch.object(app, "set_cpu_profile", REAL_SET_CPU_PROFILE), \
                 mock.patch.object(app, "write_file_safe", side_effect=fake_write), \
                 mock.patch.object(
                     app.glob,
                     "glob",
                     side_effect=lambda pattern: [epp_path] if "energy_performance_preference" in pattern else [],
                 ):
                result = app.set_cpu_profile(name)

            self.assertTrue(result["ok"], result)
            self.assertIn((max_perf_path, cfg["max_perf_pct"]), writes)
            self.assertIn((no_turbo_path, cfg["no_turbo"]), writes)
            self.assertIn((epp_path, cfg["epp"]), writes)
            self.assertIn((pl1_path, cfg["pl1"]), writes)
            self.assertIn((pl2_path, cfg["pl2"]), writes)
            paths = [path for path, _content in writes]
            # max_perf_pct scritto prima di no_turbo: in eco riporta il limite al 100%
            # prima di disattivare il Turbo.
            self.assertLess(paths.index(max_perf_path), paths.index(no_turbo_path))
            self.assertIn(cfg["label"], result["output"])

    def test_default_thermal_policy_values(self):
        self.assertEqual(app.DEFAULT_THERMAL_POLICY, {
            "cool_profile": "performance",
            "warm_enter_c": 78.0,
            "warm_exit_c": 65.0,
            "warm_profile": "balance",
            "hot_enter_c": 85.0,
            "hot_exit_c": 72.0,
            "hot_profile": "eco",
        })
        self.assertEqual(app.THERMAL_DEFAULT_POLICY["thresholds"], {
            "warm_enter": 78.0,
            "warm_exit": 65.0,
            "hot_enter": 85.0,
            "hot_exit": 72.0,
        })
        self.assertEqual(app.THERMAL_DEFAULT_POLICY["profiles"], {
            "cool": "performance",
            "warm": "balance",
            "hot": "eco",
        })
        default = app._thermal_default_config()
        self.assertEqual(default["thresholds"], app.THERMAL_DEFAULT_POLICY["thresholds"])
        self.assertEqual(default["profiles"], app.THERMAL_DEFAULT_POLICY["profiles"])

        # Senza file policy: 50 C -> Fascia 1 Performance; 78 C -> Fascia 2 Bilanciato; 85 C -> Fascia 3 Eco.
        self.active["profile"] = "eco"
        self.temp_state["package"] = 50.0
        res1 = app.save_thermal_policy({"enabled": True})
        self.assertTrue(res1["ok"], res1)
        self.assertEqual(res1["thermal"]["thresholds"], app.THERMAL_DEFAULT_POLICY["thresholds"])
        self.assertEqual(res1["thermal"]["profiles"], app.THERMAL_DEFAULT_POLICY["profiles"])
        self.assertEqual(app._thermal_runtime["band"], 1)
        self.assertEqual(self.active["profile"], "performance")

        self.temp_state["package"] = 78.0
        self.assertEqual(app.thermal_controller_tick()["profile"], "balance")
        self.assertEqual(app._thermal_runtime["band"], 2)

        self.temp_state["package"] = 85.0
        self.assertEqual(app.thermal_controller_tick()["profile"], "eco")
        self.assertEqual(app._thermal_runtime["band"], 3)

    def test_realignment_cooldown_same_band_and_immediate_band_change(self):
        # Avvio: hardware esterno su eco, 40 C -> Fascia 1 -> Performance applicato subito.
        self.active["profile"] = "eco"
        self.temp_state["package"] = 40.0
        first = app.save_thermal_policy({"enabled": True})
        self.assertTrue(first["ok"], first)
        self.assertEqual(app._thermal_runtime["band"], 1)
        self.assertEqual(self.active["calls"], ["performance"])
        t0 = app._thermal_runtime["last_apply_ts"]
        self.assertIsNotNone(t0)
        self.assertEqual(len(app.parse_thermal_history(self.history_path)), 1)
        last_change_before = self._read_policy_file()["last_change"]

        with app.thermal_policy_lock:
            cfg = app._load_thermal_policy_locked()

        # Drift esterno nella stessa fascia: entro 20 s non viene riapplicato.
        self.active["profile"] = "eco"
        skipped = app._thermal_apply_locked(cfg, 40.0, t0 + 5.0)
        self.assertTrue(skipped["ok"])
        self.assertFalse(skipped["changed"])
        self.assertTrue(skipped.get("cooldown_skipped"))
        self.assertEqual(self.active["calls"], ["performance"])
        self.assertEqual(app._thermal_runtime["last_apply_ts"], t0)
        self.assertEqual(len(app.parse_thermal_history(self.history_path)), 1)
        self.assertEqual(self._read_policy_file()["last_change"], last_change_before)

        skipped2 = app._thermal_apply_locked(cfg, 40.0, t0 + 19.9)
        self.assertTrue(skipped2.get("cooldown_skipped"))
        self.assertEqual(self.active["calls"], ["performance"])

        # A 20.0 s esatti dall'ultima applicazione il riallineamento viene eseguito.
        applied = app._thermal_apply_locked(cfg, 40.0, t0 + 20.0)
        self.assertTrue(applied["ok"])
        self.assertTrue(applied["changed"])
        self.assertNotIn("cooldown_skipped", applied)
        self.assertEqual(self.active["calls"], ["performance", "performance"])
        self.assertEqual(app._thermal_runtime["last_apply_ts"], t0 + 20.0)
        self.assertEqual(len(app.parse_thermal_history(self.history_path)), 2)

        # Il cooldown riparte dall'ultima applicazione.
        self.active["profile"] = "eco"
        skipped3 = app._thermal_apply_locked(cfg, 40.0, t0 + 30.0)
        self.assertTrue(skipped3.get("cooldown_skipped"))
        self.assertEqual(self.active["calls"], ["performance", "performance"])

        # Cambio di fascia (40 -> 80 C): applicazione immediata anche dentro il cooldown.
        band_change = app._thermal_apply_locked(cfg, 80.0, t0 + 32.0)
        self.assertTrue(band_change["ok"])
        self.assertTrue(band_change["changed"])
        self.assertEqual(band_change["band"], 2)
        self.assertEqual(band_change["profile"], "balance")
        self.assertEqual(self.active["calls"], ["performance", "performance", "balance"])
        self.assertEqual(app._thermal_runtime["last_apply_ts"], t0 + 32.0)

    def test_sensor_missing_does_not_use_nvme(self):
        self.temp_state["package"] = None
        self.temp_state["nvme"] = 75.0
        result = app.save_thermal_policy({"enabled": True})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.active["calls"], [])
        self.assertEqual(app._thermal_runtime["band"], 0)
        self.assertIn("coretemp_package_id_0", result["thermal"]["last_error"])
        tick = app.thermal_controller_tick()
        self.assertFalse(tick["ok"])
        self.assertEqual(self.active["calls"], [])
        self.assertEqual(app._thermal_runtime["band"], 0)
        self.assertEqual(result["thermal"]["temp"], None)

    def test_manual_choice_pauses_auto(self):
        self.active["profile"] = "eco"
        self.temp_state["package"] = 80.0
        result = app.save_thermal_policy({"enabled": True})
        self.assertTrue(result["ok"], result)
        # A 80°C -> Fascia 2 (78-85) -> Bilanciato.
        self.assertEqual(app._thermal_runtime["band"], 2)
        self.assertEqual(self.active["profile"], "balance")
        self.assertTrue(self._read_policy_file()["enabled"])

        paused = app.pause_thermal_auto_for_manual()
        self.assertTrue(paused)
        self.assertFalse(self._read_policy_file()["enabled"])
        self.assertEqual(app._thermal_runtime["band"], 0)
        self.assertFalse(app.pause_thermal_auto_for_manual())

        # Scelta manuale Performance: il tick automatico non deve sovrascriverla.
        app.set_cpu_profile("performance")
        self.temp_state["package"] = 80.0
        tick = app.thermal_controller_tick()
        self.assertEqual(tick, {"ok": True, "enabled": False})
        self.assertEqual(self.active["profile"], "performance")
        status = app.get_thermal_status()
        self.assertFalse(status["enabled"])
        self.assertEqual(status["auto_text"], "AUTO TERMICO: MANUALE")

        # Riattivando AUTO con 45°C torna il profilo preferito Performance.
        self.temp_state["package"] = 45.0
        resumed = app.save_thermal_policy({"enabled": True})
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(self.active["profile"], "performance")
        self.assertEqual(app._thermal_runtime["band"], 1)
        self.assertIn("AUTO TERMICO: ATTIVO (45.0°C -> Performance)", resumed["thermal"]["auto_text"])

    def test_parse_thermal_history_log_and_append(self):
        with open(self.history_path, "w", encoding="utf-8") as handle:
            handle.write(
                "2026-12-27 10:00:00 | Avvio -> performance (Turbo:ON) | Temp: 46.0C\n"
                "2026-12-27 11:00:00 | performance (Turbo:ON) -> balance_power (Turbo:ON) | Temp: 52.5C\n"
                "2026-12-27 12:00:00 | balance_power (Turbo:ON) -> power (Turbo:OFF) | Temp: 49.0C\n"
                "riga non valida\n"
                "2026-12-27 12:05:00 | power (Turbo:OFF) -> profilo_sconosciuto | Temp: 48.0C\n"
            )
        events = app.parse_thermal_history(self.history_path)
        self.assertEqual(len(events), 3)
        self.assertEqual([ev["to_category"] for ev in events], ["performance", "balanced", "eco"])
        self.assertEqual([ev["to_profile"] for ev in events], ["performance", "balance_power", "power"])
        self.assertEqual(events[0]["from_profile"], "avvio")
        self.assertEqual([ev["temp"] for ev in events], [46.0, 52.5, 49.0])
        self.assertEqual(events[1]["ts"] - events[0]["ts"], 3600)

        fixed = time.mktime(time.strptime("2026-12-27 13:00:00", "%Y-%m-%d %H:%M:%S"))
        self.assertTrue(app._append_thermal_history_event(fixed, "performance", "eco", 71.2))
        appended = app.parse_thermal_history(self.history_path)[-1]
        self.assertEqual(appended["from_category"], "performance")
        self.assertEqual(appended["to_category"], "eco")
        self.assertEqual(appended["temp"], 71.2)
        self.assertIn("power (Turbo:OFF)", appended["raw"])

    def test_history_24h_percentages_switches_and_segments(self):
        now = time.mktime(time.strptime("2026-12-27 12:00:00", "%Y-%m-%d %H:%M:%S"))
        start = now - 24 * 3600

        def stamp(ts):
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))

        with open(self.history_path, "w", encoding="utf-8") as handle:
            # Stato noto prima delle 24h: performance.
            handle.write(f"{stamp(start - 3600)} | Avvio -> performance (Turbo:ON) | Temp: 44.0C\n")
            # 6h performance, 6h balanced, 12h eco (50%); un evento interno alla stessa categoria (power -> powersave) non e' un cambio.
            handle.write(f"{stamp(start + 6 * 3600)} | performance (Turbo:ON) -> balance_power (Turbo:ON) | Temp: 58.0C\n")
            handle.write(f"{stamp(start + 12 * 3600)} | balance_power (Turbo:ON) -> power (Turbo:OFF) | Temp: 71.0C\n")
            handle.write(f"{stamp(start + 22 * 3600)} | power (Turbo:OFF) -> powersave (Turbo:OFF) | Temp: 49.0C\n")
            # Evento dopo now: ignorato.
            handle.write(f"{stamp(now + 60)} | power (Turbo:OFF) -> performance (Turbo:ON) | Temp: 50.0C\n")

        hist = app.get_thermal_history_24h(now=now, path=self.history_path, current_profile="eco")
        self.assertTrue(hist["ok"])
        self.assertEqual(hist["switches_24h"], 2)
        self.assertEqual(hist["pct_performance"], 25.0)
        self.assertEqual(hist["pct_balanced"], 25.0)
        self.assertEqual(hist["pct_eco"], 50.0)
        self.assertAlmostEqual(hist["pct_performance"] + hist["pct_balanced"] + hist["pct_eco"], 100.0)
        self.assertEqual(len(hist["segments"]), 3)
        self.assertEqual([s["category"] for s in hist["segments"]], ["performance", "balanced", "eco"])
        self.assertEqual([s["duration_sec"] for s in hist["segments"]], [6 * 3600, 6 * 3600, 12 * 3600])
        self.assertEqual([s["width_pct"] for s in hist["segments"]], [25.0, 25.0, 50.0])
        self.assertEqual(hist["segments"][0]["temp"], 44.0)
        self.assertEqual(hist["segments"][1]["temp"], 58.0)
        self.assertEqual(hist["segments"][2]["temp"], 71.0)
        self.assertTrue(hist["segments"][1]["start_label"])
        self.assertTrue(hist["segments"][1]["end_label"])
        self.assertEqual(hist["source"], "storico_profili_cpu.log")

    def test_history_24h_no_changes_is_100pct_current_profile(self):
        now = time.mktime(time.strptime("2026-12-27 12:00:00", "%Y-%m-%d %H:%M:%S"))
        hist = app.get_thermal_history_24h(now=now, path=self.history_path, current_profile="performance")
        self.assertEqual(hist["switches_24h"], 0)
        self.assertEqual(hist["pct_performance"], 100.0)
        self.assertEqual(hist["pct_balanced"], 0.0)
        self.assertEqual(hist["pct_eco"], 0.0)
        self.assertEqual(len(hist["segments"]), 1)
        self.assertEqual(hist["segments"][0]["category"], "performance")
        self.assertEqual(hist["segments"][0]["duration_sec"], 24 * 3600)
        self.assertEqual(hist["segments"][0]["width_pct"], 100.0)

    def test_internal_thermal_change_logged_and_endpoint_24h(self):
        self.active["profile"] = "balance"
        self.temp_state["package"] = 86.0
        result = app.save_thermal_policy({"enabled": True})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.active["profile"], "eco")
        events = app.parse_thermal_history(self.history_path)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["to_category"], "eco")
        self.assertEqual(events[0]["from_category"], "balanced")
        self.assertEqual(events[0]["temp"], 86.0)

        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        old_pass = app.PANEL_PASS
        app.PANEL_PASS = ""
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/thermal/history-24h", timeout=5) as resp:
                hist = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(hist["ok"])
            self.assertGreaterEqual(hist["switches_24h"], 1)
            self.assertAlmostEqual(hist["pct_performance"] + hist["pct_balanced"] + hist["pct_eco"], 100.0, places=1)
            # Con 1h in piu' dopo il cambio, l'eco copre l'ultima ora della finestra.
            later = app.get_thermal_history_24h(now=time.time() + 3600)
            self.assertGreater(later["pct_eco"], 0.0)
            self.assertEqual(later["segments"][-1]["category"], "eco")
        finally:
            app.PANEL_PASS = old_pass
            server.shutdown()
            server.server_close()

    def test_version_and_widget_24h_markers(self):
        self.assertEqual(app.APP_VERSION, "1.5.0")
        with open(TEMPLATE_PATH, "r", encoding="utf-8") as handle:
            html = handle.read()
        for marker in (
            'id="thermal-history-24h"',
            'id="thermal-history-bar"',
            'id="thermal-last-change"',
            'id="thermal-last-main"',
            'id="thermal-last-detail"',
            "PROFILI 24H •",
            "Perf:",
            "Bil:",
            "Eco:",
            ".thermal-history-seg.cat-performance { background:#f59e0b; }",
            ".thermal-history-seg.cat-balanced { background:#3b82f6; }",
            ".thermal-history-seg.cat-eco { background:#10b981; }",
            ".th-dot.cat-performance { background:#f59e0b; }",
            ".th-dot.cat-balanced { background:#3b82f6; }",
            ".th-dot.cat-eco { background:#10b981; }",
            'const THERMAL_HISTORY_COLORS = { performance: "#f59e0b", balanced: "#3b82f6", eco: "#10b981" };',
            "min-width:2px",
            "margin-right:12px",
            "@media (max-width: 1100px)",
            "function renderThermalHistory(data)",
            "/api/thermal/history-24h",
            "setInterval(loadThermalHistory, 3000)",
            'Ultimo cambio automatico: ${lc.at_label}',
            '.filter(Boolean).join(" • ")',
            "Turbo 80% · 25W / 35W",
            "Turbo 70% · 15W / 25W",
            "Turbo OFF · 10W / 15W",
        ):
            self.assertIn(marker, html)
        for removed in (
            "thermal-history-ticks",
            "thermal-actions-left",
            ">-24h<", ">-18h<", ">-12h<", ">-6h<", ">Ora<",
        ):
            self.assertNotIn(removed, html)

    def test_http_endpoints_policy_status_and_manual_pause(self):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        old_pass = app.PANEL_PASS
        app.PANEL_PASS = ""
        try:
            def post(path, payload):
                req = Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req, timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            self.active["profile"] = "eco"
            self.temp_state["package"] = 42.0
            saved = post("/api/thermal_policy", {
                "enabled": True,
                "thresholds": {"warm_enter": 58, "warm_exit": 54, "hot_enter": 70, "hot_exit": 64},
                "profiles": {"cool": "balance", "warm": "balance", "hot": "eco"},
            })
            self.assertTrue(saved["ok"], saved)
            self.assertEqual(saved["thermal"]["sensor"], "coretemp_package_id_0")
            self.assertEqual(saved["thermal"]["sensor_source"], "package")
            self.assertTrue(saved["thermal"]["sensor_available"])
            self.assertEqual(saved["thermal"]["temp"], 42.0)
            self.assertIn("AUTO TERMICO: ATTIVO (42.0°C -> Bilanciato)", saved["thermal"]["auto_text"])
            self.assertEqual(self.active["profile"], "balance")

            with urlopen(f"http://127.0.0.1:{port}/api/cpu", timeout=5) as resp:
                cpu_payload = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(cpu_payload["thermal"]["sensor"], "coretemp_package_id_0")
            self.assertTrue(cpu_payload["thermal"]["enabled"])
            self.assertEqual(cpu_payload["temp"], "42.0 C")

            manual = post("/api/cpu_set", {"profile": "performance", "manual": True})
            self.assertTrue(manual["ok"], manual)
            self.assertTrue(manual["auto_paused"])
            self.assertEqual(self.active["profile"], "performance")
            self.assertFalse(self._read_policy_file()["enabled"])
            self.assertEqual(app.get_thermal_status()["auto_text"], "AUTO TERMICO: MANUALE")
        finally:
            app.PANEL_PASS = old_pass
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
