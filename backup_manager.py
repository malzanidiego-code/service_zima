#!/usr/bin/env python3
"""
Modulo backup_manager.py per service_zima (v1.5.6).

Gestore di backup autonomo basato su rsync (file sempre in chiaro):
- persistenza dei job in stato/backup_jobs.json
- scheduler interno con stato in stato/backup_scheduler_state.json
- pianificazione daily/weekly/cron a 5 campi/manual
- esecuzione asincrona con lock atomico per job
- pre-backup database Docker tramite pg_dumpall + gzip
- riepilogo sintetico dei report per le card job
"""

import datetime
import json
import os
import posixpath
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections import deque


import storage


# ---------------------------------------------------------------------------
# Configurazione / percorsi
# ---------------------------------------------------------------------------

_DEFAULT_STATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stato")
_CONFIG = {
    "state_dir": None,
    "atomic_write_json": None,
    "report_dir_fn": storage.get_report_dir,
    "default_backup_path_fn": None,
    "lock_dir": None,
}

_JOBS_LOCK = threading.RLock()
_RUNNING_LOCK = threading.Lock()
_RUNNING_JOBS = {}
_PROCESS_LOCK = threading.Lock()
_RUNNING_PROCESSES = {}
_STOP_REQUESTS = set()

VALID_MODES = ("backup", "sync", "move")
MODE_LABELS = {"backup": "BACKUP", "sync": "SINCRONIZZA", "move": "SPOSTA"}
MODE_OPTS = {
    "backup": ["-rht", "--stats", "--modify-window=1"],
    "sync": ["-rht", "--stats", "--modify-window=1", "--delete"],
    "move": ["-rht", "--stats", "--modify-window=1", "--remove-source-files"],
}
VALID_SCHEDULE_TYPES = ("daily", "weekly", "cron", "manual")
VALID_STATUSES = ("ok", "error", "running", "stopped", "never")

WEEKDAY_INDEX = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
WEEKDAY_ORDER = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
DB_USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
PROGRESS_LINE_RE = re.compile(r"^\s*[\d.,]+\s*[kKMGTP]?B?\s+\d+%\s+[\d.,]+\s*[kKMGTP]?B/s\s+\d+:\d+:\d+")
SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")

DEFAULT_DB_RETENTION_DAYS = 7
FOLDER_STATS_MAX_FILES = 20000
FOLDER_STATS_MAX_SECONDS = 1.5


def configure(**kwargs):
    """Configura il modulo (usato da app.py e dai test)."""
    for key in ("state_dir", "atomic_write_json", "report_dir_fn",
                "default_backup_path_fn", "lock_dir"):
        if key in kwargs:
            _CONFIG[key] = kwargs[key]


def get_state_dir():
    configured = _CONFIG.get("state_dir")
    if configured:
        return str(configured)
    env_dir = os.environ.get("ZIMA_BACKUP_STATE_DIR", "").strip()
    if env_dir:
        return env_dir
    return _DEFAULT_STATE_DIR


def get_jobs_path():
    return os.path.join(get_state_dir(), "backup_jobs.json")


def get_scheduler_state_path():
    return os.path.join(get_state_dir(), "backup_scheduler_state.json")


def get_lock_dir():
    configured = _CONFIG.get("lock_dir")
    if configured:
        return str(configured)
    env_dir = os.environ.get("ZIMA_BACKUP_LOCK_DIR", "").strip()
    if env_dir:
        return env_dir
    return "/tmp"


def get_report_dir():
    fn = _CONFIG.get("report_dir_fn")
    if callable(fn):
        return fn()
    return storage.get_report_dir()


def _atomic_write_json(path, data, indent=2):
    writer = _CONFIG.get("atomic_write_json")
    if callable(writer):
        return writer(path, data, indent=indent)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=indent)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError, TypeError):
        return default


def _now_iso(ts=None):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts if ts is not None else time.time()))


def _report_date(ts=None):
    return time.strftime("%d/%m/%Y %H:%M:%S", time.localtime(ts if ts is not None else time.time()))


def _parse_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "si", "sì"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    return default


def sanitize_slug(raw, fallback="backup"):
    text = SLUG_RE.sub("_", str(raw or "").strip()).strip("._-")
    return text or fallback


def normalize_subpath(raw):
    """Sottocartella relativa al disco di destinazione, senza '..' ne' percorsi assoluti."""
    text = str(raw or "").strip().replace("\\", "/")
    if not text:
        return ""
    if any(ch in text for ch in ("\x00", "\n", "\r")):
        raise ValueError("Sottocartella destinazione non valida.")
    if text.startswith("/"):
        raise ValueError("La sottocartella di destinazione deve essere relativa al disco scelto.")
    norm = posixpath.normpath(text)
    if norm in (".", "/", ""):
        return ""
    if norm == ".." or norm.startswith("../") or "/.." in norm:
        raise ValueError("La sottocartella di destinazione non puo' contenere '..'.")
    return norm


def normalize_db_subpath(raw):
    """Percorso cartella dump DB: relativo al disco (restituito con flag) o assoluto valido."""
    text = str(raw or "").strip().replace("\\", "/")
    if not text:
        raise ValueError("Sottocartella dump database obbligatoria.")
    if any(ch in text for ch in ("\x00", "\n", "\r")):
        raise ValueError("Sottocartella dump database non valida.")
    absolute = text.startswith("/")
    norm = posixpath.normpath(text.lstrip("/") if absolute else text)
    if norm in (".", "/", "") or norm == ".." or norm.startswith("../") or "/.." in norm:
        raise ValueError("Sottocartella dump database non valida.")
    return "/" + norm if absolute else norm


def dest_path(job):
    """Percorso completo di destinazione del job."""
    dest_disk = str(job.get("dest_disk") or "").rstrip("/")
    subpath = str(job.get("dest_subpath") or "").strip("/")
    if not subpath:
        return dest_disk
    if not dest_disk:
        return "/" + subpath
    return posixpath.normpath(posixpath.join(dest_disk, subpath))


def resolve_db_dir(job):
    """Cartella dei dump DB (assoluta) per un job."""
    db = job.get("pre_backup_db") or {}
    raw = str(db.get("db_dest_subpath") or "").strip()
    if raw.startswith("/"):
        return posixpath.normpath(raw)
    base = str(job.get("dest_disk") or "").rstrip("/")
    return posixpath.normpath(posixpath.join(base, normalize_db_subpath(raw)))


# ---------------------------------------------------------------------------
# Normalizzazione e validazione job
# ---------------------------------------------------------------------------

def _default_job():
    return {
        "id": "",
        "name": "",
        "enabled": False,
        "mode": "backup",
        "source_path": "",
        "dest_disk": "",
        "dest_subpath": "",
        "report_slug": "",
        "schedule_type": "daily",
        "schedule_time": "03:00",
        "schedule_days": [],
        "schedule_cron": "",
        "exclude_patterns": [],
        "pre_backup_db": {
            "enabled": False,
            "container_name": "",
            "db_user": "",
            "db_dest_subpath": "",
            "retention_days": DEFAULT_DB_RETENTION_DAYS,
        },
        "last_run": None,
        "last_status": "never",
    }


def _normalize_excludes(raw):
    if raw is None:
        return []
    if isinstance(raw, str):
        items = raw.splitlines()
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        raise ValueError("Esclusioni non valide.")
    out = []
    for item in items:
        text = str(item or "").strip()
        if not text:
            continue
        if any(ch in text for ch in ("\x00", "\n", "\r")):
            raise ValueError("Esclusione non valida.")
        if text not in out:
            out.append(text)
        if len(out) >= 200:
            break
    return out


