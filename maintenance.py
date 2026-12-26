#!/usr/bin/env python3
"""
Modulo maintenance.py per service_zima (Area File e Manutenzione).
Gestisce cestini dinamici, avanzamento dei report e utilità sui file.
"""

import os
import re
import shutil
import threading
import time
from typing import Any, Dict, List, Optional

import storage


# Riga di rsync --info=progress2, es. "1,234,567,890  64%  70.21MB/s  0:21:30"
# oppure, con -h, "1.23G  64%  70.21MB/s  0:21:30".
_PROGRESS_RE = re.compile(
    r"^\s*([\d.,]+)\s*([kKMGTP]?)B?\s+(\d+)%\s+([\d.,]+\s*[kKMGTP]?B/s)\s+(\d+:\d+:\d+)"
    r"(?:\s+\(xfr#\d+, to-chk=\d+/\d+\))?\s*$"
)
_PROGRESS_UNITS = {"": 1, "k": 1000, "K": 1000, "M": 1000 ** 2, "G": 1000 ** 3, "T": 1000 ** 4, "P": 1000 ** 5}


def read_report_progress(name: str) -> Dict[str, Any]:
    """Legge l'avanzamento di un backup dalla coda del file .progress.

    Lo script generato dal cron scrive su report_<nome>.progress:
    una riga START con sorgente/destinazione e poi l'output di rsync.
    rsync aggiorna la riga con \\r, quindi si spezza su \\r e \\n.
    """
    safe_name = os.path.basename((name or "").strip())
    base = safe_name[:-4] if safe_name.endswith(".txt") else safe_name
    prog_path = os.path.join(storage.get_report_dir(), base + ".progress")
    res = {
        "ok": True, "available": False, "fresh": False,
        "copied": 0, "total": None, "percent": None,
        "speed": "", "eta": "", "src": "", "dst": "",
        "last_line": "", "mtime": None,
    }
    if not base or not os.path.isfile(prog_path):
        return res
    try:
        with open(prog_path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - 8192))
            chunk = f.read().decode("utf-8", "replace")
        res["mtime"] = int(os.stat(prog_path).st_mtime)
        res["fresh"] = (time.time() - os.stat(prog_path).st_mtime) < 300
        res["available"] = True
    except OSError as exc:
        return {"ok": False, "error": str(exc), **res}

    parts = [p.strip() for p in chunk.replace("\r", "\n").splitlines() if p.strip()]
    for part in parts:
        if part.startswith("START "):
            fields = part.split()
            if len(fields) >= 4:
                res["src"] = fields[-2]
                res["dst"] = fields[-1]
            continue
        m = _PROGRESS_RE.match(part)
        if m:
            raw, unit = m.group(1), m.group(2)
            if unit:
                # Con -h rsync usa unità decimali (K = 1000) e il punto decimale.
                copied = int(float(raw.replace(",", ".")) * _PROGRESS_UNITS[unit])
            else:
                copied = int(re.sub(r"[.,]", "", raw))
            percent = int(m.group(3))
            res["copied"] = copied
            res["percent"] = percent
            res["speed"] = m.group(4)
            res["eta"] = m.group(5)
            res["last_line"] = part
            if percent > 0:
                res["total"] = int(copied * 100 / percent)
    return res


_trash_lock = threading.Lock()


def scan_trash() -> Dict[str, Any]:
    """Scansiona dimensione, file e prime voci dei cestini rilevati dinamicamente."""
    trash_dirs = storage.get_dynamic_trash_paths()
    items = []
    total_bytes = 0
    total_files = 0

    for tdir in trash_dirs:
        size = 0
        count = 0
        errors = 0
        for root, _, files in os.walk(tdir):
            for fn in files:
                fp = os.path.join(root, fn)
                try:
                    size += os.path.getsize(fp)
                    count += 1
                except Exception:
                    errors += 1
        try:
            entries = sorted(os.listdir(tdir))
        except Exception:
            entries = []
        total_bytes += size
        total_files += count
        items.append({
            "path": tdir,
            "files": count,
            "size": size,
            "errors": errors,
            "entries": entries[:8],
            "entries_total": len(entries),
        })

    return {
        "ok": True,
        "trashes": items,
        "total_bytes": total_bytes,
        "total_files": total_files,
    }


def _count_files(path: str) -> int:
    """Conta i file contenuti in un percorso (1 se è già un file)."""
    if os.path.isdir(path) and not os.path.islink(path):
        total = 0
        for _, _, files in os.walk(path):
            total += len(files)
        return total
    return 1


def empty_trash(target_path: Optional[str] = None) -> Dict[str, Any]:
    """Svuota tutti i cestini dinamici oppure solo quello indicato."""
    allowed = set(storage.get_dynamic_trash_paths())
    targets = [target_path] if target_path else sorted(allowed)
    removed_files = 0
    emptied: List[str] = []
    errors: List[str] = []

    with _trash_lock:
        for tdir in targets:
            if tdir not in allowed or not os.path.isdir(tdir):
                continue
            try:
                entries = os.listdir(tdir)
            except Exception as exc:
                errors.append(f"{tdir}: {exc}")
                continue
            for entry in entries:
                full = os.path.join(tdir, entry)
                try:
                    count = _count_files(full)
                    if os.path.isdir(full) and not os.path.islink(full):
                        shutil.rmtree(full)
                    else:
                        os.remove(full)
                    removed_files += count
                except Exception as exc:
                    errors.append(f"{full}: {exc}")
            emptied.append(tdir)

    return {
        "ok": len(errors) == 0,
        "removed": removed_files,
        "emptied": emptied,
        "errors": errors,
    }

