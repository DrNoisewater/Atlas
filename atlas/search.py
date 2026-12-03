"""Search that forgives typos and understands dictated sentences.

"find my stage hand logo pictures from last year on the server." works like
`stagehand logo  kind:photos  year:2025  location:server`.

How it stays fast: SQLite FTS5 with a trigram index finds candidates by substring in milliseconds;
typo correction looks words up in a small vocabulary of names already on your drives.
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime

from .config import Config, EXT_TO_CATEGORY
from .db import DB
from .scanner import tokens_of

FILLER = set("""find search show me my the a an all files file for where is are called named that with of please
look up get open i want need to some any can you give list locate whats what's what there those these thing things
stuff um uh like""".split())

KIND_WORDS = {
    "photos": ["picture", "pictures", "photo", "photos", "image", "images", "pic", "pics", "screenshot", "screenshots"],
    "video": ["video", "videos", "clip", "clips", "movie", "movies", "recording", "recordings"],
    "documents": ["document", "documents", "doc", "docs", "paper", "papers", "spreadsheet", "spreadsheets", "notes"],
    "code": ["code", "project", "projects", "source", "script", "scripts", "repo", "repos"],
    "audio": ["music", "song", "songs", "audio", "track", "tracks"],
    "archives": ["zip", "zips", "archive", "archives"],
    "apps": ["program", "programs", "installer", "installers", "exe"],
}
WORD_TO_KIND = {w: k for k, ws in KIND_WORDS.items() for w in ws}
OBVIOUS_EXTS = set("pdf png jpg jpeg gif mp4 mp3 docx xlsx pptx psd zip exe psarc wav mkv mov txt csv heic flac blend svg".split())
RISK_PHRASES = [("not backed up", "risk"), ("isn't backed up", "risk"), ("unbacked", "risk"), ("one copy", "risk"),
                ("only copy", "risk"), ("at risk", "risk"), ("unprotected", "risk"), ("backed up", "safe"),
                ("duplicates", "dupes"), ("duplicate", "dupes"), ("duplicated", "dupes")]


# --------------------------------------------------------------------------- parsing
def clean_dictation(text: str) -> str:
    t = text.strip().lower()
    t = re.sub(r"\s+dot\s+(\w+)", r".\1", t)          # "logo dot png" -> "logo.png"
    t = re.sub(r"[“”\"!?,;:]+", " ", t)
    t = re.sub(r"\.(\s|$)", r" ", t)                     # sentence periods, not ".png"
    t = t.replace("’", "'")
    return re.sub(r"\s+", " ", t).strip()


def parse(text: str, cfg: Config) -> dict:
    q = {"terms": [], "kind": None, "exts": [], "loc": None, "after": None, "before": None,
         "min_size": None, "max_size": None, "coverage": None, "year": None, "raw": text}
    t = clean_dictation(text)
    for phrase, val in RISK_PHRASES:
        if phrase in t:
            q["coverage"] = val
            t = t.replace(phrase, " ")
            break
    now = datetime.now()
    # time phrases
    spans = {
        "today": (now.replace(hour=0, minute=0, second=0), None),
        "yesterday": (datetime.fromtimestamp(time.time() - 2 * 86400), None),
        "this week": (datetime.fromtimestamp(time.time() - 7 * 86400), None),
        "last week": (datetime.fromtimestamp(time.time() - 14 * 86400), datetime.fromtimestamp(time.time() - 7 * 86400)),
        "this month": (now.replace(day=1, hour=0, minute=0), None),
        "last month": (datetime.fromtimestamp(time.time() - 62 * 86400), now.replace(day=1)),
        "this year": (datetime(now.year, 1, 1), None),
        "last year": (datetime(now.year - 1, 1, 1), datetime(now.year, 1, 1)),
        "recently": (datetime.fromtimestamp(time.time() - 30 * 86400), None),
        "recent": (datetime.fromtimestamp(time.time() - 30 * 86400), None),
    }
    for phrase, (a, b) in spans.items():
        if re.search(rf"\b{phrase}\b", t):
            q["after"] = a.timestamp()
            q["before"] = b.timestamp() if b else None
            t = re.sub(rf"\b(from |in |since )?{phrase}\b", " ", t)
            break

    words = t.split()
    out = []
    i = 0
    loc_names = {l.id: l.name.lower() for l in cfg.locations}
    while i < len(words):
        w = words[i]
        nxt = words[i + 1] if i + 1 < len(words) else ""
        # "c drive", "on c", "on the server", "in steam"
        if w in ("on", "in", "from") and nxt:
            j = i + 1
            if nxt == "the" and i + 2 < len(words):
                j = i + 2
            cand = words[j]
            loc = _match_location(cand, cfg)
            if loc:
                q["loc"] = loc
                i = j + 1
                if i < len(words) and words[i] == "drive":
                    i += 1
                continue
        if nxt == "drive" and len(w) <= 2:
            loc = _match_location(w, cfg)
            if loc:
                q["loc"] = loc
                i += 2
                continue
        if re.fullmatch(r"(19|20)\d\d", w):
            q["year"] = int(w)
            i += 1
            continue
        if w in ("big", "large", "huge", "biggest", "largest"):
            q["min_size"] = 100 * 1024 * 1024
            i += 1
            continue
        if w in ("small", "tiny"):
            q["max_size"] = 1024 * 1024
            i += 1
            continue
        if w in WORD_TO_KIND:
            q["kind"] = WORD_TO_KIND[w]
            i += 1
            continue
        if w.startswith(".") and len(w) > 1 and w[1:].isalnum():
            q["exts"].append(w[1:])
            i += 1
            continue
        if w in OBVIOUS_EXTS:
            q["exts"].append(w)
            i += 1
            continue
        if w in FILLER or w in ("from", "on", "in", "since"):
            i += 1
            continue
        out.append(w)
        i += 1
    # "logo.png" -> term "logo" + ext png
    terms = []
    for w in out:
        m = re.fullmatch(r"(.+)\.([a-z0-9]{2,5})", w)
        if m and m.group(2) in EXT_TO_CATEGORY:
            q["exts"].append(m.group(2))
            w = m.group(1)
        terms += [t for t in re.split(r"[^0-9a-z'\-_.]+", w) if t]
    q["terms"] = [t.strip("'") for t in terms if t.strip("'")]
    return q


def _match_location(word: str, cfg: Config):
    word = word.lower()
    for l in cfg.locations:
        name = l.name.lower()
        path = l.path.lower()
        if len(word) == 1 and path.startswith(word + ":"):
            return l.id
        if len(word) >= 3 and (word in name.split() or name.startswith(word) or
                               (len(word) >= 4 and _dl(word, name.split()[0], 1) <= 1)):
            return l.id
    if word in ("server", "nas", "share", "network"):
        for l in cfg.locations:
            if l.path.startswith("\\\\") or any(k in l.name.lower() for k in ("server", "share", "vault", "nas")):
                return l.id
    if word in ("backup", "backups"):
        for l in cfg.locations:
            if l.role == "backup":
                return l.id
    return None


# --------------------------------------------------------------------------- fuzzy
def _dl(a: str, b: str, limit: int) -> int:
    """Damerau-Levenshtein (optimal string alignment) with early exit once > limit."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2 = None
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        best = cur[0]
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if prev2 is not None and i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
            best = min(best, cur[j])
        if best > limit:
            return limit + 1
        prev2, prev = prev, cur
    return prev[-1]


