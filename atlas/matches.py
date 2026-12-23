"""Finds folders that are the same thing in different places, whatever they're called or how they're laid out.

`C:\\programming\\stagehand`, `\\\\server\\old stuff\\sh backup` and `D:\\Stagehand (copy)` end up in one set, because
their files are compared by content. From there you can compare two of them, bring everything unique together in one
place, and retire the leftovers. Combining only ever adds files; retiring goes through Atlas Trash and its safety checks.
"""
from __future__ import annotations

import os
import re

from . import cleanup
from .cleanup import ROLE_RANK
from .config import Config
from .db import DB

# Program folders are full of identical libraries; that isn't your data.
NOISE = re.compile(r"(^|[\\/])(program files( \(x86\))?|programdata|appdata|windows|\.vscode|\.cargo|\.rustup|\.nuget|\.m2|\.npm|"
                   r"site-packages|steamlibrary)([\\/]|$)| - other versions([\\/]|$)", re.I)
OLD = re.compile(r"(^|[\s_\-.(])(old|copy|copies|backups?|bak|archive[ds]?|orig(inal)?|final|latest|new|main|master|temp|tmp|v?\d+(\.\d+)*)(?=$|[\s_\-.)])", re.I)
OLD_PLACE = re.compile(r"(^|[\\/\s_\-(])(old|copy|backups?|bak|archives?|downloads|temp|tmp)([\\/\s_\-)]|$)", re.I)
MAX_SPREAD = 12          # content in more places than this (licence files, icons) says nothing about a folder


def plain_name(folder: str) -> str:
    """'Stagehand-old (2)' and 'stage hand' both become 'stagehand'."""
    base = os.path.basename(folder) or folder
    cur = None
    s = base
    while s != cur:
        cur, s = s, OLD.sub(" ", s)
    return re.sub(r"[^0-9a-z]+", "", s.lower()) or re.sub(r"[^0-9a-z]+", "", base.lower())


def _under(rel_col: str = "rel") -> str:
    return f"(? IN ('', '.') OR {rel_col}=? OR substr({rel_col},1,?)=?)"


def _under_args(folder: str) -> list:
    return [folder, folder, len(folder) + 1, folder + os.sep]


def sets(db: DB, cfg: Config, limit: int = 150) -> list:
    """Groups of folders that hold the same things, biggest first."""
    locs = {l.id: l for l in cfg.locations}
    if not locs:
        return []
    marks = ",".join("?" * len(locs))
    c = db.conn
    count: dict = {}         # (loc, folder) -> files under it, recursively
    size: dict = {}
    newest: dict = {}
    projects = set()
    for r in c.execute(f"""SELECT loc, dir, project, COUNT(*) n, SUM(size) b, MAX(mtime) m FROM files
                           WHERE loc IN ({marks}) AND hidden=0 AND size>0 GROUP BY loc, dir, project""", list(locs)):
        if cfg.in_vault(r["dir"]) or NOISE.search(r["dir"]):
            continue
        if r["project"] is not None:
            projects.add((r["loc"], r["project"]))
        parts = [p for p in r["dir"].split(os.sep) if p]
        keys = [os.sep.join(parts[:i]) for i in range(1, len(parts) + 1)] + (["."] if r["project"] == "." else [])
        for k in keys:
            u = (r["loc"], k)
            count[u] = count.get(u, 0) + r["n"]
            size[u] = size.get(u, 0) + r["b"]
            newest[u] = max(newest.get(u, 0), r["m"])

    # Shared content between every two folders.
    shared: dict = {}
    cur_key, units = None, set()

    def close():
        if 2 <= len(units) <= MAX_SPREAD:
            us = sorted(units)
            for i, a in enumerate(us):
                for b in us[i + 1:]:
                    shared[(a, b)] = shared.get((a, b), 0) + 1

    for r in c.execute(f"""SELECT f.ckey, f.loc, f.dir, f.project FROM files f
                           WHERE f.loc IN ({marks}) AND f.hidden=0 AND f.size>0 AND f.ckey LIKE 'h:%' AND f.ckey IN
                             (SELECT ckey FROM files WHERE hidden=0 GROUP BY ckey HAVING COUNT(*)>1)
                           ORDER BY f.ckey""", list(locs)):
        if r["ckey"] != cur_key:
            close()
            cur_key, units = r["ckey"], set()
        folder = r["project"] if r["project"] is not None else r["dir"]
        if folder and not cfg.in_vault(folder) and not NOISE.search(folder):
            units.add((r["loc"], folder))
    close()

    # Matching subfolders of matching folders (…\Pictures\2024 and …\Photos\2024) belong to one pair higher up.
    def parent(u):
        p = os.path.dirname(u[1])
        if p.lower().split(os.sep)[0] == "users" and p.count(os.sep) < 2:
            return None              # a whole user profile isn't one thing
        return (u[0], p) if p and u not in projects and (u[0], p) in count else None

    changed = True
    while changed:
        changed = False
        by_parent: dict = {}
        for (a, b), k in shared.items():
            pa, pb = parent(a), parent(b)
            if pa and pb and pa != pb and not _inside(pa, pb):
                by_parent.setdefault(tuple(sorted((pa, pb))), []).append(((a, b), k))
        for pair, kids in by_parent.items():
            alike = any(os.path.basename(a[1]).lower() == os.path.basename(b[1]).lower() for (a, b), _ in kids)
            total = sum(k for _, k in kids)
            same_name = plain_name(pair[0][1]) == plain_name(pair[1][1])
            if (same_name or (len(kids) >= 2 and alike)) and total >= 0.5 * min(count[pair[0]], count[pair[1]]):
                for p, _ in kids:
                    shared.pop(p, None)
                shared[pair] = shared.get(pair, 0) + total
                changed = True

    # Same-named projects belong together even when they've drifted apart, as long as they look alike inside.
    by_name: dict = {}
    for u in projects:
        if u in count and u[1] != "." and len(plain_name(u[1])) >= 4:
            by_name.setdefault(plain_name(u[1]), []).append(u)
    links = []
    for (a, b), k in shared.items():
        if a not in count or b not in count or _inside(a, b):
            continue
        sim = min(1.0, k / max(1, min(count[a], count[b])))
        named = plain_name(a[1]) == plain_name(b[1])
        if (sim >= 0.5 and k >= 2) or (named and sim >= 0.1) or (sim == 1 and k == 1 and named):
            links.append((a, b))
    def file_names(u):
        return {r[0] for r in c.execute(f"SELECT DISTINCT lower(name) FROM files WHERE loc=? AND hidden=0 AND {_under()}",
                                        [u[0]] + _under_args(u[1]))}

    for us in by_name.values():
        if 2 <= len(us) <= 20:
            names = {u: file_names(u) for u in us}
            links += [(a, b) for i, a in enumerate(us) for b in us[i + 1:]
                      if len(names[a] & names[b]) >= max(1, 0.4 * min(len(names[a]), len(names[b])))]

    root: dict = {}

    def find(x):
        while root.setdefault(x, x) != x:
            x = root[x]
        return x
    for a, b in links:
        root[find(a)] = find(b)
    clusters: dict = {}
    for u in list(root):
        clusters.setdefault(find(u), []).append(u)

    out = []
    for members in clusters.values():
        members = [m for m in members if not any(o != m and o[0] == m[0] and _inside(m, o, one_way=True) for o in members)]
        if len(members) < 2:
            continue
        rows = [{"loc": u[0], "location": locs[u[0]].name, "role": locs[u[0]].role, "folder": u[1],
                 "path": os.path.normpath(os.path.join(locs[u[0]].path, u[1])), "files": count[u], "bytes": size[u],
                 "newest": newest[u], "project": u in projects} for u in members]
        latest = max(r["newest"] for r in rows)
        rows.sort(key=lambda r: (ROLE_RANK.get(r["role"], 9), bool(OLD_PLACE.search(r["folder"])),
                                 -r["newest"], -r["files"]))
        for i, r in enumerate(rows):
            r["main"], r["latest"] = i == 0, r["newest"] >= latest - 2
        behind = not rows[0]["latest"]
        if all(r["latest"] for r in rows):
            for r in rows:
                r["latest"] = False        # all the same age: nothing to point out
        name = os.path.basename(rows[0]["folder"]) or rows[0]["location"]
        out.append({"name": name, "project": any(r["project"] for r in rows), "members": rows,
                    "drives": len({locs[r["loc"]].device_key() for r in rows}),
                    "extra_bytes": sum(r["bytes"] for r in rows[1:]),
                    "newer_elsewhere": behind})
    out.sort(key=lambda s: (not s["project"], -s["extra_bytes"]))
    return out[:limit]


def _inside(a, b, one_way: bool = False) -> bool:
    if a[0] != b[0]:
        return False
    hit = b[1] in ("", ".") or a[1].startswith(b[1] + os.sep)
    return hit or (not one_way and (a[1] in ("", ".") or b[1].startswith(a[1] + os.sep)))


# ======================================================================= comparing and combining
def _files(db: DB, loc: str, folder: str) -> list:
    return db.q(f"""SELECT id, loc, rel, name, size, mtime, COALESCE(ckey,'') AS ckey, hidden, project FROM files
                    WHERE loc=? AND {_under()} ORDER BY rel""", [loc] + _under_args(folder))


def _inner(rel: str, folder: str) -> str:
    return rel if folder in ("", ".") else rel[len(folder) + 1:]


def compare(db: DB, cfg: Config, main: dict, other: dict) -> dict:
    """What `other` holds that `main` doesn't, and the reverse. Matching is by content, so moved or renamed
    files count as the same."""
    a, b = _files(db, main["loc"], main["folder"]), _files(db, other["loc"], other["folder"])
    a_keys, b_keys = {r["ckey"] for r in a}, {r["ckey"] for r in b}
    a_rel = {_inner(r["rel"], main["folder"]).lower(): r for r in a}
    a_name: dict = {}
    for r in a:
        a_name.setdefault(r["name"].lower(), r)
    same = moved = same_bytes = 0
    only_other, differ, only_main = [], [], []
    for r in b:
        if not r["size"]:
            continue
        inner = _inner(r["rel"], other["folder"])
        if r["ckey"] in a_keys and r["ckey"].startswith("h:"):
            same += 1
            same_bytes += r["size"]
            twin = a_rel.get(inner.lower())
            moved += not (twin and twin["ckey"] == r["ckey"])
            continue
        if r["hidden"]:
            continue
        twin = a_rel.get(inner.lower()) or a_name.get(r["name"].lower())
        row = {"rel": inner, "size": r["size"], "mtime": r["mtime"]}
        if twin:
            differ.append({**row, "main_mtime": twin["mtime"], "main_size": twin["size"],
                           "newer": "other" if r["mtime"] > twin["mtime"] + 2 else "main"})
        else:
            only_other.append(row)
    for r in a:
        if r["size"] and not r["hidden"] and not (r["ckey"] in b_keys and r["ckey"].startswith("h:")):
            only_main.append({"rel": _inner(r["rel"], main["folder"]), "size": r["size"], "mtime": r["mtime"]})
    cap = 400
    return {"same": same, "same_bytes": same_bytes, "moved": moved,
            "only_other": only_other[:cap], "only_other_n": len(only_other),
            "differ": differ[:cap], "differ_n": len(differ), "differ_newer": sum(d["newer"] == "other" for d in differ),
            "only_main": only_main[:cap], "only_main_n": len(only_main)}


def combine_plan(db: DB, cfg: Config, main: dict, others: list) -> list:
    """Copies that bring everything unique from `others` to the main folder's drive.

    Photo and document folders: missing files are added to the main folder, a different file with the same name
    gets a "(2)" name. Code projects: nothing is added to the working project; the differing files go to
    "<project> - other versions" next to it, with that copy's .git history if it has any of its own."""
    loc = cfg.location(main["loc"])
    have = {r["ckey"] for r in _files(db, main["loc"], main["folder"]) if r["ckey"].startswith("h:")}
    project = bool(main.get("project"))
    base = os.path.normpath(os.path.join(loc.path, main["folder"]))
    if project and main["folder"] in ("", "."):
        side = os.path.join(loc.path, "Other versions")
    else:
        side = f"{base} - other versions"
    if project:       # combined earlier? then those files are already here
        rel = os.path.relpath(side, loc.path)
        have |= {r["ckey"] for r in _files(db, main["loc"], rel) if r["ckey"].startswith("h:")}
    items = []
    for o in others:
        src = cfg.location(o["loc"])
        rows = [r for r in _files(db, o["loc"], o["folder"]) if r["size"]]
        own_history = any(r["hidden"] and r["ckey"] not in have for r in rows)
        if project:
            tag = f'{cfg.label_for(src)} - {o["folder"].replace(os.sep, " - ")}' if o["folder"] not in ("", ".") else cfg.label_for(src)
            dest = os.path.join(side, tag)
        else:
            dest = base
        for r in rows:
            if r["ckey"] in have and not (r["hidden"] and own_history):
                continue
            if not r["hidden"]:
                have.add(r["ckey"])
            items.append({"file_id": r["id"], "src": os.path.join(src.path, r["rel"]),
                          "dst": os.path.join(dest, _inner(r["rel"], o["folder"])), "size": r["size"], "target": loc.id})
    return items


def retire(db: DB, cfg: Config, others: list, progress=lambda *a: None, cancel=lambda: False) -> dict:
    """Move whole leftover folders to Atlas Trash. Each file only goes if an identical copy is confirmed elsewhere
    and enough drives still hold it, so anything unique simply stays where it is."""
    ids = []
    for o in others:
        if o["folder"] in ("", "."):
            raise ValueError("That's a whole drive. Pick a folder instead")
        ids += [f'f:{r["id"]}' for r in _files(db, o["loc"], o["folder"])]
        ids += [f'j:{r["id"]}' for r in db.q(f"SELECT id FROM junk WHERE loc=? AND {_under()}", [o["loc"]] + _under_args(o["folder"]))]
    return cleanup.move_to_trash(db, cfg, ids, False, progress, cancel, need_copy=True)
