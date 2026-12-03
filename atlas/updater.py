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
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from . import __version__

REPO = "DrNoisewater/Atlas"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET = "Atlas.exe"
CHECK_EVERY = 6 * 3600


def parse(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False)) and sys.platform == "win32"


class Updater:
    def __init__(self, home: Path):
        self.dir = Path(home) / "update"
        self.lock = threading.Lock()
        self.state = {"current": __version__, "latest": None, "available": False, "notes": "", "url": "",
                      "can_install": frozen(), "checked": None, "error": None, "busy": False, "stage": ""}
        self._asset = None

    # ---------------------------------------------------------------- check
    def check(self) -> dict:
        try:
            req = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json",
                                                       "User-Agent": "Atlas-updater"})
            with urllib.request.urlopen(req, timeout=15) as r:
                rel = json.load(r)
            tag = rel.get("tag_name", "")
            self._asset = next((a for a in rel.get("assets", []) if a.get("name") == ASSET), None)
            self.state.update(latest=tag.lstrip("v"), notes=(rel.get("body") or "")[:4000],
                              url=rel.get("html_url", ""), error=None,
                              available=bool(tag) and parse(tag) > parse(__version__))
            if self.state["available"] and not self._asset:
                self.state["can_install"] = False
        except Exception as e:  # noqa: BLE001  (offline, rate-limited, no releases yet)
            self.state["error"] = str(e)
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
            h = hashlib.sha256()
            req = urllib.request.Request(self._asset["browser_download_url"],
                                         headers={"User-Agent": "Atlas-updater", "Accept": "application/octet-stream"})
            with urllib.request.urlopen(req, timeout=60) as r, open(new, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    h.update(chunk)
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
            self.state.update(busy=False, stage="", error=str(e))
