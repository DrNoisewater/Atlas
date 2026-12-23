"""Storage recommendations based on what the index actually contains.

Best practices it applies:
  * 3-2-1: three copies, two kinds of media, one off-site (copies on the same disk count once)
  * a mirror isn't a backup: deletions and ransomware sync too, so keep versioned snapshots (Kopia)
  * game drives get wiped and reinstalled — personal files don't belong there
  * each drive gets one job; one canonical home per project
  * keep 15%+ free on every drive (SSDs slow down and wear faster when full)
"""
from __future__ import annotations

import os
import re
import time

from .config import Config, count
from .coverage import _prepare, CATEGORY_LABELS
from .db import DB
from .health import usage


def _gb(b: float) -> str:
    for unit, size in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if b >= size:
            return f"{b / size:,.1f} {unit}"
    return f"{int(b)} bytes"


def recommendations(db: DB, cfg: Config, disks: list | None = None) -> list:
    _prepare(db, cfg)
    c = db.conn
    need = cfg.rules.copies_required
    recs = []

    def add(severity, title, detail, action=None, kind="info"):
        recs.append({"severity": severity, "title": title, "detail": detail, "action": action, "kind": kind})

    locs = {l.id: l for l in cfg.locations}
    backups = [l for l in cfg.locations if l.role == "backup"]
    home = cfg.home()
    if not home:
        add("high", "Pick one drive or server as your backup",
            "Atlas then keeps a full copy of everything that matters there, with one button or on a daily schedule.", "coverage")
    else:
        last = db.last_run("backup")
        good = db.one("SELECT MAX(ts) FROM runs WHERE kind='backup' AND status IN ('ok','partial')")[0]
        days = (time.time() - good) / 86400 if good else None
        if last and last["status"] in ("failed", "paused"):
            add("high", "The last backup didn't finish", last["message"], "coverage")
        elif days is None:
            add("high", f"Nothing has been backed up to {home.name} yet", "Open Backups and press Back up now.", "coverage")
        elif days > 7:
            add("high", f"Last backup was {int(days)} days ago", "Turn on the daily backup so you don't have to remember.", "coverage")
        elif not cfg.backup.auto and not cfg.backup.schedule:
            add("medium", "Backups only run when you press the button",
                "Turn on automatic backups on the Backups page and forget about it.", "coverage")
        check = db.last_run("verify")
        if check and check["status"] == "failed":
            add("high", "Some backup copies are damaged", check["message"], "coverage")

    # ---- things that look like two drives but aren't
    disk_of = {}
    for d in disks or []:
        for letter in d.get("letters") or []:
            disk_of[letter[:1].upper()] = (d.get("number"), d.get("name"))
    for i, a in enumerate(cfg.locations):
        for b in cfg.locations[i + 1:]:
            if a.device_key() == b.device_key():
                continue
            da = disk_of.get(a.path[:1].upper()) if a.path[1:2] == ":" else None
            db_ = disk_of.get(b.path[:1].upper()) if b.path[1:2] == ":" else None
            ha, hb = (re.match(r"^\\\\([^\\]+)\\", x.path) for x in (a, b))
            if da and da == db_:
                add("high", f"{a.name} and {b.name} are the same physical disk",
                    f"Both are on {da[1]}, so if it dies you lose both. Give them the same name under Physical disk so copies "
                    "between them stop counting as safe.", "settings")
            elif ha and hb and ha[1].lower() == hb[1].lower() and not (a.device or b.device):
                add("medium", f"{a.name} and {b.name} are on the same server",
                    "If they share the same disks, give both the same name under Physical disk so they count as one.", "settings")

    # ---- drives nobody has seen in a while
    for r in db.q("SELECT loc, last_scan FROM loc_state WHERE last_scan<?", (time.time() - 45 * 86400,)):
        if r["loc"] in locs and locs[r["loc"]].enabled:
            add("medium", f"{locs[r['loc']].name} hasn't been checked for {int((time.time() - r['last_scan']) / 86400)} days",
                "Copies on it still count, but nobody knows if they're readable. Plug it in and scan.")

    # ---- space
    for l in cfg.locations:
        u = usage(l.path)
        if not u["online"]:
            add("medium", f"{l.name} is offline", f"Couldn't reach {l.path}. Its files are kept from the last scan.")
            continue
        if u["pct"] >= 95:
            add("high", f"{l.name} is almost full ({u['pct']}%)", f"Only {_gb(u['free'])} left.", "duplicates")
        elif u["pct"] >= 85:
            add("medium", f"{l.name} is {u['pct']}% full",
                "Keep at least 15% free — full SSDs slow down and wear faster.", "duplicates")

    # ---- disk health
    for d in disks or []:
        for w in d.get("warnings", []):
            add("high", f"Disk health: {d.get('name')} ({', '.join(d.get('letters') or [])})", w, "coverage")

    # ---- coverage
    risk = c.execute(f"SELECT COUNT(*), COALESCE(SUM(size),0) FROM content WHERE p=1 AND devs<{need}").fetchone()
    if risk[0]:
        add("high", f"{count(risk[0], 'important file')} on only one drive",
            f"{_gb(risk[1])} of code, photos and work has no second copy. Review and approve a copy plan.",
            "coverage", "risk")

    # originals living only on a backup drive
    for l in backups:
        r = c.execute(f"""SELECT COUNT(*), COALESCE(SUM(f.size),0) FROM files f JOIN content ct ON ct.ckey=f.ckey
                          WHERE f.loc=? AND f.protected=1 AND ct.devs<{need}""", (l.id,)).fetchone()
        if r[0]:
            add("medium", f"{l.name} is holding {count(r[0], 'original')}",
                f"{_gb(r[1])} exists only on your backup drive. A backup drive should hold copies, not the only "
                "version — give these a second home.", "coverage")

    # personal files on the game drive
    for l in cfg.locations:
        if l.role != "games":
            continue
        r = c.execute("""SELECT COUNT(*), COALESCE(SUM(size),0) FROM files
                         WHERE loc=? AND category IN ('photos','documents','code','creative')""", (l.id,)).fetchone()
        if r[0] >= 5 or r[1] > 1e8:
            add("medium", f"Personal files on {l.name}",
                f"{r[0]:,} files ({_gb(r[1])}) of photos, code or documents sit on your game drive. Game drives get "
                "wiped and reinstalled — move these to your work drive.", "search")

    # ---- duplicates
    same_disk = c.execute("SELECT COALESCE(SUM((n-devs)*size),0) FROM content WHERE n>devs AND ckey LIKE 'h:%'").fetchone()[0]
    if same_disk > 1e9:
        add("medium", f"{_gb(same_disk)} duplicated on the same disk",
            "Extra copies on the same drive don't protect you from that drive failing — they only use space.",
            "duplicates")
    extra = c.execute(f"SELECT COALESCE(SUM((devs-{need}-1)*size),0) FROM content WHERE devs>{need + 1}").fetchone()[0]
    if extra > 5e9:
        add("low", f"{_gb(extra)} is stored on {need + 2}+ drives",
            "More than three copies is past the point of usefulness. You could reclaim this.", "duplicates")

    # ---- scattered projects
    projects = c.execute("""SELECT DISTINCT loc, project FROM files WHERE project IS NOT NULL AND project<>'.'""").fetchall()
    by_name: dict = {}
    for p in projects:
        if cfg.in_vault(p["project"]):
            continue
        by_name.setdefault(os.path.basename(p["project"]).lower(), []).append(p)
    scattered = [(n, v) for n, v in by_name.items() if len(v) >= 3 and n not in ("src", "app", "test", "tests")]
    for name, v in sorted(scattered, key=lambda x: -len(x[1]))[:5]:
        where = ", ".join(f"{locs[p['loc']].name if p['loc'] in locs else p['loc']}\\{p['project']}" for p in v[:4])
        add("low", f"“{name}” exists in {len(v)} places",
            f"Pick one home for it and let the backup make the copies. Same files shows what differs. Found: {where}",
            "matches", "scatter")

    # ---- versioning / 3-2-1
    add("low", "Want hourly snapshots too?",
        "Atlas keeps older versions of files that change between backups. For work you'd hate to lose an hour of, Kopia adds "
        "compressed snapshots all day long. Atlas generated a starting script.", "kopia", "kopia")
    add("low", "Nothing is off-site yet",
        "3-2-1 means one copy outside the house. Pushing code to GitHub covers projects; for photos, a Kopia repo on "
        "Backblaze B2 or similar costs a few dollars a month.", None)
    return sorted(recs, key=lambda r: {"high": 0, "medium": 1, "low": 2}[r["severity"]])