def normalize_job_payload(payload, base=None, keep_id=False):
    """Costruisce un job validato a partire dal payload e da un eventuale job esistente.

    Ritorna (job, errors). In caso di errori il job contiene comunque i campi
    normalizzati dove possibile.
    """
    if not isinstance(payload, dict):
        return _default_job(), ["Payload job non valido."]
    job = dict(base) if isinstance(base, dict) else _default_job()
    job["pre_backup_db"] = dict(job.get("pre_backup_db") or {})
    errors = []

    if keep_id and base and base.get("id"):
        job["id"] = str(base["id"])
    elif keep_id:
        job["id"] = sanitize_slug(payload.get("id") or uuid.uuid4().hex[:8], fallback=uuid.uuid4().hex[:8])
    else:
        job["id"] = uuid.uuid4().hex[:8]

    source = payload.get("source_path", job.get("source_path", ""))
    source = str(source or "").strip().replace("\\", "/")
    if not source.startswith("/") or any(ch in source for ch in ("\x00", "\n", "\r")):
        if source:
            errors.append("Percorso origine non valido: deve essere un percorso assoluto.")
        job["source_path"] = ""
    else:
        norm_src = posixpath.normpath(source)
        if norm_src == "/" or norm_src == ".." or "/../" in norm_src:
            errors.append("Percorso origine non valido.")
            job["source_path"] = ""
        else:
            job["source_path"] = norm_src

    dest_disk = payload.get("dest_disk", job.get("dest_disk", ""))
    dest_disk = str(dest_disk or "").strip().replace("\\", "/")
    if not dest_disk.startswith("/") or any(ch in dest_disk for ch in ("\x00", "\n", "\r")):
        if dest_disk:
            errors.append("Disco destinazione non valido.")
        job["dest_disk"] = ""
    else:
        norm_disk = posixpath.normpath(dest_disk)
        if norm_disk == "/":
            errors.append("Disco destinazione non valido.")
            job["dest_disk"] = ""
        else:
            job["dest_disk"] = norm_disk

    try:
        job["dest_subpath"] = normalize_subpath(payload.get("dest_subpath", job.get("dest_subpath", "")))
    except ValueError as exc:
        errors.append(str(exc))
        job["dest_subpath"] = ""

    mode = str(payload.get("mode", job.get("mode", "backup")) or "backup").strip().lower()
    if mode not in VALID_MODES:
        errors.append("Modalita' operazione non valida (backup, sync, move).")
        mode = "backup"
    job["mode"] = mode

    raw_slug = payload.get("report_slug", job.get("report_slug", ""))
    if not str(raw_slug or "").strip():
        raw_slug = posixpath.basename(job.get("source_path") or "") or job["id"]
    job["report_slug"] = sanitize_slug(raw_slug, fallback=job["id"])

    name = payload.get("name", job.get("name", ""))
    name = str(name or "").strip()
    if not name:
        src_base = posixpath.basename(job.get("source_path") or "") or "Origine"
        dst_base = posixpath.basename(job.get("dest_disk") or "") or "Disco"
        name = f"{src_base} -> {dst_base}"
    job["name"] = name[:160]

    job["enabled"] = _parse_bool(payload.get("enabled", job.get("enabled", False)))

    schedule_type = str(payload.get("schedule_type", job.get("schedule_type", "daily")) or "daily").strip().lower()
    if schedule_type not in VALID_SCHEDULE_TYPES:
        errors.append("Pianificazione non valida (daily, weekly, cron, manual).")
        schedule_type = "daily"
    job["schedule_type"] = schedule_type

    schedule_time = str(payload.get("schedule_time", job.get("schedule_time", "03:00")) or "03:00").strip()
    if not TIME_RE.match(schedule_time):
        errors.append("Orario non valido: usa il formato HH:MM.")
        schedule_time = "03:00"
    job["schedule_time"] = schedule_time

    raw_cron = str(payload.get("schedule_cron", job.get("schedule_cron", "")) or "").strip()
    if schedule_type == "cron":
        try:
            job["schedule_cron"] = normalize_cron_expression(raw_cron)
        except ValueError as exc:
            errors.append(f"Espressione cron non valida: {exc}")
            job["schedule_cron"] = raw_cron[:120]
    elif raw_cron:
        try:
            job["schedule_cron"] = normalize_cron_expression(raw_cron)
        except ValueError:
            job["schedule_cron"] = ""
    else:
        job["schedule_cron"] = ""

    raw_days = payload.get("schedule_days", job.get("schedule_days", []))
    if isinstance(raw_days, str):
        raw_days = [part.strip() for part in raw_days.split(",")]
    days = []
    for item in raw_days or []:
        key = str(item or "").strip().lower()[:3]
        if key in WEEKDAY_INDEX and key not in days:
            days.append(key)
    if schedule_type == "weekly" and not days:
        errors.append("Per la pianificazione settimanale seleziona almeno un giorno.")
    job["schedule_days"] = days

    try:
        job["exclude_patterns"] = _normalize_excludes(payload.get("exclude_patterns", job.get("exclude_patterns", [])))
    except ValueError as exc:
        errors.append(str(exc))
        job["exclude_patterns"] = []

    raw_db = payload.get("pre_backup_db", job.get("pre_backup_db", {}))
    if not isinstance(raw_db, dict):
        raw_db = {}
    prev_db = job.get("pre_backup_db") or {}
    db = {
        "enabled": _parse_bool(raw_db.get("enabled", prev_db.get("enabled", False))),
        "container_name": str(raw_db.get("container_name", prev_db.get("container_name", "")) or "").strip(),
        "db_user": str(raw_db.get("db_user", prev_db.get("db_user", "")) or "").strip(),
        "db_dest_subpath": str(raw_db.get("db_dest_subpath", prev_db.get("db_dest_subpath", "")) or "").strip(),
        "retention_days": DEFAULT_DB_RETENTION_DAYS,
    }
    try:
        retention = int(raw_db.get("retention_days", prev_db.get("retention_days", DEFAULT_DB_RETENTION_DAYS)))
        if retention < 1 or retention > 3650:
            raise ValueError
    except (TypeError, ValueError):
        if db["enabled"]:
            errors.append("Retention giorni non valida (1-3650).")
        retention = DEFAULT_DB_RETENTION_DAYS
    db["retention_days"] = retention
    if db["enabled"]:
        if not CONTAINER_RE.match(db["container_name"]):
            errors.append("Nome container database non valido.")
        if not DB_USER_RE.match(db["db_user"]):
            errors.append("Utente database non valido.")
        try:
            db["db_dest_subpath"] = normalize_db_subpath(db["db_dest_subpath"])
        except ValueError as exc:
            errors.append(str(exc))
            db["db_dest_subpath"] = ""
    else:
        # Conserva il valore pulito se presente, senza bloccare il salvataggio.
        if db["db_dest_subpath"]:
            try:
                db["db_dest_subpath"] = normalize_db_subpath(db["db_dest_subpath"])
            except ValueError:
                db["db_dest_subpath"] = ""
    job["pre_backup_db"] = db

    last_run = payload.get("last_run", job.get("last_run"))
    job["last_run"] = str(last_run) if last_run else None
    last_status = str(payload.get("last_status", job.get("last_status", "never")) or "never").strip().lower()
    if last_status not in VALID_STATUSES:
        last_status = "never"
    job["last_status"] = last_status

    if not job.get("source_path") and not any("origine" in e.lower() for e in errors):
        errors.append("Origine obbligatoria.")
    if not job.get("dest_disk") and not any("destinazione" in e.lower() for e in errors):
        errors.append("Disco di destinazione obbligatorio.")
    return job, errors


