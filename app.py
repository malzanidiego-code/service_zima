#!/usr/bin/env python3
import re
import glob
import base64, hashlib, hmac
import http.server
import json
import math
import mimetypes
import http.client
import os
import posixpath
import shlex
import sqlite3
import shutil
import socketserver
import socket
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import Request, urlopen

# Moduli della nuova architettura: storage dinamico e manutenzione.
import sys

import storage
import maintenance
import backup_manager


def _env_int(name, default):
    """Legge una variabile d'ambiente intera con fallback sicuro."""
    try:
        value = int(str(os.environ.get(name, "") or "").strip())
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


# Percorsi relativi alla cartella dell'app: nel container /app e' il bind mount di
# /DATA/AppData/service_zima, quindi il comportamento in produzione non cambia e
# l'app funziona anche avviata da una cartella pulita su una macchina nuova.
APP_DIR = os.path.dirname(os.path.abspath(__file__))
NIGHTLY_DIR = APP_DIR
STATE_DIR = os.path.join(APP_DIR, "stato")
HOME_ICON_DIR = os.path.join(STATE_DIR, "icons")
ICON_DIR = os.path.join(APP_DIR, "icone")
INTEGRATO_CACHE_DIR = os.path.join(APP_DIR, "integrato_cache")
APP_DATA_DIRS = (STATE_DIR, HOME_ICON_DIR, ICON_DIR, INTEGRATO_CACHE_DIR)


def ensure_app_directories():
    """Crea automaticamente le cartelle dati necessarie al primo avvio."""
    created = []
    for directory in APP_DATA_DIRS:
        try:
            os.makedirs(directory, exist_ok=True)
            created.append(directory)
        except OSError as exc:
            print(f"ATTENZIONE: impossibile creare la cartella {directory}: {exc}", flush=True)
    return created


ensure_app_directories()

PORT = _env_int("PORT", 8095)
APP_VERSION = "1.5.5"
MAX_POST_BYTES = 5 * 1024 * 1024
PANEL_USER = os.environ.get("PANEL_USER", "admin")
PANEL_PASS = os.environ.get("PANEL_PASS", "")
WUD_URL = os.environ.get("WUD_URL", "").rstrip("/")
WUD_USER = os.environ.get("WUD_USER", "admin")
WUD_PASS = os.environ.get("WUD_PASS", "")
HOME_ICON_URL_PREFIX = "/api/home/icon/"
HOME_LINKS_FILE = os.path.join(STATE_DIR, "home_links.json")
GLANCES_GPU_API_URL = os.environ.get("GLANCES_GPU_API_URL", os.environ.get("GLANCES_URL", "http://127.0.0.1:61208") + "/api/5/gpu")
GLANCES_DISKIO_API_URL = os.environ.get("GLANCES_DISKIO_API_URL", os.environ.get("GLANCES_URL", "http://127.0.0.1:61208") + "/api/4/diskio")
# Percorsi e dispositivi derivati dai mount correnti: nessun nome disco fisso.
REPORT_RUNNING_STALE_SECONDS = 600
REPORT_RUNNING_MAX_AGE_NO_PROGRESS = 12 * 3600


def _last_mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def report_status(path):
    """Esito dell'ultima esecuzione, leggendo solo la coda del report.

    Ritorna: ok | error | running | unknown.
    Un "running" senza segnali di vita (progress o report non aggiornati)
    viene declassato a unknown: evita stati "in corso" per sempre.
    """
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - 65536))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return "unknown"
    status = "unknown"
    for line in tail.splitlines():
        up = line.strip().upper()
        if up.startswith(("INIZIO BACKUP", "INIZIO SINCRONIZZA", "INIZIO SPOSTA")):
            status = "running"
        elif up.startswith("ESITO:"):
            if "SUCCESSO" in up:
                status = "ok"
            elif "INTERROTT" in up:
                status = "stopped"
            elif "ERRORE" in up or "NON MONTAT" in up:
                status = "error"
            else:
                status = "unknown"
    if status == "running":
        progress = path[:-4] + ".progress" if path.endswith(".txt") else path + ".progress"
        progress_mtime = _last_mtime(progress)
        if progress_mtime is not None:
            stale = time.time() - progress_mtime > REPORT_RUNNING_STALE_SECONDS
        else:
            # Script vecchi senza .progress: soglia molto più ampia.
            stale = time.time() - (_last_mtime(path) or 0) > REPORT_RUNNING_MAX_AGE_NO_PROGRESS
        if stale:
            return "unknown"
    return status


def any_report_running():
    """True se almeno un report di backup risulta in corso (stato running)."""
    try:
        rep_dir = storage.get_report_dir()
        names = [f for f in os.listdir(rep_dir) if f.endswith(".txt")]
    except OSError:
        return False
    return any(report_status(os.path.join(rep_dir, name)) == "running" for name in names)


def _status_has_error():
    """True se l'ultima operazione rilevante e' finita in errore."""
    with power_lock:
        if power_state.get("error"):
            return True
    with duplicate_lock:
        if str(duplicate_state.get("progress", "")).startswith("Errore"):
            return True
    try:
        history = get_nightly_history()
        if history and history[0].get("status") == "error":
            return True
    except Exception:
        pass
    try:
        rep_dir = storage.get_report_dir()
        names = [f for f in os.listdir(rep_dir) if f.endswith(".txt")]
        if any(report_status(os.path.join(rep_dir, name)) == "error" for name in names):
            return True
    except OSError:
        pass
    return False


CPU_PROFILES = {
    "eco": {
        "max_perf_pct": "100",
        "no_turbo": "1",
        "epp": "power",
        "pl1": "10000000",
        "pl2": "15000000",
        "label": "Turbo OFF · 10W / 15W",
    },
    "balance": {
        "max_perf_pct": "70",
        "no_turbo": "0",
        "epp": "balance_power",
        "pl1": "15000000",
        "pl2": "25000000",
        "label": "Turbo 70% · 15W / 25W",
    },
    "performance": {
        "max_perf_pct": "80",
        "no_turbo": "0",
        "epp": "performance",
        "pl1": "25000000",
        "pl2": "35000000",
        "label": "Turbo 80% · 25W / 35W",
    },
}

power_lock = threading.Lock()
power_state = {"running": False, "progress": "", "error": "", "action": ""}

duplicate_lock = threading.Lock()
duplicate_process_lock = threading.Lock()
duplicate_process = None
duplicate_cancel_event = threading.Event()
duplicate_state = {
    "running": False,
    "task": "",
    "progress": "",
    "results": [],
    "mode": "sha256",
    "engine": "integrated",
    "scope": "compare",
    "files_a": 0,
    "files_b": 0,
    "matched_a": 0,
    "matched_b": 0,
    "errors": 0,
    "path_a": "",
    "path_b": "",
    "duration_seconds": None,
    "cache_hits": 0,
    "hashes_calculated": 0,
}

# Scansione notturna sequenziale dei soli volumi locali associati a un device fisico.
nightly_lock = threading.Lock()
nightly_cancel_event = threading.Event()


def _migrate_legacy_state_files():
    """Sposta una tantum i JSON di stato dalla radice dell'app alla cartella stato/."""
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
    except OSError:
        return
    for name in ("nightly_scan.json", "nightly_scan_history.json", "nightly_scan_state.json", "home_links.json"):
        old_path = os.path.join(NIGHTLY_DIR, name)
        new_path = os.path.join(STATE_DIR, name)
        if os.path.isfile(old_path) and not os.path.exists(new_path):
            try:
                shutil.move(old_path, new_path)
            except OSError:
                pass


_migrate_legacy_state_files()
NIGHTLY_CONFIG = os.path.join(STATE_DIR, "nightly_scan.json")
NIGHTLY_HISTORY = os.path.join(STATE_DIR, "nightly_scan_history.json")
NIGHTLY_SCHEDULE_STATE = os.path.join(STATE_DIR, "nightly_scan_state.json")
NIGHTLY_HISTORY_RUNS = 10
NIGHTLY_RESULTS_PER_DISK = 30
# Cartelle escluse dalle scansioni automatiche di /DATA: layer Docker effimeri,
# seconda vista dei dischi esterni e backup dell'app stessa.
NIGHTLY_DEFAULT_EXCLUDES = [
    "/DATA/.docker/overlay2",
    "/DATA/.media",
    "/DATA/AppData/service_zima/backup",
]


def _excludes_for_root(root, candidates):
    """Tiene solo le esclusioni che stanno dentro root (root stesso mai escluso)."""
    root_real = os.path.realpath(root)
    base = root_real.rstrip(os.sep) + os.sep
    picked = []
    for item in candidates or []:
        path = os.path.realpath(str(item))
        if path != root_real and (root_real == os.sep or path.startswith(base)) and path not in picked:
            picked.append(path)
    return picked
NIGHTLY_STATUS_LABELS = {"completed": "completata", "cancelled": "annullata", "error": "errore", "running": "in corso", "skipped": "saltato"}
nightly_state = {"running": False, "progress": "In attesa", "current": "", "completed": 0, "total": 0, "sub_pct": 0, "sub_label": "", "last_run": None, "history": []}
_nightly_history_lock = threading.Lock()
_nightly_history_cache = None


def _atomic_write_json(path, data, indent=2):
    """Scrittura atomica di un file JSON (file temporaneo nella stessa cartella + replace)."""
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


def _nightly_read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return default


def _trim_nightly_run(run):
    """Limita i gruppi salvati per disco e scarta voci non valide."""
    if not isinstance(run, dict):
        return None
    disks = []
    for disk in run.get("disks") or []:
        if not isinstance(disk, dict):
            continue
        item = dict(disk)
        results = item.get("results")
        if isinstance(results, list) and len(results) > NIGHTLY_RESULTS_PER_DISK:
            item["results"] = results[:NIGHTLY_RESULTS_PER_DISK]
        disks.append(item)
    trimmed = dict(run)
    trimmed["disks"] = disks
    return trimmed


def _nightly_history_summary(run):
    """Versione leggera di una esecuzione, senza i risultati completi (per il polling UI)."""
    if not isinstance(run, dict):
        return None
    disks = []
    for disk in run.get("disks") or []:
        if not isinstance(disk, dict):
            continue
        disks.append({key: disk[key] for key in ("path", "mount_path", "label", "status", "reason", "duplicate_groups", "duplicate_files", "duration_seconds") if key in disk})
    return {
        "started": run.get("started"),
        "finished": run.get("finished"),
        "status": run.get("status"),
        "error": run.get("error"),
        "history_error": run.get("history_error"),
        "disks": disks,
    }


def get_nightly_history():
    """Storico in memoria (caricato una sola volta dal file e compattato se necessario)."""
    global _nightly_history_cache
    with _nightly_history_lock:
        if _nightly_history_cache is not None:
            return list(_nightly_history_cache)
        raw = _nightly_read_json(NIGHTLY_HISTORY, [])
        if not isinstance(raw, list):
            raw = []
        history = []
        changed = False
        for run in raw:
            trimmed = _trim_nightly_run(run)
            if trimmed is None:
                changed = True
                continue
            if trimmed != run:
                changed = True
            history.append(trimmed)
        history = history[:NIGHTLY_HISTORY_RUNS]
        if len(history) != len(raw):
            changed = True
        _nightly_history_cache = history
        if changed and raw:
            try:
                _atomic_write_json(NIGHTLY_HISTORY, history)
            except OSError:
                pass
        return list(history)


def _save_nightly_history(history):
    global _nightly_history_cache
    trimmed = []
    for run in history or []:
        item = _trim_nightly_run(run)
        if item is not None:
            trimmed.append(item)
    trimmed = trimmed[:NIGHTLY_HISTORY_RUNS]
    with _nightly_history_lock:
        _atomic_write_json(NIGHTLY_HISTORY, trimmed)
        _nightly_history_cache = trimmed
    return trimmed


def get_nightly_config():
    cfg = _nightly_read_json(NIGHTLY_CONFIG, {})
    if not isinstance(cfg, dict):
        cfg = {}
    scan_time = str(cfg.get("time", "02:00"))
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", scan_time):
        scan_time = "02:00"
    raw_excludes = cfg.get("exclude_paths", [])
    excludes = []
    if isinstance(raw_excludes, list):
        for item in raw_excludes[:100]:
            if isinstance(item, str) and item.strip().startswith("/"):
                excludes.append(item.strip())
    return {"enabled": bool(cfg.get("enabled", False)), "time": scan_time, "exclude_paths": excludes}


def save_nightly_config(enabled, scan_time, exclude_paths=None):
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(scan_time)):
        return {"ok": False, "error": "Orario non valido. Usa HH:MM."}
    if exclude_paths is None:
        excludes = get_nightly_config()["exclude_paths"]
    else:
        excludes = [str(item).strip() for item in exclude_paths if str(item).strip().startswith("/")]
    try:
        _atomic_write_json(NIGHTLY_CONFIG, {"enabled": bool(enabled), "time": scan_time, "exclude_paths": excludes}, indent=2)
    except OSError as exc:
        return {"ok": False, "error": f"Impossibile salvare la pianificazione: {exc}"}
    return {"ok": True, "config": get_nightly_config()}


def discover_nightly_physical_roots():
    """Restituisce /DATA e i mount locali/USB distinti, evitando i bind mount sotto /DATA/.media."""
    candidates = []
    for vol in storage.discover_volumes():
        raw_path = str(vol.get("path", ""))
        path = os.path.realpath(raw_path) if raw_path else ""
        if vol.get("category") not in ("system", "external") or not vol.get("block_device"):
            continue
        if not path or not os.path.isdir(path) or not storage.is_disk_mounted(raw_path):
            continue
        if str(vol.get("fstype", "")).lower() in (
            "nfs", "nfs4", "cifs", "smb", "smb3", "smbfs", "fuse.sshfs",
            "fuse.rclone", "9p", "virtiofs", "fuse.gvfsd-fuse"
        ):
            continue
        # /DATA e' il volume principale; i dischi fisici esposti anche in
        # /DATA/.media vengono scanditi separatamente dai rispettivi /media/<nome>.
        if not any(item["path"] == path for item in candidates):
            candidates.append({
                "path": path,
                "mount_path": raw_path,
                "label": vol.get("label") or path,
                "device": vol.get("block_device"),
                "exclude_paths": [os.path.join(path, ".media")] if raw_path == "/DATA" else [],
            })

    # Deduplica mountpoint identici e mount annidati reali. /DATA/.media non e'
    # un candidato: e' una directory di esposizione/bind dei dischi, esclusa sotto.
    candidates.sort(key=lambda x: (x["path"].count(os.sep), x["path"].lower()))
    roots = []
    for item in candidates:
        nested = False
        for parent in roots:
            try:
                if os.path.commonpath([item["path"], parent["path"]]) == parent["path"]:
                    nested = True
                    break
            except ValueError:
                continue
        if not nested:
            roots.append(item)
    return roots


def run_nightly_scan():
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    report = {"started": started, "finished": None, "status": "running", "disks": []}
    try:
        roots = discover_nightly_physical_roots()
        if not roots:
            raise RuntimeError("Nessun volume montato associato con certezza a un dispositivo fisico. Scansione non avviata.")
        with nightly_lock:
            nightly_state.update({"running": True, "progress": "Preparazione scansione", "current": "", "completed": 0, "total": len(roots)})
        with duplicate_lock:
            if not duplicate_state["running"] or duplicate_state.get("task") != "nightly":
                raise RuntimeError("Stato della scansione notturna non valido.")
            duplicate_cancel_event.clear()
        for index, disk in enumerate(roots, 1):
            if nightly_cancel_event.is_set():
                raise DuplicateScanCancelled()
            # Controlla di nuovo il mount prima di accedervi: niente scansione di cartelle smontate.
            live = next((v for v in storage.discover_volumes() if os.path.realpath(v.get("path", "")) == disk["path"] and v.get("block_device") == disk["device"]), None)
            if not live or not storage.is_disk_mounted(disk["path"]):
                report["disks"].append({**disk, "status": "skipped", "reason": "Volume smontato o device cambiato"})
                continue
            with nightly_lock:
                nightly_state.update({"current": disk["label"], "progress": f"Disco {index}/{len(roots)}: {disk['label']} — scansione Integrata SHA-256", "sub_pct": 10, "sub_label": "Indicizzazione file..."})
            set_duplicate_progress(f"Scansione notturna {index}/{len(roots)}: {disk['label']} (Integrato SHA-256 + cache)")
            with duplicate_lock:
                duplicate_state.update({
                    "engine": "integrated", "mode": "sha256", "scope": "single",
                    "path_a": disk["path"], "path_b": disk["path"],
                    "files_a": 0, "files_b": 0, "matched_a": 0, "matched_b": 0,
                    "errors": 0, "cache_hits": 0, "hashes_calculated": 0,
                    "duration_seconds": None, "results": [],
                })
            t0 = time.monotonic()
            run_single_folder_duplicate_scan(
                disk["path"], "sha256",
                exclude_paths=list(disk.get("exclude_paths") or []) + get_nightly_config()["exclude_paths"],
            )
            elapsed = round(time.monotonic() - t0, 1)
            with duplicate_lock:
                results = list(duplicate_state.get("results", []))
                duplicate_state["duration_seconds"] = elapsed
            report["disks"].append({
                **disk, "status": "completed",
                "duplicate_groups": len(results),
                "duplicate_files": sum(len(g.get("paths_b", [])) for g in results),
                "duration_seconds": elapsed,
                "results": results[:NIGHTLY_RESULTS_PER_DISK],
            })
            with nightly_lock:
                nightly_state["completed"] = index
        report["status"] = "cancelled" if nightly_cancel_event.is_set() else "completed"
    except DuplicateScanCancelled:
        report["status"] = "cancelled"
    except Exception as exc:
        report["status"] = "error"
        report["error"] = str(exc)
    finally:
        report["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            history = [report] + [run for run in get_nightly_history() if isinstance(run, dict)]
            saved_history = _save_nightly_history(history)
        except Exception as exc:
            report["history_error"] = str(exc)
            try:
                saved_history = [report] + get_nightly_history()
            except Exception:
                saved_history = [report]
        label = NIGHTLY_STATUS_LABELS.get(report["status"], report["status"])
        try:
            with nightly_lock:
                nightly_state.update({
                    "running": False,
                    "progress": f"Scansione {label}",
                    "current": "",
                    "last_run": report["finished"],
                    "history": [_nightly_history_summary(run) for run in saved_history[:5]],
                })
        finally:
            with duplicate_lock:
                duplicate_state.update({"running": False, "task": "", "progress": f"Scansione notturna {label}"})
            nightly_cancel_event.clear()
            duplicate_cancel_event.clear()


def start_nightly_scan():
    with nightly_lock:
        if nightly_state["running"]:
            return {"ok": False, "error": "La scansione notturna è già in corso."}
        with duplicate_lock:
            if duplicate_state["running"]:
                return {"ok": False, "error": "È già in corso un'altra scansione dei duplicati."}
            duplicate_cancel_event.clear()
            duplicate_state.update({"running": True, "task": "nightly", "engine": "integrated", "mode": "sha256", "scope": "single", "results": [], "path_a": "", "path_b": "", "progress": "Preparazione scansione notturna..."})
        nightly_cancel_event.clear()
        nightly_state.update({"running": True, "progress": "Preparazione scansione", "current": "", "completed": 0, "total": 0})
        threading.Thread(target=run_nightly_scan, daemon=True).start()
    return {"ok": True}


def _nightly_due_candidate(window_start, now_ts, scan_time, last_date):
    """Restituisce (data, timestamp) dell'orario pianificato caduto in (window_start, now_ts]."""
    try:
        hh, mm = (int(part) for part in str(scan_time).split(":"))
    except (ValueError, AttributeError):
        return None
    lt = time.localtime(now_ts)
    pending = None
    for day_offset in (-1, 0):
        try:
            cand_ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + day_offset, hh, mm, 0, 0, 0, -1))
        except (OverflowError, ValueError):
            continue
        if window_start < cand_ts <= now_ts:
            cand_date = time.strftime("%Y-%m-%d", time.localtime(cand_ts))
            if last_date != cand_date:
                pending = (cand_date, cand_ts)
    return pending


def nightly_scheduler():
    """Avvia la scansione solo se l'orario pianificato cade tra un controllo e l'altro.

    L'ultima data eseguita e' persistita su file: un riavvio dopo l'orario
    pianificato non provoca piu' una scansione immediata.
    """
    window_start = time.time()
    last_date = None
    saved = _nightly_read_json(NIGHTLY_SCHEDULE_STATE, {})
    if isinstance(saved, dict) and isinstance(saved.get("last_date"), str):
        last_date = saved["last_date"]
    while True:
        try:
            now_ts = time.time()
            cfg = get_nightly_config()
            if not cfg["enabled"]:
                window_start = now_ts
            else:
                pending = _nightly_due_candidate(window_start, now_ts, cfg["time"], last_date)
                if pending is None:
                    window_start = now_ts
                else:
                    result = start_nightly_scan()
                    # Avanza comunque la finestra: se un'altra scansione era in corso
                    # la notte viene saltata, senza riprovare a distanza di giorni.
                    window_start = now_ts
                    if result.get("ok"):
                        last_date = pending[0]
                        try:
                            _atomic_write_json(NIGHTLY_SCHEDULE_STATE, {"last_date": last_date}, indent=2)
                        except OSError:
                            pass
        except Exception:
            pass
        time.sleep(20)

prev_cpu = None
prev_cpu_cores = {}
_cpu_usage_lock = threading.Lock()


def format_bytes(size):
    for unit in ("B", "K", "M", "G", "T"):
        if size < 1024:
            return f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}P"


def get_disk_stats(path):
    try:
        usage = shutil.disk_usage(path)
        pct = f"{(usage.used / usage.total) * 100:.0f}%" if usage.total > 0 else "0%"
        return {
            "path": path,
            "size": format_bytes(usage.total),
            "used": format_bytes(usage.used),
            "avail": format_bytes(usage.free),
            "pct": pct,
        }
    except Exception:
        return None


_disk_io_previous = {}
_disk_io_previous_at = None
_disk_io_mappings_cache = []
_disk_io_mappings_cached_at = 0.0
_disk_io_mappings_lock = threading.Lock()


def get_cached_io_device_mappings():
    """Riusa per pochi secondi la mappatura mount->device, che richiede letture sysfs/mountinfo."""
    global _disk_io_mappings_cache, _disk_io_mappings_cached_at
    now = time.monotonic()
    with _disk_io_mappings_lock:
        if now - _disk_io_mappings_cached_at < 5.0:
            return list(_disk_io_mappings_cache)
        mappings = storage.get_io_device_mappings()
        _disk_io_mappings_cache = list(mappings)
        _disk_io_mappings_cached_at = now
        return list(_disk_io_mappings_cache)


_disk_io_state_lock = threading.Lock()


