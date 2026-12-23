"""Self-update from GitHub Releases.

Atlas asks GitHub for the latest release of this repository, compares its tag with
__version__ and, in the packaged Atlas.exe, can download the new exe, check its SHA-256
against the digest GitHub publishes, swap it in after Atlas quits and start it again.
Running from source it only reports that a new version exists.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__
from .schedule import _quote

REPO = "DrNoisewater/Atlas"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE = f"https://github.com/{REPO}/releases/latest"
ASSET = "Atlas.exe"
CHECK_EVERY = 6 * 3600


def parse(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False)) and sys.platform == "win32"


def fetch(url: str, dest: Path, accept: str, timeout: int) -> None:
    """Save `url` as `dest`. Python only trusts certificates Windows has already stored and doesn't know every kind
    of proxy, so when it can't connect, Windows gets a try with its own networking (certificates are still checked)."""
    try:
        req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "Atlas-updater"})
        with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        return
    except urllib.error.HTTPError:
        raise                       # GitHub was reached and said no
    except OSError as e:
        if sys.platform != "win32":
            raise
        first = e
    script = ("$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
              "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; "
              f"Invoke-WebRequest -UseBasicParsing -Uri {_quote(url)} -OutFile {_quote(str(dest))} "
              f"-UserAgent 'Atlas-updater' -Headers @{{Accept={_quote(accept)}}} -TimeoutSec {timeout}")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                           timeout=timeout * 10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        raise first from None
    if r.returncode:
        raise first


def reason(e: Exception) -> str:
    """What went wrong, in words that say what to do about it."""
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 429 or e.headers.get("X-RateLimit-Remaining") == "0":
            return "GitHub is limiting requests from your network. Try again in an hour"
        return f"GitHub answered with error {e.code}"
    if isinstance(e, RuntimeError):
        return str(e)
    inner = getattr(e, "reason", e)
    if isinstance(inner, ssl.SSLError):
        return "Couldn't make a secure connection to GitHub. Antivirus or a network filter may be in the way"
    if isinstance(inner, socket.gaierror):
        return "Couldn't find GitHub. Check the internet connection"
    if isinstance(inner, TimeoutError):
        return "GitHub didn't answer in time"
    if isinstance(inner, PermissionError):
        return "A firewall is stopping Atlas from using the internet"
    return "Couldn't connect to GitHub"


class Updater:
    def __init__(self, home: Path):
        self.dir = Path(home) / "update"
        self.lock = threading.Lock()
        self.state = {"current": __version__, "latest": None, "available": False, "notes": "", "url": PAGE,
                      "can_install": frozen(), "checked": None, "error": None, "detail": "", "busy": False, "stage": ""}
        self._asset = None

    # ---------------------------------------------------------------- check
    def check(self) -> dict:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            info = self.dir / f"latest-{threading.get_ident()}.json"
            try:
                fetch(API, info, "application/vnd.github+json", 15)
                rel = json.loads(info.read_text(encoding="utf-8"))
            finally:
                info.unlink(missing_ok=True)
            tag = rel.get("tag_name", "")
            self._asset = next((a for a in rel.get("assets", []) if a.get("name") == ASSET), None)
            self.state.update(latest=tag.lstrip("v"), notes=(rel.get("body") or "")[:4000],
                              url=rel.get("html_url") or PAGE, error=None, detail="",
                              available=bool(tag) and parse(tag) > parse(__version__))
            if self.state["available"] and not self._asset:
                self.state["can_install"] = False
        except Exception as e:  # noqa: BLE001  (offline, rate-limited, no releases yet)
            self.state.update(error=reason(e), detail=str(e)[:300])
        self.state["checked"] = time.time()
        return self.state

    def start_background(self):
        if os.environ.get("ATLAS_NO_UPDATE_CHECK"):
            return

        def loop():
            while True:
                self.check()
                time.sleep(CHECK_EVERY)
        threading.Thread(target=loop, daemon=True).start()

    # ---------------------------------------------------------------- install
    def install(self, quit_fn) -> dict:
        """Download the new exe, verify it, and hand over to a script that swaps it in once we exit."""
        if not frozen():
            return {"ok": False, "error": "Updates install automatically only in Atlas.exe. "
                                          "From source, pull the latest code instead."}
        if not self.state["available"] or not self._asset:
            return {"ok": False, "error": "No update to install"}
        with self.lock:
            if self.state["busy"]:
                return {"ok": False, "error": "Already updating"}
            self.state.update(busy=True, stage="Downloading", error=None)
        threading.Thread(target=self._install, args=(quit_fn,), daemon=True).start()
        return {"ok": True}

    def _install(self, quit_fn):
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            new = self.dir / "Atlas.new.exe"
            fetch(self._asset["browser_download_url"], new, "application/octet-stream", 60)
            with open(new, "rb") as f:
                h = hashlib.file_digest(f, "sha256")
            size = new.stat().st_size
            if self._asset.get("size") and size != self._asset["size"]:
                raise RuntimeError("Download was incomplete")
            digest = (self._asset.get("digest") or "").lower()
            if digest.startswith("sha256:") and digest[7:] != h.hexdigest():
                raise RuntimeError("Download didn't match the release checksum")

            self.state["stage"] = "Restarting"
            target = Path(sys.executable)
            script = self.dir / "apply-update.cmd"
            # Wait for this Atlas to exit (the exe stays locked until then), swap, relaunch, tidy up.
            script.write_text(
                "@echo off\r\n"
                "set tries=0\r\n"
                ":wait\r\n"
                f'tasklist /fi "PID eq {os.getpid()}" | find "{os.getpid()}" >nul && (timeout /t 1 /nobreak >nul & goto wait)\r\n'
                ":swap\r\n"
                f'move /y "{new}" "{target}" >nul 2>&1 || (set /a tries+=1 & timeout /t 1 /nobreak >nul '
                f'& if not %tries%==60 goto swap)\r\n'
                f'start "" "{target}"\r\n'
                '(goto) 2>nul & del "%~f0"\r\n',
                encoding="utf-8")
            subprocess.Popen(["cmd", "/c", str(script)], cwd=str(self.dir),
                             creationflags=0x00000008 | 0x00000200 | 0x08000000)  # detached, new group, no window
            quit_fn()
        except Exception as e:  # noqa: BLE001
            self.state.update(busy=False, stage="", error=reason(e), detail=str(e)[:300])
