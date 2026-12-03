import os, sys, json, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from atlas.config import Config
from atlas.db import DB
from atlas import scanner, coverage, search, advisor, copier

FAKE = sys.argv[1] if len(sys.argv) > 1 else "/tmp/fake"
# the copy step writes into the fake drives, so always start from a fresh tree
import shutil, subprocess
shutil.rmtree(FAKE, ignore_errors=True)
subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "make_fake_drives.py"), FAKE], check=True)
home = tempfile.mkdtemp()
cfg = Config()
cfg.add_location("C: System", f"{FAKE}/C", "primary", "disk-c")
cfg.add_location("D: Work 500GB", f"{FAKE}/D", "primary", "disk-d")
cfg.add_location("E: Backup 6TB", f"{FAKE}/E", "backup", "disk-e")
cfg.add_location("F: Steam", f"{FAKE}/F", "games", "disk-f")
cfg.add_location("Server share", f"{FAKE}/S", "backup", "server")
db = DB(os.path.join(home, "index.db"))
r = scanner.full_scan(db, cfg)
print("scan:", json.dumps(r))
assert not db.q("SELECT 1 FROM files WHERE rel LIKE '%node_modules%'"), "node_modules should be skipped"
assert not db.q("SELECT 1 FROM files WHERE rel LIKE '%steamapps%'")
s = coverage.summary(db, cfg)
print("summary:", {k: v for k, v in s.items() if k != 'categories'})
for c in s["categories"]: print("  ", c)
groups = coverage.at_risk_groups(db, cfg)
for g in groups: print("RISK", g["location"], "|", g["folder"], g["files"], g["bytes"])
names = {g["folder"] for g in groups}
assert any(n.replace("\\", "/") == "programming/stagehand" for n in names)
assert not any("Vacation" in n for n in names), "vacation photos are on the server -> safe"
# vacation IMG_1000..1011 all on server => safe; taxes on C + E => safe
# duplicates
d = coverage.duplicates(db, cfg)
print("dupes reclaimable", d["reclaimable"], "same disk", d["same_disk_bytes"])
# search
for qtext in ["stagehnd logo", "Find my stage hand logo.", "undertone notes on steam", "vacation pictures from 2024",
              "taxes dot pdf", "resme", "pictures not backed up", "grandma leter"]:
    res = search.search(db, cfg, qtext)
    print(f"\nQ: {qtext!r} fixes={res['fixes']} {res['ms']}ms -> {res['total']}")
    for x in res["results"][:4]: print("   ", x["location"], x["rel"], "copies", x["copies"], x["score"])
# advisor
for rec in advisor.recommendations(db, cfg): print("REC", rec["severity"], rec["title"])
print(advisor.kopia_script(db, cfg))
# plan + copy
plan = coverage.build_plan(db, cfg, [g["id"] for g in groups])
print("plan", plan["count"], plan["bytes"], plan["by_target"], plan["skipped"], plan["problems"])
res = copier.execute(db, cfg, plan["items"])
print("copy", res)
s2 = coverage.summary(db, cfg)
print("after copy risk_items", s2["risk_items"])
assert s2["risk_items"] == 0, s2
# rescan keeps things consistent
scanner.full_scan(db, cfg)
s3 = coverage.summary(db, cfg)
print("after rescan risk_items", s3["risk_items"])
assert s3["risk_items"] == 0
# copy again is a no-op (plan empty)
assert coverage.build_plan(db, cfg, [g["id"] for g in groups])["count"] == 0
print("ALL OK")
