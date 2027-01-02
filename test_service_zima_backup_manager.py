import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

spec = importlib.util.spec_from_file_location("service_zima_app_backup_manager", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
import backup_manager  # noqa: E402

TEMPLATE_PATH = os.path.join(APP_DIR, "templates", "index.html")
README_PATH = os.path.join(APP_DIR, "README.md")
NOTES_PATH = os.path.join(APP_DIR, "NOTE_REVISIONE.md")


def _job_payload(**overrides):
    payload = {
        "name": "Test Job",
        "enabled": True,
        "mode": "backup",
        "source_path": "/DATA/Gallery/test",
        "dest_disk": "/media/Usb_1Tb",
        "dest_subpath": "Backup/Test",
        "report_slug": "testjob",
        "schedule_type": "daily",
        "schedule_time": "03:00",
        "schedule_days": [],
        "exclude_patterns": ["*.tmp", ".cache"],
        "pre_backup_db": {
            "enabled": False,
            "container_name": "",
            "db_user": "",
            "db_dest_subpath": "",
            "retention_days": 7,
        },
    }
    payload.update(overrides)
    return payload


class BackupManagerTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.state_dir = os.path.join(self.base, "stato")
        self.report_dir = os.path.join(self.base, "Report")
        self.lock_dir = os.path.join(self.base, "locks")
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.report_dir, exist_ok=True)
        os.makedirs(self.lock_dir, exist_ok=True)
        self._old_config = dict(backup_manager._CONFIG)
        backup_manager.configure(
            state_dir=self.state_dir,
            atomic_write_json=app._atomic_write_json,
            report_dir_fn=lambda: self.report_dir,
            default_backup_path_fn=lambda: "/media/Usb_1Tb/Backup",
            lock_dir=self.lock_dir,
        )
        with backup_manager._RUNNING_LOCK:
            backup_manager._RUNNING_JOBS.clear()
        with backup_manager._PROCESS_LOCK:
            backup_manager._RUNNING_PROCESSES.clear()
            backup_manager._STOP_REQUESTS.clear()

    def tearDown(self):
        with backup_manager._RUNNING_LOCK:
            backup_manager._RUNNING_JOBS.clear()
        with backup_manager._PROCESS_LOCK:
            backup_manager._RUNNING_PROCESSES.clear()
            backup_manager._STOP_REQUESTS.clear()
        backup_manager.configure(**self._old_config)
        self._tmp.cleanup()