def _normalize_existing_job(item):
    if not isinstance(item, dict):
        return None
    job_id = sanitize_slug(item.get("id") or uuid.uuid4().hex[:8], fallback=uuid.uuid4().hex[:8])
    base = _default_job()
    base["id"] = job_id
    job, errors = normalize_job_payload(item, base=base, keep_id=True)
    if errors and (not job.get("source_path") or not job.get("dest_disk")):
        return None
    job["id"] = job_id
    job["last_status"] = str(item.get("last_status", "never") or "never").lower()
    if job["last_status"] not in VALID_STATUSES:
        job["last_status"] = "never"
    job["last_run"] = str(item["last_run"]) if item.get("last_run") else None
    return job


# ---------------------------------------------------------------------------
# CRUD persistenza
# ---------------------------------------------------------------------------

def load_jobs():
    with _JOBS_LOCK:
        path = get_jobs_path()
        if not os.path.isfile(path):
            # Primo avvio pulito: nessun job pre-popolato.
            return []
        data = _read_json(path, [])
        if isinstance(data, dict):
            data = data.get("jobs", [])
        jobs = []
        seen = set()
        if isinstance(data, list):
            for item in data:
                job = _normalize_existing_job(item)
                if job and job["id"] not in seen:
                    seen.add(job["id"])
                    jobs.append(job)
        return jobs


def save_jobs(jobs):
    with _JOBS_LOCK:
        _atomic_write_json(get_jobs_path(), list(jobs), indent=2)


def get_job(job_id):
    for job in load_jobs():
        if job.get("id") == job_id:
            return job
    return None


def create_job(payload):
    job, errors = normalize_job_payload(payload)
    if errors:
        return {"ok": False, "error": "; ".join(errors), "errors": errors}
    with _JOBS_LOCK:
        jobs = load_jobs()
        # Evita id duplicati se raro.
        existing_ids = {j.get("id") for j in jobs}
        while job["id"] in existing_ids:
            job["id"] = uuid.uuid4().hex[:8]
        # Evita che due job scrivano lo stesso report/progress.
        existing_slugs = {j.get("report_slug") for j in jobs}
        base_slug = job["report_slug"]
        suffix = 2
        while job["report_slug"] in existing_slugs:
            if suffix == 2:
                candidate = f"{base_slug}_{job['id']}"
            else:
                candidate = f"{base_slug}_{job['id']}_{suffix}"
            job["report_slug"] = candidate
            suffix += 1
        job["last_status"] = "never"
        job["last_run"] = None
        jobs.append(job)
        save_jobs(jobs)
    return {"ok": True, "job": job}


def update_job(job_id, payload):
    with _JOBS_LOCK:
        jobs = load_jobs()
        idx = next((i for i, j in enumerate(jobs) if j.get("id") == job_id), None)
        if idx is None:
            return {"ok": False, "error": "Job non trovato."}
        base = jobs[idx]
        if is_job_running(job_id):
            # durante l'esecuzione consente solo il toggle enabled
            allowed = {"enabled"}
            if any(k in payload for k in payload.keys() - allowed):
                return {"ok": False, "error": "Job in esecuzione: modifica consentita solo per Attivo/Disattivato."}
        merged_payload = dict(payload)
        if "enabled" not in merged_payload:
            merged_payload["enabled"] = base.get("enabled", False)
        job, errors = normalize_job_payload(merged_payload, base=base, keep_id=True)
        if errors:
            return {"ok": False, "error": "; ".join(errors), "errors": errors}
        job["id"] = job_id
        job["last_run"] = base.get("last_run")
        job["last_status"] = base.get("last_status", "never")
        jobs[idx] = job
        save_jobs(jobs)
    return {"ok": True, "job": job}


def delete_job(job_id):
    with _JOBS_LOCK:
        if is_job_running(job_id):
            return {"ok": False, "error": "Job in esecuzione: attendi la fine prima di eliminarlo."}
        jobs = load_jobs()
        kept = [j for j in jobs if j.get("id") != job_id]
        if len(kept) == len(jobs):
            return {"ok": False, "error": "Job non trovato."}
        save_jobs(kept)
    return {"ok": True}


_EXPORT_JOB_FIELDS = (
    "name", "enabled", "mode", "source_path", "dest_disk", "dest_subpath",
    "report_slug", "schedule_type", "schedule_time", "schedule_cron",
    "schedule_days", "exclude_patterns",
)


def export_jobs():
    """Restituisce la configurazione dei job senza stati runtime transitori."""
    exported = []
    for job in load_jobs():
        item = {}
        for key in _EXPORT_JOB_FIELDS:
            value = job.get(key)
            if isinstance(value, list):
                value = list(value)
            item[key] = value
        item["pre_backup_db"] = dict(job.get("pre_backup_db") or {})
        exported.append(item)
    return exported


def import_jobs(payload):
    """Importa job da un payload JSON (lista o dict con chiave 'jobs'.

    I job con lo stesso `name` (case-insensitive) aggiornano quello esistente
    mantenendo id e stati; gli altri vengono aggiunti con nuovi id univoci.
    Ogni job passa dalla stessa validazione di creazione/aggiornamento.
    """
    if isinstance(payload, dict):
        raw_jobs = payload.get("jobs")
    else:
        raw_jobs = payload
    if not isinstance(raw_jobs, list):
        return {
            "ok": False,
            "error": "Formato import non valido: attesa una lista di job.",
            "imported": 0, "added": 0, "updated": 0, "skipped": 0, "errors": [],
        }
    with _JOBS_LOCK:
        jobs = load_jobs()
        existing_ids = {j.get("id") for j in jobs}
        by_name = {}
        for i, job in enumerate(jobs):
            key = str(job.get("name") or "").strip().lower()
            if key and key not in by_name:
                by_name[key] = i
        added = 0
        updated = 0
        skipped = 0
        errors = []
        for index, raw in enumerate(raw_jobs, start=1):
            if not isinstance(raw, dict):
                skipped += 1
                errors.append(f"Job #{index}: payload non valido.")
                continue
            raw_name = str(raw.get("name") or "").strip()
            name_key = raw_name.lower()
            existing_idx = by_name.get(name_key) if name_key else None
            if existing_idx is not None:
                base = jobs[existing_idx]
                merged = dict(raw)
                if "enabled" not in merged:
                    merged["enabled"] = base.get("enabled", False)
                job, errs = normalize_job_payload(merged, base=base, keep_id=True)
                if errs:
                    skipped += 1
                    errors.append(f"{raw_name}: " + "; ".join(errs))
                    continue
                job["id"] = base["id"]
                job["last_run"] = base.get("last_run")
                job["last_status"] = base.get("last_status", "never")
                # Mantiene lo slug univoco rispetto agli altri job.
                other_slugs = {j.get("report_slug") for i, j in enumerate(jobs) if i != existing_idx}
                base_slug = base.get("report_slug") or job["report_slug"]
                if job["report_slug"] in other_slugs or job["report_slug"] == base_slug:
                    job["report_slug"] = base_slug
                if job["report_slug"] in other_slugs:
                    suffix = 2
                    candidate = f"{base_slug}_{job['id']}"
                    while candidate in other_slugs:
                        candidate = f"{base_slug}_{job['id']}_{suffix}"
                        suffix += 1
                    job["report_slug"] = candidate
                jobs[existing_idx] = job
                updated += 1
            else:
                job, errs = normalize_job_payload(raw)
                if errs:
                    skipped += 1
                    errors.append(f"{raw_name or ('Job #' + str(index))}: " + "; ".join(errs))
                    continue
                while job["id"] in existing_ids:
                    job["id"] = uuid.uuid4().hex[:8]
                existing_ids.add(job["id"])
                existing_slugs = {j.get("report_slug") for j in jobs}
                base_slug = job["report_slug"]
                if job["report_slug"] in existing_slugs:
                    suffix = 2
                    candidate = f"{base_slug}_{job['id']}"
                    while candidate in existing_slugs:
                        candidate = f"{base_slug}_{job['id']}_{suffix}"
                        suffix += 1
                    job["report_slug"] = candidate
                job["last_status"] = "never"
                job["last_run"] = None
                jobs.append(job)
                if name_key and name_key not in by_name:
                    by_name[name_key] = len(jobs) - 1
                added += 1
        if added or updated:
            save_jobs(jobs)
        imported = added + updated
        result = {
            "ok": imported > 0 or not raw_jobs,
            "imported": imported,
            "added": added,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
            "total": len(jobs),
        }
        if not result["ok"]:
            result["error"] = "; ".join(errors) or "Nessun job importato."
        return result


