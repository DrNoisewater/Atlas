"""Finds what can go, and removes it safely.

Nothing is deleted outright. Removed items move into a hidden `.atlas-trash` folder at the root of the
same location (an instant rename, works on network shares too), where they can be restored. Emptying
the trash is a separate, explicit step.

Duplicate removal never lowers a file below the number of drives it's required to be on, and it
re-reads a kept copy to prove the contents still match before moving anything.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import time

from .config import Config, TRASH_DIR, lp, norm
from .coverage import _prepare, CATEGORY_LABELS
from .db import DB
from .scanner import full_hash

ROLE_RANK = {"primary": 0, "backup": 1, "games": 2, "scratch": 3}
COPY_NAME = re.compile(r"(\s-\s?copy|\scopy|\s\(\d+\)|_copy|_\d)$", re.I)
INSTALLER_EXTS = ("exe", "msi", "msix", "appx", "iso", "dmg")
ARCHIVE_EXTS = ("zip", "7z", "rar")
DAY = 86400


def _roots(cfg):
    return {l.id: l for l in cfg.locations}


def _abs(cfg, loc, rel):
    l = cfg.location(loc)
    return os.path.join(l.path, rel) if l else rel


# ======================================================================= candidates
def _keep_score(r, roles):
    """Lower is better: which copy of a duplicate to keep."""
    stem = os.path.splitext(r["name"])[0]
    d = r["dir"].lower()
    return (
        ROLE_RANK.get(roles.get(r["loc"]), 9),
        1 if COPY_NAME.search(stem) else 0,
        1 if re.search(r"(^|[\\/])(downloads|temp|tmp|old|backup|backups)([\\/]|$)", d) else 0,
        len(r["rel"]),
        r["mtime"],
    )


def duplicate_candidates(db: DB, cfg: Config, min_size: int = 64 * 1024) -> list:
    """Extra copies that can go: repeats on the same drive, and copies past `max_copies` drives.
    Files inside code projects and .git are never suggested — removing one would break the project."""
    _prepare(db, cfg)
    c = db.conn
    roles = {l.id: l.role for l in cfg.locations}
    devs = {l.id: l.device_key() for l in cfg.locations}
    max_drives = max(cfg.rules.max_copies, cfg.rules.copies_required)
    out = []
    keys = [r[0] for r in c.execute("SELECT ckey FROM content WHERE n>1 AND ckey LIKE 'h:%' AND size>=?", (min_size,))]
    for ckey in keys:
        rows = c.execute("SELECT id, loc, rel, name, dir, size, mtime, project, hidden FROM files WHERE ckey=?",
                         (ckey,)).fetchall()
        # the backup's own copies are never "extra", and never count as the copy to keep
        rows = [r for r in rows if r["loc"] in roles and not cfg.in_vault(r["rel"])]
        if len(rows) < 2:
            continue
        best_per_dev = {}
        for r in sorted(rows, key=lambda r: _keep_score(r, roles)):
            best_per_dev.setdefault(devs[r["loc"]], r)
        kept_devs = list(best_per_dev)[:max_drives]   # dict keeps best-first order
        keep_ids = {best_per_dev[d]["id"] for d in kept_devs}
        kept = [best_per_dev[d] for d in kept_devs]
        for r in rows:
            if r["id"] in keep_ids or r["project"] or r["hidden"]:
                continue
            same_dev = devs[r["loc"]] in kept_devs
            out.append({"id": f"f:{r['id']}", "file_id": r["id"], "loc": r["loc"], "rel": r["rel"], "dir": r["dir"],
                        "name": r["name"], "size": r["size"],
                        "reason": "Duplicate on the same drive" if same_dev else f"Already on {max_drives} other drives",
                        "kept": [_abs(cfg, k["loc"], k["rel"]) for k in kept][:3]})
    return out


def group_duplicates(db: DB, cfg: Config) -> list:
    """Group duplicate candidates into folders, and spot folders that are entirely duplicates."""
    cands = duplicate_candidates(db, cfg)
    names = {l.id: l.name for l in cfg.locations}
    by_loc: dict = {}
    for cnd in cands:
        by_loc.setdefault(cnd["loc"], []).append(cnd)
    groups = []
    for loc, items in by_loc.items():
        # how many indexed files live under each folder, recursively
        totals: dict = {}
        for (d,) in db.conn.execute("SELECT dir FROM files WHERE loc=?", (loc,)):
            for p in _ancestors(d):
                totals[p] = totals.get(p, 0) + 1
        cand_count: dict = {}
        for it in items:
            for p in _ancestors(it["dir"]):
                cand_count[p] = cand_count.get(p, 0) + 1
        whole = {p for p, k in cand_count.items() if p and k == totals.get(p) and k >= 2}
        top_whole = {p for p in whole if not any(a in whole for a in _ancestors(p)[:-1] if a)}
        buckets: dict = {}
        for it in items:
            anc = next((a for a in _ancestors(it["dir"]) if a in top_whole), None)
            key = (anc, True) if anc else (it["dir"], False)
            buckets.setdefault(key, []).append(it)
        for (folder, is_whole), its in buckets.items():
            groups.append({"id": f"{loc}|{folder}", "loc": loc, "location": names.get(loc, loc),
                           "folder": folder or "(top level)", "whole_folder": is_whole,
                           "files": len(its), "bytes": sum(i["size"] for i in its),
                           "reason": its[0]["reason"], "items": its[:400], "ids": [i["id"] for i in its]})
    groups.sort(key=lambda g: (not g["whole_folder"], -g["bytes"]))
    return groups


def _ancestors(d: str) -> list:
    parts = [p for p in re.split(r"[\\/]", d) if p]
    return [os.sep.join(parts[:i]) for i in range(1, len(parts) + 1)]


def junk_groups(db: DB, cfg: Config) -> list:
    """Rebuildable folders, temp files, crash dumps, Office lock files."""
    names = {l.id: l.name for l in cfg.locations}
    now = time.time()
    groups: dict = {}

    def add(kind, note, item):
        g = groups.setdefault(kind, {"kind": kind, "note": note, "items": [], "bytes": 0})
        g["items"].append(item)
        g["bytes"] += item["size"] or 0

    notes = {
        "node_modules": "Reinstalled with npm install in each project.",
        "Build output": "Recreated the next time you build the project.",
        "Python cache": "Python recreates these automatically.",
        "Python environment": "Recreate with python -m venv and pip install -r requirements.txt.",
        "Build cache": "Recreated by the build tool.",
        "Visual Studio cache": "Visual Studio recreates it when you open the solution.",
    }
    for r in db.q("SELECT * FROM junk WHERE kind<>'Empty folder' AND loc IN (%s) ORDER BY size DESC"
                  % ",".join("?" * len(names)) if names else "SELECT * FROM junk WHERE 0", list(names)):
        add(r["kind"], notes.get(r["kind"], ""), {"id": f"j:{r['id']}", "path": _abs(cfg, r["loc"], r["rel"]),
            "location": names[r["loc"]], "size": r["size"] or 0, "files": r["files"] or 0})
    for r in db.q("""SELECT id, loc, rel, size, mtime, ext, name, dir FROM files WHERE mtime<? AND (
                        lower(dir) LIKE '%appdata%local%temp%' OR ext IN ('dmp','tmp') OR name LIKE '~$%')""",
                  (now - 7 * DAY,)):
        if r["loc"] not in names:
            continue
        kind = "Crash dumps" if r["ext"] == "dmp" else "Office lock files" if r["name"].startswith("~$") else "Temp files"
        add(kind, "Left behind by programs; nothing uses them.",
            {"id": f"f:{r['id']}", "path": _abs(cfg, r["loc"], r["rel"]), "location": names[r["loc"]],
             "size": r["size"], "files": 1})
    out = sorted(groups.values(), key=lambda g: -g["bytes"])
    for g in out:
        g["ids"] = [i["id"] for i in g["items"]]
        g["count"] = len(g["items"])
        g["items"] = g["items"][:300]
    return out


def download_candidates(db: DB, cfg: Config, older_days: int = 30) -> list:
    """Old installers and archives in Downloads folders; archives already extracted are marked."""
    names = {l.id: l.name for l in cfg.locations}
    exts = INSTALLER_EXTS + ARCHIVE_EXTS
    rows = db.q(f"""SELECT id, loc, rel, dir, name, ext, size, mtime FROM files
                    WHERE (lower(dir) LIKE '%downloads%') AND ext IN ({",".join("?" * len(exts))}) AND mtime<?
                    ORDER BY size DESC LIMIT 2000""", list(exts) + [time.time() - older_days * DAY])
    out = []
    for r in rows:
        if r["loc"] not in names:
            continue
        stem = os.path.splitext(r["name"])[0]
        extracted = r["ext"] in ARCHIVE_EXTS and db.one(
            "SELECT 1 FROM files WHERE loc=? AND (dir=? OR dir LIKE ?) LIMIT 1",
            (r["loc"], os.path.join(r["dir"], stem), os.path.join(r["dir"], stem) + os.sep + "%")) is not None
        out.append({"id": f"f:{r['id']}", "path": _abs(cfg, r["loc"], r["rel"]), "location": names[r["loc"]],
                    "name": r["name"], "size": r["size"], "mtime": r["mtime"],
                    "kind": "Installer" if r["ext"] in INSTALLER_EXTS else "Archive",
                    "extracted": extracted})
    return out


def empty_folders(db: DB, cfg: Config) -> list:
    names = {l.id: l.name for l in cfg.locations}
    return [{"id": f"j:{r['id']}", "path": _abs(cfg, r["loc"], r["rel"]), "location": names[r["loc"]], "size": 0}
            for r in db.q("SELECT * FROM junk WHERE kind='Empty folder' ORDER BY loc, rel LIMIT 3000") if r["loc"] in names]


def big_and_old(db: DB, cfg: Config) -> dict:
    """Biggest files, files untouched for 2+ years, and biggest folders — each with its copy count."""
    _prepare(db, cfg)
    names = {l.id: l.name for l in cfg.locations}
    need = cfg.rules.copies_required

    def fmt(rows):
        return [{"id": f"f:{r['id']}", "path": _abs(cfg, r["loc"], r["rel"]), "location": names.get(r["loc"], "?"),
                 "name": r["name"], "size": r["size"], "mtime": r["mtime"], "category": r["category"],
                 "copies": r["devs"] or 1, "protected": bool(r["p"]), "only_copy": bool(r["p"]) and (r["devs"] or 1) < need}
                for r in rows if r["loc"] in names and not cfg.in_vault(r["rel"])]

    base = """SELECT f.id, f.loc, f.rel, f.name, f.size, f.mtime, f.category, ct.devs, ct.p FROM files f
              LEFT JOIN content ct ON ct.ckey=f.ckey WHERE f.hidden=0 AND f.project IS NULL"""
    biggest = fmt(db.q(base + " AND f.size>=50000000 ORDER BY f.size DESC LIMIT 150"))
    old = fmt(db.q(base + " AND f.size>=20000000 AND f.mtime<? ORDER BY f.size DESC LIMIT 150",
                   (time.time() - 730 * DAY,)))
    folders = []
    for l in cfg.locations:
        sizes: dict = {}
        for (d, sz) in db.conn.execute("SELECT dir, size FROM files WHERE loc=?", (l.id,)):
            for a in _ancestors(d)[:3]:
                sizes[a] = sizes.get(a, 0) + sz
        # a folder that is basically one subfolder (Users -> Users\me) adds nothing; show the subfolder
        boring = {os.path.dirname(p) for p, sz in sizes.items()
                  if os.path.dirname(p) in sizes and sz >= 0.9 * sizes[os.path.dirname(p)]}
        for p, sz in sorted(((p, sz) for p, sz in sizes.items() if p not in boring), key=lambda x: -x[1])[:12]:
            folders.append({"location": l.name, "path": os.path.join(l.path, p), "size": sz, "depth": p.count(os.sep)})
    folders.sort(key=lambda f: -f["size"])
    return {"biggest": biggest, "old": old, "folders": folders[:40]}


def recycle_bin() -> dict:
    if sys.platform != "win32":
        return {"available": False, "bytes": 0, "items": 0}
    import ctypes
    from ctypes import wintypes

    class SHQUERYRBINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_longlong), ("i64NumItems", ctypes.c_longlong)]
    info = SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(info)
    if ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info)) != 0:
        return {"available": False, "bytes": 0, "items": 0}
    return {"available": True, "bytes": info.i64Size, "items": info.i64NumItems}


def empty_recycle_bin() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    # SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND — the user already confirmed in Atlas
    return ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x7) in (0, -2147418113)


def summary(db: DB, cfg: Config) -> dict:
    d = duplicate_candidates(db, cfg)
    j = junk_groups(db, cfg)
    dl = download_candidates(db, cfg)
    e = empty_folders(db, cfg)
    t = db.one("SELECT COUNT(*), COALESCE(SUM(size),0) FROM trash WHERE state='trashed'")
    return {"dupes": {"count": len(d), "bytes": sum(x["size"] for x in d)},
            "junk": {"count": sum(g["count"] for g in j), "bytes": sum(g["bytes"] for g in j)},
            "downloads": {"count": len(dl), "bytes": sum(x["size"] for x in dl)},
            "empty": {"count": len(e), "bytes": 0},
            "trash": {"count": t[0], "bytes": t[1]},
            "recycle": recycle_bin()}


# ======================================================================= removing
class Refused(Exception):
    pass


def _hide(path: str) -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(path, 0x2)
        except Exception:  # noqa: BLE001
            pass


def _still_there(path: str, size: int) -> bool:
    try:
        return os.path.getsize(lp(path)) == size
    except OSError:
        return False


def _check_safety(db: DB, cfg: Config, row, removing: set, allow_only_copy: bool, need_copy: bool = False) -> None:
    """Raise Refused if removing this file would lose something you protect.

    * Important (protected) content may never drop below the required number of drives,
      unless you explicitly chose "remove even if it's the only copy".
    * Copies only count if they are really there right now, not just in the index.
    * Whenever another copy is what makes removal safe, that copy is re-read and compared first.
    * need_copy: refuse anything without a confirmed identical copy, important or not.
    """
    if cfg.in_vault(row["rel"]):
        raise Refused("this is part of your backup")
    if not row["size"]:
        return                       # an empty file holds nothing to lose
    devs = {l.id: l.device_key() for l in cfg.locations}
    others = []
    if row["ckey"] and row["ckey"].startswith("h:"):
        others = [o for o in db.q("SELECT id, loc, rel, size, protected FROM files WHERE ckey=? AND id<>?",
                                  (row["ckey"], row["id"])) if o["id"] not in removing and o["loc"] in devs]
        # the same file reached under a second name (nested folders, mapped drives, links) is not another copy
        others = [o for o in others if not _same_file(_abs(cfg, row["loc"], row["rel"]), _abs(cfg, o["loc"], o["rel"]))]
    important = bool(row["protected"]) or any(o["protected"] for o in others)
    before = len({devs.get(row["loc"])} | {devs[o["loc"]] for o in others})
    others = [o for o in others if _still_there(_abs(cfg, o["loc"], o["rel"]), row["size"])]
    after = len({devs[o["loc"]] for o in others})
    if important and after < min(before, cfg.rules.copies_required) and not allow_only_copy:
        raise Refused("this would leave an important file with too few copies")
    if others:
        mine = full_hash(_abs(cfg, row["loc"], row["rel"]))
        for o in others:
            op = _abs(cfg, o["loc"], o["rel"])
            try:
                if os.path.getsize(lp(op)) == row["size"] and full_hash(op) == mine:
                    return
            except OSError:
                continue
        if need_copy or (important and not allow_only_copy):
            raise Refused("couldn't confirm another identical copy still exists")
    elif need_copy:
        raise Refused("there's no other copy of this file")


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(lp(a), lp(b))
    except OSError:
        return False


def _move(src: str, dst: str) -> None:
    os.makedirs(lp(os.path.dirname(dst)), exist_ok=True)
    try:
        os.replace(lp(src), lp(dst))          # same volume: instant
    except OSError:
        shutil.move(lp(src), lp(dst))


def _prune_empty_parents(path: str, root: str) -> None:
    root = norm(root)
    d = os.path.dirname(path)
    while norm(d).startswith(root) and norm(d) != root:
        try:
            os.rmdir(lp(d))           # only succeeds when empty
        except OSError:
            return
        d = os.path.dirname(d)


def move_to_trash(db: DB, cfg: Config, ids: list, allow_only_copy: bool = False,
                  progress=lambda *a: None, cancel=lambda: False, need_copy: bool = False) -> dict:
    """Move items (f:<file id> / j:<junk id>) into .atlas-trash. Safety rules are re-checked here."""
    conn = db.conn
    batch = time.strftime("%Y-%m-%d %H%M%S") + f" {os.urandom(2).hex()}"
    removing = {int(i[2:]) for i in ids if i.startswith("f:")}
    moved = refused = 0
    moved_bytes = 0
    problems = []
    for n, item in enumerate(ids, 1):
        if cancel():
            break
        try:
            kind, num = item.split(":", 1)
            if kind == "f":
                row = db.one("SELECT * FROM files WHERE id=?", (int(num),))
                if not row:
                    raise Refused("no longer in the index")
                loc = cfg.location(row["loc"])
                rel, size, is_dir = row["rel"], row["size"], False
                _check_safety(db, cfg, row, removing, allow_only_copy, need_copy)
            elif kind == "j":
                row = db.one("SELECT * FROM junk WHERE id=?", (int(num),))
                if not row:
                    raise Refused("no longer in the index")
                loc = cfg.location(row["loc"])
                rel, size, is_dir = row["rel"], row["size"] or 0, True
            else:
                raise Refused("unknown item")
            if not loc:
                raise Refused("location was removed")
            src = os.path.join(loc.path, rel)
            if not os.path.lexists(lp(src)):
                raise Refused("already gone")
            trash_root = os.path.join(loc.path, TRASH_DIR)
            if not os.path.isdir(trash_root):
                os.makedirs(trash_root, exist_ok=True)
                _hide(trash_root)
            dst = os.path.join(trash_root, batch, rel)
            _move(src, dst)
            if kind == "f":
                _prune_empty_parents(src, loc.path)
            conn.execute("INSERT INTO trash(batch,ts,loc,orig,trash_path,size,is_dir,reason,state) "
                         "VALUES(?,?,?,?,?,?,?,?, 'trashed')",
                         (batch, time.time(), loc.id, src, dst, size, int(is_dir), item))
            conn.execute("DELETE FROM files WHERE id=?" if kind == "f" else "DELETE FROM junk WHERE id=?", (int(num),))
            conn.commit()
            moved += 1
            moved_bytes += size or 0
        except Refused as e:
            refused += 1
            problems.append({"item": item, "error": str(e)})
        except OSError as e:
            refused += 1
            problems.append({"item": item, "error": e.strerror or str(e)})
        progress("clean", n, len(ids), f"{n:,}/{len(ids):,}")
    return {"moved": moved, "bytes": moved_bytes, "refused": refused, "problems": problems[:50], "batch": batch}


def trash_list(db: DB, cfg: Config) -> list:
    names = {l.id: l.name for l in cfg.locations}
    batches = []
    for b in db.q("""SELECT batch, MIN(ts) ts, COUNT(*) n, COALESCE(SUM(size),0) bytes FROM trash
                     WHERE state='trashed' GROUP BY batch ORDER BY ts DESC"""):
        items = db.q("SELECT id, loc, orig, size, is_dir FROM trash WHERE batch=? AND state='trashed' LIMIT 300",
                     (b["batch"],))
        batches.append({**dict(b), "items": [dict(i) | {"location": names.get(i["loc"], "?")} for i in items]})
    return batches


def restore(db: DB, ids: list | None = None, batch: str | None = None) -> dict:
    conn = db.conn
    rows = (db.q("SELECT * FROM trash WHERE batch=? AND state='trashed'", (batch,)) if batch else
            db.q(f"SELECT * FROM trash WHERE state='trashed' AND id IN ({','.join('?' * len(ids or []))})", ids or []))
    ok, problems = 0, []
    for r in rows:
        try:
            if os.path.exists(lp(r["orig"])):
                raise OSError("something new is already at the original path")
            _move(r["trash_path"], r["orig"])
            tp = r["trash_path"]
            _prune_empty_parents(tp, tp[: tp.index(TRASH_DIR) + len(TRASH_DIR)])
            conn.execute("UPDATE trash SET state='restored' WHERE id=?", (r["id"],))
            ok += 1
        except OSError as e:
            problems.append({"path": r["orig"], "error": str(e)})
    conn.commit()
    return {"restored": ok, "problems": problems}


def purge(db: DB, ids: list | None = None, batch: str | None = None, everything: bool = False,
          older_than_days: int | None = None) -> dict:
    """Permanently delete from Atlas Trash."""
    conn = db.conn
    if everything:
        rows = db.q("SELECT * FROM trash WHERE state='trashed'")
    elif older_than_days is not None:
        rows = db.q("SELECT * FROM trash WHERE state='trashed' AND ts<?", (time.time() - older_than_days * DAY,))
    elif batch:
        rows = db.q("SELECT * FROM trash WHERE batch=? AND state='trashed'", (batch,))
    else:
        rows = db.q(f"SELECT * FROM trash WHERE state='trashed' AND id IN ({','.join('?' * len(ids or []))})", ids or [])
    freed, problems = 0, []

    def root_of(p):
        return p[: p.index(TRASH_DIR) + len(TRASH_DIR)]

    for r in rows:
        p = r["trash_path"]
        if TRASH_DIR not in p:          # belt and braces: only ever delete inside the trash folder
            problems.append({"path": p, "error": "outside Atlas Trash"})
            continue
        try:
            if os.path.isdir(lp(p)):
                shutil.rmtree(lp(p))
            elif os.path.exists(lp(p)):
                os.remove(lp(p))
            elif not os.path.isdir(os.path.dirname(root_of(p))):
                raise OSError("that drive isn't connected")
            _prune_empty_parents(p, root_of(p))
            conn.execute("UPDATE trash SET state='purged' WHERE id=?", (r["id"],))
            freed += r["size"] or 0
        except OSError as e:
            problems.append({"path": p, "error": str(e)})
    conn.commit()
    return {"freed": freed, "count": len(rows) - len(problems), "problems": problems}


def adopt_trash(db: DB, cfg: Config) -> int:
    """List items sitting in .atlas-trash that the index doesn't know (it was rebuilt), so they can be put back."""
    known = {r[0] for r in db.q("SELECT DISTINCT batch FROM trash")}
    rows = []
    for l in cfg.locations:
        base = os.path.join(l.path, TRASH_DIR)
        try:
            batches = [b for b in os.listdir(base) if b not in known]
        except OSError:
            continue
        for b in batches:
            for d, _, names in os.walk(lp(os.path.join(base, b))):
                for f in names:
                    p = os.path.join(d, f)
                    rel = os.path.relpath(p, lp(os.path.join(base, b)))
                    try:
                        rows.append((b, os.stat(p).st_ctime, l.id, os.path.join(l.path, rel), os.path.join(base, b, rel),
                                     os.path.getsize(p), 0, "found in trash"))
                    except OSError:
                        pass
    db.conn.executemany("INSERT INTO trash(batch,ts,loc,orig,trash_path,size,is_dir,reason) VALUES(?,?,?,?,?,?,?,?)", rows)
    db.conn.commit()
    return len(rows)
