"""Carries out an approved copy plan. Rules: never overwrite, never delete, verify every copy.

When a backed-up file has changed, its old version is moved into `.atlas-versions` first, so the backup
always holds the current file under its normal name and the earlier ones can still be brought back."""
from __future__ import annotations

import errno
import hashlib
import os
import time

from .config import Config, VERSIONS_DIR, lp, norm
from .db import DB
from .scanner import RuleSet, full_hash


def _free_name(dst: str) -> str:
    if not os.path.exists(lp(dst)):
        return dst
    base, ext = os.path.splitext(dst)
    i = 2
    while os.path.exists(lp(f"{base} ({i}){ext}")):
        i += 1
    return f"{base} ({i}){ext}"


def _copy_hashing(src: str, dst: str) -> str:
    h = hashlib.blake2b(digest_size=16)
    with open(lp(src), "rb") as fi, open(lp(dst), "xb") as fo:
        while chunk := fi.read(4 * 1024 * 1024):
            h.update(chunk)
            fo.write(chunk)
    return h.hexdigest()


def _same_content(src: str, dst: str, size: int) -> str | None:
    """The shared hash when dst already holds exactly what src holds."""
    if not os.path.isfile(lp(dst)) or os.path.getsize(lp(dst)) != size:
        return None
    digest = full_hash(dst)
    return digest if digest == full_hash(src) else None


def set_aside(conn, cfg: Config, target, dst: str, stamp: str) -> None:
    """Move the backed-up version of a changed file into the versions folder."""
    vault = os.path.join(target.path, cfg.backup_folder_name)
    rel = os.path.relpath(dst, vault)
    keep = _free_name(os.path.join(vault, VERSIONS_DIR, stamp, rel))
    size = os.path.getsize(lp(dst))
    os.makedirs(lp(os.path.dirname(keep)), exist_ok=True)
    os.rename(lp(dst), lp(keep))
    conn.execute("INSERT INTO versions(ts,loc,rel,path,size) VALUES(?,?,?,?,?)", (time.time(), target.id, rel, keep, size))
    if target.id == cfg.backup.home:
        # other files with that same content may rely on this one copy: point them at where it is now
        conn.execute("UPDATE catalog SET home_rel=? WHERE home_rel=?",
                     (os.path.relpath(keep, target.path), os.path.relpath(dst, target.path)))


def execute(db: DB, cfg: Config, items: list, progress=lambda *a: None, cancel=lambda: False) -> dict:
    """items: file_id, src, dst, size, target; on_conflict "version" sets an older file at dst aside,
    otherwise the new copy gets a free name next to it."""
    rules = RuleSet(cfg)
    stamp = time.strftime("%Y-%m-%d %H%M%S")
    versioned, stopped = 0, None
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
            if not os.path.isfile(lp(src)):
                raise FileNotFoundError("source no longer exists")
            size = os.path.getsize(lp(src))
            # same content may already be at that path from an earlier run
            digest = _same_content(src, dst, size)
            msg = "already there"
            if not digest:
                version = it.get("on_conflict") == "version"
                if not version:
                    dst = _free_name(dst)
                os.makedirs(lp(os.path.dirname(dst)), exist_ok=True)
                part = dst + ".atlas-partial"
                if os.path.exists(lp(part)):
                    os.remove(lp(part))          # our own leftover from an interrupted run
                digest = _copy_hashing(src, part)
                if full_hash(part) != digest:
                    raise IOError("verification failed: copy does not match source")
                try:
                    st = os.stat(lp(src))
                    os.utime(lp(part), (st.st_atime, st.st_mtime))
                except OSError:
                    pass
                if version and os.path.lexists(lp(dst)):
                    set_aside(conn, cfg, cfg.location(it["target"]), dst, stamp)
                    versioned += 1
                os.rename(lp(part), lp(dst))
                part = None
                msg = "copied + verified"
            if os.path.basename(dst) == "HEAD" and os.path.basename(os.path.dirname(dst)) == ".git":
                for d in ("refs", "objects"):    # git needs these even when they're empty
                    os.makedirs(lp(os.path.join(os.path.dirname(dst), d)), exist_ok=True)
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
            if part and os.path.exists(lp(part)):
                try:
                    os.remove(lp(part))
                except OSError:
                    pass
            root = cfg.location(it["target"]).path
            if isinstance(e, OSError) and (e.errno == errno.ENOSPC or getattr(e, "winerror", 0) in (39, 112)):
                stopped = f"{root} is full"
            elif not os.path.isdir(root):       # no point failing file by file
                stopped = f"Lost contact with {root}"
        conn.commit()
        if stopped:
            break
        progress("copy", copied_bytes, total, f"{n:,}/{len(items):,} — {os.path.basename(src)}")
    return {"copied": done, "failed": failed, "bytes": copied_bytes, "errors": errors[:50], "versioned": versioned,
            "stopped": stopped, "left": len(items) - done - failed}


def _record(conn, cfg: Config, rules: RuleSet, it: dict, dst: str, digest: str) -> None:
    """Add the new copy to the index so coverage updates without a rescan."""
    loc = cfg.location(it["target"])
    src_row = conn.execute("SELECT * FROM files WHERE id=?", (it["file_id"],)).fetchone()
    if not loc or not src_row:
        return
    ckey = "h:" + digest
    if not src_row["size"]:
        ckey, digest = "e:empty", None
    # Only the source: if it changed since the scan, its old twins still hold the old content.
    conn.execute("UPDATE files SET fhash=?, ckey=? WHERE id=?", (digest, ckey, src_row["id"]))
    rel = os.path.relpath(dst, loc.path)
    st = os.stat(lp(dst))
    conn.execute("""INSERT INTO files(loc,rel,name,dir,ext,size,mtime,category,project,protected,hidden,
                                      qhash,fhash,ckey,seen)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,0)
                    ON CONFLICT(loc,rel) DO UPDATE SET qhash=NULL, fhash=excluded.fhash, ckey=excluded.ckey,
                        size=excluded.size, mtime=excluded.mtime""",
                 (loc.id, rel, os.path.basename(dst), os.path.dirname(rel), src_row["ext"], st.st_size,
                  st.st_mtime, src_row["category"], None,
                  int(rules.protected(loc, norm(dst), src_row["category"], st.st_size)),
                  src_row["hidden"], digest, ckey))