class JobsPersistenceTests(BackupManagerTestBase):
    def test_first_start_on_clean_machine_is_empty(self):
        path = os.path.join(self.state_dir, "backup_jobs.json")
        self.assertFalse(os.path.exists(path))
        jobs = backup_manager.load_jobs()
        self.assertEqual(jobs, [])
        self.assertFalse(os.path.exists(path))
        self.assertFalse(hasattr(backup_manager, "build_default_jobs"))

    def test_crud_persists_in_state_dir(self):
        # Primo avvio pulito: nessun job pre-popolato, il nuovo job e' l'unico presente.
        created = backup_manager.create_job(_job_payload())
        self.assertTrue(created["ok"])
        job_id = created["job"]["id"]
        self.assertTrue(job_id)
        stored = json.load(open(os.path.join(self.state_dir, "backup_jobs.json"), "r", encoding="utf-8"))
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[-1]["id"], job_id)

        updated = backup_manager.update_job(job_id, _job_payload(name="Nuovo nome", enabled=False, exclude_patterns=["*.bak"]))
        self.assertTrue(updated["ok"])
        self.assertEqual(updated["job"]["name"], "Nuovo nome")
        self.assertFalse(updated["job"]["enabled"])
        self.assertEqual(updated["job"]["exclude_patterns"], ["*.bak"])
        self.assertEqual(updated["job"]["report_slug"], "testjob")

        listed = backup_manager.load_jobs()
        self.assertEqual(len(listed), 1)
        self.assertEqual(next(j for j in listed if j["id"] == job_id)["name"], "Nuovo nome")

        deleted = backup_manager.delete_job(job_id)
        self.assertTrue(deleted["ok"])
        remaining = backup_manager.load_jobs()
        self.assertEqual(len(remaining), 0)
        self.assertNotIn(job_id, [j["id"] for j in remaining])
        self.assertFalse(backup_manager.delete_job(job_id)["ok"])

    def test_validation_rejects_invalid_fields(self):
        result = backup_manager.create_job(_job_payload(mode="bad"))
        self.assertFalse(result["ok"])
        result = backup_manager.create_job(_job_payload(schedule_time="25:99"))
        self.assertFalse(result["ok"])
        result = backup_manager.create_job(_job_payload(schedule_type="weekly", schedule_days=[]))
        self.assertFalse(result["ok"])
        result = backup_manager.create_job(_job_payload(dest_subpath="../fuori"))
        self.assertFalse(result["ok"])
        result = backup_manager.create_job(_job_payload(dest_subpath="/assoluto"))
        self.assertFalse(result["ok"])
        result = backup_manager.create_job(_job_payload(pre_backup_db={
            "enabled": True, "container_name": "bad name;rm", "db_user": "postgres",
            "db_dest_subpath": "Backup/DB", "retention_days": 7,
        }))
        self.assertFalse(result["ok"])

    def test_name_auto_generated(self):
        created = backup_manager.create_job(_job_payload(name="", report_slug=""))
        self.assertTrue(created["ok"])
        self.assertEqual(created["job"]["name"], "test -> Usb_1Tb")
        self.assertEqual(created["job"]["report_slug"], "test")

    def test_export_and_import_jobs(self):
        # Export di una lista vuota.
        self.assertEqual(backup_manager.export_jobs(), [])
        created = backup_manager.create_job(_job_payload(name="Backup Uno", report_slug="uno"))
        self.assertTrue(created["ok"])
        job = created["job"]
        exported = backup_manager.export_jobs()
        self.assertEqual(len(exported), 1)
        for key in ("name", "enabled", "mode", "source_path", "dest_disk", "dest_subpath",
                    "report_slug", "schedule_type", "schedule_time", "schedule_days",
                    "exclude_patterns", "pre_backup_db"):
            self.assertIn(key, exported[0])
        for runtime_key in ("id", "last_run", "last_status", "status", "running", "report_summary"):
            self.assertNotIn(runtime_key, exported[0])

        # Import: nuovo job con nome diverso viene aggiunto con nuovo id.
        imported = backup_manager.import_jobs({"jobs": [_job_payload(name="Backup Due", report_slug="due")]})
        self.assertTrue(imported["ok"])
        self.assertEqual(imported["imported"], 1)
        self.assertEqual(imported["added"], 1)
        self.assertEqual(imported["updated"], 0)
        self.assertEqual(imported["skipped"], 0)
        jobs = backup_manager.load_jobs()
        self.assertEqual(len(jobs), 2)
        two = next(j for j in jobs if j["name"] == "Backup Due")
        two_id_before = two["id"]
        self.assertNotEqual(two_id_before, job["id"])
        self.assertEqual(two["last_status"], "never")

        # Import: stesso name aggiorna il job esistente senza duplicare ne' cambiare id.
        updated_payload = [{
            "name": "Backup Due", "enabled": False, "mode": "sync",
            "source_path": "/DATA/Gallery/due", "dest_disk": "/media/Usb_1Tb",
            "dest_subpath": "Backup/Due2", "report_slug": "due",
            "schedule_type": "daily", "schedule_time": "05:00",
            "schedule_days": [], "exclude_patterns": [], "pre_backup_db": {"enabled": False},
        }]
        imported = backup_manager.import_jobs(updated_payload)
        self.assertTrue(imported["ok"])
        self.assertEqual(imported["imported"], 1)
        self.assertEqual(imported["added"], 0)
        self.assertEqual(imported["updated"], 1)
        jobs = backup_manager.load_jobs()
        self.assertEqual(len(jobs), 2)
        two = next(j for j in jobs if j["name"] == "Backup Due")
        self.assertEqual(two["id"], two_id_before)
        self.assertEqual(two["mode"], "sync")
        self.assertEqual(two["schedule_time"], "05:00")
        self.assertFalse(two["enabled"])

        # Import: job non validi vengono scartati con errori; payload non valido rifiutato.
        bad = backup_manager.import_jobs({"jobs": [
            _job_payload(name="Backup Due", source_path="relativo"),
            _job_payload(name="Valido", report_slug="valido"),
        ]})
        self.assertTrue(bad["ok"])
        self.assertEqual(bad["imported"], 1)
        self.assertEqual(bad["skipped"], 1)
        self.assertTrue(bad["errors"])
        self.assertEqual(len(backup_manager.load_jobs()), 3)

        invalid = backup_manager.import_jobs({"jobs": "non-lista"})
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["imported"], 0)