def get_disk_io_stats():
    """Velocità I/O calcolate dai contatori cumulativi del kernel e dai mount attivi."""
    global _disk_io_previous, _disk_io_previous_at
    with _disk_io_state_lock:
        now = time.monotonic()
        elapsed = max(0.001, now - (_disk_io_previous_at or now))
        counters = {}
        try:
            with open("/proc/diskstats", "r", encoding="utf-8") as handle:
                for line in handle:
                    fields = line.split()
                    if len(fields) >= 10:
                        # I campi sectors_read / sectors_written sono contatori cumulativi.
                        counters[fields[2]] = (int(fields[5]) * 512, int(fields[9]) * 512)
        except (OSError, ValueError):
            counters = {}

        devices = []
        current = {}
        for mapping in get_cached_io_device_mappings():
            name = mapping["device"]
            values = counters.get(name)
            read_rate = write_rate = None
            if values is not None:
                current[name] = values
                previous = _disk_io_previous.get(name)
                if previous:
                    read_rate = max(0, values[0] - previous[0]) / elapsed / 1_000_000
                    write_rate = max(0, values[1] - previous[1]) / elapsed / 1_000_000
            devices.append({
                "label": mapping["label"],
                "device": name,
                "mount": mapping["mount"],
                "available": values is not None and name in _disk_io_previous,
                "read_mb_s": read_rate,
                "write_mb_s": write_rate,
            })
        _disk_io_previous = current
        _disk_io_previous_at = now
        return {
            "devices": devices,
            "error": "" if devices else "Nessun dispositivo I/O associato ai volumi attivi.",
        }


_smart_last_good = {}
_smart_last_good_lock = threading.Lock()


def _remember_smart_reading(reading):
    with _smart_last_good_lock:
        _smart_last_good[reading["device"]] = dict(reading)


def _smart_stale_reading(device_name, reason):
    with _smart_last_good_lock:
        good = _smart_last_good.get(device_name)
        if not good:
            return {"device": device_name, "status": "N/D", "model": reason}
        stale = dict(good)
    stale["stale"] = True
    return stale


def read_smart_device(device_path):
    device_name = os.path.basename(device_path)
    try:
        result = subprocess.run(
            ["smartctl", "--json", "--all", device_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=12,
            check=False,
        )
        payload = json.loads(result.stdout)
    except FileNotFoundError:
        return {"device": device_name, "status": "N/D", "model": "smartctl non installato"}
    except subprocess.TimeoutExpired:
        return _smart_stale_reading(device_name, "lettura SMART scaduta")
    except (json.JSONDecodeError, OSError):
        return _smart_stale_reading(device_name, "SMART non leggibile")

    device_info = payload.get("device") or {}
    model = payload.get("model_name") or payload.get("model_family") or payload.get("product") or "Modello non disponibile"
    protocol = device_info.get("protocol", "")
    smart_status = (payload.get("smart_status") or {}).get("passed")
    nvme_log = payload.get("nvme_smart_health_information_log") or {}
    critical_warning = nvme_log.get("critical_warning")
    if smart_status is True:
        status = "OK"
    elif smart_status is False or (isinstance(critical_warning, int) and critical_warning != 0):
        status = "ATTENZIONE"
    elif isinstance(critical_warning, int):
        status = "OK"
    else:
        status = "N/D"

    power_on = payload.get("power_on_time", {})
    hours = power_on.get("hours") if isinstance(power_on, dict) else None
    if not isinstance(hours, int):
        hours = payload.get("power_on_time_hours")
    temp = (payload.get("temperature") or {}).get("current")
    if not isinstance(temp, (int, float)):
        temp = nvme_log.get("temperature")
    if not isinstance(temp, (int, float)):
        for a in (payload.get("ata_smart_attributes") or {}).get("table", []):
            if a.get("id") in (194, 190) and isinstance((a.get("raw") or {}).get("value"), int):
                temp = a["raw"]["value"] & 0xFF; break
    reading = {
        "device": device_name,
        "status": status,
        "model": str(model).strip(),
        "protocol": protocol,
        "hours": hours if isinstance(hours, int) else None,
        "temp": int(round(temp)) if isinstance(temp, (int, float)) else None,
    }
    _remember_smart_reading(reading)
    return reading


SMART_CACHE_TTL_SECONDS = 180
_smart_status_cache = None
_smart_status_cached_at = 0.0
_smart_status_lock = threading.Lock()


def get_smart_status(force_refresh=False):
    """Legge SMART al massimo ogni 3 minuti; refresh esplicito disponibile dal pulsante UI."""
    global _smart_status_cache, _smart_status_cached_at
    with _smart_status_lock:
        now = time.monotonic()
        if (not force_refresh and _smart_status_cache is not None
                and now - _smart_status_cached_at < SMART_CACHE_TTL_SECONDS):
            return dict(_smart_status_cache)

        device_paths = [item["path"] for item in storage.discover_smart_devices()]
        if not device_paths:
            result = {"devices": [], "error": "Nessun disco fisico rilevato nel container."}
        else:
            with ThreadPoolExecutor(max_workers=min(5, len(device_paths))) as pool:
                devices = list(pool.map(read_smart_device, device_paths))
            error = "" if any(item["status"] != "N/D" for item in devices) else "SMART non disponibile: verifica smartmontools e accesso ai dischi."
            result = {"devices": devices, "error": error}

        _smart_status_cache = result
        _smart_status_cached_at = time.monotonic()
        return dict(result)


def run_on_host(cmd_str, timeout=300):
    full_cmd = ["nsenter", "-t", "1", "-m", "-u", "-n", "-i", "bash", "-c", cmd_str]
    try:
        res = subprocess.run(full_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
        return res.returncode, res.stdout
    except FileNotFoundError:
        return 127, "nsenter non disponibile nel container: comando host non eseguito."
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        detail = f"Timeout dopo {timeout}s: comando host interrotto."
        return 124, (output.rstrip() + "\n" + detail).strip()


DEFAULT_SETUP_BACKUP_PATH = "/media/Backup"
SETUP_BACKUP_SUBDIRS = ("Report", "Immich_Library", "Immich_DB", "Navidrome", "Config_YAML_Apps")


def get_default_backup_path():
    """Percorso di backup precompilato: primo disco esterno in /media, fallback /media/Backup."""
    try:
        for volume in storage.discover_volumes():
            path = str(volume.get("path") or "").rstrip("/")
            if (volume.get("category") == "external"
                    and path.startswith("/media/")
                    and "/" not in path[len("/media/"):]):
                return f"{path}/Backup"
    except Exception:
        pass
    return DEFAULT_SETUP_BACKUP_PATH


backup_manager.configure(
    state_dir=STATE_DIR,
    atomic_write_json=_atomic_write_json,
    default_backup_path_fn=get_default_backup_path,
)


def normalize_setup_backup_path(raw):
    """Valida il percorso di backup configurato dal Kit Post-Installazione."""
    text = str(raw or "").strip()
    if not text or any(ch in text for ch in ("\x00", "\n", "\r")):
        return get_default_backup_path()
    if not text.startswith("/"):
        text = "/" + text
    if ".." in text.split("/"):
        return get_default_backup_path()
    norm = posixpath.normpath(text)
    if norm in ("/", "/media", "/DATA") or not (norm.startswith("/media/") or norm.startswith("/DATA/")):
        return get_default_backup_path()
    return norm


def build_restore_env_command(backup_path=None):
    """Genera il comando bash per alias, variabile BACKUP_DIR e cartelle nel percorso scelto."""
    path = normalize_setup_backup_path(backup_path)
    dirs = " ".join(shlex.quote(posixpath.join(path, name)) for name in SETUP_BACKUP_SUBDIRS)
    profile_content = (
        "alias backup='sudo bash /DATA/AppData/backup_interattivo.sh'\n"
        f"export BACKUP_DIR={shlex.quote(path)}\n"
    )
    return (
        f"mkdir -p {dirs} && "
        f"printf '%s' {shlex.quote(profile_content)} > /etc/profile.d/backup.sh && "
        f"echo {shlex.quote('Alias e cartelle di Backup/Report ripristinati in ' + path)}"
    )


def read_file_safe(path, default=""):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return default


def write_file_safe(path, content):
    if os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return True
    return False


def _read_proc_stat():
    with open("/proc/stat", "r", encoding="utf-8") as f:
        parts = [float(x) for x in f.readline().split()[1:8]]
    return parts[3] + parts[4], sum(parts)


def get_cpu_usage():
    global prev_cpu
    with _cpu_usage_lock:
        try:
            idle, total = _read_proc_stat()
            if prev_cpu is None:
                prev_cpu = (idle, total)
                return "Calcolo..."
            diff_idle = idle - prev_cpu[0]
            diff_total = total - prev_cpu[1]
            prev_cpu = (idle, total)
            if diff_total > 0:
                usage = 100.0 * (1.0 - diff_idle / diff_total)
                return f"{max(0.0, min(100.0, usage)):.1f}%"
        except Exception:
            pass
    return "N/D"


def get_ram_usage():
    try:
        meminfo = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    meminfo[parts[0].rstrip(":")] = int(parts[1])
        total_kb = meminfo.get("MemTotal", 0)
        avail_kb = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
        used_kb = total_kb - avail_kb
        if total_kb > 0:
            used_gb = used_kb / (1024 * 1024)
            total_gb = total_kb / (1024 * 1024)
            pct = (used_kb / total_kb) * 100.0
            return f"{used_gb:.1f} / {total_gb:.1f} GB ({pct:.0f}%)"
    except Exception:
        pass
    return "N/D"


def get_uptime():
    try:
        secs = int(float(read_file_safe("/proc/uptime", "0 0").split()[0]))
        days, rem = divmod(secs, 86400)
        hours, rem = divmod(rem, 3600)
        mins = rem // 60
        return f"{days}g {hours}h {mins}m" if days > 0 else f"{hours}h {mins}m"
    except Exception:
        return "N/D"


def get_battery_status():
    for supply_path in sorted(glob.glob("/sys/class/power_supply/*")):
        if read_file_safe(os.path.join(supply_path, "type")).lower() != "battery":
            continue
        if read_file_safe(os.path.join(supply_path, "present"), "1") == "0":
            continue
        capacity = read_file_safe(os.path.join(supply_path, "capacity"), "N/D")
        state = read_file_safe(os.path.join(supply_path, "status"), "Unknown")
        if capacity.isdigit():
            capacity = f"{max(0, min(100, int(capacity)))}%"
        return {"level": capacity, "status": state}
    return {"level": "N/D", "status": "Non rilevata"}


def get_backlight_status():
    for device in sorted(glob.glob("/sys/class/backlight/*")):
        max_raw = read_file_safe(os.path.join(device, "max_brightness"))
        cur_raw = read_file_safe(os.path.join(device, "brightness"))
        if not (max_raw.isdigit() and cur_raw.isdigit()):
            continue
        maximum = int(max_raw)
        if maximum <= 0:
            continue
        current = max(0, min(maximum, int(cur_raw)))
        return {
            "available": True,
            "device": os.path.basename(device),
            "current": current,
            "max": maximum,
            "percent": round(current * 100 / maximum),
        }
    return {"available": False, "device": "", "current": 0, "max": 0, "percent": 0}


def set_backlight_percent(percent):
    try:
        percent = max(0, min(100, int(percent)))
    except (TypeError, ValueError):
        return {"ok": False, "error": "Percentuale non valida.", "brightness": get_backlight_status()}
    status = get_backlight_status()
    if not status["available"]:
        return {"ok": False, "error": "Nessun dispositivo di retroilluminazione rilevato.", "brightness": status}
    value = round(status["max"] * percent / 100)
    path = os.path.join("/sys/class/backlight", status["device"], "brightness")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(value))
    except Exception as e:
        return {"ok": False, "error": f"Scrittura non riuscita: {e}", "brightness": get_backlight_status()}
    return {"ok": True, "output": f"Luminosità impostata al {percent}% ({value}/{status['max']}).", "brightness": get_backlight_status()}


def get_cpu_core_usage():
    global prev_cpu_cores
    with _cpu_usage_lock:
        current = {}
        readings = []
        try:
            with open("/proc/stat", "r", encoding="utf-8") as stat_file:
                for line in stat_file:
                    fields = line.split()
                    if not fields or not fields[0].startswith("cpu") or not fields[0][3:].isdigit():
                        continue
                    name = fields[0]
                    counters = [int(value) for value in fields[1:9]]
                    idle = counters[3] + (counters[4] if len(counters) > 4 else 0)
                    total = sum(counters)
                    current[name] = (idle, total)
                    previous = prev_cpu_cores.get(name)
                    usage = None
                    if previous:
                        diff_idle = idle - previous[0]
                        diff_total = total - previous[1]
                        if diff_total > 0:
                            usage = max(0.0, min(100.0, 100.0 * (1.0 - diff_idle / diff_total)))
                    readings.append({"name": name.upper(), "usage": usage})
            prev_cpu_cores = current
        except (OSError, ValueError):
            return []
        return readings


class DockerSocketConnection(http.client.HTTPConnection):
    def __init__(self, timeout=4):
        super().__init__("localhost", timeout=timeout)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/var/run/docker.sock")


def docker_get_json(path):
    connection = DockerSocketConnection()
    try:
        connection.request("GET", path, headers={"Host": "localhost"})
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            raise RuntimeError(f"Docker API ha risposto HTTP {response.status}")
        return json.loads(body.decode("utf-8"))
    finally:
        connection.close()


# Ultimo campione CPU per container (container_id -> total_usage/system_cpu_usage/ts).
# Docker con stats?stream=false&one-shot=true puo' restituire precpu_stats vuoto,
# azzerato o uguale a cpu_stats: il delta CPU viene quindi calcolato tra due
# polling consecutivi del servizio usando questi campioni in memoria.
_DOCKER_CPU_SAMPLE_LOCK = threading.Lock()
_DOCKER_CPU_SAMPLES = {}
_DOCKER_CPU_MICRO_READ_DELAY = 0.2


def _stats_uint(value):
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def _compute_container_memory_bytes(memory_stats):
    """RAM attiva del container come ``docker stats``: usage meno Page Cache.

    cgroup v2 espone ``stats.inactive_file`` (file cache reclamabile); cgroup v1
    espone ``stats.cache``. Senza questi contatori usa ``usage``. Il risultato
    non scende mai sotto zero.
    """
    if not isinstance(memory_stats, dict):
        return 0
    usage = _stats_uint(memory_stats.get("usage"))
    inner = memory_stats.get("stats")
    if not isinstance(inner, dict):
        inner = {}
    cache = None
    if inner.get("inactive_file") is not None:
        cache = _stats_uint(inner.get("inactive_file"))
    elif inner.get("cache") is not None:
        cache = _stats_uint(inner.get("cache"))
    if cache is None:
        return usage
    return max(0, usage - cache)


def _extract_container_cpu_sample(stats):
    """Estrae (total_usage, system_cpu_usage, online_cpus) da cpu_stats."""
    stats = stats if isinstance(stats, dict) else {}
    cpu_stats = stats.get("cpu_stats") if isinstance(stats.get("cpu_stats"), dict) else {}
    cpu_usage = cpu_stats.get("cpu_usage") if isinstance(cpu_stats.get("cpu_usage"), dict) else {}
    total_usage = _stats_uint(cpu_usage.get("total_usage"))
    system_cpu_usage = _stats_uint(cpu_stats.get("system_cpu_usage"))
    online_cpus = _stats_uint(cpu_stats.get("online_cpus"))
    if online_cpus <= 0:
        percpu = cpu_usage.get("percpu_usage")
        online_cpus = len(percpu) if isinstance(percpu, list) else 0
    if online_cpus <= 0:
        online_cpus = 1
    return total_usage, system_cpu_usage, online_cpus


def _extract_precpu_sample(stats):
    """Estrae (total_usage, system_cpu_usage) da precpu_stats, se valorizzato."""
    stats = stats if isinstance(stats, dict) else {}
    precpu_stats = stats.get("precpu_stats") if isinstance(stats.get("precpu_stats"), dict) else {}
    cpu_usage = precpu_stats.get("cpu_usage") if isinstance(precpu_stats.get("cpu_usage"), dict) else {}
    return _stats_uint(cpu_usage.get("total_usage")), _stats_uint(precpu_stats.get("system_cpu_usage"))


def _fetch_container_stats_raw(container_id, api_version):
    return docker_get_json(f"/v{api_version}/containers/{container_id}/stats?stream=false&one-shot=true")


def get_one_container_stats(container, api_version):
    container_id = container.get("Id", "")
    if not container_id or any(ch not in "0123456789abcdef" for ch in container_id.lower()):
        return None
    try:
        stats = _fetch_container_stats_raw(container_id, api_version)
    except Exception:
        return None
    cpu_now, system_now, online_cpus = _extract_container_cpu_sample(stats)
    sample_ts = time.monotonic()

    with _DOCKER_CPU_SAMPLE_LOCK:
        previous = _DOCKER_CPU_SAMPLES.get(container_id)
        _DOCKER_CPU_SAMPLES[container_id] = {
            "total_usage": cpu_now,
            "system_cpu_usage": system_now,
            "monotonic_ts": sample_ts,
        }

    cpu_delta = 0
    system_delta = 0
    have_window = False
    if isinstance(previous, dict):
        prev_cpu = _stats_uint(previous.get("total_usage"))
        prev_system = _stats_uint(previous.get("system_cpu_usage"))
        # Scarta il campione se i contatori sono azzerati/regrediti (riavvio container).
        if system_now > prev_system and cpu_now >= prev_cpu:
            cpu_delta = cpu_now - prev_cpu
            system_delta = system_now - prev_system
            have_window = True

    if not have_window:
        # Fallback al primissimo giro: precpu_stats se realmente popolato e cresciuto.
        precpu_cpu, precpu_system = _extract_precpu_sample(stats)
        if precpu_system > 0 and system_now > precpu_system and cpu_now >= precpu_cpu:
            cpu_delta = cpu_now - precpu_cpu
            system_delta = system_now - precpu_system
            have_window = True

    if not have_window:
        # Precpu_stats assente/azzerato/uguale a cpu_stats: micro-lettura ravvicinata.
        try:
            if _DOCKER_CPU_MICRO_READ_DELAY > 0:
                time.sleep(_DOCKER_CPU_MICRO_READ_DELAY)
            stats_next = _fetch_container_stats_raw(container_id, api_version)
            cpu_next, system_next, online_next = _extract_container_cpu_sample(stats_next)
            if system_next > system_now and cpu_next >= cpu_now:
                cpu_delta = cpu_next - cpu_now
                system_delta = system_next - system_now
                online_cpus = online_next or online_cpus
                have_window = True
            with _DOCKER_CPU_SAMPLE_LOCK:
                _DOCKER_CPU_SAMPLES[container_id] = {
                    "total_usage": cpu_next,
                    "system_cpu_usage": system_next,
                    "monotonic_ts": time.monotonic(),
                }
        except Exception:
            pass

    # Docker stats restituisce una percentuale dove 100% = un core intero:
    # cpu_cores e' quindi il numero di core mediamente usati dal container.
    cpu_cores = (cpu_delta / system_delta * online_cpus) if have_window and cpu_delta > 0 and system_delta > 0 else 0.0
    cpu_percent = cpu_cores * 100.0

    memory_used = _compute_container_memory_bytes(stats.get("memory_stats"))
    names = container.get("Names", [])
    name = names[0].lstrip("/") if names else container_id[:12]
    return {"name": name, "cpu_percent": cpu_percent, "cpu_cores": cpu_cores, "memory_bytes": memory_used}


def _count_cpuset_cores(value):
    """Conta i core elencati in una cpuset Docker, es. '0,1' o '0-3,6'."""
    if not value:
        return 0
    cores = set()
    for chunk in str(value).split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            if "-" in chunk:
                start_text, end_text = chunk.split("-", 1)
                start, end = int(start_text), int(end_text)
                if start < 0 or end < start:
                    return 0
                cores.update(range(start, end + 1))
            else:
                core = int(chunk)
                if core < 0:
                    return 0
                cores.add(core)
        except ValueError:
            return 0
    return len(cores)


def _get_host_cpu_count():
    """Numero di core logici dell'host (online), con fallback su os.cpu_count()."""
    try:
        with open("/sys/devices/system/cpu/online", "r", encoding="utf-8") as handle:
            online = _count_cpuset_cores(handle.read().strip())
        if online > 0:
            return online
    except OSError:
        pass
    try:
        count = os.cpu_count()
        if count and count > 0:
            return int(count)
    except Exception:
        pass
    return 1


def _compute_cpu_quota(host_config, host_cpus):
    """Determina quota core e presenza di un limite esplicito da HostConfig."""
    host_cores = max(1, int(host_cpus or 1))
    host_config = host_config if isinstance(host_config, dict) else {}

    def _as_int(key):
        try:
            return int(host_config.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    nano_cpus = _as_int("NanoCpus")
    if nano_cpus > 0:
        quota = nano_cpus / 1_000_000_000.0
    else:
        cpu_quota = _as_int("CpuQuota")
        cpu_period = _as_int("CpuPeriod")
        if cpu_quota > 0 and cpu_period > 0:
            quota = cpu_quota / float(cpu_period)
        else:
            cpuset = str(host_config.get("CpusetCpus") or "").strip()
            cpuset_cores = _count_cpuset_cores(cpuset) if cpuset else 0
            quota = float(cpuset_cores) if cpuset_cores > 0 else float(host_cores)
    quota = round(float(quota), 6)
    has_cpu_limit = abs(quota - float(host_cores)) > 1e-6
    return quota, has_cpu_limit


_CASAOS_META_KEYS = ("icon", "port_map", "scheme", "index", "main")
_CASAOS_COMPOSE_META_CACHE = {}
_CASAOS_COMPOSE_META_LOCK = threading.Lock()


def _normalize_container_labels(labels):
    """Converte le label Docker (dict o lista 'chiave=valore') in un dict di stringhe."""
    result = {}
    if isinstance(labels, dict):
        for key, value in labels.items():
            if key is None:
                continue
            result[str(key)] = "" if value is None else str(value)
    elif isinstance(labels, (list, tuple)):
        for entry in labels:
            text = str(entry or "")
            if "=" in text:
                key, value = text.split("=", 1)
                result[key] = value
    return result


def _parse_casaos_yaml_scalar(raw_value):
    """Legge un valore scalare YAML semplice (stringa tra apici o non quotata con commento)."""
    text = str(raw_value or "").strip()
    if not text:
        return ""
    if text[0] in ("'", '"'):
        quote = text[0]
        chars = []
        escaped = False
        for ch in text[1:]:
            if quote == '"' and escaped:
                chars.append(ch)
                escaped = False
                continue
            if quote == '"' and ch == "\\":
                escaped = True
                continue
            if ch == quote:
                break
            chars.append(ch)
        return "".join(chars).strip()
    comment_index = len(text)
    for marker in (" #", "\t#"):
        pos = text.find(marker)
        if 0 <= pos < comment_index:
            comment_index = pos
    return text[:comment_index].strip()


def _parse_casaos_compose_text(content):
    """Estrae icon/port_map/scheme/index/main dal blocco top-level x-casaos di un compose."""
    meta = {}
    in_block = False
    child_indent = None
    for raw_line in str(content or "").splitlines():
        line = raw_line.rstrip("\r\n")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if not in_block:
            if indent == 0 and re.match(r"""^["']?x-casaos["']?\s*:\s*(?:#.*)?$""", stripped):
                in_block = True
            continue
        if indent == 0:
            break
        if child_indent is None:
            child_indent = indent
        if indent < child_indent:
            break
        if indent > child_indent:
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$", stripped)
        if not match:
            continue
        key = match.group(1).strip().lower()
        if key not in _CASAOS_META_KEYS:
            continue
        value = _parse_casaos_yaml_scalar(match.group(2))
        if value:
            meta[key] = value
    return meta


def _read_casaos_compose_meta_file(path):
    """Legge (con cache in RAM per path+mtime) i metadati x-casaos da un docker-compose.yml."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    cache_key = (path, stat.st_mtime)
    with _CASAOS_COMPOSE_META_LOCK:
        cached = _CASAOS_COMPOSE_META_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            meta = _parse_casaos_compose_text(handle.read())
    except OSError:
        return None
    with _CASAOS_COMPOSE_META_LOCK:
        for key in [k for k in _CASAOS_COMPOSE_META_CACHE if k[0] == path and k[1] != cache_key[1]]:
            _CASAOS_COMPOSE_META_CACHE.pop(key, None)
        _CASAOS_COMPOSE_META_CACHE[cache_key] = dict(meta)
    return meta


def extract_casaos_compose_meta(container_or_labels):
    """Estrae i metadati x-casaos (icon, port_map, scheme, index, main) da compose e label.

    Accetta un dict di label, una lista di label Docker ('k=v'), un container della lista
    Docker (con 'Labels') o un dict inspect (con 'Config.Labels'). I file docker-compose.yml
    referenziati dalla label com.docker.compose.project.config_files vengono letti solo se
    accessibili; le label x-casaos.* del container hanno priorità sul file compose.
    """
    labels = {}
    if isinstance(container_or_labels, dict):
        config = container_or_labels.get("Config")
        config_labels = config.get("Labels") if isinstance(config, dict) else None
        nested_labels = container_or_labels.get("Labels")
        if isinstance(config_labels, (dict, list, tuple)):
            labels.update(_normalize_container_labels(config_labels))
        if isinstance(nested_labels, (dict, list, tuple)):
            labels.update(_normalize_container_labels(nested_labels))
        if not labels:
            labels = _normalize_container_labels(container_or_labels)
    elif isinstance(container_or_labels, (list, tuple)):
        labels = _normalize_container_labels(container_or_labels)

    raw_meta = {}
    config_files = str(labels.get("com.docker.compose.project.config_files") or "").strip()
    working_dir = str(labels.get("com.docker.compose.project.working_dir") or "").strip()
    if config_files:
        for entry in config_files.split(","):
            path = entry.strip().strip('"').strip("'")
            if not path:
                continue
            if not os.path.isabs(path) and working_dir:
                path = os.path.join(working_dir, path)
            file_meta = _read_casaos_compose_meta_file(path)
            if not file_meta:
                continue
            for key in _CASAOS_META_KEYS:
                value = str(file_meta.get(key) or "").strip()
                if value and key not in raw_meta:
                    raw_meta[key] = value

    lowered_labels = {str(key).strip().lower(): str(value or "").strip() for key, value in labels.items()}
    for key in _CASAOS_META_KEYS:
        for prefix in ("x-casaos.", "casaos.", "com.casaos."):
            value = lowered_labels.get(prefix + key)
            if value:
                raw_meta[key] = value
                break

    if not raw_meta:
        return None

    icon = str(raw_meta.get("icon") or "").strip() or None
    port_match = re.match(r"^\s*(\d{1,5})", str(raw_meta.get("port_map") or ""))
    port_map = port_match.group(1) if port_match else None
    scheme = str(raw_meta.get("scheme") or "http").strip().lower()
    if scheme not in ("http", "https"):
        scheme = "http"
    index = str(raw_meta.get("index") or "/").strip() or "/"
    if not index.startswith("/"):
        index = "/" + index
    main = str(raw_meta.get("main") or "").strip() or None
    return {
        "icon": icon,
        "port_map": port_map,
        "scheme": scheme,
        "index": index,
        "main": main,
    }


def _container_matches_casaos_main(name, main, compose_service=None, compose_project=None):
    """Verifica se il container corrisponde al servizio main dichiarato in x-casaos."""
    main_norm = str(main or "").strip().lower().replace("_", "-")
    if not main_norm:
        return True
    project = str(compose_project or "").strip().lower().replace("_", "-")
    raw_candidates = (
        name,
        compose_service,
        f"{project}-{compose_service}" if project and compose_service else None,
        f"{project}-{name}-1" if project and name else None,
    )
    candidates = set()
    for value in raw_candidates:
        text = str(value or "").strip().lower().replace("_", "-")
        if not text:
            continue
        candidates.add(text)
        if project and text.startswith(project + "-"):
            rest = text[len(project) + 1:]
            candidates.add(rest)
        if text.endswith("-1"):
            candidates.add(text[:-2])
    return main_norm in candidates


def _fetch_container_meta(container_id, api_version, host_cpus, list_labels=None):
    """Legge HostConfig (quota CPU), ExposedPorts, label e metadati x-casaos tramite Docker inspect."""
    if not container_id or any(ch not in "0123456789abcdef" for ch in container_id.lower()):
        return None
    try:
        info = docker_get_json(f"/v{api_version}/containers/{container_id}/json")
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    host_config = info.get("HostConfig") if isinstance(info.get("HostConfig"), dict) else {}
    quota, has_cpu_limit = _compute_cpu_quota(host_config, host_cpus)
    exposed_ports = []
    config = info.get("Config") if isinstance(info.get("Config"), dict) else {}
    for key in (config.get("ExposedPorts") or {}):
        port_text, _, protocol = str(key).partition("/")
        if protocol.lower() in ("", "tcp") and port_text.isdigit():
            exposed_ports.append(int(port_text))
    labels = _normalize_container_labels(list_labels)
    labels.update(_normalize_container_labels(config.get("Labels")))
    return {
        "cpu_quota": quota,
        "has_cpu_limit": has_cpu_limit,
        "exposed_ports": sorted(set(exposed_ports)),
        "network_mode": str(host_config.get("NetworkMode") or ""),
        "labels": labels,
        "casaos_meta": extract_casaos_compose_meta(labels),
        "compose_service": labels.get("com.docker.compose.service") or "",
        "compose_project": labels.get("com.docker.compose.project") or "",
    }


# Cache dei metadati inspect per container: viene aggiornata solo quando
# cambia la lista dei container o lo stato (la firma include id + state).
_DOCKER_CONTAINER_META_CACHE = {"signature": None, "items": {}}

_BACKEND_ONLY_CONTAINERS = frozenset({
    "immich-postgres",
    "immich-redis",
    "immich-machine-learning",
    "beszel-agent",
    "linkwarden-meilisearch",
    "linkwarden-postgres",
})
_BACKEND_NAME_SUFFIXES = (
    "-postgres",
    "-postgresql",
    "-mysql",
    "-mariadb",
    "-mongo",
    "-mongodb",
    "-redis",
    "-valkey",
    "-meilisearch",
    "-agent",
    "-machine-learning",
    "-database",
    "-db",
    "-backend",
    "-frontend",
    "-worker",
)
_NON_WEB_PORTS = frozenset({
    53, 123, 1883, 3306, 5432, 5672, 6379, 7700, 11211, 27017, 45876,
})
_WEB_PORT_PRIORITY = {
    80: 0,
    443: 1,
    3000: 1,
    3001: 1,
    3003: 1,
    3006: 1,
    3008: 1,
    4096: 1,
    5000: 1,
    5050: 1,
    8000: 1,
    8080: 1,
    8081: 1,
    8090: 1,
    8095: 1,
    8096: 1,
    8888: 1,
    9000: 1,
    9090: 1,
    2283: 1,
    2342: 1,
    3428: 1,
    3552: 1,
    4533: 1,
    5230: 1,
    8601: 1,
    8989: 1,
    61208: 1,
    32400: 1,
}


def _is_backend_only_container(name):
    normalized = str(name or "").strip().lower()
    return normalized in _BACKEND_ONLY_CONTAINERS or normalized.endswith(_BACKEND_NAME_SUFFIXES)


_DASHBOARD_ICONS_BASE_URL = "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/"
_CONTAINER_NAME_PREFIXES = ("big-bear-", "custom-", "org-icewhale-", "icewhale-")
_CONTAINER_NAME_SUFFIXES = ("-server", "-app", "-web")
# Porta web per container in network_mode host senza ExposedPorts (es. spazio_dischi, Flask su 8190).
_HOST_NETWORK_WEB_PORT_FALLBACKS = {
    "spazio-dischi": 8190,
}
# Icone locali prioritarie in stato/icons/ (servite da /api/home/icon/<filename>).
_LOCAL_CONTAINER_ICON_OVERRIDES = {
    "lan-orangutan": "lan-orangutan.png",
    "pihole": "pi-hole.png",
    "pi-hole": "pi-hole.png",
    "wud": "wud.png",
    "memos": "memos.png",
    "mie-spese": "mie-spese.png",
    "service-zima": "service-zima.png",
}


def _is_private_ipv4(host):
    parts = str(host or "").split(".")
    if len(parts) != 4 or not all(part.isdigit() for part in parts):
        return False
    octets = [int(part) for part in parts]
    if any(octet < 0 or octet > 255 for octet in octets):
        return False
    first, second = octets[0], octets[1]
    return first == 10 or (first == 172 and 16 <= second <= 31) or (first == 192 and second == 168)


def _read_ipv4_default_gateway(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                parts = line.strip().split()
                if len(parts) < 3 or parts[1] != "00000000":
                    continue
                try:
                    gateway_value = int(parts[2], 16)
                except ValueError:
                    continue
                gateway = ".".join(str((gateway_value >> (8 * index)) & 0xFF) for index in range(4))
                if _is_private_ipv4(gateway):
                    return gateway
    except OSError:
        pass
    return None


def _read_local_ipv4_addresses(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            content = handle.read()
    except OSError:
        return []
    addresses = []
    for match in re.finditer(r"\|\-\-\s+(\d{1,3}(?:\.\d{1,3}){3})\s*\n\s*/32 host LOCAL", content):
        address = match.group(1)
        if _is_private_ipv4(address) and address not in addresses:
            addresses.append(address)
    return addresses


def _get_container_host_ip():
    """IP LAN dell'host ricavato dal network namespace host (pid: host), senza file di config."""
    gateway = _read_ipv4_default_gateway("/proc/1/net/route")
    local_addresses = _read_local_ipv4_addresses("/proc/1/net/fib_trie")
    if gateway and local_addresses:
        gateway_octets = gateway.split(".")
        for prefix_length in (3, 2, 1):
            same_network = [
                address for address in local_addresses
                if address.split(".")[:prefix_length] == gateway_octets[:prefix_length]
            ]
            if same_network:
                return same_network[0]
    if local_addresses:
        # Evita gli indirizzi dei bridge Docker (172.16.0.0/12) se esiste una LAN 192.168/10.
        non_bridge = [
            address for address in local_addresses
            if not (address.startswith("172.") and 16 <= int(address.split(".")[1]) <= 31)
        ]
        return (non_bridge or local_addresses)[0]
    return _get_docker_host_ip() or "127.0.0.1"


def _get_container_published_tcp_ports(container):
    ports = []
    seen = set()
    if not isinstance(container, dict):
        return ports
    for entry in container.get("Ports") or []:
        if not isinstance(entry, dict):
            continue
        protocol = str(entry.get("Type") or entry.get("Protocol") or "tcp").lower()
        if protocol != "tcp":
            continue
        try:
            public_port = int(entry.get("PublicPort") or 0)
            private_port = int(entry.get("PrivatePort") or 0)
        except (TypeError, ValueError):
            continue
        if public_port <= 0:
            continue
        key = (public_port, private_port)
        if key not in seen:
            seen.add(key)
            ports.append(key)
    return ports


def _web_port_sort_key(ports):
    public_port, private_port = ports
    if private_port in _WEB_PORT_PRIORITY:
        return (_WEB_PORT_PRIORITY[private_port], public_port, private_port)
    if public_port in _WEB_PORT_PRIORITY:
        return (_WEB_PORT_PRIORITY[public_port], public_port, private_port)
    return (2, public_port, private_port)


def _build_casaos_web_url(casaos_meta, host_ip):
    """Costruisce l'URL web dai metadati x-casaos (port_map, scheme, index)."""
    if not host_ip or not isinstance(casaos_meta, dict):
        return None
    port_match = re.match(r"^\s*(\d{1,5})", str(casaos_meta.get("port_map") or ""))
    if not port_match:
        return None
    port = int(port_match.group(1))
    if port <= 0 or port > 65535 or port in _NON_WEB_PORTS:
        return None
    scheme = str(casaos_meta.get("scheme") or "http").strip().lower()
    if scheme not in ("http", "https"):
        scheme = "http"
    index = str(casaos_meta.get("index") or "/").strip() or "/"
    if not index.startswith("/"):
        index = "/" + index
    path = "" if index == "/" else index.rstrip("/")
    return f"{scheme}://{host_ip}:{port}{path}"


def resolve_container_web_url(name, container, meta, host_ip, casaos_meta=None,
                              compose_service=None, compose_project=None):
    """Costruisce l'URL web da x-casaos, porte pubblicate o ExposedPorts in host mode."""
    if _is_backend_only_container(name):
        return None
    if isinstance(casaos_meta, dict) and casaos_meta.get("port_map"):
        main = casaos_meta.get("main")
        if not main or _container_matches_casaos_main(name, main, compose_service, compose_project):
            casaos_url = _build_casaos_web_url(casaos_meta, host_ip)
            if casaos_url:
                return casaos_url
    published_ports = [
        pair for pair in _get_container_published_tcp_ports(container)
        if pair[0] not in _NON_WEB_PORTS and pair[1] not in _NON_WEB_PORTS
    ]
    if published_ports:
        ordered = sorted(published_ports, key=_web_port_sort_key)
        if host_ip:
            return f"http://{host_ip}:{ordered[0][0]}"
    if meta and str(meta.get("network_mode") or "").lower() == "host":
        exposed = [
            (port, port)
            for port in (meta.get("exposed_ports") or [])
            if isinstance(port, int) and port > 0 and port not in _NON_WEB_PORTS
        ]
        if exposed and host_ip:
            chosen_port = sorted(exposed, key=_web_port_sort_key)[0][0]
            return f"http://{host_ip}:{chosen_port}"
        fallback_port = _HOST_NETWORK_WEB_PORT_FALLBACKS.get(_normalize_dashboard_icon_slug(name))
        if fallback_port and host_ip:
            return f"http://{host_ip}:{fallback_port}"
    return None


def _build_container_web_url(name, container, meta, host_ip):
    """Wrapper retrocompatibile di resolve_container_web_url senza metadati x-casaos."""
    return resolve_container_web_url(name, container, meta, host_ip)


_ICON_SLUG_ALIASES = {
    "homeassistant": "home-assistant",
    "home-assistant": "home-assistant",
    "uptimekuma": "uptime-kuma",
    "uptime-kuma": "uptime-kuma",
    "librephotosproxy": "librephotos",
    "librephotos-proxy": "librephotos",
}


def _normalize_dashboard_icon_slug(name):
    """Normalizza il nome container nello slug Dashboard Icons."""
    text = str(name or "").strip().lower().replace("_", "-")
    changed = True
    while changed:
        changed = False
        for prefix in _CONTAINER_NAME_PREFIXES:
            if text.startswith(prefix) and len(text) > len(prefix):
                text = text[len(prefix):]
                changed = True
    for suffix in _CONTAINER_NAME_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            text = text[:-len(suffix)]
    text = re.sub(r"[^a-z0-9-]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    if not text:
        return None
    return _ICON_SLUG_ALIASES.get(text, text)


def _get_local_container_icon_filename(name):
    """Restituisce il filename dell'icona locale prioritaria per il container, se prevista."""
    slug = _normalize_dashboard_icon_slug(name)
    raw_name = str(name or "").strip().lower()
    if slug == "spazio-dischi":
        zimaos_icon = os.path.join(HOME_ICON_DIR, "zimaos.png")
        return "zimaos.png" if os.path.isfile(zimaos_icon) else "service-zima.png"
    for candidate in (raw_name, slug):
        filename = _LOCAL_CONTAINER_ICON_OVERRIDES.get(candidate)
        if filename:
            return filename
    return None


def resolve_container_icon_url(name, web_url, casaos_meta=None):
    """Risolve l'icona: priorità a x-casaos, poi icone locali, poi slug Dashboard Icons."""
    if isinstance(casaos_meta, dict):
        icon = str(casaos_meta.get("icon") or "").strip()
        if re.match(r"^https?://", icon, re.IGNORECASE):
            return icon
    if not web_url:
        return None
    local_filename = _get_local_container_icon_filename(name)
    if local_filename:
        return f"{HOME_ICON_URL_PREFIX}{local_filename}"
    slug = _normalize_dashboard_icon_slug(name)
    if not slug:
        return None
    return f"{_DASHBOARD_ICONS_BASE_URL}{slug}.png"


def _build_container_icon_url(name, web_url):
    """Wrapper retrocompatibile di resolve_container_icon_url senza metadati x-casaos."""
    return resolve_container_icon_url(name, web_url)


_DOCKER_STATS_TTL = 8.0
_DOCKER_STATS_CACHE = {"ts": 0.0, "data": None}
_DOCKER_STATS_LOCK = threading.Lock()
_WUD_STATS_TTL = 60.0
_WUD_STATUS_CACHE = {"ts": 0.0, "data": None}
_WUD_STATUS_LOCK = threading.Lock()

def parse_container_health(container):
    status = str(container.get("Status", "") or "")
    match = re.search(r"\((healthy|unhealthy|health:\s*starting)\)", status, re.IGNORECASE)
    if match:
        value = match.group(1).lower()
        if value.startswith("health:"):
            return "starting", True
        return value, True
    return "none", False

def _get_host_memory_total_bytes():
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return None

def get_container_status():
    with _DOCKER_STATS_LOCK:
        if _DOCKER_STATS_CACHE["data"] is not None and (time.time() - _DOCKER_STATS_CACHE["ts"]) < _DOCKER_STATS_TTL:
            return _DOCKER_STATS_CACHE["data"]
        res = _fetch_container_status_uncached()
        _DOCKER_STATS_CACHE["data"] = res
        _DOCKER_STATS_CACHE["ts"] = time.time()
        return res

def _fetch_container_status_uncached():
    try:
        version = docker_get_json("/version")
        api_version = version.get("ApiVersion", "1.41")
        containers = docker_get_json(f"/v{api_version}/containers/json?all=1")
    except Exception as error:
        return {"available": False, "error": f"Docker non raggiungibile: {error}"}

    running = [item for item in containers if item.get("State") == "running"]
    host_cpus = max(1, int(_get_host_cpu_count() or 1))

    # Rimuove i campioni CPU dei container non piu' attivi.
    running_ids_set = {str(item.get("Id", "")) for item in running}
    with _DOCKER_CPU_SAMPLE_LOCK:
        for stale_id in [cid for cid in _DOCKER_CPU_SAMPLES if cid not in running_ids_set]:
            _DOCKER_CPU_SAMPLES.pop(stale_id, None)

    # Aggiorna la cache inspect solo se la lista o lo stato dei container e' cambiato.
    signature = tuple(sorted(
        (str(item.get("Id", "")), str(item.get("State", "")))
        for item in containers
    ))
    meta_cache = _DOCKER_CONTAINER_META_CACHE
    if meta_cache["signature"] != signature:
        running_ids = {str(item.get("Id", "")) for item in running}
        meta_cache["items"] = {
            container_id: meta
            for container_id, meta in meta_cache["items"].items()
            if container_id in running_ids
        }
        meta_cache["signature"] = signature
    missing_meta = [
        item for item in running
        if str(item.get("Id", "")) not in meta_cache["items"]
    ]
    if missing_meta:
        with ThreadPoolExecutor(max_workers=min(8, len(missing_meta))) as pool:
            fetched_meta = list(pool.map(
                lambda item: (
                    str(item.get("Id", "")),
                    _fetch_container_meta(item.get("Id", ""), api_version, host_cpus, item.get("Labels")),
                ),
                missing_meta,
            ))
        for container_id, meta in fetched_meta:
            if meta is not None:
                meta_cache["items"][container_id] = meta

    if running:
        with ThreadPoolExecutor(max_workers=min(8, len(running))) as pool:
            raw_stats = list(pool.map(lambda item: get_one_container_stats(item, api_version), running))
    else:
        raw_stats = []
    stats_by_id = {}
    for item, stat in zip(running, raw_stats):
        if stat is not None:
            stats_by_id[item.get("Id", "")] = stat

    host_ip = _get_container_host_ip()
    container_details = []
    for item in running:
        container_id = str(item.get("Id", ""))
        names = item.get("Names", [])
        name = names[0].lstrip("/") if names else container_id[:12]
        health, has_healthcheck = parse_container_health(item)
        stat = stats_by_id.get(container_id)
        meta = meta_cache["items"].get(container_id)
        if meta:
            cpu_quota = float(meta.get("cpu_quota") or host_cpus)
            has_cpu_limit = bool(meta.get("has_cpu_limit"))
        else:
            cpu_quota = float(host_cpus)
            has_cpu_limit = False
        cpu_percent = None
        if stat is not None and cpu_quota > 0:
            # Percentuale relativa alla quota CPU del container (100% = quota piena).
            cpu_percent = min(100.0, max(0.0, (stat["cpu_cores"] / cpu_quota) * 100.0))
        if meta:
            casaos_meta = meta.get("casaos_meta")
            compose_service = str(meta.get("compose_service") or "")
            compose_project = str(meta.get("compose_project") or "")
        else:
            fallback_labels = _normalize_container_labels(item.get("Labels"))
            casaos_meta = extract_casaos_compose_meta(fallback_labels)
            compose_service = fallback_labels.get("com.docker.compose.service") or ""
            compose_project = fallback_labels.get("com.docker.compose.project") or ""
        web_url = resolve_container_web_url(
            name, item, meta, host_ip, casaos_meta, compose_service, compose_project
        )
        container_details.append({
            "id": container_id,
            "name": name,
            "state": item.get("State", ""),
            "health": health,
            "has_healthcheck": has_healthcheck,
            "cpu_percent": cpu_percent,
            "cpu_quota": cpu_quota,
            "has_cpu_limit": has_cpu_limit,
            "memory_bytes": stat["memory_bytes"] if stat else None,
            "web_url": web_url,
            "icon_url": resolve_container_icon_url(name, web_url, casaos_meta),
            "casaos_meta": casaos_meta,
            "compose_service": compose_service,
            "compose_project": compose_project,
        })
    container_details.sort(key=lambda item: item["name"].lower())
    stats = [item for item in container_details if item["memory_bytes"] is not None]
    top = max(stats, key=lambda item: item["memory_bytes"], default=None)
    # Riepilogo generale riferito all'intero host: somma di (core usati / core host) * 100.
    raw_cpu_values = [
        (stat["cpu_cores"] / float(host_cpus)) * 100.0
        for stat in raw_stats
        if stat is not None
    ]
    healthy = sum(1 for item in container_details if item["health"] == "healthy")
    health_checked = sum(1 for item in container_details if item["has_healthcheck"])
    unhealthy = sum(1 for item in container_details if item["health"] == "unhealthy")
    health_starting = sum(1 for item in container_details if item["health"] == "starting")
    restarting = sum(1 for item in containers if str(item.get("State", "")).lower() == "restarting")
    return {
        "available": True,
        "running": len(running),
        "total": len(containers),
        # Riepilogo generale host-relative (100% = tutti i core dell'host).
        "cpu_percent": sum(raw_cpu_values) if raw_cpu_values else None,
        "memory_bytes": sum(item["memory_bytes"] for item in stats) if stats else None,
        "top_name": top["name"] if top else "N/D",
        "top_memory_bytes": top["memory_bytes"] if top else None,
        "host_memory_bytes": _get_host_memory_total_bytes(),
        "containers": container_details,
        "health": {
            "healthy": healthy,
            "total": health_checked,
            "unhealthy": unhealthy,
            "starting": health_starting,
            "restarting": restarting,
            "warning": unhealthy > 0 or restarting > 0,
        },
        "error": "" if stats or not running else "Statistiche dei container non disponibili.",
    }

def _wud_unavailable(message):
    return {
        "available": False,
        "updates_count": None,
        "watched": None,
        "updates_by_id": {},
        "updates_by_name": {},
        "error": message,
    }

def _fetch_wud_status_uncached():
    if not WUD_URL:
        return _wud_unavailable("WUD non configurato.")
    if not WUD_PASS:
        return _wud_unavailable("Credenziali WUD non configurate.")
    headers = {"Accept": "application/json"}
    token = base64.b64encode(f"{WUD_USER}:{WUD_PASS}".encode("utf-8")).decode("ascii")
    headers["Authorization"] = "Basic " + token
    try:
        request = Request(WUD_URL + "/api/containers", headers=headers)
        with urlopen(request, timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as error:
        return _wud_unavailable(f"WUD non raggiungibile: {error}")
    if not isinstance(payload, list):
        return _wud_unavailable("Risposta WUD non valida.")
    updates_by_id = {}
    updates_by_name = {}
    updates_count = 0
    watched = 0
    for item in payload:
        if not isinstance(item, dict):
            continue
        watched += 1
        if item.get("updateAvailable"):
            updates_count += 1
            container_id = str(item.get("id") or "").strip().lower()
            name = str(item.get("name") or item.get("displayName") or "").strip().lower()
            if container_id:
                updates_by_id[container_id] = True
            if name:
                updates_by_name[name] = True
    return {
        "available": True,
        "updates_count": updates_count,
        "watched": watched,
        "updates_by_id": updates_by_id,
        "updates_by_name": updates_by_name,
        "error": "",
    }

def get_wud_status():
    with _WUD_STATUS_LOCK:
        if _WUD_STATUS_CACHE["data"] is not None and (time.time() - _WUD_STATUS_CACHE["ts"]) < _WUD_STATS_TTL:
            return _WUD_STATUS_CACHE["data"]
        res = _fetch_wud_status_uncached()
        _WUD_STATUS_CACHE["data"] = res
        _WUD_STATUS_CACHE["ts"] = time.time()
        return res

DOCKER_GROUPS_FILE = os.path.join(STATE_DIR, "docker_groups.json")
_DOCKER_GROUP_VALUES = ("main", "support")
_DOCKER_SUPPORT_NAME_SUFFIXES = (
    "-postgres", "-redis", "-meilisearch", "-machine-learning", "-agent", "-db", "-worker",
    "-backend", "-frontend",
)
_docker_groups_lock = threading.Lock()


def load_docker_group_overrides():
    """Legge gli override manuali dei gruppi Home (stato/docker_groups.json)."""
    raw = _nightly_read_json(DOCKER_GROUPS_FILE, {})
    if isinstance(raw, dict) and isinstance(raw.get("groups"), dict):
        raw = raw.get("groups")
    groups = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            name = str(key or "").strip().lower()
            group = str(value or "").strip().lower()
            if name and group in _DOCKER_GROUP_VALUES:
                groups[name] = group
    return groups


def classify_home_docker_group(name, icon_url, overrides=None, casaos_meta=None,
                               compose_service=None, compose_project=None):
    """Classifica un container attivo in 'main' o 'support' per la Home."""
    overrides = load_docker_group_overrides() if overrides is None else overrides
    key = str(name or "").strip().lower()
    if key in overrides:
        return overrides[key]
    if isinstance(casaos_meta, dict) and casaos_meta.get("main"):
        if _container_matches_casaos_main(name, casaos_meta.get("main"), compose_service, compose_project):
            return "main"
        return "support"
    if not icon_url or any(key.endswith(suffix) for suffix in _DOCKER_SUPPORT_NAME_SUFFIXES):
        return "support"
    return "main"


def get_docker_groups_payload():
    return {"ok": True, "groups": load_docker_group_overrides()}


def save_docker_group_override(name, group):
    """Salva/rimuove l'override manuale di un container ('auto' lo riporta alla regola automatica)."""
    clean_name = str(name or "").strip()[:255]
    clean_group = str(group or "").strip().lower()
    if not clean_name:
        return {"ok": False, "error": "Nome container mancante."}
    if clean_group not in ("main", "support", "auto"):
        return {"ok": False, "error": "Gruppo non valido: usa main, support o auto."}
    key = clean_name.lower()
    with _docker_groups_lock:
        groups = load_docker_group_overrides()
        if clean_group == "auto":
            groups.pop(key, None)
        else:
            groups[key] = clean_group
        try:
            _atomic_write_json(DOCKER_GROUPS_FILE, groups)
        except OSError as exc:
            return {"ok": False, "error": f"Salvataggio gruppi Docker non riuscito: {exc}"}
    return {"ok": True, "name": clean_name, "group": clean_group, "groups": groups}


def get_home_docker_telemetry():
    docker = dict(get_container_status())
    containers = [dict(item) for item in docker.get("containers", [])]
    wud = get_wud_status()
    updates_by_id = wud.get("updates_by_id", {})
    updates_by_name = wud.get("updates_by_name", {})
    overrides = load_docker_group_overrides()
    for item in containers:
        container_id = str(item.get("id") or "").lower()
        name = str(item.get("name") or "").lower()
        item["update_available"] = bool(
            updates_by_id.get(container_id) or updates_by_name.get(name)
        )
        item["ui_group"] = classify_home_docker_group(
            item.get("name"),
            item.get("icon_url"),
            overrides,
            casaos_meta=item.get("casaos_meta"),
            compose_service=item.get("compose_service"),
            compose_project=item.get("compose_project"),
        )
    docker["containers"] = containers
    public_wud = {key: value for key, value in wud.items() if key not in ("updates_by_id", "updates_by_name")}
    return {"docker": docker, "wud": public_wud}


def _get_docker_host_ip():
    try:
        with open("/proc/net/route", "r", encoding="utf-8") as f:
            for line in f:
                parts = line.strip().split()
                if len(parts) >= 3 and parts[1] == "00000000":
                    gw = int(parts[2], 16)
                    return ".".join(str((gw >> (8 * i)) & 0xFF) for i in range(4))
    except Exception:
        pass
    return None

def get_gpu_status():
    proto = "http" + "://"
    hosts = ["127.0.0.1", "host.docker.internal"]
    gw = _get_docker_host_ip()
    if gw and gw not in hosts:
        hosts.append(gw)
    urls = [GLANCES_GPU_API_URL] + [proto + h + ":61208/api/" + v + "/gpu" for h in hosts for v in ("5", "4")]
    for url in urls:
        try:
            with urlopen(url, timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
            gpus = payload.get("data", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
            for gpu in gpus:
                usage = gpu.get("proc")
                if isinstance(usage, (int, float)) and not isinstance(usage, bool):
                    return f"{max(0.0, min(100.0, float(usage))):.1f}%"
        except Exception:
            continue
    return "N/D"

def get_cpu_status():
    no_turbo = read_file_safe("/sys/devices/system/cpu/intel_pstate/no_turbo", "N/D")
    epp = read_file_safe("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference", "N/D")

    freqs = [
        int(val) // 1000
        for p in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")
        if (val := read_file_safe(p)).isdigit()
    ]
    avg_freq = f"{sum(freqs) // len(freqs)} MHz" if freqs else "N/D"

    thermal_snapshot = collect_thermal_snapshot()
    package_temp = _thermal_resolve_cpu_temp(thermal_snapshot).get("temp")
    temp = f"{package_temp:.1f} C" if package_temp is not None else "N/D"

    pl1 = read_file_safe("/sys/class/powercap/intel-rapl:0/constraint_0_power_limit_uw")
    pl2 = read_file_safe("/sys/class/powercap/intel-rapl:0/constraint_1_power_limit_uw")
    power_str = "N/D"
    if pl1.isdigit():
        p1_w = int(pl1) // 1_000_000
        p2_w = int(pl2) // 1_000_000 if pl2.isdigit() else 0
        power_str = f"{p1_w}W / {p2_w}W" if p2_w else f"{p1_w}W"

    drv, gov = read_file_safe("/sys/devices/system/cpu/cpu0/cpufreq/scaling_driver", "N/D"), read_file_safe("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor", "N/D")
    if no_turbo == "N/D" and drv != "N/D": no_turbo = f"Driver: {drv}"
    if epp == "N/D" and gov != "N/D": epp = f"Gov: {gov}"
    if power_str == "N/D":
        f1, f2 = read_file_safe("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_min_freq"), read_file_safe("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
        if f1.isdigit() and f2.isdigit(): power_str = f"{int(f1)//1000}-{int(f2)//1000} MHz"
    active_profile = _detect_active_cpu_profile(no_turbo, epp, gov)

    return {
        "no_turbo": no_turbo,
        "epp": epp,
        "freq": avg_freq,
        "temp": temp,
        "power_limit": power_str,
        "active_profile": active_profile,
        "thermal": get_thermal_status(thermal_snapshot),
        "cpu_usage": get_cpu_usage(),
        "cpu_cores": get_cpu_core_usage(),
        "ram_usage": get_ram_usage(),
        "battery": get_battery_status(),
        "brightness": get_backlight_status(),

        "uptime": get_uptime(),
    }


def set_cpu_profile(profile):
    cfg = CPU_PROFILES.get(profile)
    if not cfg:
        return {"ok": False, "output": "Profilo non valido"}

    logs = []
    try:
        # max_perf_pct va scritto prima di no_turbo: in eco riporta il limite al 100%
        # prima di disattivare il Turbo, evitando che la frequenza base resti limitata.
        max_perf_path = "/sys/devices/system/cpu/intel_pstate/max_perf_pct"
        if write_file_safe(max_perf_path, cfg["max_perf_pct"]):
            logs.append(f"Frequenza massima Turbo {cfg['max_perf_pct']}% (max_perf_pct): OK")

        if write_file_safe("/sys/devices/system/cpu/intel_pstate/no_turbo", cfg["no_turbo"]):
            state_lbl = "OFF" if cfg["no_turbo"] == "1" else "ON"
            logs.append(f"Turbo Boost {state_lbl} (no_turbo={cfg['no_turbo']}): OK")

        epp_paths = glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference")
        for p in epp_paths:
            write_file_safe(p, cfg["epp"])
        logs.append(f"EPP impostato su {cfg['epp']} su {len(epp_paths)} core")

        if write_file_safe("/sys/class/powercap/intel-rapl:0/constraint_0_power_limit_uw", cfg["pl1"]):
            write_file_safe("/sys/class/powercap/intel-rapl:0/constraint_1_power_limit_uw", cfg["pl2"])
            logs.append(f"Power Limit impostato a {cfg['label']}")

        if not os.path.exists("/sys/devices/system/cpu/intel_pstate"):
            avail = read_file_safe("/sys/devices/system/cpu/cpu0/cpufreq/scaling_available_governors").split()
            want = "powersave" if profile == "eco" else ("performance" if profile == "performance" else ("schedutil" if "schedutil" in avail else "ondemand"))
            gpaths = glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor")
            ok_g = sum(1 for gp in gpaths if write_file_safe(gp, want))
            logs.append(f"Governor CPU impostato su {want} ({ok_g}/{len(gpaths)} core)")

        return {"ok": True, "output": "\n".join(logs)}
    except Exception as e:
        return {"ok": False, "output": f"Errore: {e}"}


# ---------------------------------------------------------------------------
# Regolatore termico automatico dei profili CPU (stato/thermal_policy.json)
# ---------------------------------------------------------------------------
THERMAL_POLICY_FILE = os.path.join(STATE_DIR, "thermal_policy.json")
THERMAL_HISTORY_FILE = os.path.join(STATE_DIR, "storico_profili_cpu.log")
THERMAL_HISTORY_WINDOW_SEC = 24 * 3600
THERMAL_HISTORY_CATEGORIES = ("performance", "balanced", "eco")
THERMAL_HISTORY_CATEGORY_LABELS = {
    "performance": "Performance",
    "balanced": "Bilanciato",
    "eco": "Eco / Protezione",
}
_THERMAL_HISTORY_PROFILE_MAP = {
    "performance": "performance",
    "balance_power": "balanced",
    "balanced": "balanced",
    "balance": "balanced",
    "power": "eco",
    "powersave": "eco",
    "eco": "eco",
}
_THERMAL_HISTORY_LOCK = threading.Lock()
THERMAL_CPU_SENSOR_KEY = "coretemp_package_id_0"
THERMAL_POLL_INTERVAL = 3.0
THERMAL_REALIGN_COOLDOWN = 20.0
THERMAL_MIN_HYSTERESIS = 4.0
THERMAL_THRESHOLD_MIN = 20.0
THERMAL_THRESHOLD_MAX = 110.0
THERMAL_CPU_CHIPS = ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz", "soc_thermal")
THERMAL_DISK_CHIP_PREFIXES = ("nvme", "drivetemp", "sata", "scsi", "usb", "mmc")
THERMAL_DISK_LABEL_HINTS = ("composite", "nvme", "ssd", "hdd", "disk")
THERMAL_BAND_KEYS = {1: "cool", 2: "warm", 3: "hot"}
THERMAL_BAND_LABELS = {1: "Fresco", 2: "Carico sostenuto", 3: "Protezione termica"}
THERMAL_PROFILE_LABELS = {"eco": "Eco", "balance": "Bilanciato", "performance": "Performance"}
DEFAULT_THERMAL_POLICY = {
    "cool_profile": "performance",
    "warm_enter_c": 78.0,
    "warm_exit_c": 65.0,
    "warm_profile": "balance",
    "hot_enter_c": 85.0,
    "hot_exit_c": 72.0,
    "hot_profile": "eco",
}
THERMAL_DEFAULT_POLICY = {
    "enabled": False,
    "thresholds": {
        "warm_enter": DEFAULT_THERMAL_POLICY["warm_enter_c"],
        "warm_exit": DEFAULT_THERMAL_POLICY["warm_exit_c"],
        "hot_enter": DEFAULT_THERMAL_POLICY["hot_enter_c"],
        "hot_exit": DEFAULT_THERMAL_POLICY["hot_exit_c"],
    },
    "profiles": {
        "cool": DEFAULT_THERMAL_POLICY["cool_profile"],
        "warm": DEFAULT_THERMAL_POLICY["warm_profile"],
        "hot": DEFAULT_THERMAL_POLICY["hot_profile"],
    },
}
_THERMAL_LAST_CHANGE_KEYS = (
    "at", "at_label", "temp", "from_band", "to_band",
    "from_profile", "to_profile", "profile_label", "reason",
)

thermal_policy_lock = threading.Lock()
_thermal_runtime = {
    "band": 0,
    "last_temp": None,
    "last_eval_ts": None,
    "last_apply_ts": None,
    "last_action": "",
    "last_error": "",
}


def _thermal_slug(text):
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").strip().lower()).strip("_")


def collect_thermal_snapshot(hwmon_glob=None):
    """Legge i sensori hwmon in un dict indicizzato da '<chip>_<label>' (es. coretemp_package_id_0).

    I sensori NVMe/disco (es. nvme_sensor_2) vengono inclusi nello snapshot ma mai usati
    dal regolatore termico: viene preferito coretemp_package_id_0 e, se assente, il
    fallback CPU principale di /api/cpu (esclusi sempre NVMe/disco).
    """
    pattern = hwmon_glob or "/sys/class/hwmon/hwmon*"
    sensors = {}
    for hw in sorted(glob.glob(pattern)):
        chip = read_file_safe(os.path.join(hw, "name"), "")
        chip_slug = _thermal_slug(chip) or "hwmon"
        for input_path in sorted(glob.glob(os.path.join(hw, "temp*_input"))):
            raw = read_file_safe(input_path)
            try:
                # sysfs hwmon espone i valori in millidegrees Celsius.
                temp = float(raw) / 1000.0
            except (TypeError, ValueError):
                continue
            if not math.isfinite(temp):
                continue
            match = re.search(r"(temp\d+)_input$", input_path)
            idx = match.group(1) if match else "temp"
            label = read_file_safe(os.path.join(hw, idx + "_label"), "")
            key = f"{chip_slug}_{_thermal_slug(label)}" if label else f"{chip_slug}_{idx}"
            base_key = key
            suffix = 2
            while key in sensors:
                key = f"{base_key}_{suffix}"
                suffix += 1
            sensors[key] = {
                "id": key,
                "temp": round(temp, 1),
                "chip": chip,
                "label": label or idx,
                "path": input_path,
            }
    package = dict(sensors[THERMAL_CPU_SENSOR_KEY]) if THERMAL_CPU_SENSOR_KEY in sensors else None
    return {"ts": time.time(), "sensors": sensors, "cpu_package": package}


def _thermal_valid_temp(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _thermal_sensor_is_disk(sensor, key=""):
    chip = str(sensor.get("chip") or "").strip().lower()
    label = str(sensor.get("label") or "").strip().lower()
    ident = str(sensor.get("id") or key or "").strip().lower()
    for token in (chip, ident):
        if not token:
            continue
        if any(token.startswith(prefix) for prefix in THERMAL_DISK_CHIP_PREFIXES):
            return True
        if re.search(r"(^|_)sd[a-z]($|_)", token):
            return True
    if any(hint in label for hint in THERMAL_DISK_LABEL_HINTS):
        return True
    return False


def _thermal_cpu_sensor_candidates(sensors):
    candidates = []
    if not isinstance(sensors, dict):
        return candidates
    for key, sensor in sensors.items():
        if not isinstance(sensor, dict):
            continue
        if _thermal_sensor_is_disk(sensor, key):
            continue
        chip = str(sensor.get("chip") or "").strip().lower()
        ident = str(sensor.get("id") or key or "").strip().lower()
        if not chip:
            chip = ident.split("_", 1)[0]
        if chip in THERMAL_CPU_CHIPS:
            candidates.append((str(key), sensor))
    return candidates


def collect_thermal_zones(tz_glob=None):
    """Legge /sys/class/thermal/thermal_zone* (fallback CPU su nodi acpi-cpufreq/non Intel)."""
    pattern = tz_glob or "/sys/class/thermal/thermal_zone*"
    zones = {}
    for tz in sorted(glob.glob(pattern)):
        ztype = read_file_safe(os.path.join(tz, "type"), "").strip()
        raw = read_file_safe(os.path.join(tz, "temp"))
        try:
            temp = float(raw) / 1000.0
        except (TypeError, ValueError):
            continue
        if not math.isfinite(temp) or temp <= 0:
            continue
        base = _thermal_slug(ztype) or _thermal_slug(os.path.basename(tz)) or "zone"
        key = base
        suffix = 2
        while key in zones:
            key = f"{base}_{suffix}"
            suffix += 1
        zones[key] = {
            "id": key,
            "type": ztype,
            "temp": round(temp, 1),
            "path": tz,
        }
    return zones


def _thermal_zone_is_disk(zone, key=""):
    text = f"{zone.get('type') or ''} {zone.get('id') or key or ''}".strip().lower()
    if re.search(r"nvme|drivetemp|sata|scsi|usb|mmc|disk|ssd|hdd", text):
        return True
    if re.search(r"(^|_)sd[a-z]($|_)", text):
        return True
    return False


def _thermal_pick_thermal_zone(zones):
    if not isinstance(zones, dict):
        return None
    usable = []
    for key, zone in zones.items():
        if not isinstance(zone, dict):
            continue
        if _thermal_zone_is_disk(zone, key):
            continue
        value = zone.get("temp")
        if not _thermal_valid_temp(value):
            continue
        usable.append((str(key), zone))
    if not usable:
        return None

    def _priority(item):
        ztype = str(item[1].get("type") or item[0]).lower()
        if "x86_pkg_temp" in ztype:
            return 0
        if "acpitz" in ztype:
            return 1
        if "cpu" in ztype or "soc" in ztype:
            return 2
        return 3

    usable.sort(key=lambda item: (_priority(item), item[0]))
    key, zone = usable[0]
    return {
        "temp": float(zone.get("temp")),
        "sensor": str(zone.get("id") or key),
        "source": "fallback_thermal_zone",
    }


def _thermal_resolve_cpu_temp(snapshot=None, zones=None):
    """Risolve la temperatura CPU: package coretemp, poi fallback CPU di /api/cpu.

    Ordine del fallback: thermal_zone* (x86_pkg_temp > acpitz > cpu/soc > altre zone
    non disco), poi media dei sensori hwmon CPU (coretemp/k10temp/zenpower/cpu_thermal/
    acpitz/soc_thermal). I sensori NVMe/disco sono sempre esclusi.
    """
    snap = snapshot if isinstance(snapshot, dict) else collect_thermal_snapshot()
    pkg = snap.get("cpu_package")
    sensors = snap.get("sensors") if isinstance(snap.get("sensors"), dict) else {}
    if not isinstance(pkg, dict):
        pkg = sensors.get(THERMAL_CPU_SENSOR_KEY)
    if isinstance(pkg, dict) and _thermal_valid_temp(pkg.get("temp")):
        return {"temp": float(pkg["temp"]), "sensor": THERMAL_CPU_SENSOR_KEY, "source": "package"}

    try:
        zone_map = zones if isinstance(zones, dict) else collect_thermal_zones()
    except Exception:
        zone_map = {}
    zone = _thermal_pick_thermal_zone(zone_map)
    if zone is not None:
        return zone

    values = []
    for key, sensor in _thermal_cpu_sensor_candidates(sensors):
        value = sensor.get("temp")
        if _thermal_valid_temp(value):
            values.append((key, float(value)))
    if values:
        avg = round(sum(value for _, value in values) / len(values), 1)
        sensor_id = values[0][0] if len(values) == 1 else "cpu_hwmon_avg"
        return {"temp": avg, "sensor": sensor_id, "source": "fallback_hwmon"}
    return {"temp": None, "sensor": None, "source": None}


def get_thermal_package_temp(snapshot=None):
    """Temperatura CPU (degC) per il regolatore.

    Usa coretemp_package_id_0 se presente; altrimenti il fallback CPU principale di
    GET /api/cpu (thermal_zone*/hwmon CPU), escludendo sempre NVMe/disco. None se
    nessun sensore CPU e' disponibile.
    """
    return _thermal_resolve_cpu_temp(snapshot).get("temp")


def _thermal_history_clean_profile(text):
    clean = re.sub(r"\([^)]*\)", "", str(text or ""))
    return clean.strip().lower()


def _thermal_profile_category(profile):
    return _THERMAL_HISTORY_PROFILE_MAP.get(_thermal_history_clean_profile(profile))


def _thermal_history_log_profile(profile):
    clean = _thermal_history_clean_profile(profile)
    if clean == "performance":
        return "performance (Turbo:ON)"
    if clean in ("balance", "balance_power", "balanced"):
        return "balance_power (Turbo:ON)"
    if clean in ("eco", "power", "powersave"):
        return "power (Turbo:OFF)"
    return str(profile or "").strip() or "Avvio"


def parse_thermal_history(path=None):
    """Legge storico_profili_cpu.log e restituisce gli eventi ordinati per timestamp."""
    path = THERMAL_HISTORY_FILE if path is None else path
    events = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
    except OSError:
        return events
    for raw_line in lines:
        line = raw_line.strip()
        if not line or "|" not in line:
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 2:
            continue
        try:
            ts = time.mktime(time.strptime(parts[0], "%Y-%m-%d %H:%M:%S"))
        except (ValueError, OverflowError):
            continue
        if "->" not in parts[1]:
            continue
        old_raw, new_raw = parts[1].split("->", 1)
        from_profile = _thermal_history_clean_profile(old_raw)
        to_profile = _thermal_history_clean_profile(new_raw)
        to_category = _thermal_profile_category(to_profile)
        if not to_category:
            continue
        temp = None
        if len(parts) >= 3:
            match = re.search(r"-?\d+(?:\.\d+)?", parts[2])
            if match:
                try:
                    value = float(match.group(0))
                    if math.isfinite(value):
                        temp = round(value, 1)
                except ValueError:
                    temp = None
        events.append({
            "ts": ts,
            "from_profile": from_profile,
            "to_profile": to_profile,
            "from_category": _thermal_profile_category(from_profile),
            "to_category": to_category,
            "temp": temp,
            "raw": line,
        })
    events.sort(key=lambda item: item["ts"])
    return events


def _append_thermal_history_event(now, from_profile, to_profile, temp):
    """Registra subito un cambio automatico nel log letto dal widget 24H."""
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(now)))
        temp_txt = f"{float(temp):.1f}C" if _thermal_valid_temp(temp) else "N/D"
        line = (
            f"{stamp} | {_thermal_history_log_profile(from_profile)} -> "
            f"{_thermal_history_log_profile(to_profile)} | Temp: {temp_txt}\n"
        )
        directory = os.path.dirname(THERMAL_HISTORY_FILE)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with _THERMAL_HISTORY_LOCK:
            with open(THERMAL_HISTORY_FILE, "a", encoding="utf-8") as handle:
                handle.write(line)
        return True
    except OSError:
        return False


def _thermal_history_current_category(current_profile=None):
    cat = _thermal_profile_category(current_profile) if current_profile else None
    if cat:
        return cat
    try:
        cat = _thermal_profile_category(_get_active_cpu_profile())
        if cat:
            return cat
    except Exception:
        pass
    try:
        with thermal_policy_lock:
            cfg = _load_thermal_policy_locked()
            band = _thermal_runtime.get("band")
            if band in (1, 2, 3):
                cat = _thermal_profile_category((cfg.get("profiles") or {}).get(THERMAL_BAND_KEYS[band]))
                if cat:
                    return cat
            last = cfg.get("last_change") or {}
            cat = _thermal_profile_category(last.get("to_profile"))
            if cat:
                return cat
            cat = _thermal_profile_category((cfg.get("profiles") or {}).get("cool"))
            if cat:
                return cat
    except Exception:
        pass
    return "balanced"


def _thermal_history_percentages(durations, total):
    pct = {}
    raw = {}
    for cat in THERMAL_HISTORY_CATEGORIES:
        raw[cat] = (float(durations.get(cat, 0.0)) / total * 100.0) if total > 0 else 0.0
        pct[cat] = round(raw[cat], 1)
    diff = round(100.0 - sum(pct.values()), 1)
    if total > 0 and abs(diff) >= 0.05:
        if diff > 0:
            idx = max(THERMAL_HISTORY_CATEGORIES, key=lambda cat: (raw[cat] - pct[cat], raw[cat]))
        else:
            idx = max(THERMAL_HISTORY_CATEGORIES, key=lambda cat: (pct[cat] - raw[cat], pct[cat]))
        pct[idx] = round(max(0.0, pct[idx] + diff), 1)
    return pct


def _thermal_history_make_segment(start, end, category, temp, window_sec):
    duration = max(0.0, float(end) - float(start))
    return {
        "category": category,
        "label": THERMAL_HISTORY_CATEGORY_LABELS.get(category, category),
        "start_ts": int(start),
        "end_ts": int(end),
        "start_label": time.strftime("%H:%M", time.localtime(start)),
        "end_label": time.strftime("%H:%M", time.localtime(end)),
        "start_full": time.strftime("%d/%m %H:%M", time.localtime(start)),
        "end_full": time.strftime("%d/%m %H:%M", time.localtime(end)),
        "duration_sec": int(round(duration)),
        "width_pct": round(duration / window_sec * 100.0, 3) if window_sec > 0 else 0.0,
        "temp": temp,
    }


def _thermal_history_internal_events():
    """Ultimo cambio registrato dal regolatore interno (fallback se manca nel log)."""
    try:
        with thermal_policy_lock:
            cfg = _load_thermal_policy_locked()
        last = cfg.get("last_change") if isinstance(cfg.get("last_change"), dict) else None
        if not last:
            return []
        try:
            at = float(last.get("at"))
        except (TypeError, ValueError):
            return []
        if not math.isfinite(at):
            return []
        to_profile = _thermal_history_clean_profile(last.get("to_profile"))
        to_category = _thermal_profile_category(to_profile)
        if not to_category:
            return []
        from_profile = _thermal_history_clean_profile(last.get("from_profile"))
        temp = last.get("temp")
        try:
            temp = round(float(temp), 1) if temp is not None else None
        except (TypeError, ValueError):
            temp = None
        return [{
            "ts": at,
            "from_profile": from_profile,
            "to_profile": to_profile,
            "from_category": _thermal_profile_category(from_profile),
            "to_category": to_category,
            "temp": temp,
            "raw": "thermal_policy.json:last_change",
        }]
    except Exception:
        return []


def get_thermal_history_24h(now=None, path=None, current_profile=None):
    """Timeline dei profili CPU nelle ultime 24 ore con percentuali e cambi."""
    now_ts = float(now) if now is not None else time.time()
    window = float(THERMAL_HISTORY_WINDOW_SEC)
    start_ts = now_ts - window
    events = parse_thermal_history(path)
    for internal in _thermal_history_internal_events():
        duplicate = any(
            abs(ev["ts"] - internal["ts"]) < 2.0 and ev["to_category"] == internal["to_category"]
            for ev in events
        )
        if not duplicate:
            events.append(internal)
    events.sort(key=lambda item: item["ts"])
    valid_events = [ev for ev in events if ev.get("to_category")]

    prior = [ev for ev in valid_events if ev["ts"] <= start_ts]
    state_temp = None
    if prior:
        state = prior[-1]["to_category"]
        state_temp = prior[-1].get("temp")
    else:
        first_in_window = next(
            (ev for ev in valid_events
             if start_ts < ev["ts"] <= now_ts and ev.get("from_category")),
            None,
        )
        if first_in_window is not None:
            state = first_in_window["from_category"]
        else:
            state = _thermal_history_current_category(current_profile)

    segments = []
    cursor = start_ts
    switches = 0
    for ev in valid_events:
        ts = ev["ts"]
        if ts <= start_ts:
            continue
        if ts > now_ts:
            break
        cat = ev["to_category"]
        if cat == state:
            continue
        if ts > cursor:
            segments.append(_thermal_history_make_segment(cursor, ts, state, state_temp, window))
        cursor = max(cursor, ts)
        state = cat
        state_temp = ev.get("temp")
        switches += 1
    if now_ts > cursor:
        segments.append(_thermal_history_make_segment(cursor, now_ts, state, state_temp, window))
    elif not segments:
        segments.append(_thermal_history_make_segment(start_ts, now_ts, state, state_temp, window))

    durations = {cat: 0.0 for cat in THERMAL_HISTORY_CATEGORIES}
    for segment in segments:
        if segment["category"] in durations:
            durations[segment["category"]] += float(segment["duration_sec"])
    total_duration = sum(durations.values()) or window
    pct = _thermal_history_percentages(durations, total_duration)
    for segment in segments:
        segment["pct"] = round(float(segment["duration_sec"]) / total_duration * 100.0, 2) if total_duration > 0 else 0.0

    return {
        "ok": True,
        "generated_at": int(now_ts),
        "window_hours": 24,
        "start_ts": int(start_ts),
        "end_ts": int(now_ts),
        "segments": segments,
        "pct_performance": pct["performance"],
        "pct_balanced": pct["balanced"],
        "pct_eco": pct["eco"],
        "pct": dict(pct),
        "switches_24h": switches,
        "current_category": segments[-1]["category"] if segments else state,
        "categories": dict(THERMAL_HISTORY_CATEGORY_LABELS),
        "source": os.path.basename(path if path is not None else THERMAL_HISTORY_FILE),
    }


def _thermal_default_config():
    return {
        "enabled": False,
        "thresholds": dict(THERMAL_DEFAULT_POLICY["thresholds"]),
        "profiles": dict(THERMAL_DEFAULT_POLICY["profiles"]),
        "last_change": None,
    }


def _thermal_parse_threshold(value, label):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Soglia {label} non valida.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"Soglia {label} non valida.")
    if not math.isfinite(number):
        raise ValueError(f"Soglia {label} non valida.")
    if number < THERMAL_THRESHOLD_MIN or number > THERMAL_THRESHOLD_MAX:
        raise ValueError(
            f"Soglia {label} fuori intervallo ({THERMAL_THRESHOLD_MIN:.0f}-{THERMAL_THRESHOLD_MAX:.0f} °C)."
        )
    return round(number, 1)


def _thermal_validate_thresholds(th):
    if th["warm_enter"] - th["warm_exit"] < THERMAL_MIN_HYSTERESIS - 1e-9:
        raise ValueError("L'isteresi della Fascia 2 (Ingresso - Rientro) deve essere di almeno 4°C.")
    if th["hot_enter"] - th["hot_exit"] < THERMAL_MIN_HYSTERESIS - 1e-9:
        raise ValueError("L'isteresi della Fascia 3 (Ingresso - Rientro) deve essere di almeno 4°C.")
    if th["hot_enter"] <= th["warm_enter"]:
        raise ValueError("La soglia di ingresso della Protezione termica deve essere maggiore di quella di Carico.")
    if th["hot_exit"] <= th["warm_exit"]:
        raise ValueError("La soglia di rientro della Protezione termica deve essere maggiore di quella di Carico.")


def _thermal_build_config(raw, base, strict):
    raw = raw if isinstance(raw, dict) else {}
    thresholds = dict(base["thresholds"])
    if "thresholds" in raw:
        incoming = raw.get("thresholds")
        if not isinstance(incoming, dict):
            if strict:
                raise ValueError("Soglie termiche non valide.")
        else:
            labels = {
                "warm_enter": "ingresso Carico",
                "warm_exit": "rientro Carico",
                "hot_enter": "ingresso Protezione",
                "hot_exit": "rientro Protezione",
            }
            for key in ("warm_enter", "warm_exit", "hot_enter", "hot_exit"):
                if key in incoming:
                    try:
                        thresholds[key] = _thermal_parse_threshold(incoming[key], labels[key])
                    except ValueError:
                        if strict:
                            raise
    try:
        _thermal_validate_thresholds(thresholds)
    except ValueError:
        if strict:
            raise
        thresholds = dict(THERMAL_DEFAULT_POLICY["thresholds"])

    profiles = dict(base["profiles"])
    if "profiles" in raw:
        incoming = raw.get("profiles")
        if not isinstance(incoming, dict):
            if strict:
                raise ValueError("Profili termici non validi.")
        else:
            labels = {
                "cool": "Fascia 1 (Fresco)",
                "warm": "Fascia 2 (Carico sostenuto)",
                "hot": "Fascia 3 (Protezione termica)",
            }
            for key in ("cool", "warm", "hot"):
                if key in incoming:
                    value = str(incoming[key] or "").strip().lower()
                    if value not in CPU_PROFILES:
                        if strict:
                            raise ValueError(f"Profilo non valido per la {labels[key]}.")
                    else:
                        profiles[key] = value

    enabled = bool(base.get("enabled", False))
    if "enabled" in raw:
        if isinstance(raw.get("enabled"), bool):
            enabled = raw["enabled"]
        elif strict:
            raise ValueError("Stato AUTO TERMICO non valido.")

    return {
        "enabled": enabled,
        "thresholds": thresholds,
        "profiles": profiles,
        "last_change": base.get("last_change"),
    }


def _thermal_sanitize_last_change(value):
    if not isinstance(value, dict):
        return None
    return {key: value[key] for key in _THERMAL_LAST_CHANGE_KEYS if key in value}


def _load_thermal_policy_locked():
    raw = _nightly_read_json(THERMAL_POLICY_FILE, {})
    if not isinstance(raw, dict):
        raw = {}
    base = _thermal_default_config()
    base["last_change"] = _thermal_sanitize_last_change(raw.get("last_change"))
    try:
        return _thermal_build_config(raw, base, strict=False)
    except Exception:
        return base


def _write_thermal_policy_locked(cfg):
    payload = {
        "enabled": bool(cfg.get("enabled")),
        "thresholds": dict(cfg.get("thresholds") or THERMAL_DEFAULT_POLICY["thresholds"]),
        "profiles": dict(cfg.get("profiles") or THERMAL_DEFAULT_POLICY["profiles"]),
        "last_change": _thermal_sanitize_last_change(cfg.get("last_change")),
    }
    _atomic_write_json(THERMAL_POLICY_FILE, payload)


def _detect_active_cpu_profile(no_turbo, epp, gov):
    active_profile = "custom"
    if no_turbo in ("0", "1"):
        if no_turbo == "1" or epp == "power":
            active_profile = "eco"
        elif epp == "performance":
            active_profile = "performance"
        else:
            active_profile = "balance"
    else:
        if gov == "powersave":
            active_profile = "eco"
        elif gov == "performance":
            active_profile = "performance"
        elif gov in ("schedutil", "ondemand", "conservative"):
            active_profile = "balance"
    return active_profile


def _get_active_cpu_profile():
    no_turbo = read_file_safe("/sys/devices/system/cpu/intel_pstate/no_turbo", "N/D")
    epp = read_file_safe("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference", "N/D")
    gov = read_file_safe("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor", "N/D")
    return _detect_active_cpu_profile(no_turbo, epp, gov)


def _thermal_target_band(current_band, temp, th):
    if current_band == 1:
        if temp >= th["hot_enter"]:
            return 3
        if temp >= th["warm_enter"]:
            return 2
        return 1
    if current_band == 2:
        if temp >= th["hot_enter"]:
            return 3
        if temp < th["warm_exit"]:
            return 1
        return 2
    if current_band == 3:
        if temp < th["hot_exit"]:
            return 1 if temp < th["warm_exit"] else 2
        return 3
    if temp >= th["hot_enter"]:
        return 3
    if temp >= th["warm_enter"]:
        return 2
    return 1


def _thermal_apply_locked(cfg, temp, now):
    th = cfg["thresholds"]
    profiles = cfg["profiles"]
    runtime = _thermal_runtime
    current_band = runtime["band"] if runtime["band"] in (1, 2, 3) else 0
    target_band = _thermal_target_band(current_band, temp, th)
    profile = profiles[THERMAL_BAND_KEYS[target_band]]
    profile_label = THERMAL_PROFILE_LABELS.get(profile, profile)
    previous_band = current_band if current_band else None
    previous_profile = _get_active_cpu_profile()
    band_changed = previous_band != target_band
    profile_changed = previous_profile != profile

    if profile_changed:
        # Anti-flapping: nella stessa fascia il riallineamento esterno viene
        # applicato al massimo ogni THERMAL_REALIGN_COOLDOWN secondi; un cambio
        # di fascia applica sempre subito.
        if not band_changed:
            last_apply = runtime.get("last_apply_ts")
            if last_apply is not None:
                try:
                    elapsed = float(now) - float(last_apply)
                except (TypeError, ValueError):
                    elapsed = THERMAL_REALIGN_COOLDOWN
                if elapsed < THERMAL_REALIGN_COOLDOWN:
                    runtime["band"] = target_band
                    runtime["last_error"] = ""
                    return {
                        "ok": True,
                        "band": target_band,
                        "profile": profile,
                        "profile_label": profile_label,
                        "changed": False,
                        "temp": round(float(temp), 1),
                        "cooldown_skipped": True,
                    }
        result = set_cpu_profile(profile)
        if not isinstance(result, dict) or not result.get("ok"):
            error = result.get("output") if isinstance(result, dict) else ""
            runtime["last_error"] = error or f"Applicazione profilo {profile_label} non riuscita."
            return {
                "ok": False,
                "error": runtime["last_error"],
                "band": runtime["band"],
                "profile": previous_profile,
                "temp": round(float(temp), 1),
            }
        runtime["last_apply_ts"] = float(now)

    runtime["band"] = target_band
    runtime["last_error"] = ""
    if band_changed or profile_changed:
        if profile_changed:
            _append_thermal_history_event(now, previous_profile, profile, temp)
        if previous_band is None:
            if profile_changed:
                reason = (
                    f"Attivazione AUTO TERMICO: {temp:.1f}°C -> {profile_label} "
                    f"(Fascia {target_band} - {THERMAL_BAND_LABELS[target_band]})"
                )
            else:
                reason = (
                    f"Attivazione AUTO TERMICO: {temp:.1f}°C, Fascia {target_band} "
                    f"({THERMAL_BAND_LABELS[target_band]}), profilo {profile_label} già attivo"
                )
        elif band_changed and profile_changed:
            reason = (
                f"{temp:.1f}°C: Fascia {previous_band} ({THERMAL_BAND_LABELS[previous_band]}) -> "
                f"Fascia {target_band} ({THERMAL_BAND_LABELS[target_band]}), profilo {profile_label}"
            )
        elif band_changed:
            reason = (
                f"{temp:.1f}°C: Fascia {previous_band} ({THERMAL_BAND_LABELS[previous_band]}) -> "
                f"Fascia {target_band} ({THERMAL_BAND_LABELS[target_band]}), profilo confermato {profile_label}"
            )
        else:
            reason = (
                f"{temp:.1f}°C: riallineamento automatico al profilo {profile_label} "
                f"(Fascia {target_band} - {THERMAL_BAND_LABELS[target_band]})"
            )
        cfg["last_change"] = {
            "at": int(now),
            "at_label": time.strftime("%d/%m/%Y %H:%M:%S", time.localtime(now)),
            "temp": round(float(temp), 1),
            "from_band": previous_band,
            "to_band": target_band,
            "from_profile": previous_profile,
            "to_profile": profile,
            "profile_label": profile_label,
            "reason": reason,
        }
        _write_thermal_policy_locked(cfg)
        runtime["last_action"] = reason
    return {
        "ok": True,
        "band": target_band,
        "profile": profile,
        "profile_label": profile_label,
        "changed": band_changed or profile_changed,
        "temp": round(float(temp), 1),
    }


def _thermal_evaluate_locked(cfg, snapshot=None):
    snap = snapshot if isinstance(snapshot, dict) else collect_thermal_snapshot()
    temp = get_thermal_package_temp(snap)
    now = time.time()
    runtime = _thermal_runtime
    runtime["last_eval_ts"] = now
    if temp is None:
        runtime["last_temp"] = None
        runtime["last_error"] = (
            f"Sensore {THERMAL_CPU_SENSOR_KEY} non disponibile e nessun fallback CPU utilizzabile."
        )
        return {"ok": False, "error": runtime["last_error"], "band": runtime["band"]}
    runtime["last_temp"] = round(temp, 1)
    return _thermal_apply_locked(cfg, temp, now)


def thermal_controller_tick():
    with thermal_policy_lock:
        cfg = _load_thermal_policy_locked()
        if not cfg.get("enabled"):
            return {"ok": True, "enabled": False}
        return _thermal_evaluate_locked(cfg)


def thermal_controller_loop(stop_event=None):
    while True:
        if stop_event is not None:
            if stop_event.wait(THERMAL_POLL_INTERVAL):
                break
        else:
            time.sleep(THERMAL_POLL_INTERVAL)
        try:
            thermal_controller_tick()
        except Exception as exc:
            with thermal_policy_lock:
                _thermal_runtime["last_error"] = f"Errore regolatore termico: {exc}"


def pause_thermal_auto_for_manual():
    with thermal_policy_lock:
        cfg = _load_thermal_policy_locked()
        if not cfg.get("enabled"):
            return False
        cfg["enabled"] = False
        _write_thermal_policy_locked(cfg)
        _thermal_runtime["band"] = 0
        _thermal_runtime["last_error"] = ""
        _thermal_runtime["last_action"] = "AUTO TERMICO in pausa per scelta manuale"
        return True


def save_thermal_policy(payload):
    if not isinstance(payload, dict):
        return {"ok": False, "error": "Configurazione termica non valida."}
    with thermal_policy_lock:
        current = _load_thermal_policy_locked()
        try:
            cfg = _thermal_build_config(payload, current, strict=True)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        cfg["last_change"] = current.get("last_change")
        try:
            _write_thermal_policy_locked(cfg)
        except OSError as exc:
            return {"ok": False, "error": f"Salvataggio politica termica non riuscito: {exc}"}
        if not cfg.get("enabled"):
            _thermal_runtime["band"] = 0
            _thermal_runtime["last_error"] = ""
            _thermal_runtime["last_action"] = "AUTO TERMICO disattivato"
            evaluation = {"ok": True, "enabled": False}
        else:
            if not current.get("enabled"):
                _thermal_runtime["band"] = 0
            evaluation = _thermal_evaluate_locked(cfg)
    return {"ok": True, "thermal": get_thermal_status(), "evaluation": evaluation}


def get_thermal_status(snapshot=None):
    with thermal_policy_lock:
        cfg = _load_thermal_policy_locked()
        runtime = dict(_thermal_runtime)
    snap = snapshot if isinstance(snapshot, dict) else collect_thermal_snapshot()
    resolved = _thermal_resolve_cpu_temp(snap)
    temp = resolved.get("temp")
    sensor = resolved.get("sensor") or THERMAL_CPU_SENSOR_KEY
    sensor_source = resolved.get("source")
    th = cfg["thresholds"]
    enabled = bool(cfg.get("enabled"))
    band = runtime.get("band") if runtime.get("band") in (1, 2, 3) else 0
    if enabled and not band and temp is not None:
        if temp >= th["hot_enter"]:
            band = 3
        elif temp >= th["warm_enter"]:
            band = 2
        else:
            band = 1
    band_key = THERMAL_BAND_KEYS.get(band, "cool")
    profile = cfg["profiles"].get(band_key, cfg["profiles"].get("cool"))
    profile_label = THERMAL_PROFILE_LABELS.get(profile, profile)
    if enabled:
        if temp is None:
            auto_text = "AUTO TERMICO: ATTIVO (sensore N/D)"
        else:
            auto_text = f"AUTO TERMICO: ATTIVO ({temp:.1f}°C -> {profile_label})"
    else:
        auto_text = "AUTO TERMICO: MANUALE"
    return {
        "enabled": enabled,
        "thresholds": dict(th),
        "profiles": dict(cfg["profiles"]),
        "current_band": band if enabled else 0,
        "current_band_label": THERMAL_BAND_LABELS.get(band) if enabled and band else None,
        "current_profile": profile if enabled else None,
        "temp": round(temp, 1) if temp is not None else None,
        "sensor": sensor,
        "sensor_source": sensor_source,
        "sensor_available": temp is not None,
        "last_change": cfg.get("last_change"),
        "last_eval_ts": runtime.get("last_eval_ts"),
        "last_action": runtime.get("last_action") or "",
        "last_error": runtime.get("last_error") or "",
        "auto_text": auto_text,
        "profile_labels": dict(THERMAL_PROFILE_LABELS),
        "band_labels": {str(k): v for k, v in THERMAL_BAND_LABELS.items()},
    }


def set_duplicate_progress(message):
    with duplicate_lock:
        duplicate_state["progress"] = message


class DuplicateScanCancelled(Exception):
    pass


def inventory_files(root, label, cancel_event=None, exclude_paths=None):
    inventory = {}
    count = 0
    errors = 0
    last_update = time.monotonic()
    excluded = {os.path.realpath(str(item)) for item in (exclude_paths or []) if item}
    seen_inodes = set()

    def on_walk_error(_error):
        nonlocal errors
        errors += 1

    for current, dirs, names in os.walk(root, topdown=True, followlinks=False, onerror=on_walk_error):
        if cancel_event and cancel_event.is_set():
            raise DuplicateScanCancelled()
        kept = []
        for name in dirs:
            full = os.path.join(current, name)
            if name == ".service_zima-quarantine" or os.path.islink(full):
                continue
            if excluded and os.path.realpath(full) in excluded:
                continue
            kept.append(name)
        dirs[:] = kept
        for name in names:
            if cancel_event and cancel_event.is_set():
                raise DuplicateScanCancelled()
            path = os.path.join(current, name)
            if os.path.islink(path):
                continue
            try:
                if not os.path.isfile(path):
                    continue
                st = os.stat(path, follow_symlinks=False)
                inode_key = (int(st.st_dev), int(st.st_ino))
                if inode_key in seen_inodes:
                    # Hardlink: stesso dato fisico, nessuno spazio recuperabile.
                    continue
                seen_inodes.add(inode_key)
                size = st.st_size
            except OSError:
                errors += 1
                continue
            inventory.setdefault(size, []).append(path)
            count += 1
            now = time.monotonic()
            if now - last_update >= 0.5:
                set_duplicate_progress(f"{label}: individuati {count} file...")
                last_update = now
    return inventory, count, errors


def count_regular_files(root, label, cancel_event=None):
    """Count scannable files without retaining a second in-memory inventory."""
    count = 0
    errors = 0

    def on_walk_error(_error):
        nonlocal errors
        errors += 1

    for current, dirs, names in os.walk(root, topdown=True, followlinks=False, onerror=on_walk_error):
        if cancel_event and cancel_event.is_set():
            raise DuplicateScanCancelled()
        dirs[:] = [name for name in dirs if name != ".service_zima-quarantine" and not os.path.islink(os.path.join(current, name))]
        for name in names:
            if cancel_event and cancel_event.is_set():
                raise DuplicateScanCancelled()
            path = os.path.join(current, name)
            if os.path.islink(path):
                continue
            try:
                if os.path.isfile(path):
                    count += 1
            except OSError:
                errors += 1
    set_duplicate_progress(f"Conteggio completato: {label.lower()}, {count} file.")
    return count, errors


def sha256_file(path, cancel_event=None):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            if cancel_event and cancel_event.is_set():
                raise DuplicateScanCancelled()
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


# Cache persistente degli hash: un hash viene riutilizzato solo se
# percorso, device, inode, dimensione, mtime e ctime coincidono.
DUPLICATE_HASH_CACHE = os.path.join(INTEGRATO_CACHE_DIR, "service_zima_hash_cache.sqlite3")
HASH_CACHE_TOUCH_INTERVAL = 7 * 24 * 3600
HASH_CACHE_RETENTION_SECONDS = 90 * 24 * 3600
_duplicate_cache_lock = threading.Lock()
_duplicate_cache_db = None
_duplicate_cache_initialized = False


def _get_duplicate_cache_db():
    """Apre una sola connessione SQLite riutilizzabile per tutta la vita del processo."""
    global _duplicate_cache_db, _duplicate_cache_initialized
    if _duplicate_cache_db is None:
        os.makedirs(os.path.dirname(DUPLICATE_HASH_CACHE), exist_ok=True)
        _duplicate_cache_db = sqlite3.connect(
            DUPLICATE_HASH_CACHE, timeout=10, check_same_thread=False
        )
        _duplicate_cache_db.execute("PRAGMA busy_timeout=10000")
        _duplicate_cache_db.execute("PRAGMA journal_mode=WAL")
        _duplicate_cache_db.execute("PRAGMA synchronous=NORMAL")
    if not _duplicate_cache_initialized:
        _duplicate_cache_db.execute("""
            CREATE TABLE IF NOT EXISTS hashes (
                path TEXT PRIMARY KEY, dev INTEGER NOT NULL, inode INTEGER NOT NULL,
                size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
                ctime_ns INTEGER NOT NULL, digest TEXT NOT NULL,
                last_used INTEGER NOT NULL DEFAULT 0
            )
        """)
        columns = {row[1] for row in _duplicate_cache_db.execute("PRAGMA table_info(hashes)")}
        if "last_used" not in columns:
            _duplicate_cache_db.execute("ALTER TABLE hashes ADD COLUMN last_used INTEGER NOT NULL DEFAULT 0")
        _duplicate_cache_db.commit()
        _duplicate_cache_initialized = True
    return _duplicate_cache_db


def _cache_fingerprint(path):
    st = os.stat(path, follow_symlinks=False)
    return (int(st.st_dev) & 0x7FFFFFFFFFFFFFFF, int(st.st_ino) & 0x7FFFFFFFFFFFFFFF, int(st.st_size) & 0x7FFFFFFFFFFFFFFF, int(st.st_mtime_ns) & 0x7FFFFFFFFFFFFFFF, int(st.st_ctime_ns) & 0x7FFFFFFFFFFFFFFF)


def _cached_sha256_file(path, cancel_event=None):
    real_path = os.path.realpath(path)
    try:
        fingerprint = _cache_fingerprint(path)
        now_ts = int(time.time())
        hit_digest = None
        with _duplicate_cache_lock:
            db = _get_duplicate_cache_db()
            row = db.execute(
                "SELECT dev,inode,size,mtime_ns,ctime_ns,digest,last_used FROM hashes WHERE path=?",
                (real_path,)
            ).fetchone()
            if row and tuple(row[:5]) == tuple(fingerprint):
                hit_digest = row[5]
                if now_ts - int(row[6] or 0) > HASH_CACHE_TOUCH_INTERVAL:
                    try:
                        db.execute("UPDATE hashes SET last_used=? WHERE path=?", (now_ts, real_path))
                        db.commit()
                    except sqlite3.Error:
                        pass
        if hit_digest is not None:
            with duplicate_lock:
                duplicate_state["cache_hits"] += 1
            return hit_digest
    except (OSError, sqlite3.Error, OverflowError):
        fingerprint = None

    digest = sha256_file(path, cancel_event)
    with duplicate_lock:
        duplicate_state["hashes_calculated"] += 1

    # Non memorizzare l'hash se il file è cambiato mentre veniva letto.
    try:
        after = _cache_fingerprint(path)
        if fingerprint is not None and after == fingerprint:
            with _duplicate_cache_lock:
                db = _get_duplicate_cache_db()
                db.execute(
                    "INSERT OR REPLACE INTO hashes(path,dev,inode,size,mtime_ns,ctime_ns,digest,last_used) VALUES(?,?,?,?,?,?,?,?)",
                    (real_path, *fingerprint, digest, int(time.time()))
                )
                db.commit()
    except (OSError, sqlite3.Error, OverflowError):
        pass
    return digest


def cleanup_hash_cache():
    """Rimuove dalla cache gli hash di file spariti (su volumi montati) o non usati da 90 giorni."""
    removed = 0
    now_ts = int(time.time())
    cutoff = now_ts - HASH_CACHE_RETENTION_SECONDS
    mount_state = {}

    def _volume_mounted(path):
        parts = path.split(os.sep)
        if len(parts) < 3:
            return True
        if parts[1] == "media" and len(parts) >= 4:
            root = os.sep + os.path.join(parts[1], parts[2])
        else:
            root = os.sep + parts[1]
        if root not in mount_state:
            try:
                mount_state[root] = storage.is_disk_mounted(root)
            except Exception:
                mount_state[root] = False
        return mount_state[root]

    with _duplicate_cache_lock:
        try:
            db = _get_duplicate_cache_db()
        except (sqlite3.Error, OSError):
            return 0

    last_rowid = 0
    backfilled = 0
    while True:
        with _duplicate_cache_lock:
            try:
                rows = db.execute(
                    "SELECT rowid, path, last_used FROM hashes WHERE rowid > ? ORDER BY rowid LIMIT 2000",
                    (last_rowid,)
                ).fetchall()
            except sqlite3.Error:
                return removed
        if not rows:
            break
        last_rowid = rows[-1][0]
        to_delete = []
        backfill = []
        recent_cutoff = now_ts - HASH_CACHE_TOUCH_INTERVAL
        for rowid, path, last_used in rows:
            last_used_int = int(last_used or 0)
            try:
                exists = os.path.exists(path)
            except OSError:
                exists = False
            if last_used_int <= 0:
                # Record migrati dalla versione precedente: verifica esistenza e assegna last_used.
                if exists:
                    backfill.append(rowid)
                elif _volume_mounted(str(path)):
                    to_delete.append(rowid)
                continue
            if last_used_int < cutoff:
                to_delete.append(rowid)
                continue
            if last_used_int >= recent_cutoff:
                continue
            if not exists and _volume_mounted(str(path)):
                to_delete.append(rowid)
        if to_delete or backfill:
            with _duplicate_cache_lock:
                try:
                    for start in range(0, len(to_delete), 500):
                        chunk = to_delete[start:start + 500]
                        db.execute("DELETE FROM hashes WHERE rowid IN (%s)" % ",".join("?" * len(chunk)), chunk)
                    for start in range(0, len(backfill), 500):
                        chunk = backfill[start:start + 500]
                        db.execute("UPDATE hashes SET last_used=? WHERE rowid IN (%s)" % ",".join("?" * len(chunk)), [now_ts, *chunk])
                    db.commit()
                    removed += len(to_delete)
                    backfilled += len(backfill)
                except sqlite3.Error:
                    pass
        time.sleep(0.02)
    if removed or backfilled:
        with _duplicate_cache_lock:
            try:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
    if removed >= 500:
        # Compatta il file SQLite solo se non è in corso una scansione.
        with duplicate_lock:
            scan_running = duplicate_state["running"]
        if not scan_running:
            with _duplicate_cache_lock:
                try:
                    db.commit()
                    db.execute("VACUUM")
                    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
    return removed


def _hash_cache_cleanup_loop():
    time.sleep(120)
    while True:
        retry_after = 24 * 3600
        try:
            with duplicate_lock:
                busy = duplicate_state["running"]
            if busy:
                retry_after = 3600
            else:
                removed = cleanup_hash_cache()
                if removed:
                    print(f"Pulizia cache hash: rimossi {removed} record obsoleti", flush=True)
        except Exception:
            pass
        time.sleep(retry_after)


def hash_inventory(inventory, common_sizes, label, total, cancel_event=None):
    hashes = {}
    errors = 0
    scanned = 0
    last_update = time.monotonic()
    for size in common_sizes:
        for path in inventory.get(size, []):
            try:
                digest = _cached_sha256_file(path, cancel_event)
            except OSError:
                errors += 1
                continue
            hashes.setdefault((size, digest), []).append(path)
            scanned += 1
            now = time.monotonic()
            if now - last_update >= 0.5:
                set_duplicate_progress(f"{label}: calcolati {scanned} di {total} file candidati...")
                last_update = now
    return hashes, errors


def _collect_czkawka_entries(value, entries):
    if isinstance(value, dict):
        path = value.get("path")
        size = value.get("size")
        digest = value.get("hash")
        if isinstance(path, str) and isinstance(size, (int, float)) and isinstance(digest, str) and digest:
            entries.append((path, int(size), digest))
        for child in value.values():
            _collect_czkawka_entries(child, entries)
    elif isinstance(value, list):
        for child in value:
            _collect_czkawka_entries(child, entries)


def _terminate_duplicate_process(process):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run_czkawka_duplicate_scan(path_a, path_b=None, single=False, excluded_directories=None, min_size_bytes=10240, max_threads=None):
    """Find duplicates with Czkawka; supports explicit directory exclusions for NAS bind mounts."""
    global duplicate_process
    binary = os.path.join(APP_DIR, "tools", "czkawka_cli")
    if not os.path.isfile(binary) or not os.access(binary, os.X_OK):
        raise RuntimeError("Czkawka non è installato nel container. Aggiorna il compose e ricrea service_zima.")

    set_duplicate_progress("Czkawka: ricerca precisa dei duplicati in una cartella..." if single else "Czkawka: confronto preciso del contenuto in corso...")
    with tempfile.TemporaryDirectory(prefix="service-zima-czkawka-") as temp_dir:
        json_path = os.path.join(temp_dir, "results.json")
        log_path = os.path.join(temp_dir, "czkawka.log")
        command = [binary, "dup", "--directories", path_a if single else path_b]
        if not single:
            command.extend(["--reference-directories", path_a])
        excl = list(excluded_directories or []) + [os.path.join(b, n) for b in ([path_a] if single else [path_a, path_b]) if b for n in (".trash", "$RECYCLE.BIN", "System Volume Information", ".service_zima-quarantine", "lost+found")]
        for excluded_path in excl:
            excluded_path = os.path.abspath(str(excluded_path))
            if os.path.isdir(excluded_path):
                command.extend(["--excluded-directories", excluded_path])
        command.extend([
            "--minimal-file-size", str(int(min_size_bytes)),
            "--use-prehash-cache",
            "--do-not-print-results",
            "--pretty-file-to-save", json_path,
        ])
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = os.path.join(NIGHTLY_DIR, "czkawka_config")
        env["XDG_CACHE_HOME"] = os.path.join(NIGHTLY_DIR, "czkawka_cache")
        os.makedirs(env["XDG_CONFIG_HOME"], exist_ok=True)
        os.makedirs(env["XDG_CACHE_HOME"], exist_ok=True)
        if not max_threads and any(x and str(x).startswith("/media/") for x in (path_a, path_b)): max_threads = 2
        if max_threads: env["RAYON_NUM_THREADS"] = str(max_threads)
        with open(log_path, "w+", encoding="utf-8") as log_file:
            process = subprocess.Popen(command, stdout=log_file, stderr=subprocess.STDOUT, env=env)
            with duplicate_process_lock:
                duplicate_process = process
            try:
                while process.poll() is None:
                    if duplicate_cancel_event.wait(0.5):
                        _terminate_duplicate_process(process)
                        raise DuplicateScanCancelled()
                    try:
                        log_file.flush(); log_file.seek(0)
                        txt = log_file.read()[-4000:]
                        sp, sl = 10, "1/4 Raccolta file..."
                        if "Starting full hashing" in txt or "check_files_hash" in txt: sp, sl = 80, "4/4 Hash completo BLAKE3..."
                        elif "Starting calculating prehash" in txt or "prehashing" in txt: sp, sl = 55, "3/4 Pre-hash BLAKE3..."
                        elif "check_file_size" in txt or "check_files_size" in txt: sp, sl = 30, "2/4 Confronto dimensioni..."
                        with nightly_lock:
                            if nightly_state.get("running"): nightly_state.update({"sub_pct": sp, "sub_label": sl})
                    except Exception: pass
            finally:
                if process.poll() is None:
                    _terminate_duplicate_process(process)
                with duplicate_process_lock:
                    if duplicate_process is process:
                        duplicate_process = None
            return_code = process.returncode
            log_file.flush()
            log_file.seek(0)
            log_tail = log_file.read()[-3000:]

        if duplicate_cancel_event.is_set():
            raise DuplicateScanCancelled()
        if return_code not in (0, 11):
            detail = log_tail.strip()
            raise RuntimeError(f"Czkawka è terminato con codice {return_code}. {detail}".strip())
        if not os.path.isfile(json_path):
            if return_code == 0:
                return []
            raise RuntimeError("Czkawka ha segnalato corrispondenze ma non ha prodotto il file JSON dei risultati.")

        parsed_path = os.path.join(temp_dir, "parsed.json")
        subprocess.run([sys.executable or "python3", os.path.join(APP_DIR, "czkawka_parser.py"), json_path, parsed_path, path_a, path_b or "", "1" if single else "0"], check=True)
        with open(parsed_path, "r", encoding="utf-8") as pf: data = json.load(pf)
        if return_code == 11 and not data["count"]: raise RuntimeError("Il JSON di Czkawka non contiene file leggibili.")
        if return_code == 11 and not data["results"]: raise RuntimeError("Czkawka ha trovato corrispondenze, ma nessuna azione è disponibile.")
        return data["results"]

def run_single_folder_duplicate_scan(root, mode="sha256", exclude_paths=None):
    """Find identical files within one tree; retain one reference per group."""
    excludes = _excludes_for_root(root, list(exclude_paths or []) + NIGHTLY_DEFAULT_EXCLUDES)
    inventory, count, errors = inventory_files(root, "Cartella selezionata", duplicate_cancel_event, exclude_paths=excludes)
    with duplicate_lock:
        duplicate_state["files_a"] = count
        duplicate_state["files_b"] = count
        duplicate_state["errors"] += errors
    results = []
    if mode == "size":
        set_duplicate_progress("Raggruppamento rapido per dimensione esatta...")
        for size, paths in inventory.items():
            if duplicate_cancel_event.is_set():
                raise DuplicateScanCancelled()
            if len(paths) > 1:
                ordered = sorted(paths, key=str.lower)
                results.append({"size": size, "paths_a": [os.path.relpath(ordered[0], root)],
                                "paths_b": [os.path.relpath(x, root) for x in ordered[1:]]})
    else:
        skip = {".trash", "$RECYCLE.BIN", "System Volume Information", ".service_zima-quarantine", "lost+found"}

        def _is_skipped(file_path):
            try:
                parts = os.path.relpath(file_path, root).split(os.sep)
            except ValueError:
                parts = file_path.split(os.sep)
            if any(part in skip for part in parts):
                return True
            # /DATA/.media/<disco> è solo l'esposizione bind dei volumi già visti
            # in /media/<disco>: lo si esclude solo quando è dentro la radice scansita.
            return bool(parts) and parts[0] == ".media"

        cand = {sz: [fp for fp in ps if not _is_skipped(fp)] for sz, ps in inventory.items() if len(ps) > 1}
        cand = {sz: ps for sz, ps in cand.items() if len(ps) > 1}
        tot_c, done_c = sum(len(ps) for ps in cand.values()), 0
        set_duplicate_progress(f"Verifica SHA-256 su {tot_c} file candidati...")
        for size, paths in cand.items():
            buckets = {}
            for index, path in enumerate(paths, 1):
                done_c += 1
                if done_c % 25 == 0:
                    pct = 15 + int(80 * done_c / max(tot_c, 1))
                    with nightly_lock:
                        if nightly_state.get("running"): nightly_state.update({"sub_pct": pct, "sub_label": f"SHA-256: {done_c}/{tot_c}"})

                try:
                    digest = _cached_sha256_file(path, duplicate_cancel_event)
                except OSError:
                    errors += 1
                    continue
                buckets.setdefault(digest, []).append(path)
                if index % 25 == 0:
                    set_duplicate_progress(f"Verifica SHA-256: {index} di {len(paths)} file della stessa dimensione...")
            for digest, matches in buckets.items():
                if len(matches) > 1:
                    ordered = sorted(matches, key=str.lower)
                    results.append({"size": size, "digest": digest,
                                    "paths_a": [os.path.relpath(ordered[0], root)],
                                    "paths_b": [os.path.relpath(x, root) for x in ordered[1:]]})
    results.sort(key=lambda item: (-item["size"], item["paths_a"][0].lower()))
    with duplicate_lock:
        duplicate_state["results"] = results
        duplicate_state["matched_a"] = len(results)
        duplicate_state["matched_b"] = sum(len(group["paths_b"]) for group in results)
        duplicate_state["errors"] += errors if mode == "sha256" else 0
        duplicate_state["progress"] = f"Completato: trovati {len(results)} gruppi di duplicati nella cartella."


def run_duplicate_scan(path_a, path_b, mode="sha256", engine="integrated"):
    started_at = time.monotonic()
    try:
        with duplicate_lock:
            scan_scope = duplicate_state.get("scope", "compare")
        if scan_scope == "single":
            if engine == "czkawka":
                results = run_czkawka_duplicate_scan(path_a, single=True)
                if duplicate_cancel_event.is_set():
                    raise DuplicateScanCancelled()
                set_duplicate_progress("Conteggio dei file nella cartella per verificare la copertura...")
                count, errors = count_regular_files(path_a, "Cartella selezionata", duplicate_cancel_event)
                with duplicate_lock:
                    duplicate_state["results"] = results
                    duplicate_state["files_a"] = count
                    duplicate_state["files_b"] = count
                    duplicate_state["matched_a"] = len(results)
                    duplicate_state["matched_b"] = sum(len(group["paths_b"]) for group in results)
                    duplicate_state["errors"] += errors
                    duplicate_state["progress"] = f"Completato con Czkawka: trovati {len(results)} gruppi di duplicati nella cartella."
                return
            run_single_folder_duplicate_scan(path_a, mode)
            return
        if engine == "czkawka":
            results = run_czkawka_duplicate_scan(path_a, path_b)
            if duplicate_cancel_event.is_set():
                raise DuplicateScanCancelled()
            set_duplicate_progress("Conteggio dei file nelle due cartelle per verificare la copertura...")
            count_a, errors_a = count_regular_files(path_a, "Prima cartella", duplicate_cancel_event)
            count_b, errors_b = count_regular_files(path_b, "Seconda cartella", duplicate_cancel_event)
            matched_a = len({path for group in results for path in group["paths_a"]})
            matched_b = len({path for group in results for path in group["paths_b"]})
            with duplicate_lock:
                duplicate_state["results"] = results
                duplicate_state["files_a"] = count_a
                duplicate_state["files_b"] = count_b
                duplicate_state["matched_a"] = matched_a
                duplicate_state["matched_b"] = matched_b
                duplicate_state["errors"] += errors_a + errors_b
                duplicate_state["progress"] = f"Completato con Czkawka: trovati {len(results)} gruppi di file identici."
            return

        set_duplicate_progress("Analisi file nella prima cartella...")
        inventory_a, count_a, errors_a = inventory_files(path_a, "Prima cartella", duplicate_cancel_event)
        with duplicate_lock:
            duplicate_state["files_a"] = count_a
            duplicate_state["errors"] += errors_a

        set_duplicate_progress("Analisi file nella seconda cartella...")
        inventory_b, count_b, errors_b = inventory_files(path_b, "Seconda cartella", duplicate_cancel_event)
        with duplicate_lock:
            duplicate_state["files_b"] = count_b
            duplicate_state["errors"] += errors_b

        common_sizes = sorted(set(inventory_a).intersection(inventory_b))
        candidates_a = sum(len(inventory_a[size]) for size in common_sizes)
        candidates_b = sum(len(inventory_b[size]) for size in common_sizes)
        results = []
        if mode == "size":
            set_duplicate_progress("Confronto rapido delle dimensioni esatte in byte...")
            for size in common_sizes:
                if duplicate_cancel_event.is_set():
                    raise DuplicateScanCancelled()
                results.append({
                    "size": size,
                    "paths_a": sorted(os.path.relpath(p, path_a) for p in inventory_a[size]),
                    "paths_b": sorted(os.path.relpath(p, path_b) for p in inventory_b[size]),
                })
        else:
            set_duplicate_progress("Confronto contenuti dei file con dimensioni compatibili...")
            hashes_a, hash_errors_a = hash_inventory(inventory_a, common_sizes, "Prima cartella", candidates_a, duplicate_cancel_event)
            hashes_b, hash_errors_b = hash_inventory(inventory_b, common_sizes, "Seconda cartella", candidates_b, duplicate_cancel_event)
            for size, digest in set(hashes_a).intersection(hashes_b):
                if duplicate_cancel_event.is_set():
                    raise DuplicateScanCancelled()
                results.append({
                    "size": size,
                    "digest": digest,
                    "paths_a": sorted(os.path.relpath(p, path_a) for p in hashes_a[(size, digest)]),
                    "paths_b": sorted(os.path.relpath(p, path_b) for p in hashes_b[(size, digest)]),
                })
        if duplicate_cancel_event.is_set():
            raise DuplicateScanCancelled()
        results.sort(key=lambda item: (-item["size"], item["paths_a"][0].lower()))
        with duplicate_lock:
            duplicate_state["results"] = results
            duplicate_state["matched_a"] = len({path for group in results for path in group["paths_a"]})
            duplicate_state["matched_b"] = len({path for group in results for path in group["paths_b"]})
            if mode != "size":
                duplicate_state["errors"] += hash_errors_a + hash_errors_b
            duplicate_state["progress"] = (
                f"Completato: trovati {len(results)} gruppi di possibili corrispondenze per dimensione."
                if mode == "size" else
                f"Completato: trovati {len(results)} gruppi di file identici."
            )
    except DuplicateScanCancelled:
        with duplicate_lock:
            duplicate_state["results"] = []
            duplicate_state["progress"] = "Scansione interrotta. I risultati parziali sono stati scartati."
    except Exception as e:
        with duplicate_lock:
            duplicate_state["results"] = []
            duplicate_state["progress"] = f"Errore durante il confronto: {e}"
    finally:
        global duplicate_process
        with duplicate_process_lock:
            if duplicate_process is not None and duplicate_process.poll() is not None:
                duplicate_process = None
        with duplicate_lock:
            duplicate_state["duration_seconds"] = round(time.monotonic() - started_at, 2)
            duplicate_state["running"] = False
            duplicate_state["task"] = ""


def perform_duplicate_action(group_index, action):
    with duplicate_lock:
        with power_lock:
            if power_state["running"]:
                return {"ok": False, "error": "È già in corso una procedura di spegnimento o riavvio."}
        if duplicate_state["running"]:
            return {"ok": False, "error": "È già in corso un'operazione sui duplicati."}
        if duplicate_state["mode"] == "size":
            return {"ok": False, "error": "Le azioni sono disponibili solo dopo un confronto preciso del contenuto."}
        groups = duplicate_state["results"]
        if group_index == "all":
            selected_groups = [(index, dict(group)) for index, group in enumerate(groups)]
        elif type(group_index) is int and 0 <= group_index < len(groups):
            selected_groups = [(group_index, dict(groups[group_index]))]
        else:
            return {"ok": False, "error": "Il gruppo selezionato non è più disponibile. Ripeti il confronto."}
        if not selected_groups:
            return {"ok": False, "error": "Non ci sono duplicati da gestire."}
        path_a = duplicate_state["path_a"]
        path_b = duplicate_state["path_b"]
        single_scope = duplicate_state.get("scope") == "single"
        duplicate_state["running"] = True

    completed = 0
    skipped = 0
    completed_by_group = {}
    total_files = sum(len(group.get("paths_b", [])) for _, group in selected_groups)
    processed_files = 0
    quarantine = os.path.join(path_b, ".service_zima-quarantine")
    try:
        if action not in ("move", "delete"):
            return {"ok": False, "error": "Azione non riconosciuta."}
        if not storage.is_safe_path(path_a, require_destructive=False) or not storage.is_safe_path(path_b, require_destructive=True) or not storage.is_disk_mounted(path_a) or not storage.is_disk_mounted(path_b):
            return {"ok": False, "error": "Uno dei dischi non è più disponibile o la destinazione è un volume di rete: nessun file è stato modificato."}
        if not single_scope and os.path.commonpath([path_a, path_b]) in (path_a, path_b):
            return {"ok": False, "error": "Le cartelle si sovrappongono: nessun file è stato modificato."}

        for group_position, (result_index, group) in enumerate(selected_groups, start=1):
            reference_digests = set()
            for relative_a in group.get("paths_a", []):
                candidate_a = os.path.realpath(os.path.join(path_a, relative_a))
                try:
                    if os.path.commonpath([path_a, candidate_a]) == path_a and not os.path.islink(os.path.join(path_a, relative_a)) and os.path.isfile(candidate_a):
                        reference_digests.add(sha256_file(candidate_a))
                except (OSError, ValueError):
                    continue

            for relative_b in group.get("paths_b", []):
                processed_files += 1
                set_duplicate_progress(f"Verifica e {'spostamento' if action == 'move' else 'eliminazione'}: {processed_files}/{total_files} file (gruppo {group_position}/{len(selected_groups)})...")
                candidate_b = os.path.realpath(os.path.join(path_b, relative_b))
                try:
                    if os.path.commonpath([path_b, candidate_b]) != path_b or os.path.islink(os.path.join(path_b, relative_b)) or not os.path.isfile(candidate_b):
                        skipped += 1
                        continue
                    digest_b = sha256_file(candidate_b)
                    if digest_b not in reference_digests:
                        skipped += 1
                        continue

                    if action == "delete":
                        os.unlink(candidate_b)
                    else:
                        destination = os.path.join(quarantine, relative_b)
                        os.makedirs(os.path.dirname(destination), exist_ok=True)
                        real_parent = os.path.realpath(os.path.dirname(destination))
                        if os.path.commonpath([quarantine, real_parent]) != quarantine:
                            skipped += 1
                            continue
                        base, extension = os.path.splitext(destination)
                        unique_destination = destination
                        suffix = 1
                        while os.path.lexists(unique_destination):
                            unique_destination = f"{base} ({suffix}){extension}"
                            suffix += 1
                        os.rename(candidate_b, unique_destination)
                    completed += 1
                    completed_by_group.setdefault(result_index, set()).add(relative_b)
                except (OSError, ValueError):
                    skipped += 1

        verb = "spostati nella quarantena" if action == "move" else "eliminati"
        message = f"Completato: {completed} file {verb}."
        if skipped:
            message += f" {skipped} saltati perché cambiati, mancanti o non accessibili."
        with duplicate_lock:
            for result_index in sorted(completed_by_group, reverse=True):
                current_group = duplicate_state["results"][result_index]
                current_group["paths_b"] = [path for path in current_group["paths_b"] if path not in completed_by_group[result_index]]
                if not current_group["paths_b"]:
                    duplicate_state["results"].pop(result_index)
        set_duplicate_progress(message)
        return {"ok": True, "completed": completed, "skipped": skipped, "message": message}
    finally:
        with duplicate_lock:
            duplicate_state["running"] = False

def set_power_state(running=None, progress=None, error=None):
    with power_lock:
        if running is not None:
            power_state["running"] = running
        if progress is not None:
            power_state["progress"] = progress
        if error is not None:
            power_state["error"] = error


def list_active_vms():
    rc, output = run_on_host("virsh list --name", timeout=15)
    return rc, [line.strip() for line in output.splitlines() if line.strip()]


def run_power_action(action):
    try:
        with duplicate_lock:
            duplicate_running = duplicate_state["running"]
        if duplicate_running:
            raise RuntimeError("Operazione di confronto ancora in corso; richiesta annullata.")

        set_power_state(progress="Verifico le macchine virtuali attive...")
        rc, vms = list_active_vms()
        if rc != 0:
            raise RuntimeError("Non riesco a verificare le VM con virsh; il sistema non verra spento.")

        for vm in vms:
            rc, state = run_on_host(f"virsh domstate {shlex.quote(vm)}", timeout=15)
            if rc != 0:
                raise RuntimeError(f"Non riesco a verificare lo stato della VM {vm}; il sistema non verra spento.")
            if "paused" in state.lower():
                raise RuntimeError(f"La VM {vm} e in pausa. Riprendila o arrestala manualmente prima di procedere.")

        if vms:
            set_power_state(progress=f"Invio richiesta di arresto ordinato a {len(vms)} VM...")
            for vm in vms:
                rc, output = run_on_host(f"virsh shutdown {shlex.quote(vm)}", timeout=20)
                if rc != 0:
                    detail = output.strip() or "virsh ha restituito un errore"
                    raise RuntimeError(f"Arresto della VM {vm} non riuscito: {detail}. Il sistema non verra spento.")

            deadline = time.monotonic() + 180
            while True:
                rc, remaining = list_active_vms()
                if rc != 0:
                    raise RuntimeError("Non riesco piu a verificare le VM; il sistema non verra spento.")
                if not remaining:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("Timeout: VM ancora attive: " + ", ".join(remaining) + ". Il sistema non verra spento.")
                set_power_state(progress="Attendo lo spegnimento ordinato: " + ", ".join(remaining))
                time.sleep(2)

        set_power_state(progress="VM arrestate; invio il comando di sistema...")
        command = "poweroff" if action == "poweroff" else "reboot"
        rc, output = run_on_host(f"systemctl --no-block {command}", timeout=15)
        if rc != 0:
            detail = output.strip() or "systemctl ha restituito un errore"
            raise RuntimeError(f"Comando di {command} non riuscito: {detail}")
        set_power_state(running=False, progress=("Spegnimento ordinato avviato." if action == "poweroff" else "Riavvio ordinato avviato."))
    except Exception as e:
        set_power_state(running=False, progress="Operazione interrotta.", error=str(e))

def build_cron_command(src, dst, mode):
    if not storage.is_safe_path(src, require_destructive=False) or not storage.is_safe_path(dst, require_destructive=False):
        raise ValueError("Percorso origine o destinazione non valido.")
    mode = mode if mode in ("sync", "move", "backup") else "backup"
    if mode == "move" and (storage.is_network_path(src) or storage.is_network_path(dst)):
        raise ValueError("Modalità SPOSTA bloccata quando origine o destinazione sono volumi di rete.")
    if mode == "sync" and storage.is_network_path(dst):
        raise ValueError("Modalità SINCRONIZZA (--delete) bloccata su volumi di rete.")
    src_clean = src.rstrip("/")
    dst_clean = dst.rstrip("/")
    # Nome usato nei report e dentro il comando bash generato: solo caratteri sicuri
    # per evitare injection tramite nomi cartella con virgolette, $, backtick ecc.
    raw_name = os.path.basename(src_clean) or "backup"
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name).strip("._-") or "backup"
    report_file = os.path.join(storage.get_report_dir(), f"report_{safe_name}.txt")
    d_src = storage.get_disk_mount(src_clean)
    d_dst = storage.get_disk_mount(dst_clean)

    modes = {
        "sync": ("-rht --stats --modify-window=1 --delete", "SINCRONIZZA", ""),
        "move": (
            "-rht --stats --modify-window=1 --remove-source-files",
            "SPOSTA",
            f" && find {shlex.quote(src_clean)} -mindepth 1 -type d -empty -delete",
        ),
        "backup": ("-rht --stats --modify-window=1", "BACKUP", ""),
    }
    opts, op_label, extra = modes.get(mode, modes["backup"])

    d_report = storage.get_disk_mount(storage.get_report_dir())
    progress_file = os.path.join(storage.get_report_dir(), f"report_{safe_name}.progress")
    # Lock atomico (symlink con il PID) contro esecuzioni sovrapposte dello stesso
    # task; se il processo non e' piu' attivo il lock lasciato da un kill viene recuperato.
    lock_file = "/tmp/zima_backup_" + hashlib.sha1(f"{mode}:{src_clean}->{dst_clean}".encode("utf-8")).hexdigest()[:12] + ".lock"
    # rsync scrive il progresso su stdout: tutto l'output va nel .progress, nel
    # report finiscono solo le righe di riepilogo/errore (senza le righe "NN%").
    progress_filter = 'tr "\\r" "\\n" < "$P" | grep -v -E "^ *[0-9.,]+[kKMGTP]?B? +[0-9]+% |^START " | tail -n 20 >> "$R"'
    inner = (
        f"L={shlex.quote(lock_file)}; "
        f'if ! ln -s "$$" "$L" 2>/dev/null; then p=$(readlink "$L" 2>/dev/null); '
        f'if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then exit 0; fi; '
        f'mv "$L" "$L.stale.$$" 2>/dev/null || exit 0; rm -f "$L.stale.$$"; '
        f'ln -s "$$" "$L" 2>/dev/null || exit 0; fi; '
        f"trap 'rm -f \"$L\"' EXIT; "
        f"R={shlex.quote(report_file)}; P={shlex.quote(progress_file)}; "
        f"if mountpoint -q {shlex.quote(d_report)} && mountpoint -q {shlex.quote(d_src)} && mountpoint -q {shlex.quote(d_dst)} && [ -d {shlex.quote(src_clean)} ]; then "
        f"mkdir -p {shlex.quote(storage.get_report_dir())} {shlex.quote(dst_clean)}; "
        f'echo "=========================================" >> "$R"; '
        f'echo "INIZIO {op_label} ({safe_name}): $(date)" >> "$R"; '
        f'echo "START {op_label} {shlex.quote(src_clean)} {shlex.quote(dst_clean)}" > "$P"; '
        f"rsync {opts} --info=progress2 {shlex.quote(src_clean + '/')} {shlex.quote(dst_clean + '/')} >> \"$P\" 2>> \"$P\"{extra}; rc=$?; "
        f"{progress_filter}; "
        f'if [ $rc -eq 0 ]; then echo "ESITO: COMPLETATO CON SUCCESSO ($(date))" >> "$R"; '
        f'else echo "ESITO: ERRORE DURANTE L OPERAZIONE ($(date))" >> "$R"; fi; '
        f'exit $rc; else echo "=========================================" >> "$R"; '
        f'echo "INIZIO {op_label} ({safe_name}): $(date)" >> "$R"; '
        f'echo "ESITO: DISCO NON MONTATO O CARTELLA ASSENTE ($(date))" >> "$R"; exit 1; fi'
    )
    # Il Cron di ZimaOS termina i task dopo 2 minuti: il lavoro parte staccato in
    # una nuova sessione (setsid), il Cron ritorna subito e rsync prosegue.
    # L'esito reale resta nel report (INIZIO/ESITO e .progress) letto da service_zima.
    return f"setsid bash -c {shlex.quote(inner)} </dev/null >/dev/null 2>&1 &"


DEFAULT_HOME_GROUPS = ["ZimaOS Server"]


def _default_home_groups():
    return [{"group": g, "items": []} for g in DEFAULT_HOME_GROUPS]


def _parse_home_bool(value):
    """Converte un flag booleano salvato in JSON/UI; None se assente o non valido."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "si", "sì"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return None


def _is_home_server_node(url, group_title):
    """Riconosce i nodi server storici (gruppo ZimaOS Server, URL radice)."""
    if str(group_title or "").strip().lower() != "zimaos server":
        return False
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    path_part = parsed.path or "/"
    if path_part != "/" or parsed.query or parsed.fragment:
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    return host == "localhost" or host.endswith(".local") or "." not in host or _is_private_ipv4(host)


def _home_item_ssh_default(item, url, group_title):
    """Retrocompatibilita': True per target SSH esistente o nodi server, False per link web."""
    for key in ("ssh_target", "ssh_url", "ssh_command"):
        if str(item.get(key, "") or "").strip():
            return True
    return _is_home_server_node(url, group_title)


def _normalize_home_groups(groups):
    if not isinstance(groups, list) or len(groups) > 100:
        raise ValueError("Elenco sezioni non valido.")
    cleaned = []
    seen_links = 0
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("Sezione non valida.")
        title = str(group.get("group", "")).strip()[:200] or "Gruppo"
        raw_items = group.get("items", [])
        if not isinstance(raw_items, list) or len(raw_items) > 500:
            raise ValueError("Elenco collegamenti non valido.")
        items = []
        for item in raw_items:
            if not isinstance(item, dict):
                raise ValueError("Collegamento non valido.")
            name = str(item.get("name", "")).strip()[:200]
            url = str(item.get("url", "")).strip()[:2048]
            icon = os.path.basename(str(item.get("icon", "")).strip())[:255]
            if not name or not url:
                raise ValueError("Ogni collegamento richiede nome e URL.")
            if not url.lower().startswith(("http://", "https://")):
                raise ValueError("URL non valido: usa http:// o https://.")
            ssh_target = str(
                item.get("ssh_target") or item.get("ssh_url") or item.get("ssh_command") or ""
            ).strip()[:2048]
            ssh_enabled = _parse_home_bool(item.get("ssh_enabled"))
            if ssh_enabled is None:
                ssh_enabled = _home_item_ssh_default(item, url, title)
            seen_links += 1
            if seen_links > 5000:
                raise ValueError("Troppi collegamenti.")
            items.append({
                "name": name,
                "url": url,
                "icon": icon,
                "ssh_enabled": bool(ssh_enabled),
                "ssh_target": ssh_target,
            })
        cleaned.append({"group": title, "items": items})
    return cleaned


def get_home_links():
    try:
        icons = sorted([f for f in os.listdir(ICON_DIR) if f.lower().endswith((".png",".svg",".jpg",".jpeg",".webp",".ico"))]) if os.path.isdir(ICON_DIR) else []
    except OSError:
        icons = []
    raw = _nightly_read_json(HOME_LINKS_FILE, None)
    try:
        groups = _normalize_home_groups(raw) if raw is not None else _default_home_groups()
    except ValueError:
        groups = _default_home_groups()
    return {"groups": groups, "icons": icons}
def fetch_dashboard_icon(slug):
    slug = re.sub(r'[^a-zA-Z0-9._-]', '', (slug or '').strip().lower())
    if not slug: return {"ok": False, "error": "Inserisci il nome icona (es. plex, immich, ollama)"}
    os.makedirs(ICON_DIR, exist_ok=True)
    base = slug.rsplit(".", 1)[0]
    h = "https://" + "cdn.jsdelivr.net"
    urls = [
        (base + ".png", h + "/gh/homarr-labs/dashboard-icons/png/" + base + ".png"),
        (base + ".svg", h + "/gh/homarr-labs/dashboard-icons/svg/" + base + ".svg"),
        (base + ".png", h + "/gh/selfhst/icons/png/" + base + ".png"),
    ]
    for fname, u in urls:
        try:
            with urlopen(u, timeout=8) as r:
                raw = r.read(2 * 1024 * 1024 + 1)
                if 50 < len(raw) <= 2 * 1024 * 1024:
                    with open(os.path.join(ICON_DIR, fname), "wb") as f: f.write(raw)
                    return {"ok": True, "icon": fname, "icons": get_home_links()["icons"]}
        except Exception:
            continue
    return {"ok": False, "error": f"Icona '{base}' non trovata su DashboardIcons."}

def save_home_links(groups):
    try:
        cleaned = _normalize_home_groups(groups)
        _atomic_write_json(HOME_LINKS_FILE, cleaned)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True}

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
HTML_TEMPLATE_PATH = os.path.join(TEMPLATES_DIR, "index.html")


def load_html_page():
    """Legge la UI da templates/index.html (un tempo blocco HTML_PAGE incorporato)."""
    with open(HTML_TEMPLATE_PATH, "r", encoding="utf-8") as handle:
        return handle.read()


def _json_for_html_script(value):
    """JSON sicuro da incorporare in <script>: evita chiusura tag e separatori JS."""
    return (
        json.dumps(value)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


HTML_PAGE = load_html_page()




def _is_same_origin(origin, host):
    """True se Origin header corrisponde esattamente all'Host della richiesta."""
    try:
        parsed = urlparse(str(origin or "").strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    return parsed.netloc.lower() == str(host or "").strip().lower()


class Handler(http.server.BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, format, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def check_auth(self):
        if not PANEL_PASS: return True
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                u, _, p = base64.b64decode(h[6:]).decode().partition(":")
                if hmac.compare_digest(u, PANEL_USER) and hmac.compare_digest(p, PANEL_PASS): return True
            except Exception: pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="service_zima"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def do_GET(self):
        if not self.check_auth(): return
        try:
            self._do_get()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            try:
                self.send_json({"ok": False, "error": f"Errore interno: {exc}"}, 500)
            except Exception:
                pass

    def _do_get(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        # API della nuova architettura modulare (le API legacy sottostanti restano compatibili).
        if parsed.path == "/api/report_progress":
            return self.send_json(maintenance.read_report_progress((qs.get("name") or [""])[0]))
        if parsed.path == "/api/trash/scan":
            return self.send_json(maintenance.scan_trash())
        if parsed.path == "/api/backups/jobs":
            return self.send_json({
                "ok": True,
                "jobs": backup_manager.list_jobs_view(report_status_fn=report_status),
            })
        if parsed.path == "/api/backups/export":
            return self.send_json({
                "ok": True,
                "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "jobs": backup_manager.export_jobs(),
            })
        if parsed.path == "/api/backups/folder-stats":
            return self.send_json(backup_manager.folder_stats((qs.get("path") or [""])[0]))
        if parsed.path == "/api/backups/cron-preview":
            expr = (qs.get("expr") or [""])[0]
            try:
                normalized = backup_manager.normalize_cron_expression(expr)
            except ValueError as exc:
                return self.send_json({"ok": False, "error": str(exc), "next_runs": []})
            preview_job = {
                "schedule_type": "cron",
                "schedule_cron": normalized,
                "schedule_time": "03:00",
                "schedule_days": [],
                "enabled": True,
            }
            return self.send_json({
                "ok": True,
                "expr": normalized,
                "next_runs": backup_manager.next_run_times(preview_job, 3),
            })

        if parsed.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("X-Content-Type-Options", "nosniff")
            # dynamic length
            page = HTML_PAGE.replace("window.__HOME_INIT__", _json_for_html_script(get_home_links())).replace("__APP_VERSION__", APP_VERSION).encode("utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        elif parsed.path.startswith("/icone/"):
            icon_name = os.path.basename(unquote(parsed.path[len("/icone/"):]))
            icon_path = os.path.realpath(os.path.join(ICON_DIR, icon_name))
            if icon_name and icon_path.startswith(os.path.realpath(ICON_DIR) + os.sep) and os.path.isfile(icon_path):
                try:
                    with open(icon_path, "rb") as icon_file:
                        icon_bytes = icon_file.read()
                    self.send_response(200)
                    self.send_header("Content-Type", mimetypes.guess_type(icon_path)[0] or "application/octet-stream")
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.send_header("Content-Length", str(len(icon_bytes)))
                    self.end_headers()
                    self.wfile.write(icon_bytes)
                except OSError:
                    self.send_error(404)
            else:
                self.send_error(404)

        elif parsed.path.startswith(HOME_ICON_URL_PREFIX):
            icon_name = os.path.basename(unquote(parsed.path[len(HOME_ICON_URL_PREFIX):]))
            icon_path = os.path.realpath(os.path.join(HOME_ICON_DIR, icon_name))
            icon_ext = os.path.splitext(icon_name)[1].lower()
            if (
                icon_name
                and icon_ext in (".png", ".svg", ".jpg", ".jpeg", ".webp", ".ico")
                and icon_path.startswith(os.path.realpath(HOME_ICON_DIR) + os.sep)
                and os.path.isfile(icon_path)
            ):
                try:
                    with open(icon_path, "rb") as icon_file:
                        icon_bytes = icon_file.read()
                    self.send_response(200)
                    self.send_header("Content-Type", mimetypes.guess_type(icon_path)[0] or "application/octet-stream")
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.send_header("Content-Length", str(len(icon_bytes)))
                    self.end_headers()
                    self.wfile.write(icon_bytes)
                except OSError:
                    self.send_error(404)
            else:
                self.send_error(404)

        elif parsed.path == "/api/browse":
            req_path = qs.get("path", [""])[0]
            if not req_path:
                items = []
                unavailable = []
                for d in storage.get_active_disk_paths(include_network=True):
                    if d != "/DATA" and not storage.is_disk_mounted(d):
                        unavailable.append(d)
                        continue
                    if os.path.isdir(d) and (st := get_disk_stats(d)):
                        items.append({"name": d, "path": d, "info": f"{st['avail']} liberi / {st['size']}"})
                error = "Dischi non montati o non visibili nel container: " + ", ".join(unavailable) if unavailable else ""
                self.send_json({"current": "", "parent": None, "items": items, "error": error})
                return

            if not storage.is_safe_path(req_path, require_destructive=False):
                self.send_json({"current": "", "parent": None, "items": [], "error": "Percorso non consentito o non raggiungibile."})
                return

            real_req = os.path.realpath(req_path)
            parent = "" if real_req in storage.get_active_disk_paths(include_network=True) else os.path.dirname(real_req)
            items = []
            disk_mount = storage.get_disk_mount(req_path)
            if disk_mount != "/DATA" and not storage.is_disk_mounted(req_path):
                self.send_json({
                    "current": real_req,
                    "parent": parent,
                    "items": [],
                    "error": f"Il volume {disk_mount} non risulta montato o visibile nel container.",
                })
                return
            try:
                with os.scandir(real_req) as entries:
                    for entry in entries:
                        if entry.name.startswith((".", "$")):
                            continue
                        try:
                            if entry.is_dir(follow_symlinks=True):
                                items.append({"name": entry.name + "/", "path": entry.path, "info": ""})
                        except OSError:
                            continue
                items.sort(key=lambda item: item["name"].casefold())
                error = ""
            except OSError as exc:
                error = f"Impossibile leggere la cartella: {exc.strerror or str(exc)}"
            self.send_json({"current": real_req, "parent": parent, "items": items, "error": error})

        elif parsed.path == "/api/duplicates/status":
            with duplicate_lock:
                payload = dict(duplicate_state)
            self.send_json(payload)
        elif parsed.path == "/api/nightly-scan/status":
            with nightly_lock:
                payload = dict(nightly_state)
            payload["config"] = get_nightly_config()
            payload["history"] = [_nightly_history_summary(run) for run in get_nightly_history()[:5]]
            self.send_json(payload)
        elif parsed.path == "/api/nightly-scan/results":
            history = get_nightly_history()
            self.send_json({"ok": True, "run": history[0] if history else None, "results_per_disk": NIGHTLY_RESULTS_PER_DISK})
        elif parsed.path == "/api/power/status":
            with power_lock:
                payload = dict(power_state)
            self.send_json(payload)
        elif parsed.path == "/api/status":
            busy_label = ""
            with power_lock:
                if power_state["running"]:
                    action = power_state.get("action")
                    busy_label = "Riavvio" if action == "reboot" else ("Spegnimento" if action == "poweroff" else "Sistema")
            if not busy_label:
                with nightly_lock:
                    if nightly_state["running"]:
                        busy_label = "Scansione"
            if not busy_label:
                with duplicate_lock:
                    if duplicate_state["running"]:
                        busy_label = "Duplicati"
            if not busy_label and any_report_running():
                busy_label = "Backup"
            has_error = False if busy_label else _status_has_error()
            self.send_json({"busy": bool(busy_label), "label": busy_label or ("Errore" if has_error else "Pronto"), "error": has_error})
        elif parsed.path == "/api/power/preflight":
            backup_running = any_report_running()
            with duplicate_lock:
                duplicate_running = duplicate_state["running"]
            with power_lock:
                power_running = power_state["running"]
            rc, vms = list_active_vms()
            self.send_json({"ok": rc == 0, "error": "Impossibile controllare le VM tramite virsh." if rc != 0 else "", "vms": vms, "backup_running": backup_running, "duplicates_running": duplicate_running, "power_running": power_running})
        elif parsed.path == "/api/setup_info":
            backup_paths = []
            try:
                for volume in storage.discover_volumes():
                    path = str(volume.get("path") or "").rstrip("/")
                    if (volume.get("category") == "external"
                            and path.startswith("/media/")
                            and "/" not in path[len("/media/"):]):
                        backup_paths.append(f"{path}/Backup")
            except Exception:
                backup_paths = []
            default_backup_path = backup_paths[0] if backup_paths else DEFAULT_SETUP_BACKUP_PATH
            self.send_json({
                "ok": True,
                "default_backup_path": default_backup_path,
                "backup_paths": backup_paths,
            })
        elif parsed.path == "/api/disks":
            local_disks = []
            cloud_disks = []
            for volume in storage.discover_volumes():
                path = volume["path"]
                if not os.path.isdir(path):
                    continue
                stats = get_disk_stats(path)
                if not stats:
                    continue
                stats["category"] = volume.get("category", "external")
                stats["label"] = volume.get("label", path)
                if volume.get("category") == "network":
                    cloud_disks.append(stats)
                else:
                    local_disks.append(stats)
            self.send_json({"disks": local_disks, "local_disks": local_disks, "cloud_disks": cloud_disks})
        elif parsed.path == "/api/smart":
            force_refresh = qs.get("refresh", ["0"])[0] == "1"
            self.send_json(get_smart_status(force_refresh=force_refresh))
        elif parsed.path == "/api/disk_io":
            self.send_json(get_disk_io_stats())

        elif parsed.path == "/api/reports":
            rep_dir = storage.get_report_dir()
            try:
                os.makedirs(rep_dir, exist_ok=True)
            except OSError:
                pass
            try:
                report_names = os.listdir(rep_dir)
            except OSError:
                report_names = []
            items = []
            for f in report_names:
                if not f.endswith(".txt"):
                    continue
                full = os.path.join(rep_dir, f)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                items.append({
                    "name": f,
                    "size": st.st_size,
                    "mtime": int(st.st_mtime),
                    "status": report_status(full),
                })
            items.sort(key=lambda x: x["mtime"], reverse=True)
            self.send_json({
                "files": [i["name"] for i in items],
                "items": items,
                "report_dir": rep_dir,
            })

        elif parsed.path == "/api/report_read":
            fname = os.path.basename(qs.get("file", [""])[0])
            fpath = os.path.join(storage.get_report_dir(), fname)
            full = (qs.get("full", ["0"])[0] or "").strip().lower() in ("1", "true", "yes", "si")
            content = "File non trovato."
            if os.path.isfile(fpath):
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    if full:
                        content = f.read()
                    else:
                        content = "".join(deque(f, maxlen=250))
            self.send_json({"content": content})

        elif parsed.path == "/api/gpu":
            self.send_json({"gpu_status": get_gpu_status()})
        elif parsed.path == "/api/cpu":
            self.send_json(get_cpu_status())
        elif parsed.path == "/api/thermal/history-24h":
            self.send_json(get_thermal_history_24h())
        elif parsed.path == "/api/containers":
            self.send_json(get_container_status())
        elif parsed.path == "/api/home/docker":
            self.send_json(get_home_docker_telemetry())
        elif parsed.path == "/api/home/docker/group":
            self.send_json(get_docker_groups_payload())

    def do_POST(self):
        if not self.check_auth(): return
        try:
            self._do_post()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            try:
                self.send_json({"ok": False, "error": f"Errore interno: {exc}"}, 500)
            except Exception:
                pass

    def _do_post(self):
        h, o = self.headers.get("Host", ""), self.headers.get("Origin", "")
        if o and h and not _is_same_origin(o, h): return self.send_json({"ok": False, "error": "CSRF"}, 403)
        parsed = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            self.close_connection = True
            return self.send_json({"ok": False, "error": "Content-Length non valido."}, 400)
        if length < 0 or length > MAX_POST_BYTES:
            self.close_connection = True
            return self.send_json({"ok": False, "error": "Richiesta troppo grande o non valida."}, 413)
        raw_body = self.rfile.read(length) if length > 0 else b""
        data = {}
        if raw_body:
            try:
                data = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return self.send_json({"ok": False, "error": "JSON non valido."}, 400)
            if not isinstance(data, dict):
                return self.send_json({"ok": False, "error": "Formato richiesta non valido."}, 400)

        # Endpoint modulari aggiuntivi. Le route storiche restano invariate.
        if parsed.path == "/api/home/docker/group":
            return self.send_json(save_docker_group_override(data.get("name", ""), data.get("group", "")))
        if parsed.path == "/api/home-links": return self.send_json(save_home_links(data.get("groups", [])))
        if parsed.path == "/api/fetch-icon": return self.send_json(fetch_dashboard_icon(data.get("name", "")))

        if parsed.path == "/api/nightly-scan/config":
            return self.send_json(save_nightly_config(data.get("enabled", False), str(data.get("time", "02:00"))))
        if parsed.path == "/api/nightly-scan/start":
            return self.send_json(start_nightly_scan())
        if parsed.path == "/api/nightly-scan/cancel":
            with nightly_lock:
                if not nightly_state["running"]:
                    return self.send_json({"ok": False, "error": "Nessuna scansione notturna in corso."})
                nightly_cancel_event.set()
                duplicate_cancel_event.set()
                nightly_state["progress"] = "Interruzione richiesta..."
            return self.send_json({"ok": True})
        if parsed.path == "/api/trash/empty":
            return self.send_json(maintenance.empty_trash(str(data.get("path", "")) or None))

        if parsed.path == "/api/backups/jobs":
            result = backup_manager.create_job(data)
            return self.send_json(result, 200 if result.get("ok") else 400)
        if parsed.path == "/api/backups/import":
            result = backup_manager.import_jobs(data)
            return self.send_json(result, 200 if result.get("ok") else 400)
        m_run = re.match(r"^/api/backups/jobs/([A-Za-z0-9_-]+)/run$", parsed.path)
        if m_run:
            result = backup_manager.start_job(m_run.group(1), manual=True)
            code = 200 if result.get("ok") else (409 if result.get("busy") else 400)
            return self.send_json(result, code)
        m_stop = re.match(r"^/api/backups(?:/jobs)?/([A-Za-z0-9_-]+)/stop$", parsed.path)
        if m_stop:
            result = backup_manager.stop_job(m_stop.group(1))
            code = 200 if result.get("ok") else 400
            return self.send_json(result, code)

        if parsed.path == "/api/duplicates/start":
            path_a = os.path.realpath(data.get("path_a", ""))
            path_b = os.path.realpath(data.get("path_b", ""))
            mode = data.get("mode", "sha256")
            engine = data.get("engine", "integrated")
            scope = data.get("scope", "compare")
            if scope not in ("compare", "single"):
                self.send_json({"ok": False, "error": "Modalità di ricerca non valida."})
                return
            if engine not in ("integrated", "czkawka"):
                self.send_json({"ok": False, "error": "Motore di scansione non valido."})
                return
            if mode not in ("sha256", "size"):
                self.send_json({"ok": False, "error": "Metodo di confronto non valido."})
                return
            if engine == "czkawka" and mode != "sha256":
                self.send_json({"ok": False, "error": "Czkawka è disponibile solo per il confronto preciso del contenuto."})
                return
            if engine == "czkawka" and not os.access(os.path.join(APP_DIR, "tools", "czkawka_cli"), os.X_OK):
                self.send_json({"ok": False, "error": "Czkawka non è disponibile nel container. Controlla il compose e i log di service_zima."})
                return
            if not storage.is_safe_path(path_a, require_destructive=False) or not storage.is_safe_path(path_b, require_destructive=False):
                self.send_json({"ok": False, "error": "Seleziona due cartelle valide sui dischi disponibili."})
                return
            try:
                overlapping = os.path.commonpath([path_a, path_b]) in (path_a, path_b)
            except ValueError:
                overlapping = True
            if scope == "compare" and overlapping:
                self.send_json({"ok": False, "error": "Le cartelle coincidono o una contiene l'altra. Scegli due cartelle separate per proteggere i riferimenti."})
                return
            if not os.path.isdir(path_a) or not os.path.isdir(path_b):
                self.send_json({"ok": False, "error": "Una delle cartelle selezionate non esiste piu."})
                return
            if not storage.is_disk_mounted(path_a) or not storage.is_disk_mounted(path_b):
                self.send_json({"ok": False, "error": "Il disco di una delle cartelle non risulta montato."})
                return
            with power_lock:
                if power_state["running"]:
                    self.send_json({"ok": False, "error": "È in corso una procedura di spegnimento o riavvio."})
                    return
            with duplicate_lock:
                if duplicate_state["running"]:
                    self.send_json({"ok": False, "error": "Un confronto e gia in corso."})
                    return
                duplicate_cancel_event.clear()
                duplicate_state.update({
                    "running": True,
                    "task": "scan",
                    "progress": "Avvio confronto...",
                    "results": [],
                    "mode": mode,
                    "engine": engine,
                    "scope": scope,
                    "files_a": 0,
                    "files_b": 0,
                    "matched_a": 0,
                    "matched_b": 0,
                    "errors": 0,
                    "path_a": path_a,
                    "path_b": path_b,
                    "duration_seconds": None,
                    "cache_hits": 0,
                    "hashes_calculated": 0,
                })
                threading.Thread(
                    target=run_duplicate_scan,
                    args=(path_a, path_b, mode, engine),
                    daemon=True,
                ).start()
            self.send_json({"ok": True})
            return

        if parsed.path == "/api/duplicates/cancel":
            with duplicate_lock:
                if not duplicate_state["running"] or duplicate_state.get("task") != "scan":
                    self.send_json({"ok": False, "error": "Non c'è una scansione in corso da interrompere."})
                    return
                duplicate_cancel_event.set()
                duplicate_state["progress"] = "Interruzione richiesta; arresto alla prima occasione..."
            self.send_json({"ok": True})
            return

        if parsed.path == "/api/duplicates/action":
            result = perform_duplicate_action(data.get("group_index"), data.get("action", ""))
            self.send_json(result)
            return

        if parsed.path == "/api/mkdir":
            base = data.get("base", "")
            name = os.path.basename(data.get("name", "").strip())
            if not name or name in (".", "..") or not storage.is_safe_path(base, require_destructive=False):
                self.send_json({"ok": False, "error": "Percorso non valido"})
                return
            if not os.path.isdir(os.path.realpath(base)):
                self.send_json({"ok": False, "error": "La cartella base non esiste o non è accessibile."})
                return
            new_path = os.path.join(os.path.realpath(base), name)
            try:
                os.makedirs(new_path, exist_ok=True)
                self.send_json({"ok": True, "path": new_path})
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)})

        elif parsed.path == "/api/cron_cmd":
            try:
                cmd = build_cron_command(data.get("src", ""), data.get("dst", ""), data.get("mode", "backup"))
            except ValueError as exc:
                self.send_json({"ok": False, "error": str(exc)})
                return
            self.send_json({"ok": True, "cmd": cmd})

        elif parsed.path == "/api/power":
            action = data.get("action")
            if action not in ("poweroff", "reboot"):
                self.send_json({"ok": False, "error": "Azione non valida."})
                return
            with duplicate_lock:
                duplicate_running = duplicate_state["running"]
            with power_lock:
                if power_state["running"]:
                    self.send_json({"ok": False, "error": "È già in corso uno spegnimento o riavvio."})
                    return
                if duplicate_running:
                    self.send_json({"ok": False, "error": "Attendi la fine del confronto duplicati."})
                    return
                power_state.update({"running": True, "progress": "Preparazione della procedura...", "error": "", "action": action})
            threading.Thread(target=run_power_action, args=(action,), daemon=True).start()
            self.send_json({"ok": True})

        elif parsed.path == "/api/thermal_policy":
            self.send_json(save_thermal_policy(data))

        elif parsed.path == "/api/cpu_set":
            profile = data.get("profile", "balance")
            auto_paused = False
            if profile in CPU_PROFILES:
                # La scelta manuale ha priorita': mette in pausa AUTO TERMICO se attivo.
                auto_paused = pause_thermal_auto_for_manual()
            result = set_cpu_profile(profile)
            if isinstance(result, dict):
                result["auto_paused"] = auto_paused
                if auto_paused:
                    result["output"] = (result.get("output", "") + "\nAUTO TERMICO messo in pausa: profilo impostato manualmente.").strip()
            self.send_json(result)

        elif parsed.path == "/api/brightness_set":
            self.send_json(set_backlight_percent(data.get("percent", 50)))

        elif parsed.path == "/api/setup_action":
            act = data.get("action", "")
            commands = {
                "install_modmanager": (
                    "set -eu; cd /tmp; "
                    "rm -f modmanager-amd64.raw modmanager-amd64.raw.sha256 modmanager.raw; "
                    "curl -fL -o modmanager-amd64.raw https://github.com/chicohaager/modmanager/releases/latest/download/modmanager-amd64.raw; "
                    "curl -fL -o modmanager-amd64.raw.sha256 https://github.com/chicohaager/modmanager/releases/latest/download/modmanager-amd64.raw.sha256; "
                    "sha256sum -c modmanager-amd64.raw.sha256; "
                    "mv modmanager-amd64.raw modmanager.raw; "
                    "zpkg install --force /tmp/modmanager.raw; "
                    "systemctl daemon-reload; systemctl restart modmanager; "
                    "rm -f modmanager.raw modmanager-amd64.raw.sha256",
                    180,
                    "\n\nRicarica la dashboard di ZimaOS (F5) per vedere Module Manager!",
                ),
                "install_zvm_extra": (
                    "set -eu; "
                    'echo "c2V0IC1ldQphcHQtZ2V0IHVwZGF0ZQphcHQtZ2V0IGluc3RhbGwgLXkgZ2l0IHNxdWFzaGZzLXRvb2xzCmdpdCBjbG9uZSAtLWRlcHRoIDEgaHR0cHM6Ly9naXRodWIuY29tL2NoaWNvaGFlZ2VyL1pWTS1FeHRyYS5naXQgL3NyYwpjZCAvc3JjCmVjaG8gIkNvbW1pdCBzb3JnZW50ZTogJChnaXQgcmV2LXBhcnNlIC0tc2hvcnQgSEVBRCkiCi4vYnVpbGQuc2gKY3AgZGlzdC96aW1hX3ZtX2V4dHJhcy5yYXcgL291dC8KY3AgZGlzdC96aW1hX3ZtX2V4dHJhcy5yYXcuc2hhMjU2IC9vdXQv" | '
                    "docker run --rm -i -v /tmp:/out golang:1.22-bookworm bash -s; "
                    "(cd /tmp && sha256sum -c zima_vm_extras.raw.sha256); "
                    "install -m 644 /tmp/zima_vm_extras.raw /var/lib/extensions/zima_vm_extras.raw; "
                    "systemd-sysext refresh; systemctl daemon-reload; "
                    "systemctl enable --now zima-vm-extras.service; "
                    "rm -f /tmp/zima_vm_extras.raw /tmp/zima_vm_extras.raw.sha256",
                    600,
                    "\n\nRicarica la dashboard di ZimaOS (F5) per aprire VM Extras!",
                ),
                "status_zvm_extra": ("systemctl status zima-vm-extras.service --no-pager", 30, ""),
                "uninstall_zvm_extra": (
                    "set -eu; "
                    "systemctl disable --now zima-vm-extras.service 2>/dev/null || true; "
                    "systemctl disable --now zima-vm-extras-watchdog.timer 2>/dev/null || true; "
                    "rm -f /etc/systemd/system/zima-vm-extras-watchdog.service "
                    "/etc/systemd/system/zima-vm-extras-watchdog.timer "
                    "/var/lib/extensions/zima_vm_extras.raw; "
                    "systemd-sysext refresh; systemctl daemon-reload; "
                    'MGMT="$(cat /var/run/casaos/management.url 2>/dev/null || true)"; '
                    'ROUTE_MSG="Route gateway non verificata."; '
                    'if [ -n "$MGMT" ]; then '
                    'if curl -fsS -X DELETE "$MGMT/v1/gateway/routes/v2/vm_extras" >/dev/null; '
                    'then ROUTE_MSG="Route gateway rimossa."; '
                    'else ROUTE_MSG="Attenzione: route gateway da verificare manualmente."; fi; fi; '
                    'echo "ZVM-Extra rimosso; i dati persistenti in /DATA/AppData/zima-vm-extras/ sono conservati."; '
                    'echo "$ROUTE_MSG"',
                    60,
                    "",
                ),
                "restore_env": (
                    build_restore_env_command(data.get("backup_path")),
                    30,
                    "",
                ),
            }
            if act not in commands:
                self.send_json({"output": "Azione non riconosciuta."})
                return
            cmd, timeout, suffix = commands[act]
            payload = {}
            if act == "restore_env":
                payload["backup_path"] = normalize_setup_backup_path(data.get("backup_path"))
            try:
                rc, out = run_on_host(cmd, timeout=timeout)
                header = f"Codice uscita: {rc}\n" if suffix else ""
                payload["output"] = f"{header}{out}{suffix}"
                self.send_json(payload)
            except Exception as e:
                payload["output"] = f"Errore host: {e}"
                self.send_json(payload)

    def do_PUT(self):
        if not self.check_auth():
            return
        try:
            self._do_put()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            try:
                self.send_json({"ok": False, "error": f"Errore interno: {exc}"}, 500)
            except Exception:
                pass

    def _do_put(self):
        h, o = self.headers.get("Host", ""), self.headers.get("Origin", "")
        if o and h and not _is_same_origin(o, h):
            return self.send_json({"ok": False, "error": "CSRF"}, 403)
        parsed = urlparse(self.path)
        m = re.match(r"^/api/backups/jobs/([A-Za-z0-9_-]+)$", parsed.path)
        if not m:
            return self.send_json({"ok": False, "error": "Endpoint non trovato."}, 404)
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            self.close_connection = True
            return self.send_json({"ok": False, "error": "Content-Length non valido."}, 400)
        if length < 0 or length > MAX_POST_BYTES:
            self.close_connection = True
            return self.send_json({"ok": False, "error": "Richiesta troppo grande o non valida."}, 413)
        raw_body = self.rfile.read(length) if length > 0 else b""
        data = {}
        if raw_body:
            try:
                data = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return self.send_json({"ok": False, "error": "JSON non valido."}, 400)
            if not isinstance(data, dict):
                return self.send_json({"ok": False, "error": "Formato richiesta non valido."}, 400)
        result = backup_manager.update_job(m.group(1), data)
        code = 200 if result.get("ok") else (404 if "non trovato" in str(result.get("error", "")).lower() else 400)
        return self.send_json(result, code)

    def do_DELETE(self):
        if not self.check_auth():
            return
        try:
            self._do_delete()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            try:
                self.send_json({"ok": False, "error": f"Errore interno: {exc}"}, 500)
            except Exception:
                pass

    def _do_delete(self):
        h, o = self.headers.get("Host", ""), self.headers.get("Origin", "")
        if o and h and not _is_same_origin(o, h):
            return self.send_json({"ok": False, "error": "CSRF"}, 403)
        parsed = urlparse(self.path)
        m = re.match(r"^/api/backups/jobs/([A-Za-z0-9_-]+)$", parsed.path)
        if not m:
            return self.send_json({"ok": False, "error": "Endpoint non trovato."}, 404)
        result = backup_manager.delete_job(m.group(1))
        code = 200 if result.get("ok") else (409 if "esecuzione" in str(result.get("error", "")).lower() else 404)
        return self.send_json(result, code)


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    ensure_app_directories()
    get_cpu_usage()
    try:
        backup_manager.cleanup_stale_locks()
        backup_manager.load_jobs()
    except Exception as exc:
        print(f"ATTENZIONE: inizializzazione backup_manager: {exc}", flush=True)
    threading.Thread(target=nightly_scheduler, daemon=True).start()
    threading.Thread(target=_hash_cache_cleanup_loop, daemon=True).start()
    threading.Thread(target=thermal_controller_loop, daemon=True).start()
    threading.Thread(target=backup_manager.backup_scheduler_loop, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    if not PANEL_PASS:
        print("ATTENZIONE: PANEL_PASS non impostata, pannello accessibile senza autenticazione.", flush=True)
    print(f"service_zima avviato sulla porta {PORT}", flush=True)
    server.serve_forever()