def _update_job_run_state(job_id, status, run_ts=None):
    with _JOBS_LOCK:
        jobs = load_jobs()
        for job in jobs:
            if job.get("id") == job_id:
                job["last_status"] = status
                if run_ts is not None:
                    job["last_run"] = _now_iso(run_ts)
                save_jobs(jobs)
                return True
    return False


# ---------------------------------------------------------------------------
# Pianificazione (daily / weekly / cron 5 campi / manual)
# ---------------------------------------------------------------------------

def _parse_cron_field(field, min_val, max_val, allow_sunday_seven=False):
    """Converte un campo cron in set di interi (supporta *, liste, intervalli, step)."""
    text = str(field or "").strip()
    if not text:
        raise ValueError("campo vuoto")
    values = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"lista non valida in '{text}'")
        if "/" in part:
            base, _, step_text = part.partition("/")
            if not step_text.isdigit() or int(step_text) <= 0:
                raise ValueError(f"step non valido in '{part}'")
            step = int(step_text)
        else:
            base, step = part, 1
        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            left, _, right = base.partition("-")
            if not (left.isdigit() and right.isdigit()):
                raise ValueError(f"intervallo non valido in '{part}'")
            start, end = int(left), int(right)
        else:
            if not base.isdigit():
                raise ValueError(f"valore non valido in '{part}'")
            start = int(base)
            end = max_val if "/" in part else start
        if start < min_val or end > max_val or start > end:
            raise ValueError(f"valore fuori intervallo in '{part}'")
        for value in range(start, end + 1, step):
            if allow_sunday_seven and value == 7:
                values.add(0)
            else:
                values.add(value)
    if not values:
        raise ValueError(f"campo vuoto in '{text}'")
    return values


def parse_cron_expression(expr):
    """Valida e interpreta un'espressione cron standard a 5 campi.

    Campi: minuto (0-59) ora (0-23) giorno_mese (1-31) mese (1-12) giorno_settimana (0-6, 7=domenica).
    Supporta '*', numeri, liste con ',', intervalli con '-' e step '/N'.
    """
    text = " ".join(str(expr or "").strip().split())
    parts = text.split(" ") if text else []
    if len(parts) != 5:
        raise ValueError("servono 5 campi (min ora giorno mese sett)")
    minute = _parse_cron_field(parts[0], 0, 59)
    hour = _parse_cron_field(parts[1], 0, 23)
    dom = _parse_cron_field(parts[2], 1, 31)
    month = _parse_cron_field(parts[3], 1, 12)
    dow = _parse_cron_field(parts[4], 0, 7, allow_sunday_seven=True)
    return {
        "expr": text,
        "minute": minute,
        "hour": hour,
        "dom": dom,
        "month": month,
        "dow": dow,
        "dom_wildcard": parts[2].strip() == "*",
        "dow_wildcard": parts[4].strip() == "*",
    }


def normalize_cron_expression(expr):
    """Ritorna l'espressione cron normalizzata (spazi singoli) o solleva ValueError."""
    return parse_cron_expression(expr)["expr"]


def is_valid_cron_expression(expr):
    try:
        parse_cron_expression(expr)
        return True
    except ValueError:
        return False


def _cron_day_matches(parsed, day):
    dom_ok = day.day in parsed["dom"]
    dow_ok = ((day.weekday() + 1) % 7) in parsed["dow"]  # Python lun=0 -> cron dom=0
    if parsed["dom_wildcard"] and parsed["dow_wildcard"]:
        return True
    if parsed["dom_wildcard"]:
        return dow_ok
    if parsed["dow_wildcard"]:
        return dom_ok
    return dom_ok or dow_ok


def job_weekdays(job):
    schedule_type = job.get("schedule_type")
    if schedule_type == "daily":
        return set(range(7))
    if schedule_type == "weekly":
        return {WEEKDAY_INDEX[d] for d in job.get("schedule_days", []) if d in WEEKDAY_INDEX}
    return set()


def next_run_times(job, count=3, now_ts=None):
    """Prossime `count` esecuzioni pianificate (lista di 'YYYY-MM-DD HH:MM')."""
    schedule_type = job.get("schedule_type")
    now_ts = time.time() if now_ts is None else now_ts
    if schedule_type == "cron":
        try:
            parsed = parse_cron_expression(job.get("schedule_cron"))
        except ValueError:
            return []
        results = []
        base_dt = datetime.datetime.fromtimestamp(now_ts)
        start_date = base_dt.date()
        hours = sorted(parsed["hour"])
        minutes = sorted(parsed["minute"])
        for offset in range(0, 366 * 5 + 1):
            day = start_date + datetime.timedelta(days=offset)
            if day.month not in parsed["month"] or not _cron_day_matches(parsed, day):
                continue
            for hh in hours:
                if offset == 0 and hh < base_dt.hour:
                    continue
                for mm in minutes:
                    if offset == 0 and (hh < base_dt.hour or (hh == base_dt.hour and mm < base_dt.minute)):
                        continue
                    cand_ts = time.mktime((day.year, day.month, day.day, hh, mm, 0, 0, 0, -1))
                    if cand_ts > now_ts:
                        results.append(time.strftime("%Y-%m-%d %H:%M", time.localtime(cand_ts)))
                        if len(results) >= count:
                            return results
        return results
    if schedule_type not in ("daily", "weekly"):
        return []
    weekdays = job_weekdays(job)
    if not weekdays:
        return []
    try:
        hh, mm = (int(part) for part in str(job.get("schedule_time", "03:00")).split(":"))
    except (TypeError, ValueError):
        return []
    base_date = datetime.datetime.fromtimestamp(now_ts).date()
    results = []
    for offset in range(0, 400):
        day = base_date + datetime.timedelta(days=offset)
        if day.weekday() not in weekdays:
            continue
        cand_ts = time.mktime((day.year, day.month, day.day, hh, mm, 0, 0, 0, -1))
        if cand_ts > now_ts:
            results.append(time.strftime("%Y-%m-%d %H:%M", time.localtime(cand_ts)))
            if len(results) >= count:
                break
    return results


def find_due_candidate(job, window_start, now_ts, last_date=None, last_ts=None):
    """Restituisce (data, timestamp) dell'occorrenza pianificata in (window_start, now_ts]."""
    schedule_type = job.get("schedule_type")
    if schedule_type not in ("daily", "weekly", "cron") or not job.get("enabled"):
        return None
    if schedule_type == "cron":
        try:
            parsed = parse_cron_expression(job.get("schedule_cron"))
        except ValueError:
            return None
        start_dt = datetime.datetime.fromtimestamp(window_start).date()
        end_dt = datetime.datetime.fromtimestamp(now_ts).date()
        if (end_dt - start_dt).days > 62:
            start_dt = end_dt - datetime.timedelta(days=8)
        hours = sorted(parsed["hour"])
        minutes = sorted(parsed["minute"])
        best = None
        day = start_dt
        while day <= end_dt:
            if day.month in parsed["month"] and _cron_day_matches(parsed, day):
                for hh in hours:
                    for mm in minutes:
                        cand_ts = time.mktime((day.year, day.month, day.day, hh, mm, 0, 0, 0, -1))
                        if not (window_start < cand_ts <= now_ts):
                            continue
                        if last_ts is not None and cand_ts <= last_ts:
                            continue
                        if best is None or cand_ts < best[1]:
                            best = (day.strftime("%Y-%m-%d"), cand_ts)
            day += datetime.timedelta(days=1)
        return best
    weekdays = job_weekdays(job)
    if not weekdays:
        return None
    try:
        hh, mm = (int(part) for part in str(job.get("schedule_time", "03:00")).split(":"))
    except (TypeError, ValueError):
        return None
    base_date = datetime.datetime.fromtimestamp(now_ts).date()
    best = None
    for back in range(0, 8):
        day = base_date - datetime.timedelta(days=back)
        if day.weekday() not in weekdays:
            continue
        cand_ts = time.mktime((day.year, day.month, day.day, hh, mm, 0, 0, 0, -1))
        if window_start < cand_ts <= now_ts:
            date_str = day.strftime("%Y-%m-%d")
            if last_date == date_str:
                continue
            if best is None or cand_ts < best[1]:
                best = (date_str, cand_ts)
    return best