class ScheduleTests(BackupManagerTestBase):
    def _ts(self, *args):
        return time.mktime((*args, 0, 0, -1))

    def test_next_run_times_daily_weekly_manual(self):
        now = self._ts(2026, 12, 30, 10, 0, 0)
        daily = backup_manager.normalize_job_payload(_job_payload(schedule_type="daily", schedule_time="02:00"))[0]
        runs = backup_manager.next_run_times(daily, 3, now_ts=now)
        self.assertEqual(len(runs), 3)
        self.assertEqual(runs[0], "2026-12-31 02:00")
        self.assertEqual(runs[1], "2027-01-01 02:00")
        self.assertEqual(runs[2], "2027-01-02 02:00")

        weekly = backup_manager.normalize_job_payload(_job_payload(
            schedule_type="weekly", schedule_time="04:30", schedule_days=["sun", "wed"]))[0]
        runs = backup_manager.next_run_times(weekly, 3, now_ts=now)
        self.assertEqual(len(runs), 3)
        import datetime
        for value in runs:
            dt = datetime.datetime.strptime(value, "%Y-%m-%d %H:%M")
            self.assertIn(dt.weekday(), (6, 2))
            self.assertEqual(dt.strftime("%H:%M"), "04:30")

        manual = backup_manager.normalize_job_payload(_job_payload(schedule_type="manual"))[0]
        self.assertEqual(backup_manager.next_run_times(manual, 3, now_ts=now), [])

    def test_due_candidate_and_scheduler_anticheat_restart(self):
        job = backup_manager.normalize_job_payload(_job_payload(enabled=True, schedule_type="daily", schedule_time="02:00"))[0]
        job["id"] = "job1"
        before = self._ts(2026, 12, 30, 1, 59, 0)
        after = self._ts(2026, 12, 30, 2, 0, 30)
        due = backup_manager.find_due_candidate(job, before, after, None)
        self.assertEqual(due[0], "2026-12-30")
        self.assertIsNone(backup_manager.find_due_candidate(job, before, after, "2026-12-30"))
        # riavvio dopo l'orario: finestra che parte dopo le 02:00 non recupera il giorno
        self.assertIsNone(backup_manager.find_due_candidate(job, after, after + 5, None))

        state = {}
        with mock.patch.object(backup_manager, "start_job", return_value={"ok": True}) as start_mock:
            fired = backup_manager.scheduler_tick(state, before, after, jobs=[job])
        self.assertEqual(len(fired), 1)
        start_mock.assert_called_once_with("job1", manual=False)
        self.assertEqual(state["jobs"]["job1"]["last_date"], "2026-12-30")
        self.assertTrue(os.path.isfile(os.path.join(self.state_dir, "backup_scheduler_state.json")))
        with mock.patch.object(backup_manager, "start_job", return_value={"ok": True}) as start_mock:
            fired = backup_manager.scheduler_tick(state, before, after, jobs=[job])
        self.assertEqual(fired, [])
        start_mock.assert_not_called()

    def test_disabled_job_not_scheduled(self):
        job = backup_manager.normalize_job_payload(_job_payload(enabled=False, schedule_type="daily", schedule_time="02:00"))[0]
        job["id"] = "job2"
        before = self._ts(2026, 12, 30, 1, 59, 0)
        after = self._ts(2026, 12, 30, 2, 0, 30)
        self.assertIsNone(backup_manager.find_due_candidate(job, before, after, None))
        with mock.patch.object(backup_manager, "start_job") as start_mock:
            self.assertEqual(backup_manager.scheduler_tick({}, before, after, jobs=[job]), [])
        start_mock.assert_not_called()

    def test_cron_parser_validates_and_supports_lists_ranges_steps(self):
        parsed = backup_manager.parse_cron_expression("0 */6 * * *")
        self.assertEqual(parsed["minute"], {0})
        self.assertEqual(parsed["hour"], {0, 6, 12, 18})
        self.assertEqual(parsed["dom"], set(range(1, 32)))
        self.assertEqual(parsed["month"], set(range(1, 13)))
        self.assertEqual(parsed["dow"], set(range(7)))

        parsed2 = backup_manager.parse_cron_expression("0 3 * * 1,3,5")
        self.assertEqual(parsed2["dow"], {1, 3, 5})
        parsed3 = backup_manager.parse_cron_expression("10-20/5 2-4 * * 0,7")
        self.assertEqual(parsed3["minute"], {10, 15, 20})
        self.assertEqual(parsed3["hour"], {2, 3, 4})
        self.assertEqual(parsed3["dow"], {0})
        self.assertEqual(backup_manager.normalize_cron_expression("  0   */6 * * * "), "0 */6 * * *")

        for bad in ("", "* * * *", "60 * * * *", "* 24 * * *", "* * 0 * *",
                    "* * * 13 *", "* * * * 8", "*/0 * * * *", "a * * * *", "5-2 * * * *"):
            self.assertFalse(backup_manager.is_valid_cron_expression(bad))
            with self.assertRaises(ValueError):
                backup_manager.parse_cron_expression(bad)

        self.assertFalse(backup_manager.create_job(_job_payload(schedule_type="cron", schedule_cron="bad"))["ok"])
        created = backup_manager.create_job(_job_payload(schedule_type="cron", schedule_cron="0 */6 * * *"))
        self.assertTrue(created["ok"])
        self.assertEqual(created["job"]["schedule_type"], "cron")
        self.assertEqual(created["job"]["schedule_cron"], "0 */6 * * *")

    def test_cron_next_runs_due_candidate_and_scheduler(self):
        now = self._ts(2026, 12, 30, 10, 0, 0)
        job = backup_manager.normalize_job_payload(_job_payload(
            schedule_type="cron", schedule_cron="0 */6 * * *"))[0]
        job["id"] = "cron1"
        runs = backup_manager.next_run_times(job, 3, now_ts=now)
        self.assertEqual(runs, ["2026-12-30 12:00", "2026-12-30 18:00", "2026-12-31 00:00"])

        weekly_cron = backup_manager.normalize_job_payload(_job_payload(
            schedule_type="cron", schedule_cron="0 3 * * 1,3,5"))[0]
        runs = backup_manager.next_run_times(weekly_cron, 3, now_ts=now)
        self.assertEqual(runs[0], "2027-01-01 03:00")
        self.assertEqual(len(runs), 3)

        manual = backup_manager.normalize_job_payload(_job_payload(schedule_type="manual"))[0]
        self.assertEqual(backup_manager.next_run_times(manual, 3, now_ts=now), [])

        before = self._ts(2026, 12, 30, 11, 59, 0)
        after = self._ts(2026, 12, 30, 12, 0, 30)
        due = backup_manager.find_due_candidate(job, before, after, None)
        self.assertIsNotNone(due)
        self.assertEqual(due[0], "2026-12-30")
        self.assertEqual(due[1], self._ts(2026, 12, 30, 12, 0, 0))
        self.assertIsNone(backup_manager.find_due_candidate(job, before, after, None, due[1]))
        # fuori finestra: nessuna occorrenza dovuta
        self.assertIsNone(backup_manager.find_due_candidate(job, after, after + 5, None))

        state = {}
        with mock.patch.object(backup_manager, "start_job", return_value={"ok": True}) as start_mock:
            fired = backup_manager.scheduler_tick(state, before, after, jobs=[job])
        self.assertEqual(len(fired), 1)
        start_mock.assert_called_once_with("cron1", manual=False)
        self.assertEqual(state["jobs"]["cron1"]["last_date"], "2026-12-30")
        self.assertEqual(state["jobs"]["cron1"]["last_fired_ts"], int(due[1]))
        with mock.patch.object(backup_manager, "start_job", return_value={"ok": True}) as start_mock:
            self.assertEqual(backup_manager.scheduler_tick(state, before, after, jobs=[job]), [])
        start_mock.assert_not_called()


