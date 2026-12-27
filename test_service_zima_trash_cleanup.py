import importlib.util
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import storage  # noqa: E402
import maintenance  # noqa: E402

spec = importlib.util.spec_from_file_location("service_zima_app_trash", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class TrashDetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.standard = [
            ".trash", ".Trash", ".Trash-0", ".Trash-1000",
            ".recycle", ".Trashes", "$RECYCLE.BIN",
        ]
        for name in self.standard:
            os.makedirs(os.path.join(self.root, name), exist_ok=True)
        os.makedirs(os.path.join(self.root, ".service_zima-quarantine"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "quarantena_duplicati"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "cartella-normale"), exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _volume(self, path):
        return {
            "path": path, "label": "test", "category": "external", "source": "/dev/sdb1",
            "fstype": "ext4", "block_device": "sdb", "allow_write": True,
            "allow_destructive": True, "allow_io": False,
        }

    def test_standard_trash_detection_and_exclusions(self):
        with mock.patch.object(storage, "discover_volumes", return_value=[self._volume(self.root)]):
            found = storage.get_dynamic_trash_paths()
        names = sorted(os.path.basename(p) for p in found)
        for mandatory in (".Trash-0", ".Trash-1000", ".Trashes", ".recycle", "$RECYCLE.BIN"):
            self.assertIn(mandatory, names)
        self.assertTrue(any(name.lower() == ".trash" for name in names))
        self.assertTrue(all(name.lower() in {n.lower() for n in self.standard} for name in names))
        self.assertEqual(len(found), len(set(found)))
        for path in found:
            self.assertNotIn(".service_zima-quarantine", path)
            self.assertNotIn("quarantena_duplicati", path)

    def test_cloud_fuse_mounts_and_quarantine_roots_are_skipped(self):
        cloud_od = os.path.join(self.root, "onedrive_personale")
        cloud_db = os.path.join(self.root, "dropbox_team")
        os.makedirs(os.path.join(cloud_od, ".Trash-1000"), exist_ok=True)
        os.makedirs(os.path.join(cloud_db, "$RECYCLE.BIN"), exist_ok=True)
        volumes = [self._volume(cloud_od), self._volume(cloud_db)]
        with mock.patch.object(storage, "discover_volumes", return_value=volumes):
            self.assertEqual(storage.get_dynamic_trash_paths(), [])
        self.assertTrue(storage._is_excluded_trash_path(r"/DATA/.service_zima-quarantine/.trash"))
        self.assertTrue(storage._is_excluded_trash_path(r"/DATA/quarantena_duplicati/.Trash-1000"))
        self.assertTrue(storage._is_excluded_trash_path("/media/onedrive_lavoro/.trash"))
        self.assertTrue(storage._is_excluded_trash_path("/media/dropbox_casa/$RECYCLE.BIN"))
        self.assertFalse(storage._is_excluded_trash_path("/media/Usb_1Tb/.Trash-1000"))

    def test_inode_dedup_keeps_one_path(self):
        real_stat = os.stat
        calls = {"n": 0}

        def fake_stat(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            calls["n"] += 1
            return os.stat_result((
                st.st_mode, 4242, 99, st.st_nlink, st.st_uid, st.st_gid,
                st.st_size, st.st_atime, st.st_mtime, st.st_ctime,
            ))

        volumes = [self._volume(self.root)]
        with mock.patch.object(storage, "discover_volumes", return_value=volumes), \
             mock.patch.object(storage.os, "stat", side_effect=fake_stat):
            found = storage.get_dynamic_trash_paths()
        self.assertEqual(len(found), 1)
        self.assertGreater(calls["n"], 0)

    def test_non_destructive_volume_ignored(self):
        vol = self._volume(self.root)
        vol["allow_destructive"] = False
        with mock.patch.object(storage, "discover_volumes", return_value=[vol]):
            self.assertEqual(storage.get_dynamic_trash_paths(), [])


class TrashMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.bin_system = os.path.join(self.root, "$RECYCLE.BIN")
        self.bin_real = os.path.join(self.root, ".Trash-1000")
        os.makedirs(os.path.join(self.bin_system, "S-1-5-21-1000"), exist_ok=True)
        os.makedirs(os.path.join(self.bin_real, "sub"), exist_ok=True)

    def tearDown(self):
        # Ripristina permessi per consentire la pulizia su Windows.
        for root, dirs, files in os.walk(self.root):
            for name in files:
                try:
                    os.chmod(os.path.join(root, name), stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
            for name in dirs:
                try:
                    os.chmod(os.path.join(root, name), 0o777)
                except OSError:
                    pass
        self.tmp.cleanup()

    def _write(self, path, content=b"x"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def test_scan_marks_only_system_files_and_empty_dirs_as_empty(self):
        self._write(os.path.join(self.bin_system, "desktop.ini"), b"x" * 120)
        self._write(os.path.join(self.bin_system, "S-1-5-21-1000", "desktop.ini"), b"x" * 80)
        self._write(os.path.join(self.bin_real, "foto.jpg"), b"y" * 333)
        self._write(os.path.join(self.bin_real, "sub", "desktop.ini"), b"z" * 40)
        with mock.patch.object(storage, "get_dynamic_trash_paths", return_value=[self.bin_system, self.bin_real]):
            result = maintenance.scan_trash()
        by_path = {item["path"]: item for item in result["trashes"]}
        empty_item = by_path[self.bin_system]
        self.assertEqual(empty_item["files"], 0)
        self.assertEqual(empty_item["size"], 0)
        self.assertIs(empty_item["empty"], True)
        self.assertEqual(empty_item["system_files"], 2)
        self.assertNotIn("desktop.ini", empty_item["entries"])
        real_item = by_path[self.bin_real]
        self.assertEqual(real_item["files"], 1)
        self.assertEqual(real_item["size"], 333)
        self.assertIs(real_item["empty"], False)
        self.assertEqual(real_item["system_files"], 1)
        self.assertIn("foto.jpg", real_item["entries"])
        self.assertEqual(result["total_files"], 1)
        self.assertEqual(result["total_bytes"], 333)

    def test_empty_trash_removes_readonly_files_and_dirs(self):
        ro_file = self._write(os.path.join(self.bin_real, "sub", "readonly.bin"), b"a" * 10)
        ro_second = self._write(os.path.join(self.bin_real, "ro2.txt"), b"b" * 20)
        ro_dir = os.path.join(self.bin_real, "dir-ro")
        os.makedirs(ro_dir, exist_ok=True)
        ro_nested = self._write(os.path.join(ro_dir, "nested.txt"), b"c" * 30)
        for path in (ro_file, ro_second, ro_nested):
            os.chmod(path, stat.S_IREAD)
            self.assertTrue(os.stat(path).st_mode & stat.S_IREAD)
        self._write(os.path.join(self.bin_system, "desktop.ini"), b"d" * 5)

        with mock.patch.object(storage, "get_dynamic_trash_paths", return_value=[self.bin_system, self.bin_real]):
            result = maintenance.empty_trash()

        self.assertIs(result["ok"], True, result)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["removed"], 4)
        self.assertEqual(sorted(result["emptied"]), sorted([self.bin_system, self.bin_real]))
        self.assertEqual(os.listdir(self.bin_real), [])
        self.assertEqual(os.listdir(self.bin_system), [])
        details = {item["path"]: item for item in result["details"]}
        self.assertEqual(details[self.bin_real]["removed"], 3)
        self.assertEqual(details[self.bin_real]["errors"], [])
        self.assertEqual(details[self.bin_system]["removed"], 1)

    def test_empty_trash_reports_residual_errors_per_bin(self):
        bad_file = self._write(os.path.join(self.bin_real, "locked.bin"), b"x")
        good_file = self._write(os.path.join(self.bin_system, "ok.txt"), b"y")
        real_remove = os.remove

        def fake_remove(path, *args, **kwargs):
            if os.path.abspath(path) == os.path.abspath(bad_file):
                raise PermissionError("accesso negato simulato")
            return real_remove(path, *args, **kwargs)

        with mock.patch.object(storage, "get_dynamic_trash_paths", return_value=[self.bin_system, self.bin_real]), \
             mock.patch.object(maintenance.os, "remove", side_effect=fake_remove):
            result = maintenance.empty_trash()

        self.assertIs(result["ok"], False)
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn(bad_file, result["errors"][0])
        details = {item["path"]: item for item in result["details"]}
        self.assertEqual(details[self.bin_real]["removed"], 0)
        self.assertEqual(len(details[self.bin_real]["errors"]), 1)
        self.assertIn("accesso negato simulato", details[self.bin_real]["errors"][0])
        self.assertEqual(details[self.bin_system]["errors"], [])
        self.assertEqual(details[self.bin_system]["removed"], 1)
        self.assertFalse(os.path.exists(good_file))

    def test_empty_trash_single_target_only(self):
        self._write(os.path.join(self.bin_real, "a.txt"), b"a")
        self._write(os.path.join(self.bin_system, "b.txt"), b"b")
        with mock.patch.object(storage, "get_dynamic_trash_paths", return_value=[self.bin_system, self.bin_real]):
            result = maintenance.empty_trash(self.bin_real)
        self.assertTrue(result["ok"])
        self.assertEqual(result["emptied"], [self.bin_real])
        self.assertEqual(os.listdir(self.bin_real), [])
        self.assertTrue(os.path.isfile(os.path.join(self.bin_system, "b.txt")))

    def test_template_trash_markers(self):
        with open(os.path.join(APP_DIR, "templates", "index.html"), "r", encoding="utf-8") as handle:
            html = handle.read()
        for marker in (
            "Cestino vuoto (solo file di sistema o cartelle vuote)",
            "trashCardErrors",
            "function scanTrash(cardErrors)",
            "scanTrash(cardErrors);",
            "Errori svuotamento:",
            ".trash-item.has-error",
            ".trash-error",
            "Gestione Cestini Nascosti (.trash, .Trash-*, $RECYCLE.BIN)",
        ):
            self.assertIn(marker, html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
