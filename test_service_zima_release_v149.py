import importlib.util
import os
import sys
import unittest

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

spec = importlib.util.spec_from_file_location("service_zima_app_v149", os.path.join(APP_DIR, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
TEMPLATE_PATH = os.path.join(APP_DIR, "templates", "index.html")
README_PATH = os.path.join(APP_DIR, "README.md")
NOTES_PATH = os.path.join(APP_DIR, "NOTE_REVISIONE.md")


class ReleaseV149Tests(unittest.TestCase):
    def test_version_is_149(self):
        self.assertEqual(app.APP_VERSION, "1.4.9")
        with open(TEMPLATE_PATH, "r", encoding="utf-8") as handle:
            html = handle.read()
        self.assertIn("v__APP_VERSION__", html)

    def test_readme_and_notes_v149_release(self):
        with open(README_PATH, "r", encoding="utf-8") as handle:
            readme = handle.read()
        self.assertIn("# Service Zima (v1.4.9)", readme)
        self.assertIn("## Novità della v1.4.9", readme)
        self.assertIn("**v1.4.9**", readme)
        for marker in (
            "Hardening sicurezza",
            "escaping sicuro del JSON",
            "sanitizzazione dei nomi cartella",
            "CSRF",
            "X-Content-Type-Options: nosniff",
            "Cache-Control: no-store",
            "run_on_host()",
            "apt-get update/install",
            "pip install -r requirements.txt",
            "test_service_zima_review_20261228.py",
            "test_service_zima_release_v149.py",
        ):
            self.assertIn(marker, readme)
        with open(NOTES_PATH, "r", encoding="utf-8") as handle:
            notes = handle.read()
        self.assertIn("### Versione v1.4.9", notes)
        self.assertIn("APP_VERSION = \"1.4.9\"", notes)

    def test_readme_documents_zimaos_compose_reimport(self):
        with open(README_PATH, "r", encoding="utf-8") as handle:
            readme = handle.read()
        for marker in (
            "Cambio o aggiornamento del compose su ZimaOS (reimport da UI)",
            "/var/lib/casaos/apps/<appid>/docker-compose.yml",
            "com.docker.compose.project.working_dir",
            "non lanciare `docker compose up -d` dalla cartella del repo",
            "non usare `down -v`",
            "App/Docker → Importa → Docker Compose",
            "memory: 1.56GB",
        ):
            self.assertIn(marker, readme)


if __name__ == "__main__":
    unittest.main()
