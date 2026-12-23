"""Backup, matching folders and Organize: the parts that copy and move files, including what happens when things go wrong."""
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from atlas.config import Config, nested_rel
from atlas.db import DB
from atlas import backup, cleanup, copier, coverage, matches, naming, organize, scanner, schedule

J = os.path.join
# Not Windows' own Temp folder: files under AppData\\Local\\Temp never count as important.
BASE = sys.argv[1] if len(sys.argv) > 1 else None
if BASE:
    os.makedirs(BASE, exist_ok=True)
n_checks = 0


def ok(cond, what):
    global n_checks
    n_checks += 1
    assert cond, what


def w(path, data=b"x", age=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
    if age:
        os.utime(path, (time.time() - age * 86400,) * 2)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def tree(root):
    return {os.path.relpath(J(d, f), root).replace("\\", "/") for d, _, fs in os.walk(root) for f in fs}


def setup(*names):
    """names: ("C", "primary"), ... -> (root folder, config, index, {name: location})"""
    r = tempfile.mkdtemp(dir=BASE)
    cfg = Config()
    for n, role in names:
        os.makedirs(J(r, n))
        cfg.add_location(n, J(r, n), role, f"disk-{n}")
    return r, cfg, DB(J(r, "index.db")), {l.name: l for l in cfg.locations}


# ================================================================ safety of what was already there
# a folder inside another location is indexed once, and its files are never "duplicates" of themselves
r, cfg, db, L = setup(("C", "primary"))
w(J(r, "C", "Pics", "only.jpg"), os.urandom(200_000))
cfg.add_location("Pics", J(r, "C", "Pics"), "primary", "disk-C")
scanner.full_scan(db, cfg)
ok(db.one("SELECT COUNT(*) FROM files")[0] == 1, "nested location indexed twice")
ok(not cleanup.duplicate_candidates(db, cfg), "a file is not its own duplicate")
ok(nested_rel(J(r, "C", "Pics"), J(r, "C")) == "Pics" and nested_rel(J(r, "C"), J(r, "C", "Pics")) is None, "nesting")

# one folder under two names is one copy
if sys.platform != "win32":
    r, cfg, db, L = setup(("S", "backup"))
    w(J(r, "S", "a.jpg"), os.urandom(200_000))
    os.symlink(J(r, "S"), J(r, "Z"))
    cfg.add_location("Z", J(r, "Z"), "backup", "disk-Z")
    scanner.full_scan(db, cfg)
    ok(coverage.summary(db, cfg)["risk_items"] == 1, "same folder twice counted as two drives")

# a folder that can't be read is unknown, not deleted; an empty mount point doesn't wipe the index
r, cfg, db, L = setup(("C", "primary"))
for i in range(60):
    w(J(r, "C", "docs" if i % 2 else "work", f"f{i}.txt"), f"file {i}")
scanner.full_scan(db, cfg)
real = os.scandir
os.scandir = lambda p: (_ for _ in ()).throw(PermissionError("gone")) if str(p).endswith("work") else real(p)
scanner.full_scan(db, cfg)
os.scandir = real
ok(db.one("SELECT COUNT(*) FROM files")[0] == 60, "files under an unreadable folder were dropped")
shutil.move(J(r, "C"), J(r, "C-real")); os.makedirs(J(r, "C"))
scanner.full_scan(db, cfg)
ok(db.one("SELECT COUNT(*) FROM files")[0] == 60, "an empty mount point wiped the index")

# a copy that has disappeared since the scan doesn't count
r, cfg, db, L = setup(("C", "primary"), ("D", "primary"), ("S", "backup"))
pic = os.urandom(100_000)
for p in ("C/a/p.jpg", "C/b/p.jpg", "S/p.jpg"):
    w(J(r, *p.split("/")), pic)
scanner.full_scan(db, cfg)
os.remove(J(r, "S", "p.jpg")); os.remove(J(r, "C", "a", "p.jpg"))
res = cleanup.move_to_trash(db, cfg, [f"f:{x['id']}" for x in db.q("SELECT id FROM files WHERE rel LIKE '%b%p.jpg'")])
ok(res["refused"] == 1 and os.path.exists(J(r, "C", "b", "p.jpg")), "removed the last real copy")

# ================================================================ the dedicated backup
r, cfg, db, L = setup(("C", "primary"), ("D", "primary"), ("S", "backup"))
vac = [os.urandom(90_000) for _ in range(4)]
for p in ("stagehand", "undertone"):
    w(J(r, "C", "programming", p, ".git", "HEAD"), "ref: refs/heads/main\n")
    w(J(r, "C", "programming", p, "main.py"), f"print('{p}')\n" * 20)
    w(J(r, "C", "programming", p, "pkg", "__init__.py"), b"")
for i, b in enumerate(vac):
    w(J(r, "C", "Users", "me", "Pictures", "Vacation 2024", f"IMG_{i}.jpg"), b)
    if i < 3:
        w(J(r, "S", "old stuff", "trip", f"{i}.jpg"), b)            # same photos, other names, other folder
w(J(r, "C", "Users", "me", "Documents", "Taxes.pdf"), os.urandom(50_000))
w(J(r, "D", "Docs", "Taxes copy.pdf"), read(J(r, "C", "Users", "me", "Documents", "Taxes.pdf")))
scanner.full_scan(db, cfg)
ok(backup.run(db, cfg)["status"] == "failed", "backup ran without a chosen drive")
ok(backup.set_home(db, cfg, L["S"].id)["ok"], "choose backup")
res = backup.run(db, cfg)
ok(res["status"] == "ok", res)
V = J(r, "S", "Atlas Backup")
have = tree(V)
for p in ("stagehand", "undertone"):
    for f in (".git/HEAD", "main.py", "pkg/__init__.py"):
        ok(f"C/programming/{p}/{f}" in have, f"project not complete in backup: {p}/{f}")
    ok(os.path.isdir(J(V, "C", "programming", p, ".git", "refs")), "git folders")
ok([f for f in have if f.endswith(".jpg")] == ["C/Users/me/Pictures/Vacation 2024/IMG_3.jpg"], "photos already there were copied again")
ok(sum("Taxes" in f for f in have) == 1, "the same document twice")
ok("Atlas catalog.csv" in have, "catalog")
st = backup.status(db, cfg)
ok(st["pending"]["files"] == 0 and st["done"]["files"] == 12, st["pending"])
scanner.full_scan(db, cfg)
ok(backup.run(db, cfg)["copied"] == 0, "second backup copied something")
ok(coverage.summary(db, cfg)["risk_items"] == 0, "still at risk")

# a changed file: the backup holds the new one under its own name and keeps the old one
main = J(r, "C", "programming", "stagehand", "main.py")
old = read(main)
w(main, "print('v2')\n" * 30)
scanner.full_scan(db, cfg)
res = backup.run(db, cfg)
ok(res["versioned"] == 1 and read(J(V, "C", "programming", "stagehand", "main.py")) == read(main), res)
v = backup.versions(db, cfg, "main.py")
ok(len(v) == 1 and read(v[0]["path"]) == old, "old version kept")
db.conn.execute("UPDATE versions SET path=replace(path,?,?)", (J(r, "S") + os.sep, J(r, "old letter") + os.sep))   # the drive had another letter
got = backup.restore_version(db, cfg, v[0]["id"], J(r, "out"))
ok(read(got["path"]) == old, "old version restored")

# three files share one backup copy; editing the one it's stored under must not cost the others their backup, or look like damage
twin = b"shared resume " * 40
trio = [("C", J("Users", "me", "Documents", "Resume.docx")), ("D", J("Docs", "Resume.docx")), ("D", J("Docs", "Resume old.docx"))]
for d, rel in trio:
    w(J(r, d, rel), twin)
scanner.full_scan(db, cfg); backup.run(db, cfg)
stored = [t for t in trio if os.path.exists(J(r, "S", "Atlas Backup", *t))]
ok(len(stored) == 1, stored)
lost, kept = [t for t in trio if t != stored[0]]
os.remove(J(r, *lost))
w(J(r, *stored[0]), b"edited " * 90)
scanner.full_scan(db, cfg)
res = backup.run(db, cfg)
ok(res["status"] == "ok" and res["copied"] == 2 and res["versioned"] == 1 and "health" not in res, res)
ok(backup.todo(db, cfg)["pending"]["files"] == 0, "twin left without a copy")
out = backup.clear_versions(db, cfg, 0)
ok(out["count"] and not out["problems"] and not os.path.exists(v[0]["path"]), "old versions really deleted")
for (d, rel), want in ((lost, twin), (kept, twin), (stored[0], b"edited " * 90)):
    at = db.one("SELECT home_rel FROM catalog WHERE label=? AND rel=?", (d, rel))["home_rel"]
    ok(read(J(r, "S", at)) == want, (d, rel, at))
check = backup.verify(db, cfg)
ok(not check["damaged"] and not check["missing"], check)
for t in (stored[0], kept):
    os.remove(J(r, *t))

# deleted by mistake -> still restorable, projects come back complete, nothing is overwritten
os.remove(J(r, "C", "Users", "me", "Documents", "Taxes.pdf")); os.remove(J(r, "D", "Docs", "Taxes copy.pdf"))
scanner.full_scan(db, cfg); backup.run(db, cfg)
ok(backup.status(db, cfg)["gone"]["files"] == 5, "deleted files listed")
picks = [{"label": g["label"], "folder": g["folder"]} for g in backup.restorable(db)]
out = backup.restore(db, cfg, picks, J(r, "back"))
ok(not out["problems"], out)
back = tree(J(r, "back"))
ok({"C/Users/me/Documents/Taxes.pdf", "C/programming/stagehand/pkg/__init__.py", "C/Users/me/Pictures/Vacation 2024/IMG_0.jpg"} <= back, back)
ok(read(J(r, "back", "C", "Users", "me", "Pictures", "Vacation 2024", "IMG_0.jpg")) == vac[0], "matched by content, restored under its own name")
if shutil.which("git"):
    g = subprocess.run(["git", "-c", "safe.directory=*", "-C", J(r, "back", "C", "programming", "stagehand"), "rev-parse", "--git-dir"], capture_output=True)
    ok(g.returncode == 0, "restored project is a git repository")
ok(backup.restore(db, cfg, picks, J(r, "back"))["restored"] == 0, "restoring twice makes no second copies")

# quiet damage on the backup drive is found and replaced
target = J(V, "C", "programming", "undertone", "main.py")
t = os.stat(target).st_mtime
w(target, b"\0" * os.path.getsize(target)); os.utime(target, (t, t))
chk = backup.verify(db, cfg)
ok(len(chk["damaged"]) == 1, chk)
backup.run(db, cfg)
ok(read(target) == read(J(r, "C", "programming", "undertone", "main.py")), "damaged copy replaced")
ok(not backup.verify(db, cfg)["damaged"], "clean after repair")

# wrong drive in the backup's place, or no drive at all
shutil.move(J(r, "S"), J(r, "S-real")); os.makedirs(J(r, "S"))
ok(backup.run(db, cfg)["status"] == "failed" and not os.listdir(J(r, "S")), "wrote to a drive that isn't the backup")
os.rmdir(J(r, "S")); shutil.move(J(r, "S-real"), J(r, "S"))

# lots of files changing at once pauses the backup
for i in range(150):
    w(J(r, "C", "Users", "me", "Documents", "notes", f"n{i}.txt"), f"note {i} " * 5)
scanner.full_scan(db, cfg)
ok(backup.run(db, cfg)["status"] == "ok", "150 new files are fine")
for i in range(150):
    w(J(r, "C", "Users", "me", "Documents", "notes", f"n{i}.txt"), os.urandom(60))
scanner.full_scan(db, cfg)
ok(backup.run(db, cfg)["status"] == "paused", "mass change went through")
ok(read(J(V, "C", "Users", "me", "Documents", "notes", "n0.txt")) == b"note 0 " * 5, "backup untouched while paused")
ok(backup.run(db, cfg, force=True)["status"] == "ok", "back up anyway")

# the backup drive filling up or vanishing halfway stops cleanly and continues later
for i in range(5):
    w(J(r, "C", "Users", "me", "Documents", "more", f"m{i}.txt"), f"more {i}")
scanner.full_scan(db, cfg)
real_copy, calls = copier._copy_hashing, []


def flaky(a, b):
    calls.append(a)
    if len(calls) == 3:
        raise OSError(28, "No space left on device")
    return real_copy(a, b)


copier._copy_hashing = flaky
res = backup.run(db, cfg)
copier._copy_hashing = real_copy
ok(res["status"] == "failed" and res["copied"] == 2 and "full" in res["message"], res)
ok(not [f for f in tree(V) if f.endswith(".atlas-partial")], "half-written file left behind")
ok(backup.run(db, cfg)["copied"] == 3, "continues where it stopped")

# new PC: only the backup drive survives
cfg2 = Config()
new = cfg2.add_location("Backup drive", J(r, "S"), "backup", "disk-S")
db2 = DB(J(tempfile.mkdtemp(dir=BASE), "i.db"))
res = backup.set_home(db2, cfg2, new.id)
ok(res["adopted"] and res["imported"] > 150, res)
out = backup.restore(db2, cfg2, [{"label": "C", "folder": J("programming", "stagehand")}], J(r, "newpc"))
ok(out["restored"] == 3 and read(J(r, "newpc", "C", "programming", "stagehand", "main.py")) == read(main), out)

# ================================================================ same files, different folders
r, cfg, db, L = setup(("C", "primary"), ("D", "primary"), ("S", "backup"))
src = {f"mod{i}.py": f"def f{i}(): pass\n" * 30 for i in range(8)}
for name, body in src.items():
    w(J(r, "C", "programming", "stagehand", "src", name), body)
    w(J(r, "S", "misc", "SH backup", "code", name), body)                 # other name, other layout
w(J(r, "C", "programming", "stagehand", "package.json"), "{}")
w(J(r, "D", "Stagehand-old", "package.json"), "{}")
for name in list(src)[:6]:
    w(J(r, "D", "Stagehand-old", name), src[name], 200)
w(J(r, "D", "Stagehand-old", "mod7.py"), "an older mod7\n" * 9, 200)
w(J(r, "D", "Stagehand-old", "lost_idea.py"), "only here\n" * 9, 200)
for i in range(5):
    w(J(r, "C", "Users", "me", "Pictures", "Lake", f"IMG_{i}.jpg"), vac[0] + bytes([i]))
    w(J(r, "S", "Photos", "2023 Lake trip", f"{i}.jpg"), vac[0] + bytes([i]))
w(J(r, "S", "Photos", "2023 Lake trip", "extra.jpg"), vac[1])
w(J(r, "C", "programming", "unrelated", "package.json"), '{"name":"other"}')
w(J(r, "C", "programming", "unrelated", "x.js"), "1;" * 50)
scanner.full_scan(db, cfg)
sets = matches.sets(db, cfg)
folders = [{m["folder"].replace("\\", "/") for m in s["members"]} for s in sets]
sh = next((s for s in sets if s["name"] == "stagehand"), None)
ok(sh and {m["folder"].replace("\\", "/") for m in sh["members"]} == {"programming/stagehand", "Stagehand-old", "misc/SH backup/code"}, folders)
ok(sh["members"][0]["folder"].replace("\\", "/") == "programming/stagehand" and sh["members"][0]["main"], "main copy")
ok({"Users/me/Pictures/Lake", "Photos/2023 Lake trip"} in folders, folders)
ok(not any("programming/unrelated" in f for f in folders), "unrelated project matched")
main_m = sh["members"][0]
old_m = next(m for m in sh["members"] if m["folder"] == "Stagehand-old")
c = matches.compare(db, cfg, main_m, old_m)
ok(c["same"] == 7 and [x["rel"] for x in c["only_other"]] == ["lost_idea.py"] and [x["rel"] for x in c["differ"]] == ["mod7.py"], c)
before = tree(J(r, "C", "programming", "stagehand"))
others = [m for m in sh["members"] if m is not main_m]
res = copier.execute(db, cfg, matches.combine_plan(db, cfg, main_m, others))
ok(res["copied"] == 2 and tree(J(r, "C", "programming", "stagehand")) == before, "combining changed the working project")
ok({os.path.basename(f) for f in tree(J(r, "C", "programming", "stagehand - other versions"))} == {"mod7.py", "lost_idea.py"}, "unique files gathered")
# nothing may go until enough drives hold it; after a backup the leftovers can
res = matches.retire(db, cfg, [old_m])
ok(os.path.exists(J(r, "D", "Stagehand-old", "lost_idea.py")), "retired before it was backed up")
scanner.full_scan(db, cfg)
backup.set_home(db, cfg, L["S"].id)
ok(backup.run(db, cfg)["status"] == "ok", "backup after combining")
res = matches.retire(db, cfg, [old_m])
ok(not res["refused"] and not os.path.exists(J(r, "D", "Stagehand-old")), res)
# video isn't "important" by default, but a unique one still can't be retired away
w(J(r, "D", "clips", "a.mp4"), vac[2]); w(J(r, "C", "clips", "a.mp4"), vac[2]); w(J(r, "D", "clips", "unique.mp4"), vac[3])
scanner.full_scan(db, cfg)
matches.retire(db, cfg, [{"loc": L["D"].id, "folder": "clips"}])
ok(os.listdir(J(r, "D", "clips")) == ["unique.mp4"], "a unique file was retired")
# photo folders: the missing photo is added
lake = next(s for s in matches.sets(db, cfg) if any("Lake" in m["folder"] for m in s["members"]))
items = matches.combine_plan(db, cfg, lake["members"][0], lake["members"][1:])
ok([os.path.basename(i["dst"]) for i in items] == ["extra.jpg"], items)

# ================================================================ organize
r, cfg, db, L = setup(("D", "primary"), ("E", "primary"))
exif = (b"\xff\xd8\xff\xe1" + (72).to_bytes(2, "big") + b"Exif\0\0" + b"II*\0" + (8).to_bytes(4, "little")
        + (1).to_bytes(2, "little") + b"\x32\x01" + (2).to_bytes(2, "little") + (20).to_bytes(4, "little") + (26).to_bytes(4, "little")
        + b"\0" * 4 + b"2021:06:15 10:00:00\0" + b"\0" * 30)
D = J(r, "D")
w(J(D, "Downloads", "beach.jpg"), exif)
w(J(D, "Downloads", "invoice 7-24-2025 (1).pdf"), "inv")
w(J(D, "Downloads", "setup.exe"), "exe")
w(J(D, "Tools", "Thing", "thing.exe"), "exe2"); w(J(D, "Tools", "Thing", "readme.txt"), "read me")
w(J(D, "Client Acme", "Proposal.docx"), "prop"); w(J(D, "Client Acme", "Notes.docx"), "notes")
w(J(D, "stuff", "proj", "package.json"), "{}"); w(J(D, "stuff", "proj", "a.js"), "1")
scanner.full_scan(db, cfg)
here = {"loc": L["D"].id, "folder": ""}
p = organize.plan(db, cfg, here, here)
to = {i["src"].replace("\\", "/"): i["dst"].replace("\\", "/") for g in p["groups"] for i in g["items"]}
ok(to["Downloads/beach.jpg"] == "Photos/2021/2021-06/beach.jpg", to)
ok(to["Downloads/invoice 7-24-2025 (1).pdf"] == "Documents/Finance/2025/2025-07-24 invoice.pdf", to)
ok(to["Client Acme/Notes.docx"] == "Documents/Work/Client Acme/Notes.docx" == to["Client Acme/Proposal.docx"].replace("Proposal", "Notes"), to)
ok(not any(k.startswith("Tools") for k in to), "took a program apart")
ok(to["stuff/proj"] == "Code/proj" and "stuff/proj/a.js" not in to, to)
before = tree(D)
picks = [i for g in p["groups"] for i in g["items"]]
res = organize.apply(db, cfg, L["D"].id, L["D"].id, picks)
ok(res["moved"] == len(picks) and not res["problems"], res)
ok("Code/proj/a.js" in tree(D) and len(tree(D)) == len(before), tree(D))
ok(not organize.plan(db, cfg, here, here)["groups"], "wants to move things again right after organizing")
rows = {x["rel"].replace("\\", "/") for x in db.q("SELECT rel FROM files")}
ok(rows == tree(D), "index follows the move")
ok(db.one("SELECT COUNT(*) FROM files_fts WHERE files_fts MATCH 'beach'")[0] == 1, "search follows the move")
ok(organize.undo(db, cfg, res["batch"])["restored"] == len(picks) and tree(D) == before, "undo")
# to another drive: verified copy, original waits in the trash
real_rename = os.rename
os.rename = lambda a, b: (_ for _ in ()).throw(OSError(18, "cross-device")) if J("E", "") in str(b) and ".atlas-partial" not in str(a) else real_rename(a, b)
real_stat = os.stat
class Other:
    def __init__(s, st): s.__dict__ = {k: getattr(st, k) for k in dir(st) if k.startswith("st_")}; s.st_dev = -1
os.stat = lambda p, **k: Other(real_stat(p, **k)) if str(p).startswith(J(r, "E")) else real_stat(p, **k)
one = [{"id": f"f:{db.one('SELECT id FROM files WHERE name=?', ('beach.jpg',))['id']}", "src": J("Downloads", "beach.jpg"), "dst": J("Photos", "beach.jpg")}]
res = organize.apply(db, cfg, L["D"].id, L["E"].id, one)
os.rename, os.stat = real_rename, real_stat
ok(res["moved"] == 1 and read(J(r, "E", "Photos", "beach.jpg")) == exif and not os.path.exists(J(D, "Downloads", "beach.jpg")), res)
ok(cleanup.trash_list(db, cfg)[0]["n"] == 1, "original kept in trash")

# ================================================================ names
for a, b in [("invoice 7-24-2025 (1).pdf", "2025-07-24 invoice.pdf"), ("My%20File%20-%20Copy.docx", "My File.docx"), ("IMG_20240704_1.jpg", "IMG_20240704_1.jpg"),
             ("notes 03-04-2024.txt", "notes 03-04-2024.txt"), ("20240115_report.pdf", "2024-01-15 report.pdf"), (".gitignore", ".gitignore"), ("con.txt", "con_.txt")]:
    ok(naming.clean_name(a) == b, (a, naming.clean_name(a), b))
ok(naming.check("2025-04-15 Federal tax return.pdf")["ok"] and len(naming.check("final_FINAL v2 - Copy.docx")["issues"]) >= 2, "name check")

ok("StartWhenAvailable" in schedule.script_for("02:00") and not schedule.set_daily("25:99")["ok"], "daily schedule")

# ================================================================ settings, index and server hold up
r, cfg, db, L = setup(("C", "primary"), ("S", "backup"))
p = __import__("pathlib").Path(r, "config.json")
cfg.save(p); cfg.save(p); p.write_text("{ broken")
ok(len(Config.load(p).locations) == 2, "damaged settings fall back to the previous copy")
bad = J(r, "bad", "index.db"); w(bad, b"not a database at all" * 100)
ok(DB(bad).recovered, "damaged index is rebuilt")

from atlas.server import App, serve
home = J(r, "home"); os.makedirs(home); shutil.copy(p.with_suffix(".bak"), J(home, "config.json"))
w(J(r, "C", "Documents", "Plan.docx"), "plan" * 50)
app = App(home); httpd = serve(app)
base = f"http://127.0.0.1:{httpd.server_address[1]}/api/"


def call(path, body=None, host=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Atlas-Token": app.token, **({"Host": host} if host else {})})
    try:
        with urllib.request.urlopen(req) as x:
            return json.loads(x.read())
    except urllib.error.HTTPError as e:
        return {"http": e.code, **json.loads(e.read())}


def wait():
    while call("job")["running"]:
        time.sleep(0.05)
    return call("job")


ok(call("state", host="evil.example")["http"] == 403, "answered to a foreign host name")
s_id = next(l.id for l in app.cfg.locations if l.name == "S")
ok(call("backup/settings", {"home": s_id, "auto": True})["ok"], "choose backup over the API")
ok(call("backup/run", {})["ok"], "start"); j = wait()
ok(j["result"]["status"] == "ok" and j["result"]["copied"] == 1, j)
st = call("backup")
ok(st["pending"]["files"] == 0 and st["home"] == s_id and st["history"][0]["status"] == "ok", st)
for route in ("summary", "risk", "recs", "matches", "names", "organize/history", "organize/starter", "backup/restorable", "backup/versions",
              "cleanup/summary", "cleanup/dupes", "cleanup/big", "names/check?name=a.txt"):
    ok("http" not in (x := call(route)) if isinstance(x := call(route), dict) else True, route)
c_id = next(l.id for l in app.cfg.locations if l.name == "C")
ok("error" in call("config", {"locations": [{"id": c_id, "name": "C", "path": J(r, "C")}, {"name": "again", "path": J(r, "C")}]}), "same folder accepted twice")
ok(call("organize/plan", {"src": {"loc": c_id, "folder": "../S"}, "dest": {"loc": c_id, "folder": ""}})["http"] == 400, "left the drive")
ok(call("organize/folders", {"loc": c_id, "folder": "Library"})["made"], "starter folders")
app2 = App(home)
ok(app.lock.acquire() and not app2.backup_now(), "two Atlas processes worked at once"); app.lock.release()
httpd.shutdown()
print(f"BACKUP OK ({n_checks} checks)")
