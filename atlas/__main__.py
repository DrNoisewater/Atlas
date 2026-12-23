"""Start Atlas: local server + an app window (Edge in app mode, which every Windows 10/11 PC has)."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import webbrowser

from .server import App, serve


def find_edge() -> str | None:
    candidates = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return shutil.which("msedge") or shutil.which("chrome") or shutil.which("chromium")


def main() -> None:
    ap = argparse.ArgumentParser(prog="atlas")
    ap.add_argument("--home", help="where the index and settings live (default %%LOCALAPPDATA%%\\Atlas)")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--no-window", action="store_true", help="just run the server and print the URL")
    ap.add_argument("--scan", action="store_true", help="scan now without opening a window, then exit")
    ap.add_argument("--backup", action="store_true", help="scan, then back up to the chosen drive, then exit")
    args = ap.parse_args()

    app = App(args.home)

    if args.scan or args.backup:   # for Task Scheduler: atlas.exe --backup
        def p(stage, d, t, msg):
            print(f"\r[{stage}] {msg[:100]:<100}", end="", flush=True)
        from . import backup
        for _ in range(120):       # an open window may be busy; wait up to an hour for it
            if app.lock.acquire():
                break
            time.sleep(30)
        else:
            app.db.log_run("backup" if args.backup else "scan", "failed", "Atlas was busy with something else for over an hour")
            sys.exit(1)
        try:
            app.scan_now(p, lambda: False)
            r = backup.run(app.db, app.cfg, p) if args.backup else {"status": "ok", "message": "Scan finished"}
        except Exception as e:  # noqa: BLE001 — nobody is watching, so leave a note for the window
            r = {"status": "failed", "message": str(e)}
            app.db.log_run("backup" if args.backup else "scan", "failed", str(e))
        finally:
            app.save()
            app.lock.release()
        print("\n" + r["message"])
        sys.exit(0 if r["status"] == "ok" else 1)

    httpd = serve(app, args.port)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Atlas running at {url}")
    app.updater.start_background()

    # Rescan automatically if the index is more than 6 hours old.
    last = app.db.meta_get("last_full_scan")
    if app.cfg.locations and (not last or time.time() - float(last) > 6 * 3600):
        app.scan()

    edge = None if args.no_window else find_edge()
    if edge:
        profile = os.path.join(app.home, "window")
        proc = subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1320,880",
                                 "--no-first-run", "--disable-features=Translate"])
        app.window = proc
        proc.wait()               # closing the window quits Atlas
        # a job that copies or moves files finishes first, so nothing is left half-done
        reading = ("starting", "scan", "junk", "match", "quick-hash", "full-hash", "vocab", "compare")
        while app.job.state["running"] and app.job.state["stage"] not in reading:
            time.sleep(1)
    else:
        if not args.no_window:
            webbrowser.open(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    httpd.shutdown()


if __name__ == "__main__":
    main()
