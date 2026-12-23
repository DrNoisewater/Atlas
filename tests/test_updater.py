"""The update check, its plain-worded errors, and the fallback through Windows' own networking.
Talks only to a small server on this machine. Usage: python tests/test_updater.py"""
import hashlib
import json
import os
import ssl
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from atlas import updater

EXE = os.urandom(3 << 20)
hits = []


class Fake(BaseHTTPRequestHandler):
    def do_GET(self):
        hits.append((self.path, self.headers.get("Accept"), self.headers.get("User-Agent")))
        if self.path == "/limit":
            self.send_response(403); self.send_header("X-RateLimit-Remaining", "0"); self.send_header("Content-Length", "0"); self.end_headers(); return
        body = EXE if self.path == "/Atlas.exe" else json.dumps(
            {"tag_name": "v99.0.0", "body": "Größer – better", "html_url": "https://example.invalid/r", "assets": [
                {"name": "Atlas.exe", "size": len(EXE), "digest": "sha256:" + hashlib.sha256(EXE).hexdigest(),
                 "browser_download_url": base + "/Atlas.exe"}]}, ensure_ascii=False).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        pass


def ok(cond, what):
    assert cond, what


srv = HTTPServer(("127.0.0.1", 0), Fake)
base = f"http://127.0.0.1:{srv.server_port}"
threading.Thread(target=srv.serve_forever, daemon=True).start()
real_open = urllib.request.urlopen


def no_certificate(*a, **k):
    raise urllib.error.URLError(ssl.SSLCertVerificationError("unable to get local issuer certificate"))


with tempfile.TemporaryDirectory() as home:
    updater.API = base + "/latest"
    u = updater.Updater(Path(home) / "it's Größe")
    s = u.check()
    ok(s["available"] and s["latest"] == "99.0.0" and not s["error"] and s["notes"] == "Größer – better", s)

    # Python can't connect: Windows does it instead, elsewhere the reason is shown
    urllib.request.urlopen = no_certificate
    hits.clear()
    u = updater.Updater(Path(home) / "it's Größe")
    s = u.check()
    if sys.platform == "win32":
        ok(s["available"] and s["latest"] == "99.0.0" and not s["error"], s)
        ok(hits == [("/latest", "application/vnd.github+json", "Atlas-updater")], hits)
        exe = u.dir / "Atlas.new.exe"
        updater.fetch(base + "/Atlas.exe", exe, "application/octet-stream", 60)
        ok(exe.read_bytes() == EXE, "download through Windows differs")
        updater.API = "http://127.0.0.1:9/latest"
        s = updater.Updater(Path(home)).check()
    ok("secure connection" in s["error"] and "issuer" in s["detail"] and s["url"] == updater.PAGE, s)
    ok(not s["available"] and not list(Path(home).rglob("latest-*")), "leftovers")

    urllib.request.urlopen = real_open
    updater.API = base + "/limit"
    ok("limiting requests" in updater.Updater(Path(home)).check()["error"], "rate limit")

srv.shutdown()
print("UPDATER OK" + (" (with the Windows route)" if sys.platform == "win32" else " (Windows route not run here)"))
