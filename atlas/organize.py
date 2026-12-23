"""Proposes a tidy home for loose files, moves what you approve, and can undo it.

Layout it files into (under a folder you choose):
    Code/<project>            Photos/2024/2024-07 Vacation     Documents/<area>/2024
    Creative  Videos  Music   Installers  Archives

It leaves alone: program and system folders, anything inside a code project (a project moves whole or not at all),
and folders of documents or creative work that belong together, which move as one. Every move is written down before it
happens, so a batch can be undone even if Atlas was closed halfway. Nothing is ever overwritten.
"""
from __future__ import annotations

import os
import re
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from . import cleanup, copier, naming
from .config import Config, TRASH_DIR, count as many, lp, norm
from .db import DB
from .scanner import full_hash

TOP = {"code": "Code", "photos": "Photos", "documents": "Documents", "creative": "Creative", "video": "Videos",
       "audio": "Music", "apps": "Installers", "archives": "Archives"}
AREAS = [
    ("Finance", r"tax|w-?2|1099|invoice|receipt|bank|statement|budget|payroll|paystub|loan|credit|expense"),
    ("Medical", r"medical|doctor|hospital|prescription|vaccin|dental|lab result|insurance card"),
    ("Home", r"lease|mortgage|warranty|manual|appliance|insurance|utility|electric|rent|vehicle|registration"),
    ("Legal", r"contract|agreement|will|deed|certificate|passport|licen[cs]e|notar"),
    ("School", r"school|class|homework|essay|syllabus|course|lecture|assignment|thesis"),
    ("Travel", r"itinerary|flight|hotel|boarding|travel|trip|visa"),
    ("Work", r"resume|cv|cover letter|proposal|client|meeting|project|report|presentation|work|quarterly"),
]
AREA_RX = [(a, re.compile(rf"(?<![a-z])({rx})", re.I)) for a, rx in AREAS]
# Folder names that say nothing about their contents.
GENERIC = {"downloads", "desktop", "documents", "my documents", "pictures", "my pictures", "photos", "images", "videos", "my videos",
           "music", "my music", "new folder", "misc", "stuff", "random", "temp", "files", "docs", "dcim", "camera", "camera roll",
           "saved pictures", "users", "onedrive", "sorting", "unsorted", "other", "work", "old", "backup", "backups", "data"}
GENERIC_RX = re.compile(r"^(new folder( \(\d+\))?|\d{3}[a-z_]{3,8}|\d{4}|\d{4}[-_ ]\d{2}([-_ ]\d{2})?|img|dsc)$", re.I)
SYSTEM_RX = re.compile(r"(^|[\\/])(windows|program files( \(x86\))?|programdata|appdata|\$[^\\/]*|\.[^\\/]+|steamlibrary|steamapps|"
                       r"library|node_modules|xboxgames|epic games|games?|my games|saved games)([\\/]|$)", re.I)
MAX_ITEMS = 4000


# ======================================================================= when was it taken
def exif_date(path: str) -> datetime | None:
    """Date taken from a JPEG's EXIF block. Reads only the first 128 KB."""
    try:
        with open(lp(path), "rb") as f:
            b = f.read(131072)
        if b[:2] != b"\xff\xd8":
            return None
        i = 2
        while i + 4 < len(b) and b[i] == 0xFF:
            size = struct.unpack(">H", b[i + 2:i + 4])[0]
            if b[i + 1] == 0xE1 and b[i + 4:i + 10] == b"Exif\0\0":
                t = b[i + 10:i + 2 + size]
                e = "<" if t[:2] == b"II" else ">"

                def entries(off):
                    n = struct.unpack(e + "H", t[off:off + 2])[0]
                    for k in range(min(n, 200)):
                        tag, _, cnt, val = struct.unpack(e + "HHII", t[off + 2 + 12 * k:off + 14 + 12 * k])
                        yield tag, cnt, val
                first = {tag: (cnt, val) for tag, cnt, val in entries(struct.unpack(e + "I", t[4:8])[0])}
                sub = {tag: (cnt, val) for tag, cnt, val in entries(first[0x8769][1])} if 0x8769 in first else {}
                for tag, table in ((0x9003, sub), (0x9004, sub), (0x0132, first)):
                    if tag in table:
                        raw = t[table[tag][1]:table[tag][1] + 19].decode("ascii", "ignore")
                        try:
                            d = datetime.strptime(raw, "%Y:%m:%d %H:%M:%S")
                            if 1990 <= d.year <= datetime.now().year + 1:
                                return d
                        except ValueError:
                            continue
                return None
            i += 2 + size
    except (OSError, struct.error, KeyError, IndexError):
        pass
    return None


def _taken(path: str, name: str, mtime: float, ext: str) -> datetime:
    d = exif_date(path) if ext in ("jpg", "jpeg") else None
    if not d:
        found, _ = naming.find_date(name)
        d = datetime(found.year, found.month, found.day) if found else None
    try:
        return d or datetime.fromtimestamp(mtime)
    except (OSError, ValueError, OverflowError):
        return datetime(1980, 1, 1)


# ======================================================================= proposing
def _generic(part: str) -> bool:
    return part.lower() in GENERIC or bool(GENERIC_RX.match(part))


def _area(text: str) -> str:
    return next((a for a, rx in AREA_RX if rx.search(text)), "General")


def plan(db: DB, cfg: Config, src: dict, dest: dict, rename: bool = True) -> dict:
    """src/dest: {"loc": id, "folder": relative folder}. Returns groups of proposed moves; nothing is touched."""
    sl, dl = cfg.location(src["loc"]), cfg.location(dest["loc"])
    if not sl or not dl:
        raise ValueError("Pick a folder on one of your drives")
    scope, library = os.path.normpath(src.get("folder") or "."), os.path.normpath(dest.get("folder") or ".")
    scope, library = ("" if x == "." else x.strip("\\/") for x in (scope, library))
    if cfg.in_vault(library) or (scope and cfg.in_vault(scope)):
        raise ValueError("The Atlas Backup folder looks after itself. Pick another folder")
    if ".." in scope.split(os.sep) or ".." in library.split(os.sep):
        raise ValueError("Pick a folder inside the drive")
    rows = db.q("""SELECT id, rel, dir, name, ext, size, mtime, category, project FROM files
                   WHERE loc=? AND hidden=0 AND (?='' OR substr(rel,1,?)=?) ORDER BY dir, name""",
                (sl.id, scope, len(scope) + 1, scope + os.sep))
    tidy_tops = {t.lower() for t in TOP.values()}
    areas = {a for a, _ in AREAS} | {"General"}
    # a folder with programs in it is a program: its readme and pictures stay with it
    programs = {r["dir"] for r in rows if r["ext"] in ("exe", "dll") and r["dir"] and not _generic(os.path.basename(r["dir"]))}

    projects, loose, left = {}, [], 0
    for r in rows:
        if cfg.in_vault(r["rel"]) or SYSTEM_RX.search(r["dir"]) or \
                any(r["dir"] == p or r["dir"].startswith(p + os.sep) for p in programs):
            continue
        if sl.id == dl.id:         # already filed under the library
            inner = r["rel"][len(library) + 1:] if library and r["rel"].startswith(library + os.sep) else r["rel"] if not library else ""
            top = inner.split(os.sep)
            # "Documents" straight from Windows isn't filed yet unless it's the library's own
            if len(top) > 2 and top[0].lower() == "documents" and top[1] in areas:
                continue
            if len(top) > 2 and top[0].lower() in tidy_tops and not (scope and norm(scope).startswith(norm(os.path.join(library, top[0])))):
                continue
        if r["project"] is not None:
            if r["project"] != ".":
                p = projects.setdefault(r["project"], {"files": 0, "size": 0})
                p["files"] += 1
                p["size"] += r["size"]
            continue
        loose.append(r)

    # Anything with a real folder name stays with its folder-mates.
    def album(r):
        parts = [p for p in r["dir"][len(scope):].split(os.sep) if p]
        if parts and parts[0].lower() == "users":
            parts = parts[2:]
        elif scope.lower() == "users":
            parts = parts[1:]
        return [p for p in parts if not _generic(p)]

    photos = [r for r in loose if r["category"] == "photos"][:MAX_ITEMS]
    with ThreadPoolExecutor(8) as pool:
        taken = dict(zip((r["id"] for r in photos),
                         pool.map(lambda r: _taken(os.path.join(sl.path, r["rel"]), r["name"], r["mtime"], r["ext"]), photos)))
    dates: dict = {}
    for r in photos:
        if album(r):
            dates.setdefault(r["dir"], []).append(taken[r["id"]])
    middle = {d: sorted(t)[len(t) // 2] for d, t in dates.items()}     # one wrong date can't misfile an album

    items = []
    for r in loose:
        cat, keep = r["category"], album(r)
        if cat not in TOP or (cat == "photos" and r["id"] not in taken) or (cat == "apps" and r["ext"] in ("dll", "sys")):
            left += 1
            continue
        name = naming.clean_name(r["name"]) if rename and cat in ("documents", "archives", "apps") else r["name"]
        if cat == "photos":
            d = middle.get(r["dir"], taken[r["id"]])
            if "screenshot" in r["rel"].lower():
                where = ["Screenshots", str(d.year)]
            else:
                title = re.sub(r"\s{2,}", " ", re.sub(r"(?<!\d)(19|20)\d\d([-_ ]\d\d)?([-_ ]\d\d)?(?!\d)", " ", " - ".join(keep[-2:]))).strip(" -_") if keep else ""
                where = [str(d.year), f"{d:%Y-%m} {title}".strip()]
        elif cat == "documents":
            year = naming.find_date(r["name"])[0]
            y = re.search(r"(?<!\d)(19[89]\d|20[0-4]\d)(?!\d)", r["name"])
            year = str(year.year) if year else y[1] if y else str(datetime.fromtimestamp(max(r["mtime"], 0)).year)
            where = [_area(" ".join(keep))] + keep if keep else [_area(os.path.splitext(r["name"])[0].replace("_", " ")), year]
            if keep:
                name = r["name"]            # files that belong together keep the names they refer to each other by
        elif cat == "code":
            where = ["Loose scripts"] + keep
        else:
            where = keep
        dst = os.path.join(library, TOP[cat], *where, name)
        if norm(dst) == norm(r["rel"]) and sl.id == dl.id:
            continue
        items.append({"id": f"f:{r['id']}", "src": r["rel"], "dst": dst, "size": r["size"], "files": 1, "top": TOP[cat],
                      "dir": False, "on": cat not in ("creative", "code")})
    for p, info in projects.items():
        dst = os.path.join(library, TOP["code"], os.path.basename(p))
        inside = library and norm(p).startswith(norm(os.path.join(library, TOP["code"])) + os.sep)
        if inside or (not library and p.split(os.sep)[0].lower() == "code") or norm(dst) == norm(p):
            continue
        items.append({"id": f"d:{p}", "src": p, "dst": dst, "size": info["size"], "files": info["files"], "top": TOP["code"],
                      "dir": True, "on": False})

    groups: dict = {}
    for it in items:
        key = (it["dir"], it["src"] if it["dir"] else os.path.dirname(it["src"]), os.path.dirname(it["dst"]), it["top"])
        g = groups.setdefault(key, {"top": it["top"], "from": key[1] or "(top level)", "to": it["dst"] if it["dir"] else key[2],
                                    "files": 0, "bytes": 0, "on": it["on"], "project": it["dir"], "renamed": 0, "items": []})
        g["files"] += it["files"]
        g["bytes"] += it["size"]
        g["renamed"] += os.path.basename(it["src"]) != os.path.basename(it["dst"])
        g["items"].append({"id": it["id"], "src": it["src"], "dst": it["dst"], "size": it["size"]})
    out = sorted(groups.values(), key=lambda g: (list(TOP.values()).index(g["top"]), g["to"].lower()))
    return {"groups": out, "files": sum(g["files"] for g in out), "left": left, "src": sl.id, "dst": dl.id,
            "same_drive": sl.id == dl.id, "scope": scope, "library": library}


# ======================================================================= moving
def _reindex(db: DB, src_loc: str, src_rel: str, dst_loc: str, dst_rel: str, is_dir: bool) -> None:
    """Follow a move in the index. Rows are re-inserted because the search index only follows inserts and deletes."""
    c = db.conn
    rows = db.q("SELECT * FROM files WHERE loc=? AND " + ("substr(rel,1,?)=?" if is_dir else "rel=?"),
                (src_loc, len(src_rel) + 1, src_rel + os.sep) if is_dir else (src_loc, src_rel))
    for r in rows:
        rel = dst_rel + r["rel"][len(src_rel):]
        project = r["project"]
        if project is not None:
            project = dst_rel + project[len(src_rel):] if is_dir and project.startswith(src_rel) else project
        c.execute("DELETE FROM files WHERE id=? OR (loc=? AND rel=?)", (r["id"], dst_loc, rel))
        c.execute("""INSERT INTO files(id,loc,rel,name,dir,ext,size,mtime,category,project,protected,hidden,qhash,fhash,ckey,seen)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (r["id"], dst_loc, rel, os.path.basename(rel), os.path.dirname(rel), r["ext"], r["size"], r["mtime"],
                   r["category"], project, r["protected"], r["hidden"], r["qhash"], r["fhash"], r["ckey"], r["seen"]))
    if is_dir:
        c.execute("DELETE FROM junk WHERE loc=? AND substr(rel,1,?)=?", (src_loc, len(src_rel) + 1, src_rel + os.sep))


def _carry(src: str, dst: str, src_root: str, batch: str) -> None:
    """Move one file or folder. Across drives: copy, read back, and only then set the original aside in Atlas Trash."""
    os.makedirs(lp(os.path.dirname(dst)), exist_ok=True)
    if os.path.lexists(lp(dst)):
        raise OSError("something is already there")
    try:
        os.rename(lp(src), lp(dst))
        return
    except OSError:
        if os.path.isdir(lp(src)):
            raise OSError("the folder is in use, or is on another drive. Close programs using it and try again") from None
        if os.stat(lp(src)).st_dev == os.stat(lp(os.path.dirname(dst))).st_dev:
            raise
    part = dst + ".atlas-partial"
    if os.path.exists(lp(part)):
        os.remove(lp(part))
    digest = copier._copy_hashing(src, part)
    if full_hash(part) != digest:
        os.remove(lp(part))
        raise OSError("the copy didn't verify, so the original was left alone")
    st = os.stat(lp(src))
    os.utime(lp(part), (st.st_atime, st.st_mtime))
    os.rename(lp(part), lp(dst))
    try:
        cleanup._move(src, os.path.join(src_root, TRASH_DIR, batch, os.path.relpath(src, src_root)))
    except OSError:
        os.remove(lp(dst))          # original is locked: stay with one file, where it was
        raise


def apply(db: DB, cfg: Config, src_loc: str, dst_loc: str, picks: list, progress=lambda *a: None,
          cancel=lambda: False) -> dict:
    """picks: [{"id", "src", "dst"}] as proposed by plan() (or with their own "loc", to rename in place).
    Every item is checked again before it moves."""
    batch = time.strftime("%Y-%m-%d %H%M%S") + f" {os.urandom(2).hex()}"
    moved, size, problems = 0, 0, []
    c = db.conn
    for n, it in enumerate(picks, 1):
        if cancel():
            break
        sl, dl = cfg.location(it.get("loc") or src_loc), cfg.location(it.get("loc") or dst_loc)
        rel, is_dir = it["src"], it["id"].startswith("d:")
        src = os.path.join(sl.path, rel)
        mid = None
        try:
            if cfg.in_vault(rel) or cfg.in_vault(it["dst"]) or os.path.isabs(it["dst"]) or ".." in it["dst"].split(os.sep):
                raise OSError("not allowed there")
            if is_dir:
                row = db.one("SELECT COUNT(*) n, SUM(size) size FROM files WHERE loc=? AND project=?", (sl.id, rel))
                if not row["n"] or not os.path.isdir(lp(src)):
                    raise OSError("the project isn't there any more")
            else:
                row = db.one("SELECT size, mtime FROM files WHERE id=? AND loc=? AND rel=?", (int(it["id"][2:]), sl.id, rel))
                if not row or not os.path.isfile(lp(src)):
                    raise OSError("the file isn't there any more")
            dst = copier._free_name(os.path.join(dl.path, it["dst"])) if not is_dir else os.path.join(dl.path, it["dst"])
            dst_rel = os.path.relpath(dst, dl.path)
            mid = c.execute("INSERT INTO moves(batch,ts,src_loc,src_rel,dst_loc,dst_rel,size,is_dir,state) VALUES(?,?,?,?,?,?,?,?,'started')",
                            (batch, time.time(), sl.id, rel, dl.id, dst_rel, row["size"] or 0, int(is_dir))).lastrowid
            c.commit()
            _carry(src, dst, sl.path, batch)
            _reindex(db, sl.id, rel, dl.id, dst_rel, is_dir)
            _trash_row(db, sl, src, batch, row["size"], mid)
            c.execute("UPDATE moves SET state='done' WHERE id=?", (mid,))
            cleanup._prune_empty_parents(src, sl.path)
            moved += 1
            size += row["size"] or 0
        except OSError as e:
            problems.append({"path": rel, "error": e.strerror or str(e)})
            if mid:
                c.execute("UPDATE moves SET state='failed' WHERE id=?", (mid,))
        c.commit()
        progress("organize", n, len(picks), f"{n:,}/{len(picks):,} — {os.path.basename(rel)}")
    msg = f"Moved {many(moved, 'item')}" + (f", {len(problems):,} left where they were" if problems else "")
    db.log_run("organize", "partial" if problems else "ok", msg, {"batch": batch, "problems": problems[:50]})
    db.bump()
    return {"moved": moved, "bytes": size, "problems": problems[:50], "batch": batch, "message": msg}


def _trash_row(db: DB, loc, src: str, batch: str, size, mid: int) -> None:
    """After a cross-drive move the original waits in Atlas Trash; list it there."""
    keep = os.path.join(loc.path, TRASH_DIR, batch, os.path.relpath(src, loc.path))
    if os.path.exists(lp(keep)):
        cleanup._hide(os.path.join(loc.path, TRASH_DIR))
        db.conn.execute("INSERT INTO trash(batch,ts,loc,orig,trash_path,size,is_dir,reason) VALUES(?,?,?,?,?,?,0,?)",
                        (batch, time.time(), loc.id, src, keep, size or 0, f"moved to another drive (m:{mid})"))


def batches(db: DB, cfg: Config) -> list:
    names = {l.id: l.name for l in cfg.locations}
    out = []
    for b in db.q("""SELECT batch, MIN(ts) ts, COUNT(*) n, SUM(size) bytes FROM moves WHERE state IN ('done','started')
                     GROUP BY batch ORDER BY ts DESC LIMIT 30"""):
        items = db.q("SELECT src_loc, src_rel, dst_loc, dst_rel, size FROM moves WHERE batch=? AND state IN ('done','started') LIMIT 200",
                     (b["batch"],))
        out.append({**dict(b), "items": [{"from": f'{names.get(i["src_loc"], "?")} › {i["src_rel"]}',
                                          "to": f'{names.get(i["dst_loc"], "?")} › {i["dst_rel"]}', "size": i["size"]} for i in items]})
    return out


def undo(db: DB, cfg: Config, batch: str, progress=lambda *a: None, cancel=lambda: False) -> dict:
    """Put a batch back where it came from, newest move first."""
    rows = db.q("SELECT * FROM moves WHERE batch=? AND state IN ('done','started') ORDER BY id DESC", (batch,))
    back, problems = 0, []
    for n, r in enumerate(rows, 1):
        if cancel():
            break
        sl, dl = cfg.location(r["src_loc"]), cfg.location(r["dst_loc"])
        try:
            if not sl or not dl:
                raise OSError("that drive was removed from Atlas")
            src, dst = os.path.join(sl.path, r["src_rel"]), os.path.join(dl.path, r["dst_rel"])
            if r["state"] == "started" and not os.path.exists(lp(dst)):
                db.conn.execute("UPDATE moves SET state='failed' WHERE id=?", (r["id"],))
                continue                    # it never left
            _carry(dst, src, dl.path, f"{batch} undo")
            _trash_row(db, dl, dst, f"{batch} undo", r["size"], r["id"])
            _reindex(db, dl.id, r["dst_rel"], sl.id, r["src_rel"], bool(r["is_dir"]))
            cleanup._prune_empty_parents(dst, dl.path)
            db.conn.execute("UPDATE moves SET state='undone' WHERE id=?", (r["id"],))
            back += 1
        except OSError as e:
            problems.append({"path": r["dst_rel"], "error": e.strerror or str(e)})
        db.conn.commit()
        progress("organize", n, len(rows), f"{n:,}/{len(rows):,}")
    msg = f"Put back {many(back, 'item')}" + (f", {len(problems):,} couldn't be" if problems else "")
    db.log_run("organize", "partial" if problems else "ok", msg, {"problems": problems[:50]})
    db.bump()
    return {"restored": back, "problems": problems[:50], "message": msg}


def folders(db: DB, cfg: Config, loc_id: str) -> list:
    """Folders on a drive worth organizing, for the folder box."""
    count: dict = {}
    for r in db.conn.execute("SELECT dir, COUNT(*) n FROM files WHERE loc=? AND project IS NULL AND hidden=0 GROUP BY dir", (loc_id,)):
        if not r["dir"] or cfg.in_vault(r["dir"]) or SYSTEM_RX.search(r["dir"]):
            continue
        for a in cleanup._ancestors(r["dir"])[:4]:
            count[a] = count.get(a, 0) + r["n"]
    return sorted(count, key=lambda k: (k.count(os.sep) > 2, -count[k]))[:300]


# ======================================================================= starter folders
STARTER = {
    "Code": "One folder per project, named after the project. One home per project; let the backup make the copies.",
    "Photos": "Year, then month and event: 2024\\2024-07 Vacation. Leave camera file names alone.",
    "Documents": "Area, then year: Finance\\2025. Start names with the date: 2025-04-15 Federal tax return.pdf",
    "Creative": "One folder per piece of work, with everything it uses inside it.",
    "Videos": "Finished videos and recordings. Phone and camera clips go with Photos.",
    "Music": "Artist, then album.",
    "Installers": "Anything you could download again. Safe to empty.",
    "Archives": "Finished projects and old years, zipped or as they were.",
    "Inbox": "Drop things here when you're in a hurry, then use Organize on it once a week.",
}


def make_folders(cfg: Config, loc_id: str, folder: str) -> dict:
    loc = cfg.location(loc_id)
    rel = os.path.normpath(folder or ".")
    if not loc or os.path.isabs(rel) or rel.split(os.sep)[0] == ".." or cfg.in_vault(rel):
        raise ValueError("Pick a folder on one of your drives")
    base = os.path.normpath(os.path.join(loc.path, rel))
    made = []
    for name in STARTER:
        p = os.path.join(base, name)
        if not os.path.isdir(p):
            os.makedirs(p)
            made.append(name)
    note = os.path.join(base, "Where things go.txt")
    if not os.path.exists(note):
        with open(note, "w", encoding="utf-8") as f:
            f.write("Where things go\n===============\n\n" + "\n".join(f"{k:<11}{v}" for k, v in STARTER.items()) + "\n")
    return {"ok": True, "made": made, "path": base}