def suggested_layout(cfg: Config) -> list:
    """One job per drive."""
    jobs = {"primary": "Work: OS, apps, and your active files",
            "backup": "Copies only — never the only home of anything",
            "games": "Games only — safe to wipe and reinstall",
            "scratch": "Downloads and temp — nothing here is protected"}
    out = []
    for l in cfg.locations:
        job = jobs.get(l.role, "")
        if l.role == "primary":
            job = ("Windows and programs, plus what you're working on right now" if l.path.upper().startswith("C:")
                   else "Home for your files: one Code folder, Photos, Documents")
        out.append({"name": l.name, "path": l.path, "role": l.role, "job": job})
    return out


def protected_roots(db: DB, cfg: Config, limit: int = 20) -> list:
    """Top folders that hold protected files on working drives — what to snapshot."""
    c = db.conn
    roots: dict = {}
    for l in cfg.locations:
        if l.role != "primary":
            continue
        for r in c.execute("SELECT dir, project, size FROM files WHERE loc=? AND protected=1", (l.id,)):
            if r["project"] and r["project"] != ".":
                key = r["project"]
            else:
                parts = [p for p in r["dir"].replace("/", "\\").split("\\") if p]
                depth = 3 if parts and parts[0].lower() == "users" else 1
                key = "\\".join(parts[:depth]) if parts else ""
            full = os.path.join(l.path, key) if key else l.path
            roots[full] = roots.get(full, 0) + r["size"]
    # drop roots nested inside other roots
    ordered = sorted(roots, key=len)
    kept: dict = {}
    for p in ordered:
        parent = next((k for k in kept if p.startswith(k.rstrip("\\/") + os.sep) or p.startswith(k.rstrip("\\/") + "\\")), None)
        if parent:
            kept[parent] += roots[p]
        else:
            kept[p] = roots[p]
    return sorted(({"path": k, "bytes": v} for k, v in kept.items()), key=lambda x: -x["bytes"])[:limit]


