"""One drive or server share is chosen as THE backup, and everything that matters ends up on it.

How it decides what is already backed up:
  * photos, documents and other loose files are matched by content, so a photo that already sits in a
    differently named folder on the backup drive is not copied again
  * code projects only count when the whole project is there together, because a project missing one
    file that "exists somewhere else" can't be opened

Copies land in `<backup>/Atlas Backup/<drive>/<original path>`. Nothing in there is ever overwritten or
deleted: a changed file's older version moves to `.atlas-versions`. A plain CSV catalog next to the
copies says where every file is, so the backup is usable without Atlas and on a new PC.
"""
from __future__ import annotations

import csv
import json
import os
import platform
import shutil
import sys
import time
import uuid

from . import copier
from .config import Config, Location, VERSIONS_DIR, count, lp, norm
from .coverage import _group_key
from .db import DB
from .scanner import full_hash

MARKER = ".atlas-backup.json"
CATALOG = "Atlas catalog.csv"
README = "READ ME - Atlas Backup.txt"
ORDER = {"documents": 0, "code": 1, "creative": 2, "photos": 3}     # what gets copied first
DAY = 86400
VERIFY_SLICE = 500_000_000      # re-checked after every backup, oldest check first


class BackupError(Exception):
    pass


def vault_path(cfg: Config, loc: Location) -> str:
    return os.path.join(loc.path, cfg.backup_folder_name)


# ======================================================================= choosing the backup
def candidates(cfg: Config) -> list:
    """Every location, best backup choice first: a different disk from your files, with the most room."""
    working = {l.device_key() for l in cfg.locations if l.role == "primary" and l.enabled}
    out = []
    for l in cfg.locations:
        try:
            u = shutil.disk_usage(l.path)
            free, total, online = u.free, u.total, True
        except OSError:
            free = total = 0
            online = False
        alone = l.device_key() not in working or l.role == "backup"
        reasons = []
        if not online:
            reasons.append("offline right now")
        if not alone:
            reasons.append("you also work on this drive, so files here would have no second disk")
        if l.role == "games":
            reasons.append("game drives get wiped")
        out.append({"id": l.id, "name": l.name, "path": l.path, "free": free, "total": total, "online": online,
                    "network": l.path.startswith(("\\\\", "//")), "good": online and alone and l.role != "games",
                    "note": "; ".join(reasons)})
    out.sort(key=lambda c: (not c["good"], cfg.location(c["id"]).role != "backup", -c["free"]))
    return out


def _read_marker(cfg: Config, loc: Location) -> dict | None:
    try:
        with open(lp(os.path.join(vault_path(cfg, loc), MARKER)), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def home_problem(cfg: Config) -> str | None:
    """Why the backup can't be used right now, in words; None when it's ready."""
    loc = cfg.home()
    if not loc:
        return "No backup drive chosen yet"
    if not os.path.isdir(loc.path):
        return f"{loc.name} isn't reachable ({loc.path}). Plug it in or check the server"
    marker = _read_marker(cfg, loc)
    if cfg.backup.vault_id and (not marker or marker.get("id") != cfg.backup.vault_id):
        return (f"{loc.path} doesn't hold the backup Atlas made before. It may be a different drive, or the share "
                f"isn't mounted. If you really want to start over here, choose it as the backup again")
    return None


def set_home(db: DB, cfg: Config, loc_id: str, other_pc: str = "") -> dict:
    """Choose the backup. A drive that already holds an Atlas Backup is picked up where it left off.
    If another PC made that backup, `other_pc` says what to do: "continue" it (this PC replaces that one)
    or keep this PC "separate" in a folder of its own, so two PCs never mix their files."""
    loc = cfg.location(loc_id)
    if not loc:
        raise BackupError("That location isn't set up")
    if not os.path.isdir(loc.path):
        raise BackupError(f"Can't reach {loc.path}")
    pc = platform.node() or "this PC"
    marker = _read_marker(cfg, loc)
    if marker and marker.get("pc", pc) != pc:
        if other_pc == "separate":
            cfg.backup_folder_name = f"Atlas Backup ({''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in pc)})"
        elif other_pc != "continue":
            return {"ok": False, "other_pc": marker["pc"]}
    vault = vault_path(cfg, loc)
    probe = os.path.join(vault, f".write-test-{uuid.uuid4().hex[:6]}")
    try:
        os.makedirs(lp(vault), exist_ok=True)
        with open(lp(probe), "w") as f:
            f.write("ok")
        os.remove(lp(probe))
    except OSError as e:
        raise BackupError(f"Atlas can't write to {loc.path}: {e.strerror or e}") from e
    marker = _read_marker(cfg, loc)
    adopted = bool(marker and marker.get("id"))
    if not adopted:
        marker = {"id": uuid.uuid4().hex, "created": time.strftime("%Y-%m-%d %H:%M"), "made_by": "Atlas"}
    if marker.get("pc") != pc:
        marker["pc"] = pc
        with open(lp(os.path.join(vault, MARKER)), "w", encoding="utf-8") as f:
            json.dump(marker, f)
    if marker["id"] != cfg.backup.vault_id:      # another backup drive: its own catalog applies from here on
        db.conn.execute("DELETE FROM catalog")
        db.conn.commit()
    loc.role, loc.enabled = "backup", True
    cfg.backup.home, cfg.backup.vault_id = loc.id, marker["id"]
    imported = import_catalog(db, cfg)
    return {"ok": True, "adopted": adopted, "imported": imported}


# ======================================================================= what is and isn't backed up
def survey(db: DB, cfg: Config, target: Location) -> tuple:
    """Look up every protected file on `target`.
    Returns (present, missing): present = (label, rel, ckey, size, mtime, target_rel, folder) tuples,
    missing = copy items with everything the copier and the UI need."""
    c = db.conn
    sources = [l for l in cfg.locations if l.enabled and l.id != target.id and l.device_key() != target.device_key()]
    present, missing = [], []
    if not sources:
        return present, missing
    marks = ",".join("?" * len(sources))
    ids = [l.id for l in sources]

    # Which folders on the target hold a given project in full?
    totals = {(r["loc"], r["project"]): r["n"] for r in c.execute(
        f"SELECT loc, project, COUNT(*) n FROM files WHERE protected=1 AND project IS NOT NULL AND size>0 "
        f"AND loc IN ({marks}) GROUP BY loc, project", ids)}
    hits: dict = {}
    for r in c.execute(f"""SELECT f.loc, f.project, f.rel, h.rel AS hrel FROM files f JOIN files h ON h.ckey=f.ckey
                           WHERE h.loc=? AND h.name=f.name AND f.loc IN ({marks}) AND f.protected=1
                             AND f.project IS NOT NULL AND f.size>0 AND f.ckey LIKE 'h:%'""", [target.id] + ids):
        inner = r["rel"] if r["project"] == "." else r["rel"][len(r["project"]) + 1:]
        if r["hrel"] == inner:
            root = ""
        elif r["hrel"].endswith(os.sep + inner):
            root = r["hrel"][:-(len(inner) + 1)]
        else:
            continue
        roots = hits.setdefault((r["loc"], r["project"]), {})
        roots[root] = roots.get(root, 0) + 1

    for src in sources:
        prefix = os.path.join(cfg.backup_folder_name, cfg.label_for(src)) + os.sep
        canon = {}          # what already sits at each file's own place in the backup
        canon_dir = set()
        for r in c.execute("SELECT rel, dir, ckey, size FROM files WHERE loc=? AND substr(rel,1,?)=?",
                           (target.id, len(prefix), prefix)):
            canon[r["rel"][len(prefix):]] = (r["ckey"], r["size"])
            canon_dir.add((r["dir"][len(prefix):] if len(r["dir"]) >= len(prefix) else "", r["ckey"]))
        whole = {}
        for (loc, project), roots in hits.items():
            if loc == src.id:
                own = prefix + project if project != "." else prefix.rstrip(os.sep)
                full = [x for x, k in roots.items() if k >= totals[(loc, project)]]
                if full:
                    whole[project] = own if own in full else min(full, key=len)
        for f in c.execute("""SELECT id, rel, dir, name, project, category, size, mtime, ckey,
                                 (SELECT h.rel FROM files h WHERE h.loc=? AND h.ckey=files.ckey LIMIT 1) AS elsewhere
                              FROM files WHERE loc=? AND protected=1""", (target.id, src.id)):
            here = canon.get(f["rel"])
            at = None
            if here and here[1] == f["size"] and (here[0] == f["ckey"] or not f["size"]) and f["ckey"]:
                at = prefix + f["rel"]
            elif f["project"] is not None:
                if f["project"] in whole and f["size"]:
                    inner = f["rel"] if f["project"] == "." else f["rel"][len(f["project"]) + 1:]
                    at = os.path.join(whole[f["project"]], inner)
                elif f["project"] in whole and not whole[f["project"]].startswith(prefix):
                    at = prefix + f["rel"]     # an empty file: the catalog entry alone is enough to restore it
                elif f["size"] and (f["dir"], f["ckey"]) in canon_dir:
                    at = f["elsewhere"]        # same folder, stored under a "(2)" name
            elif f["elsewhere"] and (f["ckey"] or "").startswith("h:"):
                at = f["elsewhere"]
            if at:
                present.append((src.label, f["rel"], f["ckey"], f["size"], f["mtime"], at, _group_key(f)))
            else:
                missing.append({"file_id": f["id"], "src": os.path.join(src.path, f["rel"]),
                                "dst": os.path.join(target.path, prefix + f["rel"]), "size": f["size"],
                                "target": target.id, "on_conflict": "version", "loc": src.id, "rel": f["rel"],
                                "ckey": f["ckey"], "category": f["category"], "folder": _group_key(f), "project": f["project"],
                                "changed": here is not None})
    # Two names that differ only in case can't both exist on a Windows drive.
    taken: set = set()
    for it in missing:
        key = it["dst"].lower()
        if key in taken:
            it["on_conflict"] = "rename"
        taken.add(key)
    missing.sort(key=lambda i: (ORDER.get(i["category"], 9), i["loc"], i["folder"], i["size"]))
    return present, missing


def dedupe(items: list) -> list:
    """The same photo in two folders only needs copying once; every project file is needed in its place."""
    seen, out = set(), []
    for m in items:
        if m["project"] is None and (m["ckey"] or "").startswith("h:"):
            if (m["target"], m["ckey"]) in seen:
                continue
            seen.add((m["target"], m["ckey"]))
        out.append(m)
    return out


def pending_groups(cfg: Config, missing: list) -> list:
    """The to-do list by folder, biggest first."""
    names = {l.id: l.name for l in cfg.locations}
    groups: dict = {}
    for it in missing:
        gid = f'{it["loc"]}|{it["folder"]}'
        g = groups.setdefault(gid, {"id": gid, "loc": it["loc"], "location": names.get(it["loc"], "?"),
                                    "folder": it["folder"], "files": 0, "bytes": 0, "changed": 0, "categories": {}, "sample": []})
        if len(g["sample"]) < 40:
            g["sample"].append({"rel": it["rel"], "size": it["size"], "changed": it["changed"]})
        g["files"] += 1
        g["bytes"] += it["size"]
        g["changed"] += it["changed"]
        g["categories"][it["category"]] = g["categories"].get(it["category"], 0) + 1
    for g in groups.values():
        g["top_category"] = max(g["categories"], key=g["categories"].get)
    return sorted(groups.values(), key=lambda g: -g["bytes"])[:400]


def todo(db: DB, cfg: Config) -> dict:
    """What is and isn't on the backup, in numbers. The slow part of status(): it reads the whole index."""
    if not cfg.home():
        return {"pending": None, "done": None, "groups": []}
    present, missing = survey(db, cfg, cfg.home())
    missing = dedupe(missing)
    return {"pending": {"files": len(missing), "bytes": sum(m["size"] for m in missing),
                        "changed": sum(m["changed"] for m in missing)},
            "done": {"files": len(present), "bytes": sum(p[3] for p in present)}, "groups": pending_groups(cfg, missing)}


def status(db: DB, cfg: Config, work: dict | None = None) -> dict:
    """Everything the Backups page and the Overview headline need. `work` is an earlier todo() result."""
    loc = cfg.home()
    last, ok = db.last_run("backup"), db.last_run("backup", "ok")
    out = {"home": loc.id if loc else None, "name": loc.name if loc else None, "path": loc.path if loc else None,
           "auto": cfg.backup.auto, "schedule": cfg.backup.schedule, "problem": home_problem(cfg),
           "candidates": candidates(cfg), "last": last, "last_ok": ok["ts"] if ok else None,
           "last_check": db.last_run("verify"), "platform": sys.platform, "history": history(db), **(work or todo(db, cfg))}
    if not loc:
        return out
    out["same_disk"] = [l.name for l in cfg.locations if l.enabled and l.id != loc.id and l.device_key() == loc.device_key()]
    v = db.one("SELECT COUNT(*) n, COALESCE(SUM(size),0) b FROM versions WHERE state='kept' AND loc=?", (loc.id,))
    g = db.one("SELECT COUNT(*) n, COALESCE(SUM(size),0) b FROM catalog WHERE gone>0")
    out["versions"], out["gone"] = {"files": v["n"], "bytes": v["b"]}, {"files": g["n"], "bytes": g["b"]}
    return out


# ======================================================================= backing up
def _guard(db: DB, cfg: Config, missing: list) -> str | None:
    """Spot a mass change (ransomware, a sync gone wrong, a half-empty drive) before the backup follows it."""
    known = db.one("SELECT COUNT(*) FROM catalog WHERE gone=0")[0]
    limit = max(100, known * cfg.backup.guard_percent / 100)
    changed = sum(m["changed"] for m in missing)
    online = [l.label for l in cfg.locations if l.enabled and l.label and
              db.one("SELECT 1 FROM loc_state WHERE loc=? AND online=1", (l.id,))]
    lost = 0
    if online:
        # gone from the drive it was on, and that content isn't anywhere else on your working drives either
        lost = db.one(f"""SELECT COUNT(*) FROM catalog k WHERE k.gone=0 AND k.size>0 AND k.label IN ({",".join("?" * len(online))})
                          AND NOT EXISTS (SELECT 1 FROM files f WHERE f.ckey='h:'||k.hash AND f.loc<>?)
                          AND NOT EXISTS (SELECT 1 FROM files f JOIN temp.labels t ON t.loc=f.loc
                                          WHERE t.label=k.label AND f.rel=k.rel)""", online + [cfg.backup.home])[0]
    if changed > limit:
        return (f"{changed:,} files that were already backed up have all changed since last time. That can be ransomware "
                f"or a sync problem. Open a few of them to check before backing up")
    if lost > limit:
        return (f"{lost:,} files that were backed up are no longer on your drives. If this is a new PC or a replaced drive, "
                f"restore them first")
    return None


def run(db: DB, cfg: Config, progress=lambda *a: None, cancel=lambda: False, groups: list | None = None,
        force: bool = False) -> dict:
    """Copy everything that isn't on the backup yet (or just `groups`). Safe to stop and run again."""
    def finish(status, message, **extra):
        out = {"status": status, "message": message, **extra}
        db.log_run("backup", status, message, extra)
        db.bump()
        return out

    problem = home_problem(cfg)
    if problem:
        return finish("failed", problem)
    loc = cfg.home()
    for l in cfg.locations:
        cfg.label_for(l)
    _label_table(db, cfg)
    progress("compare", 0, 0, "Working out what isn't backed up yet…")
    present, missing = survey(db, cfg, loc)
    known = {(m["loc"], m["rel"]) for m in missing}
    if groups is not None:
        wanted = set(groups)
        missing = [m for m in missing if f'{m["loc"]}|{m["folder"]}' in wanted]
    missing = dedupe(missing)
    if not force:
        why = _guard(db, cfg, missing)
        if why:
            return finish("paused", why)
    need, free = sum(m["size"] for m in missing), shutil.disk_usage(loc.path).free
    if need > free - min(free * 0.05, 5e9):
        return finish("failed", f"{loc.name} is too full: this needs {need / 1e9:,.1f} GB and {free / 1e9:,.1f} GB is free")

    res = copier.execute(db, cfg, missing, progress, cancel)
    if res["copied"]:
        progress("compare", 0, 0, "Updating the backup catalog…")
        present, left = survey(db, cfg, loc)
        # Replacing a changed file can take away the copy an unchanged twin relied on; give that one its own now.
        twins = dedupe([m for m in left if (m["loc"], m["rel"]) not in known]) if res["versioned"] else []
        if twins and not res["stopped"] and not cancel():
            more = copier.execute(db, cfg, twins, progress, cancel)
            for k in ("copied", "failed", "bytes", "versioned", "left"):
                res[k] += more[k]
            res["errors"], res["stopped"] = (res["errors"] + more["errors"])[:50], more["stopped"]
            present, _ = survey(db, cfg, loc)
    changed = _update_catalog(db, cfg, present)
    if changed or not os.path.exists(lp(os.path.join(vault_path(cfg, loc), CATALOG))):
        write_catalog(db, cfg)
    if res["stopped"]:
        return finish("failed", f'{res["stopped"]}. {count(res["copied"], "file")} copied, the rest continue next time', **res)
    if cancel():
        return finish("stopped", f'Stopped after {count(res["copied"], "file")}. The rest continue next time', **res)
    check = verify(db, cfg, progress, cancel, budget=VERIFY_SLICE, log=False)
    note = ""
    bad = len(check["damaged"]) + len(check["missing"])
    if bad:
        fresh = {norm(p) for p in check["damaged"] + check["missing"]}
        _, again = survey(db, cfg, loc)
        fixed = copier.execute(db, cfg, [m for m in again if norm(os.path.relpath(m["dst"], loc.path)) in fresh], progress, cancel)
        res["health"] = {**check, "replaced": fixed["copied"]}
        note = f'. Found {count(bad, "damaged or missing copy")} and replaced {fixed["copied"]:,}'
        if fixed["copied"] < bad:
            note += ". Run a full check to see the rest"
    if res["failed"]:
        return finish("partial", f'Backed up {count(res["copied"], "file")}. {res["failed"]:,} couldn\'t be read or copied{note}', **res)
    return finish("ok", (f'Backed up {count(res["copied"], "file")}' if res["copied"] else "Everything was already backed up") + note, **res)


def _label_table(db: DB, cfg: Config) -> None:
    c = db.conn
    c.execute("CREATE TEMP TABLE IF NOT EXISTS labels(loc TEXT, label TEXT)")
    c.execute("DELETE FROM temp.labels")
    c.executemany("INSERT INTO temp.labels VALUES(?,?)", [(l.id, cfg.label_for(l)) for l in cfg.locations])


# ======================================================================= catalog
def _update_catalog(db: DB, cfg: Config, present: list) -> int:
    c, now = db.conn, time.time()
    before = c.total_changes
    c.executemany("""INSERT INTO catalog(label,rel,hash,size,mtime,home_rel,ts) VALUES(?,?,?,?,?,?,?)
                     ON CONFLICT(label,rel) DO UPDATE SET hash=excluded.hash, size=excluded.size, mtime=excluded.mtime,
                       home_rel=excluded.home_rel, ts=excluded.ts, gone=0,
                       verified=CASE WHEN catalog.home_rel=excluded.home_rel AND catalog.hash=excluded.hash
                                THEN catalog.verified ELSE 0 END
                     WHERE catalog.hash IS NOT excluded.hash OR catalog.home_rel<>excluded.home_rel OR catalog.gone>0""",
                  ((lab, rel, ckey[2:] if ckey.startswith("h:") else "", size, mtime, at, now)
                   for lab, rel, ckey, size, mtime, at, _ in present))
    # Files deleted from your drives stay in the backup and are listed as deleted, so they can be brought back.
    online = [l.label for l in cfg.locations if l.enabled and
              db.one("SELECT 1 FROM loc_state WHERE loc=? AND online=1", (l.id,))]
    if online:
        c.execute(f"""UPDATE catalog SET gone=? WHERE gone=0 AND label IN ({",".join("?" * len(online))})
                      AND NOT EXISTS (SELECT 1 FROM temp.labels t JOIN files f ON f.loc=t.loc
                                      WHERE t.label=catalog.label AND f.rel=catalog.rel AND f.protected=1)""", [now] + online)
    c.commit()
    return c.total_changes - before


def _stamp(t) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t or 0))
    except (OSError, ValueError, OverflowError):
        return "1980-01-01 00:00:00"


def _unstamp(s: str) -> float:
    return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))


CSV_COLUMNS = ["drive", "original path", "size", "modified", "content hash", "where it is on this drive", "status", "backed up"]


def write_catalog(db: DB, cfg: Config) -> None:
    """Written next to the copies and swapped in whole, so a half-written catalog can never replace a good one."""
    vault = vault_path(cfg, cfg.home())
    tmp, final = os.path.join(vault, CATALOG + ".new"), os.path.join(vault, CATALOG)
    with open(lp(tmp), "w", newline="", encoding="utf-8-sig", errors="surrogateescape") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLUMNS)
        for r in db.conn.execute("SELECT * FROM catalog ORDER BY label, rel"):
            w.writerow([r["label"], r["rel"], r["size"], _stamp(r["mtime"]), r["hash"], r["home_rel"],
                        "deleted from your drives" if r["gone"] else "current", _stamp(r["ts"])])
    os.replace(lp(tmp), lp(final))
    note = os.path.join(vault, README)
    if not os.path.exists(lp(note)):
        with open(lp(note), "w", encoding="utf-8") as f:
            f.write("This folder was made by Atlas. It holds copies of your files, one folder per drive, in their original\n"
                    "folder structure. You can open and copy anything out of here without Atlas.\n\n"
                    f"- \"{CATALOG}\" opens in Excel and lists where every file is. Files that were already somewhere\n"
                    "  else on this drive weren't copied twice; the catalog says where they are.\n"
                    f"- \"{VERSIONS_DIR}\" (hidden) holds older versions of files that changed, by date.\n"
                    "- To get everything back on a new PC: install Atlas, add this drive, choose it as the backup\n"
                    "  and use Restore on the Backups page.\n\nPlease don't rename or tidy up inside this folder.\n")


def import_catalog(db: DB, cfg: Config) -> int:
    """Pick up the catalog found on the backup drive when this PC doesn't know it (new PC, lost index)."""
    if db.one("SELECT 1 FROM catalog LIMIT 1") or not cfg.home():
        return 0
    path = os.path.join(vault_path(cfg, cfg.home()), CATALOG)
    if not os.path.isfile(lp(path)):
        return 0
    rows = []
    with open(lp(path), newline="", encoding="utf-8-sig", errors="surrogateescape") as f:
        for r in csv.DictReader(f):
            try:
                def native(p):      # the backup may have been made on another system
                    return p.replace("\\", os.sep) if os.sep == "/" and "/" not in p else p
                rows.append((r[CSV_COLUMNS[0]], native(r[CSV_COLUMNS[1]]), r[CSV_COLUMNS[4]], int(r[CSV_COLUMNS[2]]),
                             _unstamp(r[CSV_COLUMNS[3]]), native(r[CSV_COLUMNS[5]]), _unstamp(r[CSV_COLUMNS[7]]),
                             0 if r[CSV_COLUMNS[6]] == "current" else time.time()))
            except (KeyError, ValueError, TypeError):
                continue
    db.conn.executemany("INSERT OR IGNORE INTO catalog(label,rel,hash,size,mtime,home_rel,ts,gone) VALUES(?,?,?,?,?,?,?,?)", rows)
    db.conn.commit()
    return len(rows)


