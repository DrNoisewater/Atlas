"""Walks each location, keeps the index current, and works out which files are the same content.

Speed tricks:
  * rescans only touch rows whose size/mtime changed (hashes are kept otherwise)
  * a file whose size is unique across every drive cannot have a copy anywhere -> no hashing needed
  * same-size files get a quick hash (first + last 64 KB); only quick-hash collisions get a full hash
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .config import (Config, Location, EXT_TO_CATEGORY, PROJECT_MARKERS, PROJECT_MARKER_EXTS,
                     DEFAULT_SKIP_FILES, PERSONAL_MEDIA_DIRS, ALWAYS_SKIP, JUNK_DIRS, norm, lp, nested_rel,
                     volume_id)
from .db import DB

Progress = Callable[[str, int, int, str], None]
CHUNK = 64 * 1024
BATCH = 2000


def _noop(*_):
    pass


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------- rules
class RuleSet:
    """Decides category / protected for a file. Built once per scan from the config."""

    def __init__(self, cfg: Config):
        r = cfg.rules
        self.protect = set(r.protect_categories)
        self.include = [norm(p) for p in r.include_folders if p.strip()]
        self.exclude = [norm(p) for p in r.exclude_folders if p.strip()]
        self.skip_dirs = {d.lower() for d in r.skip_dirs}
        self.skip_files = {f.lower() for f in DEFAULT_SKIP_FILES}
        self.min_size = r.min_size
        self.cfg = cfg

    @staticmethod
    def _under(path: str, roots: list) -> bool:
        return any(path == r or path.startswith(r.rstrip("\\/") + os.sep) for r in roots)

    def category(self, ext: str, in_project: bool, personal: bool) -> str:
        cat = EXT_TO_CATEGORY.get(ext, "other")
        if in_project:
            return "code"
        if cat == "video" and personal:
            return "photos"          # phone/camera video counts as personal media
        return cat

    TEMP_RE = re.compile(r"[\\/]appdata[\\/]local[\\/]temp[\\/]|[\\/]~\$[^\\/]*$|\.(tmp|dmp)$", re.I)

    def protected(self, loc: Location, abspath_norm: str, category: str, size: int, in_project: bool = False) -> bool:
        if size < self.min_size and not in_project:
            return False      # ...but an empty __init__.py is part of its project
        if "atlas backup" in abspath_norm.lower() and self.cfg.in_vault(os.path.relpath(abspath_norm, norm(loc.path))):
            return False      # backup copies aren't originals
        if self.TEMP_RE.search(abspath_norm):
            return False      # temp files, crash dumps, Office lock files are never "important"
        if self.exclude and self._under(abspath_norm, self.exclude):
            return False
        if self.include and self._under(abspath_norm, self.include):
            return True
        if loc.role == "scratch":
            return False      # games drives still count: Steam's own folders are never indexed
        return category in self.protect


def junk_kind(name: str, siblings: set, path: str) -> str | None:
    """Is this folder something a tool can rebuild? Only says yes when the evidence is clear."""
    low = name.lower()
    if low in JUNK_DIRS:
        return JUNK_DIRS[low]
    sib = {n.lower() for n in siblings}
    if low == "target" and sib & {"cargo.toml", "pom.xml"}:
        return "Build output"
    if low in ("bin", "obj") and any(n.endswith((".csproj", ".fsproj", ".vbproj")) for n in sib):
        return "Build output"
    if low in ("dist", "build") and sib & {"package.json", "pyproject.toml", "setup.py", "vite.config.ts", "vite.config.js"}:
        return "Build output"
    if low in (".venv", "venv", "env") and os.path.isfile(os.path.join(path, "pyvenv.cfg")):
        return "Python environment"
    return None


# --------------------------------------------------------------------------- scanning
def scan_location(db: DB, cfg: Config, loc: Location, progress: Progress = _noop,
                  cancel=lambda: False) -> dict:
    rules = RuleSet(cfg)
    root = loc.path
    conn = db.conn

    def offline(why):
        """Keep the last-known files rather than pretend they were deleted."""
        conn.execute("INSERT INTO loc_state(loc,last_scan,online,error) VALUES(?,NULL,0,?) "
                     "ON CONFLICT(loc) DO UPDATE SET online=0, error=excluded.error", (loc.id, why))
        conn.commit()
        return {"online": False, "files": 0, "error": why}

    if not os.path.isdir(root):
        return offline(f"Not reachable: {root}")
    vid = volume_id(root)
    if loc.volume and vid and vid != loc.volume:
        return offline(f"A different drive is at {root} now")
    # a location inside this one is scanned on its own, so its files aren't counted twice
    inner = [nested_rel(l.path, root) for l in cfg.locations if l.id != loc.id and l.enabled]
    prune = {norm(r) for r in inner if r}

    gen = int(db.meta_get(f"gen:{loc.id}", 0)) + 1
    db.meta_set(f"gen:{loc.id}", gen)      # saved first, so a stopped scan never shares its number with the next
    unread = []                            # folders that couldn't be listed this time
    batch, junk, count, total_bytes, errors = [], [], 0, 0, 0
    root_is_personal = any(p in PERSONAL_MEDIA_DIRS for p in re.split(r"[\\/]", root.lower()))
    # stack: (abs_dir, rel_dir, project_rel or None, personal, hidden)
    stack = [(root, "", None, root_is_personal, False)]
    t_last = 0.0

    def flush():
        nonlocal batch
        if not batch:
            return
        conn.executemany(
            """INSERT INTO files(loc,rel,name,dir,ext,size,mtime,category,project,protected,hidden,seen)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(loc,rel) DO UPDATE SET
                 qhash = CASE WHEN files.size=excluded.size AND files.mtime=excluded.mtime THEN files.qhash END,
                 fhash = CASE WHEN files.size=excluded.size AND files.mtime=excluded.mtime THEN files.fhash END,
                 ckey  = CASE WHEN files.size=excluded.size AND files.mtime=excluded.mtime THEN files.ckey END,
                 size=excluded.size, mtime=excluded.mtime, category=excluded.category,
                 project=excluded.project, protected=excluded.protected, hidden=excluded.hidden,
                 seen=excluded.seen""", batch)
        conn.commit()
        batch = []

    while stack:
        if cancel():
            flush()
            raise Cancelled()
        absdir, reldir, project, personal, hidden = stack.pop()
        try:
            with os.scandir(lp(absdir)) as it:
                entries = list(it)
        except OSError:
            errors += 1
            unread.append(reldir)
            continue

        names = {e.name for e in entries}
        if not entries and reldir and project is None and not hidden:
            junk.append((loc.id, reldir, "Empty folder", 0, gen))
        if project is None and (names & PROJECT_MARKERS or any(n.endswith(PROJECT_MARKER_EXTS) for n in names)):
            project = reldir or "."

        for e in entries:
            rel = os.path.join(reldir, e.name) if reldir else e.name
            path = os.path.join(absdir, e.name)
            try:
                if e.is_dir(follow_symlinks=False):
                    low = e.name.lower()
                    if low in ALWAYS_SKIP or (prune and norm(rel) in prune):
                        continue
                    jk = junk_kind(e.name, names, path)
                    if jk:
                        junk.append((loc.id, rel, jk, e.stat(follow_symlinks=False).st_mtime, gen))
                        continue
                    if low in rules.skip_dirs:
                        continue
                    if getattr(e, "is_junction", lambda: False)():
                        continue
                    stack.append((path, rel, project, personal or low in PERSONAL_MEDIA_DIRS,
                                  hidden or low == ".git"))
                elif e.is_file(follow_symlinks=False):
                    if e.name.lower() in rules.skip_files or e.name.endswith(".atlas-partial"):
                        continue
                    st = e.stat(follow_symlinks=False)
                    ext = os.path.splitext(e.name)[1].lstrip(".").lower()
                    cat = rules.category(ext, project is not None, personal)
                    prot = rules.protected(loc, norm(path), cat, st.st_size, project is not None)
                    batch.append((loc.id, rel, e.name, reldir, ext, st.st_size, st.st_mtime, cat,
                                  project, int(prot), int(hidden), gen))
                    count += 1
                    total_bytes += st.st_size
                    if len(batch) >= BATCH:
                        flush()
            except OSError:
                errors += 1
                unread.append(rel)
        now = time.monotonic()
        if now - t_last > 0.25:
            progress("scan", count, 0, f"{loc.name}: {count:,} files — {reldir or root}")
            t_last = now

    flush()
    conn.executemany("""INSERT INTO junk(loc,rel,kind,dir_mtime,seen) VALUES(?,?,?,?,?)
                        ON CONFLICT(loc,rel) DO UPDATE SET kind=excluded.kind, dir_mtime=excluded.dir_mtime,
                        seen=excluded.seen""", junk)
    before = conn.execute("SELECT COUNT(*) FROM files WHERE loc=?", (loc.id,)).fetchone()[0]
    if "" in unread or not os.path.isdir(root):
        return offline(f"Lost contact with {root} during the scan")
    if count == 0 and before >= 50:
        return offline(f"{root} looks empty but held {before:,} files. If that's right, remove it here and add it again")
    # Whatever sits under a folder we couldn't read is unknown, not gone.
    for rel in unread:
        for t in ("files", "junk"):
            conn.execute(f"UPDATE {t} SET seen=? WHERE loc=? AND (rel=? OR substr(rel,1,?)=?)",
                         (gen, loc.id, rel, len(rel) + 1, rel + os.sep))
    # Only now that the walk finished cleanly do we drop files that disappeared.
    conn.execute("DELETE FROM files WHERE loc=? AND seen<>?", (loc.id, gen))
    conn.execute("DELETE FROM junk WHERE loc=? AND seen<>?", (loc.id, gen))
    conn.execute("INSERT INTO loc_state(loc,last_scan,online,files,bytes,error) VALUES(?,?,1,?,?,?) "
                 "ON CONFLICT(loc) DO UPDATE SET last_scan=excluded.last_scan, online=1, "
                 "files=excluded.files, bytes=excluded.bytes, error=excluded.error",
                 (loc.id, time.time(), count, total_bytes, f"{errors} unreadable items" if errors else None))
    conn.commit()
    return {"online": True, "files": count, "bytes": total_bytes, "errors": errors}


def reapply_rules(db: DB, cfg: Config) -> None:
    """Recompute 'protected' after the user changes rules — no rescan needed."""
    rules = RuleSet(cfg)
    conn = db.conn
    for loc in cfg.locations:
        rows = conn.execute("SELECT id, rel, category, size, project FROM files WHERE loc=?", (loc.id,)).fetchall()
        upd = [(int(rules.protected(loc, norm(os.path.join(loc.path, r["rel"])), r["category"], r["size"],
                                    r["project"] is not None)), r["id"])
               for r in rows]
        conn.executemany("UPDATE files SET protected=? WHERE id=?", upd)
    conn.commit()


# --------------------------------------------------------------------------- hashing
def _quick_hash(path: str, size: int) -> str:
    if size <= 2 * CHUNK:
        return full_hash(path)      # read whole anyway, and then it's the same hash a copy gets
    h = hashlib.blake2b(digest_size=16)
    h.update(size.to_bytes(8, "little"))
    with open(lp(path), "rb") as f:
        h.update(f.read(CHUNK))
        f.seek(-CHUNK, os.SEEK_END)
        h.update(f.read(CHUNK))
    return h.hexdigest()


def full_hash(path: str) -> str:
    h = hashlib.blake2b(digest_size=16)
    with open(lp(path), "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def hash_and_match(db: DB, cfg: Config, progress: Progress = _noop, cancel=lambda: False,
                   workers: int = 8) -> dict:
    """Assign every file a content key (ckey). Files sharing a ckey are the same content."""
    conn = db.conn
    roots = {l.id: l.path for l in cfg.locations}
    online = {r["loc"] for r in conn.execute("SELECT loc FROM loc_state WHERE online=1")}

    def abspath(r):
        return os.path.join(roots[r["loc"]], r["rel"])

    def run(stage, rows, fn, column):
        rows = [r for r in rows if r["loc"] in roots and r["loc"] in online]
        done = 0
        with ThreadPoolExecutor(workers) as pool:
            for i in range(0, len(rows), 256):
                if cancel():
                    raise Cancelled()
                part = rows[i:i + 256]
                results = list(pool.map(lambda r: _safe(fn, r), part))
                upd = [(h, r["id"]) for r, h in zip(part, results) if h]
                conn.executemany(f"UPDATE files SET {column}=? WHERE id=?", upd)
                conn.commit()
                done += len(part)
                progress(stage, done, len(rows), f"{done:,} / {len(rows):,}")

    def _safe(fn, r):
        try:
            return fn(r)
        except OSError:
            return None

    # 1) quick-hash only files whose size is shared with another file (protected first)
    need_q = conn.execute("""
        SELECT id, loc, rel, size FROM files
        WHERE qhash IS NULL AND size>0 AND size IN (SELECT size FROM files WHERE size>0 GROUP BY size HAVING COUNT(*)>1)
        ORDER BY protected DESC, size""").fetchall()
    run("quick-hash", need_q, lambda r: _quick_hash(abspath(r), r["size"]), "qhash")
    # small files: quick hash already covers the whole file
    conn.execute(f"UPDATE files SET fhash=qhash WHERE fhash IS NULL AND qhash IS NOT NULL AND size<={2 * CHUNK}")
    conn.commit()

    # 2) full hash only where quick hashes collide
    need_f = conn.execute("""
        SELECT id, loc, rel, size FROM files
        WHERE fhash IS NULL AND qhash IN (SELECT qhash FROM files WHERE qhash IS NOT NULL GROUP BY qhash HAVING COUNT(*)>1)
        ORDER BY protected DESC, size""").fetchall()
    run("full-hash", need_f, lambda r: full_hash(abspath(r)), "fhash")

    # 3) content keys
    conn.executescript("""
        UPDATE files SET ckey = 'h:' || fhash WHERE fhash IS NOT NULL;
        UPDATE files SET ckey = 'u:' || id WHERE fhash IS NULL;
        UPDATE files SET ckey = 'e:empty' WHERE size=0;
    """)
    conn.commit()
    return {"quick_hashed": len(need_q), "full_hashed": len(need_f)}


def folder_size(path: str) -> tuple:
    total = files = 0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(lp(d)) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        pass
        except OSError:
            pass
    return total, files


def measure_junk(db: DB, cfg: Config, progress: Progress = _noop, cancel=lambda: False) -> None:
    """Size up rebuildable folders. Re-measured only when the folder itself changed."""
    conn = db.conn
    roots = {l.id: l.path for l in cfg.locations}
    rows = conn.execute("""SELECT id, loc, rel, dir_mtime FROM junk WHERE kind<>'Empty folder'
                           AND (size IS NULL OR measured_mtime IS NULL OR measured_mtime<>dir_mtime)""").fetchall()
    for i, r in enumerate(rows, 1):
        if cancel():
            raise Cancelled()
        if r["loc"] not in roots:
            continue
        size, files = folder_size(os.path.join(roots[r["loc"]], r["rel"]))
        conn.execute("UPDATE junk SET size=?, files=?, measured_mtime=? WHERE id=?", (size, files, r["dir_mtime"], r["id"]))
        if i % 20 == 0:
            conn.commit()
            progress("junk", i, len(rows), r["rel"])
    conn.execute("UPDATE junk SET size=0, files=0 WHERE kind='Empty folder'")
    conn.commit()


# --------------------------------------------------------------------------- vocabulary
_SPLIT = re.compile(r"[^0-9a-zA-Z]+|(?<=[a-z])(?=[A-Z])|(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])")


def tokens_of(text: str) -> list:
    return [t.lower() for t in _SPLIT.split(text) if t and len(t) >= 2]


def rebuild_vocab(db: DB) -> int:
    """Words used in file/folder names, for 'did you mean' style correction."""
    conn = db.conn
    counts: dict = {}
    for (name, d) in conn.execute("SELECT name, dir FROM files WHERE hidden=0"):
        for t in tokens_of(os.path.splitext(name)[0]):
            counts[t] = counts.get(t, 0) + 1
        if d:
            for t in tokens_of(d.replace("\\", " ").replace("/", " ")):
                counts[t] = counts.get(t, 0) + 1
    conn.execute("DELETE FROM vocab")
    conn.execute("DELETE FROM vocab_fts")
    conn.executemany("INSERT INTO vocab(token,n) VALUES(?,?)", counts.items())
    conn.execute("INSERT INTO vocab_fts(rowid, token) SELECT rowid, token FROM vocab")
    conn.commit()
    return len(counts)


def full_scan(db: DB, cfg: Config, progress: Progress = _noop, cancel=lambda: False, only: list | None = None) -> dict:
    out = {}
    for i, loc in enumerate(cfg.locations):
        if not loc.enabled or (only and loc.id not in only):
            continue
        twin = next((o for o in cfg.locations[:i] if o.enabled and nested_rel(loc.path, o.path) == ""), None)
        if twin:      # the same folder under a second name is not a second copy
            db.conn.execute("DELETE FROM files WHERE loc=?", (loc.id,))
            db.conn.execute("INSERT INTO loc_state(loc,online,files,bytes,error) VALUES(?,0,0,0,?) ON CONFLICT(loc) DO UPDATE "
                            "SET online=0, files=0, bytes=0, error=excluded.error", (loc.id, f"Same folder as {twin.name}"))
            db.conn.commit()
            out[loc.id] = {"online": False, "files": 0}
            continue
        out[loc.id] = scan_location(db, cfg, loc, progress, cancel)
    progress("junk", 0, 0, "Measuring rebuildable folders…")
    measure_junk(db, cfg, progress, cancel)
    progress("match", 0, 0, "Matching identical files across drives…")
    out["hash"] = hash_and_match(db, cfg, progress, cancel)
    progress("vocab", 0, 0, "Building search vocabulary…")
    out["vocab"] = rebuild_vocab(db)
    db.meta_set("last_full_scan", time.time())
    db.bump()
    return out
