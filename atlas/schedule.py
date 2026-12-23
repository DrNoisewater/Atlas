"""A daily backup through Windows Task Scheduler, so it runs whether or not Atlas is open."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

TASK = "Atlas backup"


def _command() -> tuple:
    if getattr(sys, "frozen", False):
        return sys.executable, "--backup"
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe")
    script = Path(__file__).resolve().parent.parent / "run_atlas.py"
    return str(quiet if quiet.exists() else exe), f'"{script}" --backup'


def _quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def script_for(at: str) -> str:
    exe, args = _command()
    return ("$ErrorActionPreference='Stop';"
            f"$a=New-ScheduledTaskAction -Execute {_quote(exe)} -Argument {_quote(args)};"
            f"$t=New-ScheduledTaskTrigger -Daily -At {_quote(at)};"
            # a PC that was off or on battery at that time still gets its backup
            "$s=New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
            "-MultipleInstances IgnoreNew;"
            f"Register-ScheduledTask -TaskName {_quote(TASK)} -Action $a -Trigger $t -Settings $s -Force | Out-Null")


def set_daily(at: str) -> dict:
    """at: "HH:MM", or "" to turn it off."""
    if at and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        return {"ok": False, "error": "Pick a time like 02:00"}
    if sys.platform != "win32":
        return {"ok": False, "error": "The daily schedule needs Windows"}
    ps = script_for(at) if at else \
        f"Unregister-ScheduledTask -TaskName {_quote(TASK)} -Confirm:$false -ErrorAction SilentlyContinue"
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True,
                           timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error": str(e)}
    if r.returncode:
        return {"ok": False, "error": (r.stderr or "Windows refused the scheduled task").strip().splitlines()[0][:200]}
    return {"ok": True}