class LockAndPreflightTests(BackupManagerTestBase):
    def test_job_lock_is_atomic_and_cleans_stale(self):
        ok, path = backup_manager.acquire_job_lock("abc")
        self.assertTrue(ok)
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(path.endswith("zima_backup_job_abc.lock"))
        ok2, _ = backup_manager.acquire_job_lock("abc")
        self.assertFalse(ok2)
        self.assertTrue(backup_manager.is_job_running("abc"))
        backup_manager.release_job_lock("abc", path)
        self.assertFalse(os.path.isfile(path))
        self.assertFalse(backup_manager.is_job_running("abc"))

        stale_path = backup_manager.job_lock_path("stale")
        with open(stale_path, "w", encoding="utf-8") as handle:
            handle.write("999999")
        with mock.patch.object(backup_manager, "_pid_alive", return_value=False):
            ok, path = backup_manager.acquire_job_lock("stale")
            self.assertTrue(ok)
            backup_manager.release_job_lock("stale", path)
            # nuovo lock stale creato a mano e ripulito all'avvio
            with open(stale_path, "w", encoding="utf-8") as handle:
                handle.write("999999")
            removed = backup_manager.cleanup_stale_locks()
            self.assertIn(stale_path, removed)
            self.assertFalse(os.path.exists(stale_path))

    def test_preflight_blocks_network_sync_and_move_and_mount_errors(self):
        job = backup_manager.normalize_job_payload(_job_payload(mode="sync"))[0]
        errors = backup_manager.preflight_job(
            job,
            safe_path_fn=lambda p, require_destructive=False: True,
            network_path_fn=lambda p: p.startswith("/media/Usb_1Tb"),
            disk_mounted_fn=lambda p: True,
            isdir_fn=lambda p: True,
        )
        self.assertTrue(any("SINCRONIZZA" in e for e in errors))

        job["mode"] = "move"
        errors = backup_manager.preflight_job(
            job,
            safe_path_fn=lambda p, require_destructive=False: True,
            network_path_fn=lambda p: False,
            disk_mounted_fn=lambda p: False,
            isdir_fn=lambda p: False,
        )
        self.assertTrue(any("montato" in e for e in errors))

        errors = backup_manager.preflight_job(
            job,
            safe_path_fn=lambda p, require_destructive=False: True,
            network_path_fn=lambda p: False,
            disk_mounted_fn=lambda p: True,
            isdir_fn=lambda p: False,
        )
        self.assertTrue(any("assente" in e for e in errors))

        job["mode"] = "backup"
        errors = backup_manager.preflight_job(
            job,
            safe_path_fn=lambda p, require_destructive=False: False,
            network_path_fn=lambda p: False,
            disk_mounted_fn=lambda p: True,
            isdir_fn=lambda p: True,
        )
        self.assertTrue(any("origine" in e for e in errors))
        self.assertTrue(any("destinazione" in e for e in errors))


