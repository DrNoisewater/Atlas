"""Local web server for the UI. Binds to 127.0.0.1 only; every write needs a per-launch token."""
from __future__ import annotations

import json
import mimetypes
import os
import secrets
import string
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from . import __version__, advisor, cleanup, copier, coverage, health, scanner, search
from .updater import Updater
from .config import Config, Location, Rules, ROLES, data_dir
from .db import DB

UI_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parent.parent)) / "atlas" / "ui" \
    if getattr(sys, "frozen", False) else Path(__file__).parent / "ui"


class Job:
    """One background job at a time (scan or copy), with progress the UI polls."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"running": False, "kind": None, "stage": "", "done": 0, "total": 0, "msg": "",
                      "result": None, "error": None, "started": None, "finished": None}
        self._cancel = False

    def start(self, kind: str, fn) -> bool:
        with self.lock:
            if self.state["running"]:
                return False
            self._cancel = False
            self.state.update(running=True, kind=kind, stage="starting", done=0, total=0, msg="",
                              result=None, error=None, started=time.time(), finished=None)

        def progress(stage, done, total, msg):
            self.state.update(stage=stage, done=done, total=total, msg=msg)

        def run():
            try:
                self.state["result"] = fn(progress, lambda: self._cancel)
            except scanner.Cancelled:
                self.state["error"] = "Cancelled"
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self.state["error"] = str(e)
            finally:
                self.state.update(running=False, finished=time.time())

        threading.Thread(target=run, daemon=True).start()
        return True

    def cancel(self):
        self._cancel = True


class App:
    def __init__(self, home: Path | None = None):
        self.home = Path(home or data_dir())
        self.cfg_path = self.home / "config.json"
        self.cfg = Config.load(self.cfg_path)
        self.db = DB(self.home / "index.db")
        self.job = Job()
        self.token = secrets.token_urlsafe(24)
        self.updater = Updater(self.home)
        self.window = None          # the app window process, so an update can close it

    def quit_for_update(self):
        if self.window and self.window.poll() is None:
            self.window.terminate()
        threading.Timer(2.0, os._exit, (0,)).start()

    # ---------------------------------------------------------------- actions
    def scan(self, only=None) -> bool:
        return self.job.start("scan", lambda p, c: scanner.full_scan(self.db, self.cfg, p, c, only))

    def copy(self, groups, target) -> dict:
        plan = coverage.build_plan(self.db, self.cfg, groups, target)
        if plan["problems"]:
            return {"ok": False, "problems": plan["problems"]}
        ok = self.job.start("copy", lambda p, c: copier.execute(self.db, self.cfg, plan["items"], p, c))
        return {"ok": ok, "count": plan["count"], "bytes": plan["bytes"]}

    def state(self) -> dict:
        st = {r["loc"]: dict(r) for r in self.db.q("SELECT * FROM loc_state")}
        locs = []
        for l in self.cfg.locations:
            u = health.usage(l.path)
            locs.append({**l.__dict__, "device": l.device or "", "device_key": l.device_key(), "usage": u,
                         "scan": st.get(l.id)})
        last = self.db.meta_get("last_full_scan")
        return {"version": __version__, "locations": locs, "rules": self.cfg.rules.__dict__,
                "roles": ROLES, "job": self.job.state, "last_scan": float(last) if last else None,
                "backup_folder_name": self.cfg.backup_folder_name, "platform": sys.platform}

    def save_config(self, body: dict) -> dict:
        locs = []
        for l in body.get("locations", []):
            if not l.get("path"):
                continue
            locs.append(Location(id=l.get("id") or secrets.token_hex(4), name=l.get("name") or l["path"],
                                 path=l["path"], role=l.get("role") if l.get("role") in ROLES else "primary",
                                 device=l.get("device", ""), enabled=bool(l.get("enabled", True))))
        r = body.get("rules", {})
        rules = Rules(**{k: v for k, v in {**self.cfg.rules.__dict__, **r}.items() if k in Rules.__dataclass_fields__})
        rules.copies_required = max(1, min(4, int(rules.copies_required)))
        removed = {l.id for l in self.cfg.locations} - {l.id for l in locs}
        self.cfg.locations, self.cfg.rules = locs, rules
        self.cfg.save(self.cfg_path)
        for lid in removed:
            self.db.conn.execute("DELETE FROM files WHERE loc=?", (lid,))
            self.db.conn.execute("DELETE FROM loc_state WHERE loc=?", (lid,))
        self.db.conn.commit()
        if not self.job.state["running"]:
            scanner.reapply_rules(self.db, self.cfg)
        return {"ok": True}

    def indexed_path(self, path: str) -> bool:
        """Only open/reveal files Atlas itself indexed."""
        for l in self.cfg.locations:
            root = os.path.normcase(os.path.normpath(l.path))
            p = os.path.normcase(os.path.normpath(path))
            if p.startswith(root):
                rel = os.path.relpath(path, l.path)
                if self.db.one("SELECT 1 FROM files WHERE loc=? AND rel=?", (l.id, rel)):
                    return True
        return False

    def open_path(self, path: str, reveal: bool) -> dict:
        if not self.indexed_path(path):
            return {"ok": False, "error": "Not an indexed file"}
        if not os.path.exists(path):
            return {"ok": False, "error": "File no longer exists — rescan to refresh"}
        if sys.platform == "win32":
            if reveal:
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                os.startfile(path)  # noqa: S606 — user clicked this file
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path) if reveal else path])
        return {"ok": True}


def suggest_drives() -> list:
    """Drive letters present on this PC, with their volume labels."""
    out = []
    if sys.platform != "win32":
        return out
    import ctypes
    k = ctypes.windll.kernel32
    mask = k.GetLogicalDrives()
    for i, letter in enumerate(string.ascii_uppercase):
        if not mask & (1 << i):
            continue
        root = f"{letter}:\\"
        kind = k.GetDriveTypeW(root)  # 2 removable, 3 fixed, 4 network
        if kind not in (2, 3, 4):
            continue
        name = ctypes.create_unicode_buffer(261)
        k.GetVolumeInformationW(root, name, 261, None, None, None, None, 0)
        out.append({"path": root, "label": name.value, "network": kind == 4,
                    "usage": health.usage(root)})
    return out


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        server_version = "Atlas"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _authed(self):
            return secrets.compare_digest(self.headers.get("X-Atlas-Token", ""), app.token)

        def do_GET(self):
            u = urlparse(self.path)
            qs = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path in ("/", "/index.html"):
                    html = (UI_DIR / "index.html").read_text(encoding="utf-8").replace("__ATLAS_TOKEN__", app.token)
                    return self._send(200, html.encode(), "text/html; charset=utf-8")
                if u.path.startswith("/ui/"):
                    f = (UI_DIR / u.path[4:]).resolve()
                    if UI_DIR.resolve() not in f.parents or not f.is_file():
                        return self._send(404, {"error": "not found"})
                    return self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")
                if not u.path.startswith("/api/"):
                    return self._send(404, {"error": "not found"})
                if not self._authed():
                    return self._send(403, {"error": "forbidden"})
                route = u.path[5:]
                if route == "ping":
                    return self._send(200, {"ok": True})
                if route == "state":
                    return self._send(200, app.state())
                if route == "job":
                    return self._send(200, app.job.state)
                if route == "summary":
                    return self._send(200, coverage.summary(app.db, app.cfg))
                if route == "risk":
                    return self._send(200, {"groups": coverage.at_risk_groups(app.db, app.cfg),
                                            "targets": [t for t in coverage.backup_targets(app.cfg, "")]})
                if route == "risk/files":
                    loc, folder = qs.get("id", "|").split("|", 1)
                    return self._send(200, coverage.group_files(app.db, app.cfg, loc, folder))
                if route == "dupes":
                    return self._send(200, coverage.duplicates(app.db, app.cfg))
                if route == "cleanup/summary":
                    return self._send(200, cleanup.summary(app.db, app.cfg))
                if route == "cleanup/dupes":
                    return self._send(200, cleanup.group_duplicates(app.db, app.cfg))
                if route == "cleanup/junk":
                    return self._send(200, cleanup.junk_groups(app.db, app.cfg))
                if route == "cleanup/downloads":
                    return self._send(200, cleanup.download_candidates(app.db, app.cfg))
                if route == "cleanup/empty":
                    return self._send(200, cleanup.empty_folders(app.db, app.cfg))
                if route == "cleanup/big":
                    return self._send(200, cleanup.big_and_old(app.db, app.cfg))
                if route == "cleanup/trash":
                    return self._send(200, cleanup.trash_list(app.db, app.cfg))
                if route == "recs":
                    disks = health.physical_disks()
                    return self._send(200, {"recs": advisor.recommendations(app.db, app.cfg, disks),
                                            "layout": advisor.suggested_layout(app.cfg), "disks": disks})
                if route == "kopia":
                    return self._send(200, {"script": advisor.kopia_script(app.db, app.cfg)})
                if route == "search":
                    return self._send(200, search.search(app.db, app.cfg, qs.get("q", "")))
                if route == "drives":
                    return self._send(200, suggest_drives())
                if route == "update":
                    return self._send(200, app.updater.state)
                return self._send(404, {"error": "unknown route"})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

        def do_POST(self):
            u = urlparse(self.path)
            if not self._authed():
                return self._send(403, {"error": "forbidden"})
            try:
                n = int(self.headers.get("Content-Length", 0) or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                route = u.path[5:]
                if route == "scan":
                    return self._send(200, {"ok": app.scan(body.get("only"))})
                if route == "cancel":
                    app.job.cancel()
                    return self._send(200, {"ok": True})
                if route == "plan":
                    p = coverage.build_plan(app.db, app.cfg, body.get("groups", []), body.get("target"))
                    p["sample"] = p.pop("items")[:200]
                    return self._send(200, p)
                if route == "copy":
                    return self._send(200, app.copy(body.get("groups", []), body.get("target")))
                if route == "cleanup/remove":
                    ids = [i for i in body.get("ids", []) if isinstance(i, str) and i[:2] in ("f:", "j:")]
                    ok = app.job.start("clean", lambda p, c: cleanup.move_to_trash(
                        app.db, app.cfg, ids, bool(body.get("allow_only_copy")), p, c))
                    return self._send(200, {"ok": ok, "count": len(ids)})
                if route == "cleanup/restore":
                    return self._send(200, cleanup.restore(app.db, body.get("ids"), body.get("batch")))
                if route == "cleanup/purge":
                    ok = app.job.start("purge", lambda p, c: cleanup.purge(
                        app.db, body.get("ids"), body.get("batch"), bool(body.get("all"))))
                    return self._send(200, {"ok": ok})
                if route == "cleanup/recycle":
                    return self._send(200, {"ok": cleanup.empty_recycle_bin()})
                if route == "config":
                    return self._send(200, app.save_config(body))
                if route == "open":
                    return self._send(200, app.open_path(body.get("path", ""), bool(body.get("reveal"))))
                if route == "update/check":
                    return self._send(200, app.updater.check())
                if route == "update/install":
                    if app.job.state["running"]:
                        return self._send(200, {"ok": False, "error": "Wait for the current job to finish first"})
                    return self._send(200, app.updater.install(app.quit_for_update))
                return self._send(404, {"error": "unknown route"})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

    return H


def serve(app: App, port: int = 0) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd
