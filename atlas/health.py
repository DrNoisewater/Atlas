"""Drive space and (on Windows) physical disk health via Storage cmdlets. Read-only."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time

_cache = {"t": 0.0, "disks": None}

PS_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$parts = Get-Partition | Where-Object DriveLetter | Select-Object DriveLetter, DiskNumber
$out = foreach ($d in Get-PhysicalDisk) {
  $r = $d | Get-StorageReliabilityCounter
  [pscustomobject]@{
    number = [int]$d.DeviceId; name = $d.FriendlyName; media = "$($d.MediaType)"; bus = "$($d.BusType)"
    health = "$($d.HealthStatus)"; status = "$($d.OperationalStatus)"; size = $d.Size
    temperature = $r.Temperature; wear = $r.Wear; power_on_hours = $r.PowerOnHours
    read_errors = $r.ReadErrorsUncorrected; write_errors = $r.WriteErrorsUncorrected
    letters = @($parts | Where-Object DiskNumber -eq ([int]$d.DeviceId) | ForEach-Object { "$($_.DriveLetter):" })
  }
}
$out | ConvertTo-Json -Depth 3
"""


def physical_disks(max_age: float = 600) -> list:
    """List physical disks with health counters. Some counters need Atlas to run as admin."""
    if sys.platform != "win32":
        return []
    if _cache["disks"] is not None and time.time() - _cache["t"] < max_age:
        return _cache["disks"]
    try:
        res = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_SCRIPT],
                             capture_output=True, text=True, timeout=45,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(res.stdout or "[]")
        disks = data if isinstance(data, list) else [data]
    except Exception:  # noqa: BLE001
        disks = []
    for d in disks:
        d["warnings"] = disk_warnings(d)
    _cache.update(t=time.time(), disks=disks)
    return disks


def disk_warnings(d: dict) -> list:
    w = []
    if d.get("health") and d["health"] not in ("Healthy", "0"):
        w.append(f"Windows reports health as {d['health']}")
    if (d.get("read_errors") or 0) > 0 or (d.get("write_errors") or 0) > 0:
        w.append("Uncorrected read/write errors logged — copy anything unique off this disk soon")
    if (d.get("wear") or 0) >= 80:
        w.append(f"SSD wear at {d['wear']}%")
    if (d.get("temperature") or 0) >= 60:
        w.append(f"Running hot ({d['temperature']}°C)")
    return w


def usage(path: str) -> dict:
    try:
        u = shutil.disk_usage(path)
        return {"total": u.total, "used": u.used, "free": u.free, "online": True,
                "pct": round(100 * u.used / u.total, 1) if u.total else 0}
    except OSError:
        return {"total": 0, "used": 0, "free": 0, "online": False, "pct": 0}