class CommandBuilderTests(BackupManagerTestBase):
    def test_build_rsync_command_modes_exclusions_and_progress(self):
        sync_job = backup_manager.normalize_job_payload(_job_payload(mode="sync", exclude_patterns=["*.tmp", "node_modules", ".cache"]))[0]
        argv = backup_manager.build_rsync_command(sync_job)
        self.assertEqual(argv[0], "rsync")
        self.assertIn("--delete", argv)
        self.assertIn("--info=progress2", argv)
        self.assertIn("--exclude=*.tmp", argv)
        self.assertIn("--exclude=node_modules", argv)
        self.assertIn("--exclude=.cache", argv)
        self.assertEqual(argv[-2], "/DATA/Gallery/test/")
        self.assertEqual(argv[-1], "/media/Usb_1Tb/Backup/Test/")

        move_job = backup_manager.normalize_job_payload(_job_payload(mode="move"))[0]
        move_argv = backup_manager.build_rsync_command(move_job)
        self.assertIn("--remove-source-files", move_argv)
        self.assertNotIn("--delete", move_argv)

        backup_job = backup_manager.normalize_job_payload(_job_payload(mode="backup"))[0]
        backup_argv = backup_manager.build_rsync_command(backup_job)
        self.assertNotIn("--delete", backup_argv)
        self.assertNotIn("--remove-source-files", backup_argv)

    def test_build_db_dump_script_and_retention(self):
        job = backup_manager.normalize_job_payload(_job_payload(pre_backup_db={
            "enabled": True,
            "container_name": "immich-postgres",
            "db_user": "postgres",
            "db_dest_subpath": "Backup/Immich_DB",
            "retention_days": 7,
        }))[0]
        db_file = os.path.join("/media/Usb_1Tb/Backup/Immich_DB", backup_manager.db_dump_filename(job, time.mktime((2026, 12, 30, 2, 0, 0, 0, 0, -1))))
        self.assertTrue(db_file.endswith("testjob_db_2026-12-30.sql.gz"))
        script = backup_manager.build_db_dump_script(job, db_file)
        self.assertIn("set -o pipefail", script)
        self.assertIn("docker exec immich-postgres pg_dumpall --clean --if-exists --username=postgres", script)
        self.assertIn("| gzip >", script)
        self.assertIn(".sql.gz", script)
        self.assertIn("mv ", script)

        db_dir = os.path.join(self.base, "db")
        os.makedirs(db_dir, exist_ok=True)
        old_file = os.path.join(db_dir, "testjob_db_2026-12-01.sql.gz")
        new_file = os.path.join(db_dir, "testjob_db_2026-12-30.sql.gz")
        other_file = os.path.join(db_dir, "altro_db_2026-12-01.sql.gz")
        for path in (old_file, new_file, other_file):
            open(path, "wb").write(b"x")
        now = time.time()
        os.utime(old_file, (now - 10 * 86400, now - 10 * 86400))
        os.utime(other_file, (now - 10 * 86400, now - 10 * 86400))
        removed = backup_manager.cleanup_old_db_dumps(db_dir, "testjob", 7, now)
        self.assertEqual(removed, [old_file])
        self.assertFalse(os.path.exists(old_file))
        self.assertTrue(os.path.exists(new_file))
        self.assertTrue(os.path.exists(other_file))

    def test_run_streaming_captures_tail_and_progress(self):
        progress = os.path.join(self.report_dir, "report_x.progress")
        argv = [sys.executable, "-c", "import sys; print('riga uno', flush=True); sys.stderr.write('riga due\\n')"]
        rc, tail = backup_manager._run_streaming(argv, progress_path=progress)
        self.assertEqual(rc, 0)
        self.assertEqual(tail, ["riga uno", "riga due"])
        content = open(progress, "r", encoding="utf-8").read()
        self.assertIn("riga uno", content)
        self.assertIn("riga due", content)