# ======================================================================= checking the backup
def verify(db: DB, cfg: Config, progress=lambda *a: None, cancel=lambda: False, budget: int | None = None,
           log: bool = True) -> dict:
    """Re-read backed-up files and compare them with their recorded hash. Drives do lose bits quietly.
    A damaged or missing copy is dropped from the index, so the next backup makes a fresh one."""
    problem = home_problem(cfg)
    if problem:
        raise BackupError(problem)
    loc, c = cfg.home(), db.conn
    rows = c.execute("""SELECT home_rel, hash, size, MIN(verified) v FROM catalog WHERE hash<>'' GROUP BY home_rel, hash
                        ORDER BY v, home_rel""").fetchall()
    total = sum(r["size"] for r in rows)
    goal = min(total, budget or total)
    checked = read = changed = 0
    damaged, missing = [], []
    for r in rows:
        if cancel() or (budget and read >= budget):
            break
        path = os.path.join(loc.path, r["home_rel"])
        row = c.execute("SELECT id, size, mtime FROM files WHERE loc=? AND rel=?", (loc.id, r["home_rel"])).fetchone()
        try:
            st = os.stat(lp(path))
            actual = full_hash(path)
        except OSError as e:
            if not os.path.isdir(loc.path):
                raise BackupError(f"Lost contact with {loc.path} during the check") from e
            missing.append(r["home_rel"])
            c.execute("DELETE FROM files WHERE loc=? AND rel=?", (loc.id, r["home_rel"]))
            continue
        checked += 1
        read += st.st_size
        if actual == r["hash"]:
            c.execute("UPDATE catalog SET verified=? WHERE home_rel=? AND hash=?", (time.time(), r["home_rel"], r["hash"]))
        else:
            if row and (row["size"] != st.st_size or abs(row["mtime"] - st.st_mtime) > 2):
                changed += 1         # edited there on purpose since the last scan, not rot
            else:
                damaged.append(r["home_rel"])
            c.execute("UPDATE files SET fhash=?, ckey=?, qhash=NULL WHERE loc=? AND rel=?",
                      (actual, "h:" + actual, loc.id, r["home_rel"]))
        if checked % 50 == 0:
            c.commit()
        progress("verify", min(read, goal), goal, f'{checked:,} checked — {os.path.basename(r["home_rel"])}')
    c.commit()
    out = {"checked": checked, "bytes": read, "damaged": damaged[:200], "missing": missing[:200], "changed": changed}
    if log:
        bad = len(damaged) + len(missing)
        db.log_run("verify", "failed" if bad else "ok",
                   f"Found {count(bad, 'damaged or missing copy')}. Run a backup to replace what's still on your drives" if bad
                   else f"{count(checked, 'backup copy')} read back fine", out)
        db.bump()
    return out


