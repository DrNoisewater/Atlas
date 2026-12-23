"""Answers: is everything that matters on at least two different physical drives?

A "copy" is counted per physical device, not per file: two copies on the same disk are one copy
as far as a dead disk is concerned. Folder structure doesn't matter — files are matched by content.
"""
from __future__ import annotations

import shutil

from .config import Config
from .db import DB

CATEGORY_LABELS = {"code": "Code", "photos": "Photos & videos", "documents": "Documents & work",
                   "creative": "Creative projects", "video": "Video", "audio": "Audio",
                   "archives": "Archives", "apps": "Programs", "other": "Other"}


def _prepare(db: DB, cfg: Config) -> None:
    """Temp tables: location -> device, and one row per distinct content."""
    c = db.conn
    c.execute("DROP TABLE IF EXISTS temp.loc_dev")
    c.execute("CREATE TEMP TABLE loc_dev(loc TEXT PRIMARY KEY, device TEXT, role TEXT, name TEXT)")
    c.executemany("INSERT INTO loc_dev VALUES(?,?,?,?)",
                  [(l.id, l.device_key(), l.role, l.name) for l in cfg.locations])
    c.execute("DROP TABLE IF EXISTS temp.content")
    c.execute("""CREATE TEMP TABLE content AS
                 SELECT f.ckey AS ckey, MAX(f.protected) AS p, COUNT(DISTINCT d.device) AS devs,
                        COUNT(*) AS n, MAX(f.size) AS size
                 FROM files f JOIN loc_dev d ON d.loc=f.loc
                 WHERE f.ckey IS NOT NULL AND f.size>0
                 GROUP BY f.ckey""")
    c.execute("CREATE INDEX temp.ix_content ON content(ckey)")


def summary(db: DB, cfg: Config) -> dict:
    _prepare(db, cfg)
    need = cfg.rules.copies_required
    c = db.conn
    cats = []
    for r in c.execute(f"""
        SELECT f.category AS cat,
               COUNT(DISTINCT f.ckey) AS items,
               COUNT(DISTINCT CASE WHEN ct.devs>={need} THEN f.ckey END) AS safe,
               COUNT(DISTINCT CASE WHEN ct.devs< {need} THEN f.ckey END) AS risk
        FROM files f JOIN content ct ON ct.ckey=f.ckey
        WHERE ct.p=1 AND f.protected=1
        GROUP BY f.category ORDER BY items DESC"""):
        cats.append(dict(r) | {"label": CATEGORY_LABELS.get(r["cat"], r["cat"])})
    # byte totals counted once per content
    tot = c.execute(f"""SELECT
            COALESCE(SUM(CASE WHEN p=1 AND devs>={need} THEN size END),0) AS safe_bytes,
            COALESCE(SUM(CASE WHEN p=1 AND devs< {need} THEN size END),0) AS risk_bytes,
            COALESCE(SUM(CASE WHEN p=1 AND devs>={need} THEN 1 END),0) AS safe_items,
            COALESCE(SUM(CASE WHEN p=1 AND devs< {need} THEN 1 END),0) AS risk_items,
            COALESCE(SUM(CASE WHEN p=0 THEN size END),0) AS unprotected_bytes,
            COALESCE(SUM((n-1)*size),0) AS duplicate_bytes
        FROM content""").fetchone()
    files = c.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files").fetchone()
    per_loc = {r["loc"]: dict(r) for r in c.execute(f"""
        SELECT f.loc AS loc,
               COALESCE(SUM(CASE WHEN ct.p=1 AND ct.devs>={need} THEN f.size END),0) AS safe,
               COALESCE(SUM(CASE WHEN ct.p=1 AND ct.devs< {need} THEN f.size END),0) AS risk,
               COALESCE(SUM(CASE WHEN ct.p=1 AND ct.devs< {need} THEN 1 END),0) AS risk_files,
               COALESCE(SUM(f.size),0) AS indexed
        FROM files f JOIN content ct ON ct.ckey=f.ckey GROUP BY f.loc""")}
    return {"categories": cats, **dict(tot), "files": files[0], "bytes": files[1], "copies_required": need,
            "per_location": per_loc}


def _group_key(row) -> str:
    """Group at-risk files into meaningful folders: the code project, or the top folder levels."""
    if row["project"] and row["project"] != ".":
        return row["project"]
    parts = [p for p in row["dir"].replace("/", "\\").split("\\") if p]
    if not parts:
        return "(top level)"
    # Users\<name>\Pictures\Vacation reads better than Users\<name>
    depth = 4 if parts[0].lower() == "users" else 2
    return "\\".join(parts[:depth])


def at_risk_groups(db: DB, cfg: Config, limit: int = 400) -> list:
    """Folders containing protected files that live on fewer than the required number of drives."""
    _prepare(db, cfg)
    need = cfg.rules.copies_required
    groups: dict = {}
    seen_ckeys: set = set()
    rows = db.conn.execute(f"""
        SELECT f.id, f.loc, f.rel, f.dir, f.project, f.category, f.size, f.ckey, ct.devs, d.name AS locname
        FROM files f JOIN content ct ON ct.ckey=f.ckey JOIN loc_dev d ON d.loc=f.loc
        WHERE ct.p=1 AND ct.devs<{need}
        ORDER BY f.loc, f.dir""")
    for r in rows:
        key = (r["loc"], _group_key(r))
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"loc": r["loc"], "location": r["locname"], "folder": key[1], "files": 0,
                               "bytes": 0, "categories": {}, "zero_copies_elsewhere": 0}
        if r["ckey"] in seen_ckeys:      # same content twice on one drive: count once
            continue
        seen_ckeys.add(r["ckey"])
        g["files"] += 1
        g["bytes"] += r["size"]
        g["categories"][r["category"]] = g["categories"].get(r["category"], 0) + 1
    out = sorted((g for g in groups.values() if g["files"]), key=lambda g: -g["bytes"])
    for g in out:
        g["id"] = f'{g["loc"]}|{g["folder"]}'
        g["top_category"] = max(g["categories"], key=g["categories"].get) if g["categories"] else "other"
    return out[:limit]