class FolderStatsAndWorkerTests(BackupManagerTestBase):
    def test_folder_stats_exact_and_truncated(self):
        root = os.path.join(self.base, "cartella")
        os.makedirs(root, exist_ok=True)
        for i in range(5):
            with open(os.path.join(root, f"file{i}.bin"), "wb") as handle:
                handle.write(b"x" * 100)
        res = backup_manager.folder_stats(root.replace("\\", "/"), max_files=100, safe_path_fn=lambda p, require_destructive=False: True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["exact"])
        self.assertEqual(res["files"], 5)
        self.assertEqual(res["size"], 500)

        res2 = backup_manager.folder_stats(root.replace("\\", "/"), max_files=3, safe_path_fn=lambda p, require_destructive=False: True)
        self.assertTrue(res2["ok"])
        self.assertFalse(res2["exact"])
        self.assertLessEqual(res2["files"], 3)

        res3 = backup_manager.folder_stats("/non/consentito", safe_path_fn=lambda p, require_destructive=False: False)
        self.assertFalse(res3["ok"])

    def test_worker_writes_report_progress_and_status(self):
        created = backup_manager.create_job(_job_payload())
        job = created["job"]
        job["dest_disk"] = self.base.replace("\\", "/") + "/dest"
        job["source_path"] = self.base.replace("\\", "/") + "/src"
        job["last_status"] = "running"
        with mock.patch.object(backup_manager, "preflight_job", return_value=[]), \
                mock.patch.object(backup_manager, "_run_streaming", return_value=(0, ["Number of files: 1", "total size is 100"])):
            ok = backup_manager.run_job_worker(job)
        self.assertTrue(ok)
        report = open(os.path.join(self.report_dir, "report_testjob.txt"), "r", encoding="utf-8").read()
        self.assertRegex(report, r"INIZIO BACKUP \(testjob\): \d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}")
        self.assertIn("Number of files: 1", report)
        self.assertRegex(report, r"ESITO: COMPLETATO CON SUCCESSO \(\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}\)")
        self.assertNotRegex(report, r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) ")
        progress = open(os.path.join(self.report_dir, "report_testjob.progress"), "r", encoding="utf-8").read()
        self.assertTrue(progress.startswith("START BACKUP "))
        self.assertEqual(backup_manager.get_job(job["id"])["last_status"], "ok")
        self.assertIsNotNone(backup_manager.get_job(job["id"])["last_run"])

    def test_stop_job_terminates_process_updates_report_and_releases_lock(self):
        created = backup_manager.create_job(_job_payload(report_slug="stopjob"))
        job_id = created["job"]["id"]
        ok, lock_path = backup_manager.acquire_job_lock(job_id)
        self.assertTrue(ok)
        backup_manager._update_job_run_state(job_id, "running", time.time())
        report_path = os.path.join(self.report_dir, "report_stopjob.txt")
        with open(report_path, "w", encoding="utf-8") as handle:
            handle.write("=========================================\nINIZIO BACKUP (stopjob): 30/12/2026 10:00:00\n")
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            backup_manager._register_running_process(job_id, proc)
            result = backup_manager.stop_job(job_id)
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "stopped")
            self.assertIsNotNone(proc.poll())
            report = open(report_path, "r", encoding="utf-8").read()
            self.assertRegex(report, r"ESITO: INTERROTTO DALL'UTENTE \(\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}\)")
            self.assertEqual(backup_manager.get_job(job_id)["last_status"], "stopped")
            self.assertFalse(backup_manager.is_job_running(job_id))
            self.assertFalse(os.path.exists(lock_path))
            self.assertEqual(backup_manager.summarize_report_text(report)["status"], "stopped")
            missing = backup_manager.stop_job("job-inesistente")
            self.assertFalse(missing["ok"])
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            with backup_manager._PROCESS_LOCK:
                backup_manager._RUNNING_PROCESSES.pop(job_id, None)
                backup_manager._STOP_REQUESTS.discard(job_id)

    def test_worker_error_and_preflight_failure_reports(self):
        created = backup_manager.create_job(_job_payload(report_slug="errjob"))
        job = created["job"]
        job["dest_disk"] = self.base.replace("\\", "/") + "/dest"
        job["source_path"] = self.base.replace("\\", "/") + "/src"
        with mock.patch.object(backup_manager, "preflight_job", return_value=[]), \
                mock.patch.object(backup_manager, "_run_streaming", return_value=(1, ["rsync error"])):
            ok = backup_manager.run_job_worker(job)
        self.assertFalse(ok)
        report = open(os.path.join(self.report_dir, "report_errjob.txt"), "r", encoding="utf-8").read()
        self.assertIn("ESITO: ERRORE DURANTE L OPERAZIONE", report)
        self.assertEqual(backup_manager.get_job(job["id"])["last_status"], "error")

        with mock.patch.object(backup_manager, "preflight_job", return_value=["Disco destinazione non montato o non visibile."]), \
                mock.patch.object(backup_manager, "_run_streaming") as stream_mock:
            ok = backup_manager.run_job_worker(job)
        self.assertFalse(ok)
        stream_mock.assert_not_called()
        report = open(os.path.join(self.report_dir, "report_errjob.txt"), "r", encoding="utf-8").read()
        self.assertIn("ESITO: DISCO NON MONTATO O CARTELLA ASSENTE", report)


class ReportSummaryTests(BackupManagerTestBase):
    def test_summarize_report_text_and_file(self):
        text = (
            "=========================================\n"
            "INIZIO BACKUP (testjob): Wed Dec 30 02:00:00 CET 2026\n"
            "Number of files: 12 (reg: 10, dir: 2)\n"
            "Number of regular files transferred: 10\n"
            "Total file size: 1.50G bytes\n"
            "Total transferred file size: 250.00M bytes\n"
            "ESITO: COMPLETATO CON SUCCESSO (Wed Dec 30 02:05:00 CET 2026)\n"
        )
        summary = backup_manager.summarize_report_text(text)
        self.assertTrue(summary["available"])
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["total_size"], "1.50G bytes")
        self.assertEqual(summary["transferred_files"], "10")
        self.assertEqual(summary["transferred_size"], "250.00M bytes")
        self.assertIn("Wed Dec 30 02:05:00 CET 2026", summary["finished_at"])
        self.assertIn("Wed Dec 30 02:00:00 CET 2026", summary["started_at"])

        running = backup_manager.summarize_report_text("INIZIO BACKUP (x): date\nNumber of files: 2 (reg: 2)\n")
        self.assertEqual(running["status"], "running")
        error = backup_manager.summarize_report_text(
            "INIZIO BACKUP (x): date\nESITO: ERRORE DURANTE L OPERAZIONE (today)\n")
        self.assertEqual(error["status"], "error")

        report_path = os.path.join(self.report_dir, "report_testjob.txt")
        with open(report_path, "w", encoding="utf-8") as handle:
            handle.write(text)
        progress_path = os.path.join(self.report_dir, "report_testjob.progress")
        with open(progress_path, "w", encoding="utf-8") as handle:
            handle.write("START BACKUP /src /dst\n1.2G  64%  70.21MB/s  0:21:30\n")
        summary_file = backup_manager.summarize_report("testjob")
        self.assertTrue(summary_file["available"])
        self.assertEqual(summary_file["file"], "report_testjob.txt")
        self.assertEqual(summary_file["speed"], "70.21MB/s")
        self.assertEqual(summary_file["eta"], "0:21:30")
        self.assertFalse(backup_manager.summarize_report("assente")["available"])