# ======================================================================= getting files back
def _shelf(rel: str) -> str:
    """The folder a file is listed under in the Restore picker."""
    parts = [p for p in os.path.dirname(rel).split(os.sep) if p]
    return os.sep.join(parts[:4 if parts and parts[0].lower() == "users" else 2])


def restorable(db: DB, text: str = "") -> list:
    """Folders in the backup, for the Restore picker."""
    groups: dict = {}
    words = text.lower().split()
    for r in db.conn.execute("SELECT label, rel, size, mtime, gone FROM catalog"):
        if words and not all(w in r["label"].lower() + os.sep + r["rel"].lower() for w in words):
            continue
        folder = _shelf(r["rel"])
        g = groups.setdefault((r["label"], folder), {"label": r["label"], "folder": folder, "files": 0, "bytes": 0,
                                                    "gone": 0, "newest": 0})
        g["files"] += 1
        g["bytes"] += r["size"] or 0
        g["gone"] += 1 if r["gone"] else 0
        g["newest"] = max(g["newest"], r["mtime"] or 0)
    return sorted(groups.values(), key=lambda g: (g["label"].lower(), g["folder"].lower()))[:2000]


def restore(db: DB, cfg: Config, picks: list, dest: str, deleted: bool = True, text: str = "",
            progress=lambda *a: None, cancel=lambda: False) -> dict:
    """Copy folders out of the backup into `dest`, verified, never overwriting anything there."""
    problem = home_problem(cfg)
    if problem:
        raise BackupError(problem)
    if not dest or not os.path.isabs(dest):
        raise BackupError("Type a full folder path to restore to")
    loc = cfg.home()
    if norm(dest) == norm(vault_path(cfg, loc)) or norm(dest).startswith(norm(vault_path(cfg, loc)) + os.sep):
        raise BackupError("Pick a folder outside the backup itself")
    words, todo = text.lower().split(), []
    for p in picks:
        folder = p.get("folder", "")
        for r in db.q("SELECT * FROM catalog WHERE label=? AND (?='' OR substr(rel,1,?)=?)",
                      (p["label"], folder, len(folder) + 1, folder + os.sep)):
            if _shelf(r["rel"]) != folder:
                continue                    # listed (and picked) under a deeper folder
            if (r["gone"] and not deleted) or (words and not all(
                    w in r["label"].lower() + os.sep + r["rel"].lower() for w in words)):
                continue
            todo.append(r)
    total = sum(r["size"] or 0 for r in todo)
    os.makedirs(lp(dest), exist_ok=True)
    if total > shutil.disk_usage(dest).free:
        raise BackupError(f"Not enough room there: {total / 1e9:,.1f} GB needed")
    ok = same = done = 0
    problems = []
    for n, r in enumerate(todo, 1):
        if cancel():
            break
        src, dst = os.path.join(loc.path, r["home_rel"]), os.path.join(dest, r["label"], r["rel"])
        part = None
        try:
            if os.path.isfile(lp(dst)) and os.path.getsize(lp(dst)) == (r["size"] or 0) and \
                    (not r["hash"] or full_hash(dst) == r["hash"]):
                same += 1
                continue
            dst = copier._free_name(dst)
            os.makedirs(lp(os.path.dirname(dst)), exist_ok=True)
            part = dst + ".atlas-partial"
            if os.path.exists(lp(part)):
                os.remove(lp(part))
            if r["size"]:
                digest = copier._copy_hashing(src, part)
            else:
                digest = open(lp(part), "xb").close()
            if r["hash"] and digest != r["hash"]:
                raise IOError("the backup copy is damaged or has changed")
            os.utime(lp(part), (r["mtime"], r["mtime"]))
            os.rename(lp(part), lp(dst))
            part = None
            if os.path.basename(dst) == "HEAD" and os.path.basename(os.path.dirname(dst)) == ".git":
                for d in ("refs", "objects"):
                    os.makedirs(lp(os.path.join(os.path.dirname(dst), d)), exist_ok=True)
            ok += 1
        except OSError as e:
            problems.append({"path": r["rel"], "error": e.strerror or str(e)})
            if part and os.path.exists(lp(part)):
                os.remove(lp(part))
        done += r["size"] or 0
        progress("restore", done, total, f'{n:,}/{len(todo):,} — {os.path.basename(r["rel"])}')
    msg = f"Restored {count(ok, 'file')} to {dest}" + (f", {same:,} were already there" if same else "") + \
          (f", {len(problems):,} failed" if problems else "")
    db.log_run("restore", "partial" if problems else "ok", msg, {"problems": problems[:50]})
    return {"restored": ok, "same": same, "problems": problems[:50], "message": msg, "dest": dest}


# ---- older versions
def versions(db: DB, cfg: Config, text: str = "", limit: int = 300) -> list:
    words = text.lower().split()
    out = []
    for r in db.conn.execute("SELECT * FROM versions WHERE state='kept' AND loc=? ORDER BY ts DESC", (cfg.backup.home,)):
        if all(w in r["rel"].lower() for w in words):
            out.append(dict(r))
            if len(out) >= limit:
                break
    return out


def _version_path(cfg: Config, r) -> str:
    """Where an older version is now: the backup drive may have a new letter since it was set aside."""
    marker, loc = os.sep + VERSIONS_DIR + os.sep, cfg.location(r["loc"])
    if not loc or marker not in r["path"]:
        return r["path"]
    return os.path.join(vault_path(cfg, loc), VERSIONS_DIR, r["path"].split(marker, 1)[1])


def restore_version(db: DB, cfg: Config, vid: int, dest: str) -> dict:
    """Copy one older version out. It never replaces the current file."""
    r = db.one("SELECT * FROM versions WHERE id=? AND state='kept'", (vid,))
    path = _version_path(cfg, r) if r else ""
    if not r or not os.path.isfile(lp(path)):
        raise BackupError("That version isn't there any more")
    if not dest or not os.path.isabs(dest):
        raise BackupError("Type a full folder path to restore to")
    base, ext = os.path.splitext(os.path.basename(r["rel"]))
    dst = copier._free_name(os.path.join(dest, f"{base} (version until {time.strftime('%Y-%m-%d', time.localtime(r['ts']))}){ext}"))
    os.makedirs(lp(dest), exist_ok=True)
    digest = copier._copy_hashing(path, dst)
    if full_hash(dst) != digest:
        os.remove(lp(dst))
        raise BackupError("The copy didn't verify, try again")
    return {"ok": True, "path": dst}


def clear_versions(db: DB, cfg: Config, older_days: int) -> dict:
    """Permanently delete older versions past a certain age. Only ever run by an explicit click."""
    freed, cleared, problems = 0, 0, []
    home, marker = cfg.home(), os.sep + VERSIONS_DIR + os.sep
    if not home or not os.path.isdir(lp(vault_path(cfg, home))):
        raise BackupError("The backup drive isn't connected")
    for r in db.q("SELECT * FROM versions WHERE state='kept' AND loc=? AND ts<?",
                  (cfg.backup.home, time.time() - older_days * DAY)):
        path = _version_path(cfg, r)
        try:
            if marker not in path:
                raise OSError("outside the versions folder")
            if db.one("SELECT 1 FROM catalog WHERE home_rel=?", (os.path.relpath(path, home.path),)):
                continue            # the only backup of some other file: keep it
            if os.path.exists(lp(path)):
                os.remove(lp(path))
            root = path[: path.index(marker) + len(marker) - 1]
            d = os.path.dirname(path)
            while len(d) > len(root):
                try:
                    os.rmdir(lp(d))
                except OSError:
                    break
                d = os.path.dirname(d)
            db.conn.execute("UPDATE versions SET state='cleared' WHERE id=?", (r["id"],))
            freed += r["size"] or 0
            cleared += 1
        except OSError as e:
            problems.append({"path": path, "error": str(e)})
    db.conn.commit()
    return {"freed": freed, "count": cleared, "problems": problems[:50]}


def history(db: DB, limit: int = 12) -> list:
    out = []
    for r in db.q("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)):
        d = dict(r)
        d["detail"] = json.loads(d["detail"] or "{}")
        out.append(d)
    return out
