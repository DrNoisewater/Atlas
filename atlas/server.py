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

from . import (__version__, advisor, backup, cleanup, copier, coverage, health, matches, naming, organize, scanner,
               schedule, search)
from .lock import JobLock
from .updater import Updater
from .config import Config, Location, Rules, ROLES, data_dir, follow_volumes, location_problem
from .db import DB

UI_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parent.parent)) / "atlas" / "ui" \
    if getattr(sys, "frozen", False) else Path(__file__).parent / "ui"


class Job:
    """One background job at a time (scan, backup, move...), with progress the UI polls."""

    def __init__(self, lock: JobLock, done=lambda: None):
        self.shared, self.done = lock, done
        self.lock = threading.Lock()
        self.state = {"running": False, "kind": None, "stage": "", "done": 0, "total": 0, "msg": "",
                      "result": None, "error": None, "started": None, "finished": None}
        self._cancel = False

    def start(self, kind: str, fn) -> bool:
        with self.lock:
            if self.state["running"] or not self.shared.acquire():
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
                try:
                    self.done()
                finally:
                    self.shared.release()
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
        self.lock = JobLock(self.home)
        self.job = Job(self.lock, self._after_job)
        self._cache: dict = {}
        self._cache_lock = threading.Lock()
        self.save()
        if self.db.recovered:
            cleanup.adopt_trash(self.db, self.cfg)
            self.db.log_run("index", "ok", "The index was damaged and has been set aside. Scan to rebuild it; your files weren't touched")
        self.token = secrets.token_urlsafe(24)
        self.updater = Updater(self.home)
        self.window = None          # the app window process, so an update can close it

    def quit_for_update(self):
        if self.window and self.window.poll() is None:
            self.window.terminate()
        threading.Timer(2.0, os._exit, (0,)).start()

    # ---------------------------------------------------------------- shared
    def save(self):
        """Give every location its fixed backup folder name and drive serial, then write settings if anything changed."""
        before = [(l.label, l.volume, l.path) for l in self.cfg.locations]
        follow_volumes(self.cfg)
        for l in self.cfg.locations:
            self.cfg.label_for(l)
        if before != [(l.label, l.volume, l.path) for l in self.cfg.locations]:
            self.cfg.save(self.cfg_path)

    def _after_job(self):
        self.db.bump()
        self.todo()               # have it ready before the page asks

    def todo(self) -> dict:
        return self.cached("todo", lambda: backup.todo(self.db, self.cfg))

    def cached(self, name: str, fn, seconds: float = float("inf")):
        """Results worked out from the whole index are kept until the index or the settings change."""
        rev = self.db.meta_get("rev", 0)
        with self._cache_lock:
            hit = self._cache.get(name)
            if hit and hit[0] == rev and time.time() - hit[2] < seconds:
                return hit[1]
        value = fn()
        with self._cache_lock:
            self._cache[name] = (rev, value, time.time())
        return value

    # ---------------------------------------------------------------- actions
    def scan(self, only=None) -> bool:
        return self.job.start("scan", lambda p, c: self.scan_now(p, c, only, self.cfg.backup.auto))

    def scan_now(self, progress, cancel, only=None, then_backup=False) -> dict:
        self.save()
        out = scanner.full_scan(self.db, self.cfg, progress, cancel, only)
        if then_backup and self.cfg.backup.home:
            out["backup"] = backup.run(self.db, self.cfg, progress, cancel)
        return out

    def backup_now(self, groups=None, force=False, scan=True) -> bool:
        """The one button: look for changes, then copy whatever isn't on the backup yet."""
        def work(p, c):
            self.save()
            if scan:
                scanner.full_scan(self.db, self.cfg, p, c)
            return backup.run(self.db, self.cfg, p, c, groups, force)
        return self.job.start("backup", work)

    def set_backup(self, body: dict) -> dict:
        """Choose the backup drive and how it runs."""
        b = self.cfg.backup
        if self.job.state["running"]:
            return {"ok": False, "error": "Wait for the current job to finish first"}
        out = {"ok": True}
        if body.get("path"):
            path, new = body["path"].strip().strip('"'), None
            hit = next((l for l in self.cfg.locations if os.path.normcase(os.path.normpath(l.path)) ==
                        os.path.normcase(os.path.normpath(path))), None)
            if not hit:
                if not os.path.isabs(path) or not os.path.isdir(path):
                    return {"ok": False, "error": f"Can't find {path}. For a server, use \\\\server\\share"}
                new = hit = self.cfg.add_location(body.get("name") or path, path, "backup")
                problem = location_problem(self.cfg.locations)
                if problem:
                    self.cfg.locations.remove(new)
                    return {"ok": False, "error": problem}
            body["home"] = hit.id
        if body.get("home"):
            out = backup.set_home(self.db, self.cfg, body["home"], body.get("other_pc", ""))
        if "auto" in body:
            b.auto = bool(body["auto"])
        if "schedule" in body:
            r = schedule.set_daily(body["schedule"])
            if not r["ok"]:
                return r
            b.schedule = body["schedule"]
        self.save()
        self.cfg.save(self.cfg_path)
        scanner.reapply_rules(self.db, self.cfg)
        self.db.bump()
        return out

    def matches(self) -> dict:
        """Matching folders, with how much of each is already on the backup."""
        return {"sets": matches.sets(self.db, self.cfg), "home": self.cfg.backup.home}

    def folder_ref(self, m: dict) -> dict:
        if not isinstance(m, dict) or not self.cfg.location(m.get("loc", "")) or ".." in str(m.get("folder", "")).split(os.sep):
            raise ValueError("That folder isn't in the index")
        folder = os.path.normpath(m.get("folder") or ".")
        if self.cfg.in_vault(folder):
            raise ValueError("That's inside the backup")
        return {"loc": m["loc"], "folder": folder, "project": self.db.one(
            "SELECT 1 FROM files WHERE loc=? AND project=? LIMIT 1", (m["loc"], folder)) is not None}

    def match_job(self, kind: str, main: dict, others: list) -> dict:
        main, others = self.folder_ref(main), [self.folder_ref(o) for o in others]
        if not others or any(matches._inside((main["loc"], main["folder"]), (o["loc"], o["folder"])) or
                             (o["loc"], o["folder"]) == (main["loc"], main["folder"]) for o in others):
            raise ValueError("Pick folders that aren't inside each other")
        if kind == "retire":
            return {"ok": self.job.start("clean", lambda p, c: matches.retire(self.db, self.cfg, others, p, c))}
        items = matches.combine_plan(self.db, self.cfg, main, others)
        if kind == "plan":
            return {"count": len(items), "bytes": sum(i["size"] for i in items),
                    "sample": [{"src": i["src"], "dst": i["dst"], "size": i["size"]} for i in items[:200]]}
        return {"ok": self.job.start("combine", lambda p, c: copier.execute(self.db, self.cfg, items, p, c)), "count": len(items)}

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
        locs, old = [], {l.id: l for l in self.cfg.locations}
        for l in body.get("locations", []):
            if not l.get("path"):
                continue
            locs.append(Location(id=l.get("id") or secrets.token_hex(4), name=l.get("name") or l["path"],
                                 path=l["path"], role=l.get("role") if l.get("role") in ROLES else "primary",
                                 device=l.get("device", ""), enabled=bool(l.get("enabled", True))))
            was = old.get(locs[-1].id)
            if was:
                locs[-1].label = was.label
                locs[-1].volume = was.volume if was.path == locs[-1].path else ""
        problem = location_problem(locs)
        if problem:
            return {"ok": False, "error": problem}
        if self.job.state["running"]:
            return {"ok": False, "error": "Wait for the current job to finish first"}
        r = body.get("rules", {})
        rules = Rules(**{k: v for k, v in {**self.cfg.rules.__dict__, **r}.items() if k in Rules.__dataclass_fields__})
        rules.copies_required = max(1, min(4, int(rules.copies_required)))
        removed = {l.id for l in self.cfg.locations} - {l.id for l in locs}
        self.cfg.locations, self.cfg.rules = locs, rules
        if self.cfg.backup.home in removed:
            self.cfg.backup.home = ""
        self.save()
        self.cfg.save(self.cfg_path)
        for lid in removed:
            self.db.conn.execute("DELETE FROM files WHERE loc=?", (lid,))
            self.db.conn.execute("DELETE FROM loc_state WHERE loc=?", (lid,))
        self.db.conn.commit()
        scanner.reapply_rules(self.db, self.cfg)
        self.db.bump()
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

        def _local(self):
            """Only answer to our own address, so a web page can't reach Atlas through a made-up host name."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
            return host in ("127.0.0.1", "localhost")

        def _authed(self):
            return secrets.compare_digest(self.headers.get("X-Atlas-Token", ""), app.token)

        def do_GET(self):
            u = urlparse(self.path)
            qs = {k: v[0] for k, v in parse_qs(u.query).items()}
            if not self._local():
                return self._send(403, {"error": "forbidden"})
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
                    return self._send(200, app.cached("summary", lambda: coverage.summary(app.db, app.cfg)))
                if route == "backup":
                    return self._send(200, backup.status(app.db, app.cfg, app.todo()))
                if route == "backup/restorable":
                    return self._send(200, backup.restorable(app.db, qs.get("q", "")))
                if route == "backup/versions":
                    return self._send(200, backup.versions(app.db, app.cfg, qs.get("q", "")))
                if route == "matches":
                    return self._send(200, app.cached("matches", app.matches))
                if route == "names":
                    return self._send(200, app.cached("names", lambda: naming.worst_names(app.db, app.cfg)))
                if route == "names/check":
                    return self._send(200, naming.check(qs.get("name", "")))
                if route == "organize/folders":
                    return self._send(200, organize.folders(app.db, app.cfg, qs.get("loc", "")))
                if route == "organize/history":
                    return self._send(200, organize.batches(app.db, app.cfg))
                if route == "organize/starter":
                    return self._send(200, organize.STARTER)
                if route == "risk":
                    return self._send(200, {"groups": app.cached("risk", lambda: coverage.at_risk_groups(app.db, app.cfg)),
                                            "targets": [t for t in coverage.backup_targets(app.cfg, "")]})
                if route == "risk/files":
                    loc, folder = qs.get("id", "|").split("|", 1)
                    return self._send(200, coverage.group_files(app.db, app.cfg, loc, folder))
                if route == "dupes":
                    return self._send(200, coverage.duplicates(app.db, app.cfg))
                if route == "cleanup/summary":
                    return self._send(200, app.cached("clean", lambda: cleanup.summary(app.db, app.cfg), 60))
                if route == "cleanup/dupes":
                    return self._send(200, app.cached("dupes", lambda: cleanup.group_duplicates(app.db, app.cfg)))
                if route == "cleanup/junk":
                    return self._send(200, cleanup.junk_groups(app.db, app.cfg))
                if route == "cleanup/downloads":
                    return self._send(200, cleanup.download_candidates(app.db, app.cfg))
                if route == "cleanup/empty":
                    return self._send(200, cleanup.empty_folders(app.db, app.cfg))
                if route == "cleanup/big":
                    return self._send(200, app.cached("big", lambda: cleanup.big_and_old(app.db, app.cfg)))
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
            if not self._local() or not self._authed():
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
                        app.db, app.cfg, ids, bool(body.get("allow_only_copy")), p, c, bool(body.get("duplicates"))))
                    return self._send(200, {"ok": ok, "count": len(ids)})
                if route == "cleanup/restore":
                    out = cleanup.restore(app.db, body.get("ids"), body.get("batch"))
                    app.db.bump()
                    return self._send(200, out)
                if route == "backup/run":
                    return self._send(200, {"ok": app.backup_now(body.get("groups"), bool(body.get("force")), bool(body.get("scan", True)))})
                if route == "backup/settings":
                    return self._send(200, app.set_backup(body))
                if route == "backup/verify":
                    return self._send(200, {"ok": app.job.start("verify", lambda p, c: backup.verify(app.db, app.cfg, p, c))})
                if route == "backup/restore":
                    return self._send(200, {"ok": app.job.start("restore", lambda p, c: backup.restore(
                        app.db, app.cfg, body.get("picks", []), body.get("dest", "").strip(), bool(body.get("deleted")), body.get("q", ""), p, c))})
                if route == "backup/version":
                    return self._send(200, backup.restore_version(app.db, app.cfg, int(body["id"]), body.get("dest", "").strip()))
                if route == "backup/clear-versions":
                    out = backup.clear_versions(app.db, app.cfg, max(0, int(body.get("days", 90))))
                    app.db.bump()
                    return self._send(200, out)
                if route == "matches/compare":
                    return self._send(200, matches.compare(app.db, app.cfg, app.folder_ref(body["main"]), app.folder_ref(body["other"])))
                if route in ("matches/plan", "matches/combine", "matches/retire"):
                    return self._send(200, app.match_job(route[8:], body["main"], body.get("others", [])))
                if route == "organize/plan":
                    return self._send(200, organize.plan(app.db, app.cfg, body["src"], body["dest"], bool(body.get("rename", True))))
                if route == "organize/apply":
                    picks = [i for i in body.get("items", []) if i.get("id") and i.get("src") and i.get("dst")]
                    return self._send(200, {"ok": app.job.start("organize", lambda p, c: organize.apply(
                        app.db, app.cfg, body.get("src"), body.get("dst"), picks, p, c)), "count": len(picks)})
                if route == "organize/undo":
                    return self._send(200, {"ok": app.job.start("organize", lambda p, c: organize.undo(app.db, app.cfg, body["batch"], p, c))})
                if route == "organize/folders":
                    return self._send(200, organize.make_folders(app.cfg, body["loc"], body.get("folder", "")))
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
            except (backup.BackupError, ValueError, KeyError) as e:
                return self._send(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

    return H


def serve(app: App, port: int = 0) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd
