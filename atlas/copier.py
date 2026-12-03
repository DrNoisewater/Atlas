"""Carries out an approved copy plan. Rules: never overwrite, never delete, verify every copy."""
from __future__ import annotations

import hashlib
import os
import sys
import time

from .config import Config
from .db import DB
from .scanner import RuleSet, full_hash
from .config import norm


def _long(p: str) -> str:
    """Windows paths over 260 chars need the \\\\?\\ prefix."""
    if sys.platform == "win32" and len(p) > 240 and not p.startswith("\\\\?\\"):
        return "\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + os.path.abspath(p)
    return p


def _free_name(dst: str) -> str:
    if not os.path.exists(_long(dst)):
        return dst
    base, ext = os.path.splitext(dst)
    i = 2
    while os.path.exists(_long(f"{base} ({i}){ext}")):
        i += 1
    return f"{base} ({i}){ext}"


def _copy_hashing(src: str, dst: str) -> str:
    h = hashlib.blake2b(digest_size=16)
    with open(_long(src), "rb") as fi, open(_long(dst), "xb") as fo:
        while chunk := fi.read(4 * 1024 * 1024):
            h.update(chunk)
            fo.write(chunk)
    return h.hexdigest()


def execute(db: DB, cfg: Config, items: list, progress=lambda *a: None, cancel=lambda: False) -> dict:
    rules = RuleSet(cfg)
    conn = db.conn
    done = failed = copied_bytes = 0
    total = sum(i["size"] for i in items)
    errors = []
    for n, it in enumerate(items, 1):
        if cancel():
            break
        src, dst = it["src"], it["dst"]
        part = None
        try:
            if not os.path.isfile(_long(src)):
                raise FileNotFoundError("source no longer exists")
            # same content may already be at that path from an earlier run
            if os.path.exists(_long(dst)) and os.path.getsize(_long(dst)) == it["size"] \
                    and full_hash(_long(dst)) == full_hash(_long(src)):
                msg = "already there"
                digest = full_hash(_long(dst))
            else:
                dst = _free_name(dst)
                os.makedirs(_long(os.path.dirname(dst)), exist_ok=True)
                part = dst + ".atlas-partial"
                if os.path.exists(_long(part)):
                    os.remove(_long(part))          # our own leftover from an interrupted run
                digest = _copy_hashing(src, part)
                if full_hash(part) != digest:
                    raise IOError("verification failed: copy does not match source")
                try:
                    st = os.stat(_long(src))
                    os.utime(_long(part), (st.st_atime, st.st_mtime))
                except OSError:
                    pass
                os.rename(_long(part), _long(dst))
                part = None
                msg = "copied + verified"
            _record(conn, cfg, rules, it, dst, digest)
            done += 1
            copied_bytes += it["size"]
            conn.execute("INSERT INTO copy_log(ts,src,dst,size,ok,message) VALUES(?,?,?,?,1,?)",
                         (time.time(), src, dst, it["size"], msg))
        except Exception as e:  # noqa: BLE001 — every failure is logged and the run continues
            failed += 1
            errors.append({"src": src, "error": str(e)})
            conn.execute("INSERT INTO copy_log(ts,src,dst,size,ok,message) VALUES(?,?,?,?,0,?)",
                         (time.time(), src, dst, it["size"], str(e)))
            if part and os.path.exists(_long(part)):
                try:
                    os.remove(_long(part))
                except OSError:
                    pass
        conn.commit()
        progress("copy", copied_bytes, total, f"{n:,}/{len(items):,} — {os.path.basename(src)}")
    return {"copied": done, "failed": failed, "bytes": copied_bytes, "errors": errors[:50]}


def _record(conn, cfg: Config, rules: RuleSet, it: dict, dst: str, digest: str) -> None:
    """Add the new copy to the index so coverage updates without a rescan."""
    loc = cfg.location(it["target"])
    src_row = conn.execute("SELECT * FROM files WHERE id=?", (it["file_id"],)).fetchone()
    if not loc or not src_row:
        return
    ckey = "h:" + digest
    # the source may have been "unique" (never hashed) — give all its siblings the real key
    conn.execute("UPDATE files SET fhash=?, ckey=? WHERE ckey=?", (digest, ckey, src_row["ckey"]))
    rel = os.path.relpath(dst, loc.path)
    st = os.stat(_long(dst))
    conn.execute("""INSERT INTO files(loc,rel,name,dir,ext,size,mtime,category,project,protected,hidden,
                                      qhash,fhash,ckey,seen)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,0)
                    ON CONFLICT(loc,rel) DO UPDATE SET fhash=excluded.fhash, ckey=excluded.ckey,
                        size=excluded.size, mtime=excluded.mtime""",
                 (loc.id, rel, os.path.basename(dst), os.path.dirname(rel), src_row["ext"], st.st_size,
                  st.st_mtime, src_row["category"], None,
                  int(rules.protected(loc, norm(dst), src_row["category"], st.st_size)),
                  src_row["hidden"], digest, ckey))