def _allowed(term: str) -> int:
    return 0 if len(term) <= 2 else 1 if len(term) <= 5 else 2 if len(term) <= 9 else 3


def corrections(db: DB, term: str, max_out: int = 6) -> list:
    """Known words close to `term` (typos, Whisper misspellings). Returns [(word, distance)]."""
    if len(term) < 3:
        return []
    exact = db.one("SELECT n FROM vocab WHERE token=?", (term,))
    tris = {term[i:i + 3] for i in range(len(term) - 2)}
    match = " OR ".join('"' + t.replace('"', '""') + '"' for t in tris)
    try:
        cands = db.q("SELECT v.token, v.n FROM vocab_fts JOIN vocab v ON v.rowid=vocab_fts.rowid "
                     "WHERE vocab_fts MATCH ? LIMIT 3000", (match,))
    except Exception:  # noqa: BLE001
        cands = []
    lim = _allowed(term)
    scored = []
    for c in cands:
        w = c["token"]
        if w == term:
            continue
        d = _dl(term, w, lim)
        # prefix typing: "stageh" -> "stagehand"
        if d > lim and len(term) >= 4 and w.startswith(term):
            d = 1
        if d <= lim:
            scored.append((w, d, c["n"]))
    scored.sort(key=lambda x: (x[1], -x[2]))
    out = [(w, d) for w, d, _ in scored[:max_out]]
    if exact and out and out[0][1] > 1:
        out = []          # the word exists as typed; don't wander far
    return out


# --------------------------------------------------------------------------- query
def _fts_quote(s: str) -> str:
    return '"' + s.replace('"', '""') + '"'


def search(db: DB, cfg: Config, text: str, limit: int = 80) -> dict:
    t0 = time.perf_counter()
    q = parse(text, cfg)
    terms = q["terms"]
    fixes = {}

    # Build alternative groups per term. Also try gluing neighbours: "stage hand" -> "stagehand".
    groups = []
    i = 0
    while i < len(terms):
        a = terms[i]
        if i + 1 < len(terms):
            glued = a + terms[i + 1]
            hit = db.one("SELECT n FROM vocab WHERE token=?", (glued,))
            alt = [w for w, d in corrections(db, glued) if d <= 1] if not hit else []
            if hit or alt:
                g = [glued] + alt
                groups.append({"term": f"{a} {terms[i + 1]}", "alts": g, "orig": glued})
                fixes[f"{a} {terms[i + 1]}"] = g[0] if hit else alt[0]
                i += 2
                continue
        alts = [a]
        exists = db.one("SELECT n FROM vocab WHERE token=?", (a,)) if len(a) >= 3 else True
        fx = corrections(db, a)
        alts += [w for w, _ in fx]
        if fx and not exists:
            fixes[a] = fx[0][0]
        groups.append({"term": a, "alts": alts, "orig": a})
        i += 1

    where, args = ["f.hidden=0"], []
    if q["kind"]:
        where.append("f.category=?" if q["kind"] != "photos" else "(f.category='photos' OR f.ext IN ('jpg','jpeg','png','heic','webp','gif'))")
        if q["kind"] != "photos":
            args.append(q["kind"])
    if q["exts"]:
        where.append(f"f.ext IN ({','.join('?' * len(q['exts']))})")
        args += q["exts"]
    if q["loc"]:
        where.append("f.loc=?")
        args.append(q["loc"])
    if q["after"]:
        where.append("f.mtime>=?")
        args.append(q["after"])
    if q["before"]:
        where.append("f.mtime<?")
        args.append(q["before"])
    if q["year"]:   # modified that year, or the year is in the name/folder ("Vacation 2024")
        y = q["year"]
        where.append("((f.mtime>=? AND f.mtime<?) OR instr(f.name, ?)>0 OR instr(f.dir, ?)>0)")
        args += [datetime(y, 1, 1).timestamp(), datetime(y + 1, 1, 1).timestamp(), str(y), str(y)]
    if q["min_size"]:
        where.append("f.size>=?")
        args.append(q["min_size"])
    if q["max_size"]:
        where.append("f.size<=?")
        args.append(q["max_size"])
    join = ""
    if q["coverage"]:
        from .coverage import _prepare
        _prepare(db, cfg)
        join = " JOIN content ct ON ct.ckey=f.ckey"
        need = cfg.rules.copies_required
        where.append({"risk": f"ct.p=1 AND ct.devs<{need}", "safe": f"ct.devs>={need}", "dupes": "ct.n>1"}[q["coverage"]])

    long_groups = [g for g in groups if all(len(a) >= 3 for a in g["alts"])]
    short_groups = [g for g in groups if g not in long_groups]
    for g in short_groups:     # trigram index needs 3+ chars; filter short words directly
        where.append("(instr(lower(f.name), ?)>0 OR instr(lower(f.dir), ?)>0)")
        args += [g["orig"], g["orig"]]

    sql_where = " AND ".join(where)
    if long_groups:
        match = " AND ".join("(" + " OR ".join(_fts_quote(a) for a in g["alts"]) + ")" for g in long_groups)
        sql = (f"SELECT f.* FROM files_fts JOIN files f ON f.id=files_fts.rowid{join} "
               f"WHERE files_fts MATCH ? AND {sql_where} ORDER BY bm25(files_fts, 5.0, 1.0) LIMIT 3000")
        rows = db.q(sql, [match] + args)
    elif groups or any(q[k] for k in ("kind", "exts", "loc", "after", "year", "min_size", "max_size", "coverage")):
        rows = db.q(f"SELECT f.* FROM files f{join} WHERE {sql_where} ORDER BY f.mtime DESC LIMIT 3000", args)
    else:
        rows = []

    results = sorted((_score(r, groups) for r in rows), key=lambda x: -x["score"])[:limit]
    _attach_copies(db, cfg, results)
    return {"query": q, "fixes": fixes, "results": results, "total": len(rows),
            "ms": round((time.perf_counter() - t0) * 1000, 1)}


def _score(r, groups) -> dict:
    name = r["name"].lower()
    stem = os.path.splitext(name)[0]
    dirl = r["dir"].lower()
    name_tokens = set(tokens_of(stem))
    s = 0.0
    for g in groups:
        best = 0.0
        for k, a in enumerate(g["alts"]):
            w = 1.0 if k == 0 or a == g["orig"] else 0.75
            if a in name_tokens or stem == a:
                v = 4.0
            elif stem.startswith(a):
                v = 3.5
            elif a in name:
                v = 2.5
            elif a in dirl:
                v = 1.2
            else:
                v = 0
            best = max(best, v * w)
        s += best
    age_days = (time.time() - r["mtime"]) / 86400
    s += 0.6 if age_days < 30 else 0.3 if age_days < 365 else 0
    s += 0.3 * r["protected"]
    s -= min(len(name), 80) / 200
    d = dict(r)
    d["score"] = round(s, 3)
    return d


def _attach_copies(db: DB, cfg: Config, results: list) -> None:
    dev = {l.id: l.device_key() for l in cfg.locations}
    names = {l.id: l.name for l in cfg.locations}
    roots = {l.id: l.path for l in cfg.locations}
    for r in results:
        r["location"] = names.get(r["loc"], r["loc"])
        r["path"] = os.path.join(roots.get(r["loc"], ""), r["rel"])
        if r["ckey"] and r["ckey"].startswith("h:"):
            others = db.q("SELECT loc, rel FROM files WHERE ckey=?", (r["ckey"],))
            r["copies"] = len({dev.get(o["loc"]) for o in others})
            r["also_on"] = sorted({names.get(o["loc"], "?") for o in others if o["loc"] != r["loc"]})
        else:
            r["copies"] = 1
            r["also_on"] = []
        for k in ("qhash", "fhash", "seen"):
            r.pop(k, None)