def _risk_rows(db: DB, cfg: Config, loc: str) -> list:
    need = cfg.rules.copies_required
    return db.conn.execute(f"""
        SELECT f.id, f.rel, f.dir, f.project, f.name, f.size, f.mtime, f.category, f.ckey, ct.devs
        FROM files f JOIN content ct ON ct.ckey=f.ckey
        WHERE f.loc=? AND ct.p=1 AND ct.devs<{need} ORDER BY f.size DESC""", (loc,)).fetchall()


def group_files(db: DB, cfg: Config, loc: str, folder: str, limit: int = 500) -> list:
    _prepare(db, cfg)
    return [dict(r) for r in _risk_rows(db, cfg, loc) if _group_key(r) == folder][:limit]


def backup_targets(cfg: Config, source_loc: str) -> list:
    src = cfg.location(source_loc)
    out = []
    for l in cfg.locations:
        if l.role != "backup" or not l.enabled or l.id == source_loc:
            continue
        if src and l.device_key() == src.device_key():
            continue
        try:
            free = shutil.disk_usage(l.path).free
            online = True
        except OSError:
            free, online = 0, False
        out.append({"id": l.id, "name": l.name, "path": l.path, "free": free, "online": online})
    return out


def build_plan(db: DB, cfg: Config, group_ids: list, target_id: str | None = None) -> dict:
    """Turn approved folders into a list of copies. Nothing is copied until execute().
    Goes to the chosen target, else your backup drive, else the backup drive that already has that folder."""
    from .backup import dedupe, survey
    items, skipped = [], []
    by_target: dict = {}
    todo: dict = {}        # target id -> {group id: [items]}
    here: dict = {}        # target id -> groups that already have something there
    risky = {gid.split("|", 1)[0]: None for gid in group_ids}
    _prepare(db, cfg)
    for loc_id in risky:
        risky[loc_id] = {(r["id"]) for r in _risk_rows(db, cfg, loc_id)}

    def on(tid):
        if tid not in todo:
            groups: dict = {}
            present, missing = survey(db, cfg, cfg.location(tid))
            for m in missing:
                groups.setdefault(f'{m["loc"]}|{m["folder"]}', []).append(m)
            todo[tid] = groups
            by_label = {l.label: l.id for l in cfg.locations}
            here[tid] = {f"{by_label.get(p[0])}|{p[6]}" for p in present}
        return todo[tid]

    for gid in group_ids:
        loc_id = gid.split("|", 1)[0]
        if not cfg.location(loc_id):
            continue
        targets = [t for t in backup_targets(cfg, loc_id) if t["online"]]
        if target_id:
            targets = [t for t in targets if t["id"] == target_id]
        if not targets:
            skipped.append({"group": gid, "reason": "No online backup drive on a different disk"})
            continue
        for t in targets:
            on(t["id"])
        tgt = max(targets, key=lambda t: (t["id"] == cfg.backup.home, gid in here[t["id"]], t["free"]))["id"]
        for m in on(tgt).get(gid, []):
            # Without a chosen backup only files short of a copy are taken; a project always goes complete.
            if tgt != cfg.backup.home and m["file_id"] not in risky[loc_id] and not m["project"]:
                continue
            items.append({**m, "group": gid})
    items = dedupe(items)
    total = sum(m["size"] for m in items)
    for m in items:
        by_target[m["target"]] = by_target.get(m["target"], 0) + m["size"]
    problems = []
    for tid, need_bytes in by_target.items():
        free = next((t["free"] for t in backup_targets(cfg, "") if t["id"] == tid), 0)
        if need_bytes > free * 0.95:
            problems.append(f"{cfg.location(tid).name} needs {need_bytes:,} bytes but has {free:,} free")
    return {"items": items, "bytes": total, "count": len(items), "skipped": skipped, "problems": problems,
            "by_target": {cfg.location(k).name: v for k, v in by_target.items()}}


def duplicates(db: DB, cfg: Config, limit: int = 200) -> dict:
    """Content stored more times than needed. Reported only — Atlas never deletes."""
    _prepare(db, cfg)
    need = cfg.rules.copies_required
    c = db.conn
    groups = []
    for r in c.execute("""SELECT ckey, n, devs, size, (n-1)*size AS extra FROM content
                          WHERE n>1 AND ckey LIKE 'h:%' ORDER BY extra DESC LIMIT ?""", (limit,)):
        inst = c.execute("""SELECT f.rel, f.name, d.name AS location, d.device FROM files f
                            JOIN loc_dev d ON d.loc=f.loc WHERE f.ckey=? LIMIT 12""", (r["ckey"],)).fetchall()
        same_disk = r["n"] > r["devs"]
        groups.append({"ckey": r["ckey"], "copies": r["n"], "drives": r["devs"], "size": r["size"],
                       "reclaimable": max(0, r["n"] - need) * r["size"],
                       "same_disk": same_disk,
                       "instances": [dict(i) for i in inst]})
    reclaim = c.execute(f"SELECT COALESCE(SUM((n-{need})*size),0) FROM content WHERE n>{need} AND ckey LIKE 'h:%'").fetchone()[0]
    same_disk = c.execute("SELECT COALESCE(SUM((n-devs)*size),0) FROM content WHERE n>devs AND ckey LIKE 'h:%'").fetchone()[0]
    return {"groups": groups, "reclaimable": reclaim, "same_disk_bytes": same_disk}