def load_scheduler_state():
    data = _read_json(get_scheduler_state_path(), {})
    if not isinstance(data, dict):
        data = {}
    jobs_state = data.get("jobs")
    if not isinstance(jobs_state, dict):
        jobs_state = {}
    return {"jobs": jobs_state}


def save_scheduler_state(state):
    _atomic_write_json(get_scheduler_state_path(), state, indent=2)


def scheduler_tick(state, window_start, now_ts=None, jobs=None):
    """Controlla i job dovuti nella finestra e avvia quelli pianificati.

    Ritorna la lista di (job_id, result). Aggiorna `state` e lo salva se cambia.
    """
    now_ts = time.time() if now_ts is None else now_ts
    if jobs is None:
        jobs = load_jobs()
    jobs_state = state.setdefault("jobs", {})
    fired = []
    changed = False
    for job in jobs:
        job_id = job.get("id")
        if not job_id:
            continue
        entry = jobs_state.get(job_id)
        last_date = entry.get("last_date") if isinstance(entry, dict) else None
        last_fired_ts = entry.get("last_fired_ts") if isinstance(entry, dict) else None
        due = find_due_candidate(job, window_start, now_ts, last_date, last_fired_ts)
        if not due:
            continue
        date_str, cand_ts = due
        result = start_job(job_id, manual=False)
        new_entry = {"last_date": date_str, "last_ts": int(now_ts)}
        if job.get("schedule_type") == "cron":
            new_entry["last_fired_ts"] = int(cand_ts)
        jobs_state[job_id] = new_entry
        changed = True
        fired.append((job_id, result))
    if changed:
        try:
            save_scheduler_state(state)
        except OSError:
            pass
    return fired


def backup_scheduler_loop(stop_event=None, poll_interval=20.0):
    """Loop scheduler interno, avviato all'avvio di service_zima."""
    window_start = time.time()
    state = load_scheduler_state()
    while True:
        if stop_event is not None and stop_event.is_set():
            break
        try:
            now_ts = time.time()
            scheduler_tick(state, window_start, now_ts)
            window_start = now_ts
        except Exception:
            pass
        if stop_event is not None:
            stop_event.wait(poll_interval)
        else:
            time.sleep(poll_interval)


# ---------------------------------------------------------------------------
# Lock atomico per job
# ---------------------------------------------------------------------------

def _sanitize_id(job_id):
    return sanitize_slug(job_id, fallback="job")


def job_lock_path(job_id, lock_dir=None):
    base = lock_dir or get_lock_dir()
    return os.path.join(base, f"zima_backup_job_{_sanitize_id(job_id)}.lock")