def kopia_script(db: DB, cfg: Config) -> str:
    roots = protected_roots(db, cfg)
    backups = [l for l in cfg.locations if l.role == "backup"]
    repo = os.path.join(backups[0].path, "KopiaRepo") if backups else r"E:\KopiaRepo"
    lines = [
        "# Kopia setup generated by Atlas — review before running (PowerShell).",
        "# Install: winget install Kopia.KopiaUI   (or the CLI: winget install Kopia.Kopia)",
        f'kopia repository create filesystem --path "{repo}"',
        "",
        "# Keep: 24 hourly, 14 daily, 8 weekly, 12 monthly, 3 yearly",
        "kopia policy set --global --keep-latest 10 --keep-hourly 24 --keep-daily 14 --keep-weekly 8 "
        "--keep-monthly 12 --keep-annual 3",
        "kopia policy set --global --compression zstd",
    ]
    for d in ("node_modules", ".venv", "venv", "__pycache__", "target", "bin", "obj", ".vs"):
        lines.append(f"kopia policy set --global --add-ignore {d}")
    lines.append("")
    lines.append("# Folders that hold your protected files (largest first)")
    for r in roots:
        lines.append(f'kopia snapshot create "{r["path"]}"   # {_gb(r["bytes"])}')
    if len(backups) > 1:
        second = os.path.join(backups[1].path, "KopiaRepo")
        lines += ["", "# Second copy of the whole repository on another disk",
                  f'kopia repository sync-to filesystem --path "{second}"']
    lines += ["", "# Then in KopiaUI, set the snapshot schedule (e.g. hourly) for each folder."]
    return "\n".join(lines)