class BackupApiTests(BackupManagerTestBase):
    def setUp(self):
        super().setUp()
        self.server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self._old_pass = app.PANEL_PASS
        app.PANEL_PASS = ""

    def tearDown(self):
        app.PANEL_PASS = self._old_pass
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def _request(self, method, path, payload=None, headers=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
                      headers={"Content-Type": "application/json", **(headers or {})})
        with urlopen(req, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_jobs_endpoints_crud_and_run(self):
        status, data = self._request("GET", "/api/backups/jobs")
        self.assertEqual(status, 200)
        self.assertEqual(data["jobs"], [])

        status, data = self._request("POST", "/api/backups/jobs", _job_payload())
        self.assertEqual(status, 200)
        job_id = data["job"]["id"]

        status, data = self._request("GET", "/api/backups/jobs")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["jobs"]), 1)
        for job in data["jobs"]:
            self.assertIn("report_file", job)
            self.assertIn("report_summary", job)

        status, data = self._request("PUT", f"/api/backups/jobs/{job_id}", _job_payload(name="Modificato"))
        self.assertEqual(status, 200)
        self.assertEqual(data["job"]["name"], "Modificato")

        with mock.patch.object(backup_manager, "start_job", return_value={"ok": True}) as start_mock:
            status, data = self._request("POST", f"/api/backups/jobs/{job_id}/run", {})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        start_mock.assert_called_once_with(job_id, manual=True)

        with mock.patch.object(backup_manager, "start_job", return_value={"ok": False, "busy": True, "error": "occupato"}):
            with self.assertRaises(HTTPError) as ctx:
                self._request("POST", f"/api/backups/jobs/{job_id}/run", {})
        self.assertEqual(ctx.exception.code, 409)

        with mock.patch.object(backup_manager, "stop_job", return_value={"ok": True, "status": "stopped"}) as stop_mock:
            status, data = self._request("POST", f"/api/backups/{job_id}/stop", {})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        stop_mock.assert_called_once_with(job_id)

        with mock.patch.object(backup_manager, "stop_job", return_value={"ok": True, "status": "stopped"}) as stop_mock:
            status, data = self._request("POST", f"/api/backups/jobs/{job_id}/stop", {})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        stop_mock.assert_called_once_with(job_id)

        with mock.patch.object(backup_manager, "stop_job", return_value={"ok": False, "error": "Nessun backup in esecuzione."}):
            with self.assertRaises(HTTPError) as ctx:
                self._request("POST", f"/api/backups/{job_id}/stop", {})
        self.assertEqual(ctx.exception.code, 400)

        status, data = self._request("DELETE", f"/api/backups/jobs/{job_id}")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertNotIn(job_id, [j["id"] for j in backup_manager.load_jobs()])

    def test_export_import_endpoints(self):
        status, data = self._request("GET", "/api/backups/export")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["exported_at"])
        self.assertEqual(data["jobs"], [])

        self._request("POST", "/api/backups/jobs", _job_payload(name="Job Export"))
        status, data = self._request("GET", "/api/backups/export")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["jobs"]), 1)
        self.assertEqual(data["jobs"][0]["name"], "Job Export")
        self.assertNotIn("last_status", data["jobs"][0])
        exported_jobs = data["jobs"]

        status, data = self._request("POST", "/api/backups/import", {"jobs": exported_jobs})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["imported"], 1)
        self.assertEqual(data["updated"], 1)

        status, data = self._request("POST", "/api/backups/import", {"jobs": [
            _job_payload(name="Job Importato A", report_slug="importa"),
            _job_payload(name="Job Importato B", report_slug="importb"),
        ]})
        self.assertEqual(status, 200)
        self.assertEqual(data["imported"], 2)
        self.assertEqual(data["added"], 2)
        self.assertEqual(len(backup_manager.load_jobs()), 3)

        with self.assertRaises(HTTPError) as ctx:
            self._request("POST", "/api/backups/import", {"jobs": [
                _job_payload(name="Rotto", source_path="non-assoluto"),
            ]})
        self.assertEqual(ctx.exception.code, 400)

    def test_put_rejects_cross_origin(self):
        self._request("POST", "/api/backups/jobs", _job_payload())
        status, data = self._request("GET", "/api/backups/jobs")
        job_id = data["jobs"][0]["id"]
        with self.assertRaises(HTTPError) as ctx:
            self._request("PUT", f"/api/backups/jobs/{job_id}", {"name": "x"},
                          headers={"Origin": "http://evil.example"})
        self.assertEqual(ctx.exception.code, 403)

    def test_cron_preview_endpoint(self):
        status, data = self._request("GET", "/api/backups/cron-preview?expr=" + quote("0 */6 * * *"))
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["expr"], "0 */6 * * *")
        self.assertEqual(len(data["next_runs"]), 3)
        status, data = self._request("GET", "/api/backups/cron-preview?expr=" + quote("0 */6 * *"))
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertEqual(data["next_runs"], [])
        self.assertTrue(data.get("error"))