def _pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_lock_pid(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return int((handle.read() or "").strip().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def acquire_job_lock(job_id, lock_dir=None, pid=None):
    """Acquisisce il lock atomico del job. Ritorna (ok, lock_path)."""
    path = job_lock_path(job_id, lock_dir)
    directory = os.path.dirname(path)
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError:
        return False, path
    owner = os.getpid() if pid is None else int(pid)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(str(owner))
            with _RUNNING_LOCK:
                _RUNNING_JOBS[job_id] = path
            return True, path
        except FileExistsError:
            existing = _read_lock_pid(path)
            if existing is not None and _pid_alive(existing):
                return False, path
            # lock stale (processo non piu' attivo): rimuovi e riprova
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            except OSError:
                return False, path
        except OSError:
            return False, path
    return False, path


def release_job_lock(job_id, lock_path=None):
    path = lock_path or job_lock_path(job_id)
    try:
        os.unlink(path)
    except OSError:
        pass
    with _RUNNING_LOCK:
        if _RUNNING_JOBS.get(job_id) == path:
            _RUNNING_JOBS.pop(job_id, None)


def is_job_running(job_id, lock_dir=None):
    with _RUNNING_LOCK:
        if job_id in _RUNNING_JOBS:
            path = _RUNNING_JOBS[job_id]
            if os.path.exists(path):
                return True
            _RUNNING_JOBS.pop(job_id, None)
    path = job_lock_path(job_id, lock_dir)
    if not os.path.exists(path):
        return False
    pid = _read_lock_pid(path)
    return pid is not None and _pid_alive(pid)


def cleanup_stale_locks(lock_dir=None):
    """Rimuove i lock rimasti orfani (es. dopo un reboot del container)."""
    base = lock_dir or get_lock_dir()
    removed = []
    try:
        names = os.listdir(base)
    except OSError:
        return removed
    for name in names:
        if not name.startswith("zima_backup_job_") or not name.endswith(".lock"):
            continue
        path = os.path.join(base, name)
        pid = _read_lock_pid(path)
        if pid is None or not _pid_alive(pid):
            try:
                os.unlink(path)
                removed.append(path)
            except OSError:
                pass
    return removed


# ---------------------------------------------------------------------------
# Preflight, comandi e dump database
# ---------------------------------------------------------------------------

def _existing_ancestor(path):
    current = path
    parent = os.path.dirname(current)
    while current and not os.path.exists(current) and parent and parent != current:
        current = parent
        parent = os.path.dirname(current)
    return current


def preflight_job(job, safe_path_fn=None, network_path_fn=None,
                  disk_mounted_fn=None, isdir_fn=None):
    """Verifica sicurezza mount e percorsi prima di eseguire il job.

    Ritorna una lista di errori (vuota se il job puo' partire).
    """
    safe = safe_path_fn or storage.is_safe_path
    network = network_path_fn or storage.is_network_path
    mounted = disk_mounted_fn or storage.is_disk_mounted
    isdir = isdir_fn or os.path.isdir
    errors = []
    src = job.get("source_path") or ""
    dst = dest_path(job)
    dest_disk = job.get("dest_disk") or ""
    if not safe(src, require_destructive=False):
        errors.append("Percorso origine non valido o non su un volume montato.")
    elif not mounted(src):
        errors.append("Disco origine non montato o non visibile.")
    elif not isdir(src):
        errors.append("Cartella origine assente.")
    if not safe(dest_disk, require_destructive=False):
        errors.append("Percorso destinazione non valido o non su un volume montato.")
    elif not mounted(dest_disk):
        errors.append("Disco destinazione non montato o non visibile.")
    else:
        # La destinazione puo' non esistere ancora (sottocartelle da creare):
        # verifica il percorso esistente piu' vicino, senza uscire dal disco scelto.
        check_path = _existing_ancestor(dst)
        if not safe(check_path, require_destructive=False):
            errors.append("Percorso destinazione non valido o non su un volume montato.")
        else:
            mount = storage.get_disk_mount(check_path)
            if mount and not mounted(mount):
                errors.append("Disco destinazione non montato o non visibile.")
    if job.get("mode") == "move" and (network(src) or network(dst)):
        errors.append("Modalita' SPOSTA bloccata quando origine o destinazione sono volumi di rete.")
    if job.get("mode") == "sync" and network(dst):
        errors.append("Modalita' SINCRONIZZA (--delete) bloccata su volumi di rete.")
    db = job.get("pre_backup_db") or {}
    if db.get("enabled"):
        try:
            db_dir = resolve_db_dir(job)
        except ValueError:
            db_dir = ""
        if not db_dir:
            errors.append("Cartella dump database non valida.")
        else:
            check_db = _existing_ancestor(db_dir)
            if not safe(check_db, require_destructive=False):
                errors.append("Cartella dump database non valida o non su un volume montato.")
            db_disk = storage.get_disk_mount(check_db) or ""
            if db_disk and not mounted(db_disk):
                errors.append("Disco dump database non montato o non visibile.")
            if not CONTAINER_RE.match(str(db.get("container_name") or "")):
                errors.append("Nome container database non valido.")
            if not DB_USER_RE.match(str(db.get("db_user") or "")):
                errors.append("Utente database non valido.")
    return errors


def build_rsync_command(job, src=None, dst=None):
    """Costruisce l'argv di rsync per il job (esclusioni e progresso inclusi)."""
    mode = job.get("mode") if job.get("mode") in MODE_OPTS else "backup"
    src = (job.get("source_path") if src is None else src) or ""
    dst = dest_path(job) if dst is None else dst
    argv = ["rsync"] + list(MODE_OPTS[mode])
    for pattern in job.get("exclude_patterns") or []:
        text = str(pattern or "").strip()
        if text:
            argv.append("--exclude=" + text)
    argv.append("--info=progress2")
    argv.append(src.rstrip("/") + "/")
    argv.append(dst.rstrip("/") + "/")
    return argv


def db_dump_filename(job, now_ts=None):
    date_text = time.strftime("%Y-%m-%d", time.localtime(now_ts if now_ts is not None else time.time()))
    return f"{sanitize_slug(job.get('report_slug') or 'db', 'db')}_db_{date_text}.sql.gz"


def build_db_dump_script(job, db_file):
    """Script shell con pipefail: docker exec pg_dumpall | gzip > file.sql.gz."""
    db = job.get("pre_backup_db") or {}
    container = shlex.quote(str(db.get("container_name") or ""))
    user = shlex.quote(str(db.get("db_user") or "postgres"))
    target = shlex.quote(str(db_file))
    tmp = shlex.quote(str(db_file) + ".tmp")
    return (
        "set -o pipefail; "
        f"docker exec {container} pg_dumpall --clean --if-exists --username={user} "
        f"| gzip > {tmp} && mv {tmp} {target} "
        f"|| {{ rm -f {tmp}; exit 1; }}"
    )


def _nsenter_available():
    return os.name != "nt" and bool(shutil.which("nsenter")) and os.path.isdir("/proc/1/ns")


def build_db_dump_argv(script):
    """Esegue lo script nel contesto host (docker CLI disponibile) se possibile."""
    if _nsenter_available():
        return ["nsenter", "-t", "1", "-m", "-u", "-n", "-i", "bash", "-c", script]
    return ["bash", "-c", script]


def cleanup_old_db_dumps(db_dir, report_slug, retention_days, now_ts=None):
    """Rimuove i dump del job piu' vecchi di retention_days. Ritorna lista rimossi."""
    removed = []
    try:
        retention_days = int(retention_days)
    except (TypeError, ValueError):
        retention_days = DEFAULT_DB_RETENTION_DAYS
    if retention_days < 1:
        retention_days = 1
    cutoff = (time.time() if now_ts is None else now_ts) - retention_days * 86400
    prefix = f"{sanitize_slug(report_slug or 'db', 'db')}_db_"
    try:
        names = os.listdir(db_dir)
    except OSError:
        return removed
    for name in names:
        if not name.startswith(prefix) or not name.endswith(".sql.gz"):
            continue
        path = os.path.join(db_dir, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.unlink(path)
                removed.append(path)
        except OSError:
            continue
    return removed


# ---------------------------------------------------------------------------
# Esecuzione job
# ---------------------------------------------------------------------------

def _append_report(report_path, lines):
    directory = os.path.dirname(report_path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(report_path, "a", encoding="utf-8") as handle:
        for line in lines:
            handle.write(str(line).rstrip("\n") + "\n")
        handle.flush()


def _register_running_process(job_id, proc):
    if not job_id or proc is None:
        return
    with _PROCESS_LOCK:
        _RUNNING_PROCESSES[job_id] = proc


def _unregister_running_process(job_id, proc):
    if not job_id:
        return
    with _PROCESS_LOCK:
        if _RUNNING_PROCESSES.get(job_id) is proc:
            _RUNNING_PROCESSES.pop(job_id, None)


def _clear_stop_request(job_id):
    with _PROCESS_LOCK:
        _STOP_REQUESTS.discard(job_id)


def _is_stop_requested(job_id):
    with _PROCESS_LOCK:
        return job_id in _STOP_REQUESTS


def _signal_running_process(proc, force=False):
    if proc is None or proc.poll() is not None:
        return
    sig = signal.SIGKILL if force else signal.SIGTERM
    if os.name != "nt":
        try:
            os.killpg(os.getpgid(proc.pid), sig)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        if force:
            proc.kill()
        else:
            proc.terminate()
    except OSError:
        pass


def _is_progress_or_start(line):
    stripped = str(line or "").strip()
    return (not stripped) or stripped.startswith("START ") or bool(PROGRESS_LINE_RE.match(stripped))


def _run_streaming(argv, progress_path=None, max_tail_lines=20, job_id=None):
    """Esegue un processo in nuova sessione, scrivendo l'output su progress_path.

    Ritorna (returncode, ultime_righe_non_progresso).
    """
    tail = deque(maxlen=max_tail_lines)
    buffer_lines = deque(maxlen=400)
    tail_buf = ""
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        start_new_session=(os.name != "nt"),
    )
    _register_running_process(job_id, proc)
    pf = None
    try:
        if progress_path:
            pf = open(progress_path, "ab")
        stdout = proc.stdout
        while True:
            chunk = stdout.read(4096) if stdout is not None else b""
            if not chunk:
                break
            if pf is not None:
                pf.write(chunk)
                pf.flush()
            text = chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else str(chunk)
            parts = re.split(r"[\r\n]+", tail_buf + text)
            tail_buf = parts.pop() if parts else ""
            for part in parts:
                if not _is_progress_or_start(part):
                    buffer_lines.append(part.rstrip())
        if tail_buf and not _is_progress_or_start(tail_buf):
            buffer_lines.append(tail_buf.rstrip())
        rc = proc.wait()
    finally:
        if pf is not None:
            try:
                pf.close()
            except OSError:
                pass
        _unregister_running_process(job_id, proc)
    for line in list(buffer_lines)[-max_tail_lines:]:
        if line.strip():
            tail.append(line)
    return rc, list(tail)


def _remove_empty_dirs(root):
    """Rimuove le cartelle vuote sotto root (per la modalita' SPOSTA)."""
    if not root or not os.path.isdir(root):
        return
    for current, dirs, files in os.walk(root, topdown=False):
        if os.path.realpath(current) == os.path.realpath(root):
            continue
        try:
            if not os.listdir(current):
                os.rmdir(current)
        except OSError:
            pass


def _write_progress_start(progress_path, op_label, src, dst):
    directory = os.path.dirname(progress_path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(progress_path, "w", encoding="utf-8") as handle:
        handle.write(f"START {op_label} {src} {dst}\n")
        handle.flush()


def run_job_worker(job, lock_path=None):
    """Esegue il job in background: pre-backup DB (opzionale) + rsync + report."""
    job_id = job.get("id") or ""
    slug = sanitize_slug(job.get("report_slug") or "backup", "backup")
    mode = job.get("mode") if job.get("mode") in MODE_OPTS else "backup"
    op_label = MODE_LABELS[mode]
    src = job.get("source_path") or ""
    dst = dest_path(job)
    started_ts = time.time()
    try:
        try:
            rep_dir = get_report_dir()
            os.makedirs(rep_dir, exist_ok=True)
        except OSError as exc:
            _update_job_run_state(job_id, "error", started_ts)
            return False
        report_path = os.path.join(rep_dir, f"report_{slug}.txt")
        progress_path = os.path.join(rep_dir, f"report_{slug}.progress")

        errors = preflight_job(job)
        _append_report(report_path, [
            "=========================================",
            f"INIZIO {op_label} ({slug}): {_report_date(started_ts)}",
        ])
        if errors:
            detail = " ".join(errors)
            esito = "ESITO: DISCO NON MONTATO O CARTELLA ASSENTE" if any(
                "montato" in e.lower() or "assente" in e.lower() or "non valido" in e.lower() for e in errors
            ) else "ESITO: ERRORE DURANTE L OPERAZIONE"
            _append_report(report_path, [
                f"Dettaglio: {detail}",
                f"{esito} ({_report_date()})",
            ])
            _update_job_run_state(job_id, "error", started_ts)
            return False
        if _is_stop_requested(job_id):
            _update_job_run_state(job_id, "stopped", started_ts)
            return False

        try:
            os.makedirs(dst, exist_ok=True)
        except OSError as exc:
            _append_report(report_path, [
                f"Errore creazione destinazione: {exc}",
                f"ESITO: ERRORE DURANTE L OPERAZIONE ({_report_date()})",
            ])
            _update_job_run_state(job_id, "error", started_ts)
            return False
        if _is_stop_requested(job_id):
            _update_job_run_state(job_id, "stopped", started_ts)
            return False

        _write_progress_start(progress_path, op_label, src, dst)

        db = job.get("pre_backup_db") or {}
        if db.get("enabled"):
            try:
                db_dir = resolve_db_dir(job)
                os.makedirs(db_dir, exist_ok=True)
                removed = cleanup_old_db_dumps(db_dir, slug, db.get("retention_days", DEFAULT_DB_RETENTION_DAYS), started_ts)
                db_file = os.path.join(db_dir, db_dump_filename(job, started_ts))
                script = build_db_dump_script(job, db_file)
                rc_db, tail_db = _run_streaming(build_db_dump_argv(script), progress_path=None, job_id=job_id)
                if _is_stop_requested(job_id):
                    _update_job_run_state(job_id, "stopped", started_ts)
                    return False
                if rc_db != 0:
                    lines = [f"Pre-backup database FALLITO (codice {rc_db})."] + tail_db
                    lines.append(f"ESITO: ERRORE DURANTE L OPERAZIONE ({_report_date()})")
                    _append_report(report_path, lines)
                    _update_job_run_state(job_id, "error", started_ts)
                    return False
                info = [f"Pre-backup database completato: {db_file}"]
                if removed:
                    info.append(f"Dump vecchi rimossi: {len(removed)}")
                _append_report(report_path, info)
            except Exception as exc:
                if _is_stop_requested(job_id):
                    _update_job_run_state(job_id, "stopped", started_ts)
                    return False
                _append_report(report_path, [
                    f"Pre-backup database FALLITO: {exc}",
                    f"ESITO: ERRORE DURANTE L OPERAZIONE ({_report_date()})",
                ])
                _update_job_run_state(job_id, "error", started_ts)
                return False
        if _is_stop_requested(job_id):
            _update_job_run_state(job_id, "stopped", started_ts)
            return False

        argv = build_rsync_command(job, src, dst)
        rc, tail_lines = _run_streaming(argv, progress_path=progress_path, max_tail_lines=20, job_id=job_id)
        if _is_stop_requested(job_id):
            _update_job_run_state(job_id, "stopped", started_ts)
            return False
        if tail_lines:
            _append_report(report_path, tail_lines)
        if rc == 0:
            if mode == "move":
                try:
                    _remove_empty_dirs(src)
                except Exception:
                    pass
            _append_report(report_path, [f"ESITO: COMPLETATO CON SUCCESSO ({_report_date()})"])
            _update_job_run_state(job_id, "ok", started_ts)
            return True
        _append_report(report_path, [f"ESITO: ERRORE DURANTE L OPERAZIONE ({_report_date()})"])
        _update_job_run_state(job_id, "error", started_ts)
        return False
    except Exception as exc:
        try:
            rep_dir = get_report_dir()
            report_path = os.path.join(rep_dir, f"report_{slug}.txt")
            _append_report(report_path, [
                f"Errore imprevisto: {exc}",
                f"ESITO: ERRORE DURANTE L OPERAZIONE ({_report_date()})",
            ])
        except Exception:
            pass
        try:
            _update_job_run_state(job_id, "error", started_ts)
        except Exception:
            pass
        return False
    finally:
        _clear_stop_request(job_id)
        if lock_path:
            release_job_lock(job_id, lock_path)


def start_job(job_id, manual=False):
    """Avvia il job in background (thread daemon). Nessun timeout."""
    job = get_job(job_id)
    if not job:
        return {"ok": False, "error": "Job non trovato."}
    if not manual and not job.get("enabled"):
        return {"ok": False, "error": "Job disattivato."}
    ok, lock_path = acquire_job_lock(job_id)
    if not ok:
        return {"ok": False, "busy": True, "error": "Backup gia' in esecuzione per questo job."}
    _clear_stop_request(job_id)
    _update_job_run_state(job_id, "running", time.time())
    try:
        thread = threading.Thread(target=run_job_worker, args=(job, lock_path), daemon=True)
        thread.start()
    except Exception as exc:
        release_job_lock(job_id, lock_path)
        _update_job_run_state(job_id, "error", time.time())
        return {"ok": False, "error": f"Impossibile avviare il thread: {exc}"}
    return {"ok": True, "job_id": job_id, "status": "running"}


def stop_job(job_id):
    """Interrompe il job in esecuzione: SIGTERM, poi SIGKILL dopo 3 secondi."""
    job_id = str(job_id or "").strip()
    if not job_id:
        return {"ok": False, "error": "Job non valido."}
    with _PROCESS_LOCK:
        proc = _RUNNING_PROCESSES.get(job_id)
        active_proc = proc if (proc is not None and proc.poll() is None) else None
        if active_proc is not None:
            _STOP_REQUESTS.add(job_id)
    if active_proc is None:
        if not is_job_running(job_id):
            return {"ok": False, "error": "Nessun backup in esecuzione per questo job."}
        with _PROCESS_LOCK:
            _STOP_REQUESTS.add(job_id)
    else:
        _signal_running_process(active_proc, force=False)
        deadline = time.monotonic() + 3.0
        while active_proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if active_proc.poll() is None:
            _signal_running_process(active_proc, force=True)
            try:
                active_proc.wait(timeout=1.0)
            except Exception:
                pass
    job = get_job(job_id)
    if job:
        slug = sanitize_slug(job.get("report_slug") or "backup", "backup")
        try:
            rep_dir = get_report_dir()
            os.makedirs(rep_dir, exist_ok=True)
            report_path = os.path.join(rep_dir, f"report_{slug}.txt")
            _append_report(report_path, [f"ESITO: INTERROTTO DALL'UTENTE ({_report_date()})"])
        except OSError:
            pass
    _update_job_run_state(job_id, "stopped")
    release_job_lock(job_id)
    return {"ok": True, "job_id": job_id, "status": "stopped"}


# ---------------------------------------------------------------------------
# Riepilogo report e viste API
# ---------------------------------------------------------------------------

_REPORT_START_PREFIXES = ("INIZIO BACKUP", "INIZIO SINCRONIZZA", "INIZIO SPOSTA")
_REPORT_TOTAL_SIZE_RE = re.compile(r"^\s*Total file size:\s*(.+?)\s*$", re.I)
_REPORT_TRANSF_FILES_RE = re.compile(r"^\s*Number of regular files transferred:\s*(.+?)\s*$", re.I)
_REPORT_FILES_RE = re.compile(r"^\s*Number of files:\s*([^\(]+?)(?:\s*\(.*)?\s*$", re.I)
_REPORT_TRANSF_SIZE_RE = re.compile(r"^\s*Total transferred file size:\s*(.+?)\s*$", re.I)
_REPORT_SPEED_RE = re.compile(r"([\d.,]+\s*[kKMGTP]?B/s)")
_REPORT_PROGRESS_TAIL_RE = re.compile(r"^\s*[\d.,]+\s*[kKMGTP]?B?\s+\d+%\s+([\d.,]+\s*[kKMGTP]?B/s)\s+(\d+:\d+:\d+)")


def _empty_report_summary():
    return {
        "available": False,
        "status": "unknown",
        "started_at": "",
        "outcome": "",
        "finished_at": "",
        "total_size": "",
        "transferred_files": "",
        "transferred_size": "",
        "speed": "",
        "eta": "",
    }


def parse_progress_speed(text):
    """Estrae (velocità, eta) dall'ultima riga di progresso rsync nel testo."""
    speed = eta = ""
    for part in str(text or "").replace("\r", "\n").splitlines():
        match = _REPORT_PROGRESS_TAIL_RE.match(part.strip())
        if match:
            speed, eta = match.group(1), match.group(2)
    return speed, eta


def summarize_report_text(text):
    """Estrae il riepilogo sintetico dell'ultimo blocco di report_<slug>.txt."""
    result = _empty_report_summary()
    lines = [line.rstrip() for line in str(text or "").replace("\r", "\n").splitlines() if line.strip()]
    if not lines:
        return result
    result["available"] = True
    start_idx = None
    for idx, line in enumerate(lines):
        if line.strip().upper().startswith(_REPORT_START_PREFIXES):
            start_idx = idx
    block = lines[start_idx:] if start_idx is not None else lines
    if start_idx is not None:
        result["started_at"] = re.sub(
            r"^INIZIO\s+[A-Za-z]+\s*\([^)]*\):\s*", "", block[0].strip(), flags=re.I
        ).strip()
    outcome_found = False
    for line in block:
        stripped = line.strip()
        upper = stripped.upper()
        if upper.startswith("ESITO:"):
            outcome_found = True
            result["outcome"] = stripped
            match = re.search(r"\(([^()]*)\)\s*$", stripped)
            if match:
                result["finished_at"] = match.group(1).strip()
            if "SUCCESSO" in upper:
                result["status"] = "ok"
            elif "INTERROTT" in upper:
                result["status"] = "stopped"
            elif "ERRORE" in upper or "NON MONTAT" in upper:
                result["status"] = "error"
            else:
                result["status"] = "unknown"
        match = _REPORT_TOTAL_SIZE_RE.match(stripped)
        if match:
            result["total_size"] = match.group(1).strip()
        match = _REPORT_TRANSF_FILES_RE.match(stripped)
        if match:
            result["transferred_files"] = match.group(1).strip()
        else:
            match = _REPORT_FILES_RE.match(stripped)
            if match and not result["transferred_files"]:
                result["transferred_files"] = match.group(1).strip()
        match = _REPORT_TRANSF_SIZE_RE.match(stripped)
        if match:
            result["transferred_size"] = match.group(1).strip()
        speeds = _REPORT_SPEED_RE.findall(stripped)
        if speeds:
            result["speed"] = speeds[-1]
    if not outcome_found and start_idx is not None:
        result["status"] = "running"
    return result


def summarize_report(slug, report_dir=None):
    """Riepilogo dell'ultimo report del job (testo + eventuale velocita' dal .progress)."""
    directory = report_dir or get_report_dir()
    safe_slug = sanitize_slug(slug or "backup", "backup")
    file_name = f"report_{safe_slug}.txt"
    report_path = os.path.join(directory, file_name)
    result = _empty_report_summary()
    result["file"] = file_name
    try:
        size = os.path.getsize(report_path)
        with open(report_path, "rb") as handle:
            if size > 65536:
                handle.seek(size - 65536)
                raw = handle.read().decode("utf-8", "replace")
                if "\n" in raw:
                    raw = raw.split("\n", 1)[1]
            else:
                raw = handle.read().decode("utf-8", "replace")
        result = summarize_report_text(raw)
        result["file"] = file_name
    except OSError:
        return result
    progress_path = os.path.join(directory, f"report_{safe_slug}.progress")
    try:
        psize = os.path.getsize(progress_path)
        with open(progress_path, "rb") as handle:
            if psize > 8192:
                handle.seek(psize - 8192)
            ptext = handle.read().decode("utf-8", "replace")
        speed, eta = parse_progress_speed(ptext)
        if speed and not result.get("speed"):
            result["speed"] = speed
        if eta and not result.get("eta"):
            result["eta"] = eta
    except OSError:
        pass
    return result


def job_public_view(job, report_status_fn=None):
    item = dict(job)
    item["dest_path"] = dest_path(job)
    item["next_runs"] = next_run_times(job, 3)
    running = is_job_running(job["id"])
    item["running"] = running
    live_status = None
    if callable(report_status_fn):
        try:
            rep_dir = get_report_dir()
            report_path = os.path.join(rep_dir, f"report_{item['report_slug']}.txt")
            if os.path.isfile(report_path):
                live_status = report_status_fn(report_path)
        except Exception:
            live_status = None
    item["live_status"] = live_status
    try:
        item["report_file"] = f"report_{item['report_slug']}.txt"
        item["report_summary"] = summarize_report(item["report_slug"])
    except Exception:
        item["report_file"] = f"report_{item.get('report_slug', '')}.txt"
        item["report_summary"] = _empty_report_summary()
    if running or live_status == "running":
        item["status"] = "running"
    elif live_status in ("ok", "error", "stopped"):
        item["status"] = live_status
    else:
        status = item.get("last_status") or "never"
        # Un job rimasto "running" dopo un riavvio/crash non deve restare
        # bloccato in corso: senza lock attivo viene considerato interrotto.
        if status == "running":
            status = "error"
        item["status"] = status
    return item


def list_jobs_view(report_status_fn=None):
    return [job_public_view(job, report_status_fn) for job in load_jobs()]


def folder_stats(path, max_files=FOLDER_STATS_MAX_FILES, max_seconds=FOLDER_STATS_MAX_SECONDS,
                 safe_path_fn=None):
    """Stima rapida di file e dimensione della cartella selezionata.

    Si ferma dopo max_files o max_seconds: in quel caso exact=False.
    """
    started = time.monotonic()
    safe = safe_path_fn or storage.is_safe_path
    raw = str(path or "").strip()
    if not raw or not os.path.isabs(raw):
        return {"ok": False, "error": "Percorso non valido."}
    if not safe(raw, require_destructive=False):
        return {"ok": False, "error": "Percorso non consentito o non raggiungibile."}
    target = os.path.realpath(raw)
    if not os.path.isdir(target):
        return {"ok": False, "error": "La cartella selezionata non esiste o non e' accessibile."}
    files = 0
    size = 0
    exact = True
    stack = [target]
    try:
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        if files >= max_files or (time.monotonic() - started) >= max_seconds:
                            exact = False
                            break
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                files += 1
                                size += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
            except OSError:
                continue
            if not exact:
                break
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "path": target,
        "files": files,
        "size": size,
        "exact": exact,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }
