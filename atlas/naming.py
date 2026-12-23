"""File naming: checks a name against a few plain rules, and cleans up what can be fixed without guessing."""
from __future__ import annotations

import os
import re
from datetime import date
from urllib.parse import unquote

ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
COPY_TAIL = re.compile(r"(\s*-\s*copy(\s*\(\d+\))?|\s+copy(\s*\d+)?|\s*\(\d{1,2}\)|\s*\(copy\))$", re.I)
VAGUE = {"untitled", "document", "new", "new document", "new text document", "scan", "image", "file", "stuff", "misc", "asdf",
         "test", "download", "unnamed", "book1", "presentation1", "doc1", "video", "photo", "notes"}
CAMERA = re.compile(r"^(img|dsc|dscn|dscf|pxl|mvi|vid|p|gopr|gh|mov|sam|cimg|screenshot|scan)[\s_-]?\d+", re.I)

# (pattern, order of year/month/day groups). Only forms with one possible reading.
DATES = [
    (re.compile(r"(?<!\d)((?:19|20)\d\d)[-_. ](0?[1-9]|1[0-2])[-_. ](0?[1-9]|[12]\d|3[01])(?!\d)"), (1, 2, 3)),
    (re.compile(r"(?<!\d)((?:19|20)\d\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)"), (1, 2, 3)),
    (re.compile(r"(?<!\d)(0?[1-9]|1[0-2])[-_. ](1[3-9]|2\d|3[01])[-_. ]((?:19|20)\d\d)(?!\d)"), (3, 1, 2)),   # 7-24-2025
    (re.compile(r"(?<!\d)(1[3-9]|2\d|3[01])[-_. ](0?[1-9]|1[0-2])[-_. ]((?:19|20)\d\d)(?!\d)"), (3, 2, 1)),   # 24-7-2025
]
UNCLEAR_DATE = re.compile(r"(?<!\d)(0?[1-9]|1[0-2])[-_.](0?[1-9]|1[0-2])[-_.]((?:19|20)?\d\d)(?!\d)")


def find_date(text: str):
    """(date, match) for the first unambiguous date in a name, else (None, None)."""
    for rx, (y, m, d) in DATES:
        hit = rx.search(text)
        if hit:
            try:
                return date(int(hit[y]), int(hit[m]), int(hit[d])), hit
            except ValueError:
                continue
    return None, None


def clean_name(name: str, date_first: bool = True) -> str:
    """A tidier version of a file name. Only does what can't lose meaning; the extension never changes type."""
    stem, ext = os.path.splitext(name)
    if not stem or stem.startswith(".") or stem.startswith("~$"):
        return name
    s = stem
    if re.search(r"%[0-9A-Fa-f]{2}", s):
        s = unquote(s)
    s = ILLEGAL.sub("-", s)
    if " " not in s and s.count("+") >= 2:
        s = s.replace("+", " ")
    cur = None
    while cur != s:                       # "Report (1) - Copy" needs two passes
        cur, s = s, COPY_TAIL.sub("", s)
    d, hit = find_date(s)
    if d and date_first and not CAMERA.match(s):
        rest = (s[:hit.start()] + " " + s[hit.end():])
        rest = re.sub(r"\(\s*\)|\[\s*\]", " ", rest)
        rest = re.sub(r"^[\s_\-.,]+|[\s_\-.,]+$", "", re.sub(r"\s{2,}", " ", rest))
        s = f"{d.isoformat()} {rest}".strip()
    s = re.sub(r"\s{2,}", " ", s).strip(" .")
    if s.lower() in RESERVED:
        s += "_"
    if not s:
        return name
    return s + ext.strip()


def check(name: str) -> dict:
    """What's good and what could be better about a name, in plain words."""
    stem, ext = os.path.splitext(name.strip())
    issues, low = [], stem.lower()
    if ILLEGAL.search(stem):
        issues.append("Has characters Windows doesn't allow in names")
    if len(name) > 100:
        issues.append(f"{len(name)} characters is long. Under 60 stays readable and avoids path-length trouble")
    if COPY_TAIL.search(stem):
        issues.append("“Copy” or “(1)” says nothing about what's different. Say what changed, or remove the extra one")
    if re.search(r"(^|[\s_\-.])(final|latest|newest|new|old|real|fixed)([\s_\-.\d]|$)", low):
        issues.append("Words like final, new and old stop being true. Use v01, v02, v03 or a date")
    m = re.search(r"(?:^|[\s_\-.])v(\d)$", low)
    if m:
        issues.append(f"Write v0{m[1]} instead of v{m[1]}, so v10 sorts after v09")
    d, hit = find_date(stem)
    if d and not stem.startswith(d.isoformat()) and not CAMERA.match(stem):
        issues.append(f"Put the date first, as {d.isoformat()}, so files sort in time order")
    elif not d and UNCLEAR_DATE.search(stem):
        issues.append("This date can be read two ways (month first or day first). Use year-month-day")
    if low.strip() in VAGUE or re.fullmatch(r"(untitled|new|document|scan|image)[\s_\-]*\(?\d*\)?", low):
        issues.append("Say what it is: who or what it's about, then what kind of document")
    if re.search(r"%[0-9A-Fa-f]{2}", stem):
        issues.append("Has web codes like %20 left in it")
    if re.search(r"\s{2,}|^\s|\s$", stem):
        issues.append("Has extra spaces")
    better = clean_name(name.strip())
    return {"name": name, "issues": issues, "better": better if better != name.strip() else None, "ok": not issues}


def worst_names(db, cfg, limit: int = 60) -> list:
    """Your own files most in need of a better name: documents and loose files, not code or camera photos."""
    out = []
    rows = db.conn.execute("""SELECT id, loc, rel, name, size, mtime FROM files WHERE protected=1 AND hidden=0 AND project IS NULL
                              AND category IN ('documents','creative') ORDER BY mtime DESC LIMIT 50000""")
    locs = {l.id: l for l in cfg.locations}
    for r in rows:
        if r["loc"] not in locs or cfg.in_vault(r["rel"]):
            continue
        c = check(r["name"])
        if c["issues"]:
            out.append({"id": f"f:{r['id']}", "loc": r["loc"], "src": r["rel"],
                        "dst": os.path.join(os.path.dirname(r["rel"]), c["better"]) if c["better"] else None, "path": os.path.join(locs[r["loc"]].path, r["rel"]), "name": r["name"], "better": c["better"],
                        "issues": c["issues"], "mtime": r["mtime"]})
    out.sort(key=lambda x: (-len(x["issues"]), -x["mtime"]))
    return out[:limit]