class ReleaseV154DocsTests(unittest.TestCase):
    def test_version_and_template_v154(self):
        self.assertEqual(app.APP_VERSION, "1.5.6")
        html = open(TEMPLATE_PATH, "r", encoding="utf-8").read()
        for marker in (
            "v__APP_VERSION__",
            ">2. Crea Backup<",
            "I miei Backup (Jobs)",
            "+ Nuovo Backup",
            "Scegli questa cartella",
            "Sfoglia cartelle...",
            "Cron personalizzato",
            "backup-schedule-cron",
            "Altri Report (Manutenzione / Sistema)",
            "Report completo",
            "backup-report-modal",
            "backup-job-card",
            "backup-job-header",
            "backup-report-panel",
            "backup-progress-track",
            "backup-progress-fill",
            "backup-metrics-grid",
            "backup-metrics-grid.five",
            "repeat(5, minmax(0, 1fr))",
            "min-height: 76px;",
            "white-space: nowrap;",
            "--:--:--",
            "backup-metric-item",
            "backup-metric-label",
            "backup-metric-value",
            "backup-report-status",
            "backup-job-actions",
            "Ferma",
            "stopBackupJob",
            "/stop",
            "Interrotto",
            "Mai eseguito",
            "Esito",
            "formatBackupReportDate",
            "/api/report_progress",
            "/api/report_read",
            "Pre-Backup Database Docker (pg_dumpall)",
            "/api/backups/jobs",
            "/api/backups/export",
            "/api/backups/import",
            "Esporta",
            "Importa",
            "backup-import-file",
            "accept=\".json,application/json\"",
            "exportBackupJobs",
            "handleBackupImportFile",
            "triggerBackupImport",
            "service_zima_backup_jobs_",
            "Importati ",
            "Importa JSON",
            "/api/backups/folder-stats",
            "/api/backups/cron-preview",
            ">4. Cestini<",
            ">5. Post-Installazione &amp; Tuning<",
            ">6. File duplicati<",
        ):
            self.assertIn(marker, html)
        self.assertNotIn("backup-job-main", html)
        self.assertNotIn("backup-job-top", html)
        self.assertNotIn("backup-report-grid", html)
        self.assertNotIn("backup-report-head", html)
        self.assertNotIn("Avanzamento live", html)
        self.assertNotIn("2. Prepara Script", html)
        self.assertNotIn("showTab('reports', this)", html)
        self.assertNotIn(">4. Report<", html)
        self.assertNotIn(">7. File duplicati<", html)
        # La vecchia scheda 2 rimossa non deve essere inizializzata al caricamento pagina.
        self.assertNotIn('browse("src", "")', html)
        self.assertNotIn("updateCronFreq();", html)

    def test_readme_and_notes_v154(self):
        readme = open(README_PATH, "r", encoding="utf-8").read()
        for marker in (
            "# Service Zima (v1.5.6)",
            "## Novità della v1.5.6",
            "### Novità della v1.5.5",
            "### Novità della v1.5.4",
            "### Novità della v1.5.3",
            "**v1.5.6**",
            "x-casaos",
            "_ICON_SLUG_ALIASES",
            "test_service_zima_casaos_docker_meta.py",
            "backup_manager.py",
            "2. Crea Backup",
            "backup_jobs.json",
            "backup_scheduler_state.json",
            "Sfoglia cartelle",
            "Cron personalizzato",
            "Ferma",
            "stop_job",
            "/api/backups/<id>/stop",
            "backup-report-panel",
            "backup-metrics-grid",
            "backup-metrics-grid.five",
            "/api/backups/jobs",
            "/api/backups/export",
            "/api/backups/import",
            "export_jobs",
            "import_jobs",
            "Esporta",
            "Importa",
            "/api/backups/folder-stats",
            "/api/backups/cron-preview",
            "Altri Report (Manutenzione / Sistema)",
            "test_service_zima_backup_manager.py",
        ):
            self.assertIn(marker, readme)
        notes = open(NOTES_PATH, "r", encoding="utf-8").read()
        self.assertIn("### Versione v1.5.4", notes)
        self.assertIn("### Versione v1.5.5", notes)
        self.assertIn("### Versione v1.5.6", notes)
        self.assertIn('APP_VERSION = "1.5.6"', notes)


if __name__ == "__main__":
    unittest.main()
