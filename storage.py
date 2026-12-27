#!/usr/bin/env python3
"""
Modulo core/storage.py per service_zima.
Rilevamento dinamico dei volumi montati (/DATA e /media/*), classificazione
(locale, esterno/USB, rete), risoluzione device I/O per Glances e percorsi speciali.
"""

import json
import os
import re
from typing import Any, Dict, List, Optional

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
DEFAULT_REPORT_DIR = "/media/Usb_1Tb/Backup/Report"

LOCAL_FS_TYPES = {
    "ext2", "ext3", "ext4", "btrfs", "xfs", "zfs",
    "ntfs", "ntfs3", "fuseblk", "exfat", "vfat", "msdos", "f2fs"
}

NETWORK_FS_TYPES = {
    "cifs", "smb3", "smbfs", "nfs", "nfs4",
    "fuse.sshfs", "fuse.rclone", "fuse.gvfsd-fuse"
}

IGNORED_FS_TYPES = {
    "tmpfs", "devtmpfs", "overlay", "squashfs",
    "proc", "sysfs", "cgroup", "cgroup2", "autofs"
}


def load_config() -> Dict[str, Any]:
    """Carica la configurazione persistente da /app/config.json."""
    if os.path.isfile(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def _unescape_mount_field(value: str) -> str:
    """Decodifica eventuali caratteri ottali in /proc/self/mountinfo (es. \040)."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), value)


def _resolve_parent_block_device(source: str) -> Optional[str]:
    """
    Risale dal device della partizione (es. /dev/sdb1, /dev/nvme0n1p2, /dev/mapper/...)
    al dispositivo fisico padre riconosciuto da Glances/sysfs (es. sdb, nvme0n1).
    """
    if not source.startswith("/dev/"):
        return None

    real_dev = os.path.realpath(source)
    dev_name = os.path.basename(real_dev)
    sys_block_entry = f"/sys/class/block/{dev_name}"

    if not os.path.exists(sys_block_entry):
        return None

    # Se e' una partizione, risaliamo alla directory del disco padre in sysfs
    real_sys = os.path.realpath(sys_block_entry)
    parent_sys = os.path.dirname(real_sys)
    if os.path.exists(os.path.join(parent_sys, "dev")):
        return os.path.basename(parent_sys)

    # Gestione device-mapper / LVM / LUKS (es. /dev/dm-0 -> slaves/sda1 -> sda)
    slaves_dir = os.path.join(real_sys, "slaves")
    if os.path.isdir(slaves_dir):
        slaves = sorted(os.listdir(slaves_dir))
        if slaves:
            return _resolve_parent_block_device(f"/dev/{slaves[0]}")

    return dev_name


def _classify_volume(mountpoint: str, source: str, fstype: str) -> Optional[str]:
    """
    Restituisce la categoria del volume:
    - 'system'  : /DATA
    - 'external': unita' locale/USB montata in /media/<nome>
    - 'network' : condivisione di rete montata in /media/<nome>
    - None      : virtuale/sistema o fuori perimetro (ignorato)
    """
    fs = fstype.lower().strip()
    if fs in IGNORED_FS_TYPES:
        return None

    if mountpoint == "/DATA":
        return "system"

    if mountpoint.startswith("/media/"):
        rel = mountpoint[len("/media/"):]
        # Consideriamo solo i mount diretti /media/<nome>
        if not rel or "/" in rel:
            return None
        source_l = source.lower()
        cloud_markers = ("dropbox", "onedrive", "google-drive", "googledrive", "rclone", "webdav", "pcloud", "mega")
        if (fs in NETWORK_FS_TYPES or fs.startswith("fuse.")
                or source.startswith("//") or ":/" in source
                or any(marker in source_l or marker in mountpoint.lower() for marker in cloud_markers)):
            return "network"
        if fs in LOCAL_FS_TYPES or source.startswith("/dev/"):
            return "external"

    return None


def _parse_mountinfo() -> List[Dict[str, str]]:
    """Legge /proc/self/mountinfo per ottenere i mount visibili dal container."""
    mounts: List[Dict[str, str]] = []
    try:
        with open("/proc/self/mountinfo", "r", encoding="utf-8") as f:
            for line in f:
                parts = line.strip().split(" - ")
                if len(parts) != 2:
                    continue
                left = parts[0].split()
                right = parts[1].split()
                if len(left) < 5 or len(right) < 2:
                    continue
                mountpoint = _unescape_mount_field(left[4])
                fstype = right[0]
                source = _unescape_mount_field(right[1])
                mounts.append({
                    "mountpoint": mountpoint,
                    "fstype": fstype,
                    "source": source,
                })
    except Exception:
        pass
    return mounts


def discover_volumes() -> List[Dict[str, Any]]:
    """
    Rileva dinamicamente tutti i volumi attivi e accessibili nel container.
    """
    by_mount: Dict[str, Dict[str, Any]] = {}

    for entry in _parse_mountinfo():
        mp = entry["mountpoint"]
        category = _classify_volume(mp, entry["source"], entry["fstype"])
        if not category:
            continue
        if not os.path.isdir(mp):
            continue

        parent_dev = _resolve_parent_block_device(entry["source"]) if category in ("system", "external") else None
        label = "Sistema (/DATA)" if mp == "/DATA" else os.path.basename(mp)

        # In caso di mount sovrapposti sullo stesso punto, prevale l'ultimo in mountinfo
        by_mount[mp] = {
            "path": mp,
            "label": label,
            "category": category,          # 'system' | 'external' | 'network'
            "source": entry["source"],
            "fstype": entry["fstype"],
            "block_device": parent_dev,    # es. 'nvme0n1', 'sda', oppure None
            "allow_write": True,
            "allow_destructive": category in ("system", "external"),
            "allow_io": parent_dev is not None,
        }

    # Garantisce che /DATA sia presente anche se sul sistema host non e' un mount separato
    if "/DATA" not in by_mount and os.path.isdir("/DATA"):
        by_mount["/DATA"] = {
            "path": "/DATA",
            "label": "Sistema (/DATA)",
            "category": "system",
            "source": "rootfs",
            "fstype": "local",
            "block_device": None,
            "allow_write": True,
            "allow_destructive": True,
            "allow_io": False,
        }

    # Ordine deterministico: prima /DATA, poi /media/* in ordine alfabetico
    ordered: List[Dict[str, Any]] = []
    if "/DATA" in by_mount:
        ordered.append(by_mount.pop("/DATA"))
    for mp in sorted(by_mount.keys(), key=lambda x: x.lower()):
        ordered.append(by_mount[mp])

    return ordered



def discover_smart_devices() -> List[Dict[str, str]]:
    """Elenca solo dischi fisici plausibili per SMART, escludendo device virtuali.

    Include SATA/SAS/USB (sdX), NVMe (nvmeXnY), MMC e vecchi IDE.
    NBD, loop, device-mapper, RAID software e dispositivi sotto /sys/devices/virtual
    non vengono interrogati con smartctl.
    """
    devices: List[Dict[str, str]] = []
    try:
        names = sorted(os.listdir("/sys/block"))
    except OSError:
        return devices

    for name in names:
        is_candidate = (
            re.fullmatch(r"sd[a-z]+", name) is not None
            or re.fullmatch(r"nvme\d+n\d+", name) is not None
            or re.fullmatch(r"mmcblk\d+", name) is not None
            or re.fullmatch(r"hd[a-z]+", name) is not None
        )
        if not is_candidate:
            continue
        sys_path = os.path.realpath(os.path.join("/sys/block", name))
        if sys_path.startswith("/sys/devices/virtual/"):
            continue
        dev_path = f"/dev/{name}"
        if os.path.exists(dev_path):
            devices.append({"name": name, "path": dev_path})
    return devices

def get_active_disk_paths(include_network: bool = True) -> List[str]:
    """Restituisce la lista dinamica dei percorsi disco (sostituisce DISKS)."""
    vols = discover_volumes()
    if include_network:
        return [v["path"] for v in vols]
    return [v["path"] for v in vols if v["category"] in ("system", "external")]


def get_io_device_mappings() -> List[Dict[str, str]]:
    """
    Restituisce le associazioni dinamiche (label, device, mount)
    per abbinare i contatori I/O di Glances ai volumi montati.
    """
    grouped: Dict[str, Dict[str, str]] = {}
    for volume in discover_volumes():
        device = volume.get("block_device")
        if not volume.get("allow_io") or not device:
            continue
        if device not in grouped:
            grouped[device] = {
                "label": volume["label"],
                "device": device,
                "mount": volume["path"],
            }
        else:
            # Più partizioni dello stesso disco fisico: una sola riga I/O.
            grouped[device]["label"] += f" + {volume['label']}"
    return list(grouped.values())


def is_safe_path(path: str, require_destructive: bool = False) -> bool:
    """
    Verifica che il percorso reale ricada in un volume attualmente montato.
    Risolve i symlink (es. /media/ZimaOS-HD -> /DATA) e impedisce che una
    cartella omonima non montata sotto /media venga trattata come disco.
    """
    if not path:
        return False
    try:
        norm = os.path.realpath(os.path.abspath(path))
        if not os.path.exists(norm):
            # Per la creazione di directory ammette un target inesistente solo
            # se il suo genitore esiste già ed è dentro un volume valido.
            parent = os.path.realpath(os.path.dirname(norm))
            if not os.path.isdir(parent):
                return False
            norm = parent
        for vol in discover_volumes():
            if require_destructive and vol["category"] == "network":
                continue
            root = os.path.realpath(vol["path"])
            if norm == root or norm.startswith(root.rstrip("/") + "/"):
                # Verifica che il mountpoint sia ancora presente nel mountinfo.
                if vol["path"] == "/DATA" or any(
                    m["mountpoint"] == vol["path"] for m in _parse_mountinfo()
                ):
                    return True
    except (OSError, ValueError):
        return False
    return False


def get_disk_mount(path: str) -> Optional[str]:
    """Restituisce il mount attivo più specifico, anche attraverso symlink."""
    norm = os.path.realpath(os.path.abspath(path))
    candidates = []
    for volume in discover_volumes():
        root = os.path.realpath(volume["path"])
        if norm == root or norm.startswith(root.rstrip("/") + "/"):
            candidates.append(volume["path"])
    if not candidates:
        return None
    return max(candidates, key=lambda item: len(os.path.realpath(item)))


def is_network_path(path: str) -> bool:
    """True se il percorso appartiene a un volume di rete/cloud rilevato."""
    if not path:
        return False
    try:
        norm = os.path.realpath(os.path.abspath(path))
        for vol in discover_volumes():
            if vol.get("category") != "network":
                continue
            root = os.path.realpath(vol["path"])
            base = root.rstrip(os.sep)
            if norm == root or norm.startswith(base + os.sep):
                return True
    except Exception:
        return False
    return False


def is_disk_mounted(path: str) -> bool:
    """Verifica il mount usando /proc/self/mountinfo, senza dipendere da mountpoint."""
    mount = get_disk_mount(path)
    if not mount:
        return False
    if mount == "/DATA":
        return os.path.isdir("/DATA")
    return any(item["mountpoint"] == mount for item in _parse_mountinfo()) and os.path.isdir(mount)


TRASH_STANDARD_NAMES = frozenset({".trash", "$recycle.bin", ".recycle", ".trashes"})
TRASH_STANDARD_PREFIXES = (".trash-",)
TRASH_EXCLUDED_SEGMENTS = frozenset({".service_zima-quarantine", "quarantena_duplicati"})
TRASH_EXCLUDED_PREFIXES = ("onedrive_", "dropbox_")


def _is_standard_trash_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    return low in TRASH_STANDARD_NAMES or low.startswith(TRASH_STANDARD_PREFIXES)


def _is_excluded_trash_path(path: str) -> bool:
    """True se il percorso ricade in quarantena duplicati o in un mount cloud FUSE."""
    parts = [part.lower() for part in str(path or "").replace("\\", "/").split("/") if part]
    for part in parts:
        if part in TRASH_EXCLUDED_SEGMENTS or part.startswith(TRASH_EXCLUDED_PREFIXES):
            return True
    return False


def get_dynamic_trash_paths() -> List[str]:
    """
    Individua dinamicamente le cartelle cestino esistenti sui volumi locali/USB attivi.
    Include .trash, .Trash, .Trash-*, .recycle, .Trashes e $RECYCLE.BIN, con deduplica
    per (st_dev, st_ino) ed esclusione di quarantena duplicati e mount cloud FUSE.
    """
    found: List[str] = []
    seen = set()
    roots: List[str] = []

    for v in discover_volumes():
        if not v.get("allow_destructive"):
            continue
        mp = v["path"]
        if _is_excluded_trash_path(mp):
            continue
        if mp not in roots:
            roots.append(mp)
        if mp.startswith("/media/"):
            name = os.path.basename(mp)
            aliased = f"/DATA/.media/{name}"
            if aliased not in roots and not _is_excluded_trash_path(aliased):
                roots.append(aliased)

    for root in roots:
        if not os.path.isdir(root):
            continue
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for entry in entries:
            if not _is_standard_trash_name(entry):
                continue
            c = os.path.join(root, entry)
            if _is_excluded_trash_path(c) or not os.path.isdir(c):
                continue
            try:
                st = os.stat(c)
            except OSError:
                continue
            # Stessa cartella vista da percorsi diversi (bind mount): deduplica per inode.
            key = (st.st_dev, st.st_ino)
            if key in seen:
                continue
            seen.add(key)
            found.append(c)

    return found


def get_report_dir() -> str:
    """
    Restituisce il percorso dei report configurato in /app/config.json.
    Se non configurato o se il disco esterno non e' montato, fa fallback su /DATA/Backup/Report.
    """
    cfg = load_config()
    configured = str(cfg.get("report_dir", "")).strip()
    if configured and is_safe_path(configured, require_destructive=False):
        mount = get_disk_mount(configured)
        if mount and is_disk_mounted(mount):
            return configured
    return DEFAULT_REPORT_DIR if is_disk_mounted(get_disk_mount(DEFAULT_REPORT_DIR) or "") else "/DATA/Backup/Report"


if __name__ == "__main__":
    print("=== VOLUMI RILEVATI ===")
    print(json.dumps(discover_volumes(), indent=2, ensure_ascii=False))
    print("\n=== MAPPING I/O ===")
    print(json.dumps(get_io_device_mappings(), indent=2, ensure_ascii=False))
    print("\n=== CESTINI RILEVATI ===")
    print(json.dumps(get_dynamic_trash_paths(), indent=2, ensure_ascii=False))
    print("\n=== REPORT DIR ATTIVA ===")
    print(get_report_dir())
