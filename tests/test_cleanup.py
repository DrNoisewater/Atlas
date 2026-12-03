import os, sys, tempfile, shutil, subprocess, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from atlas.config import Config
from atlas.db import DB
from atlas import scanner, coverage, cleanup

FAKE = sys.argv[1] if len(sys.argv) > 1 else "/tmp/fakec"
shutil.rmtree(FAKE, ignore_errors=True)
subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "make_fake_drives.py"), FAKE], check=True)
cfg = Config()
for name, d, role in [("C", "C", "primary"), ("D", "D", "primary"), ("E", "E", "backup"), ("F", "F", "games"), ("S", "S", "backup")]:
    cfg.add_location(name, f"{FAKE}/{d}", role, f"disk-{d}")
db = DB(os.path.join(tempfile.mkdtemp(), "i.db"))
scanner.full_scan(db, cfg)

# a source "bin" folder in a non-.NET project is NOT junk and IS indexed
junk = cleanup.junk_groups(db, cfg)
kinds = {g["kind"]: g for g in junk}
print("junk:", {k: (g["count"], g["bytes"]) for k, g in kinds.items()})
assert "node_modules" in kinds and "Build output" in kinds and "Temp files" in kinds and "Crash dumps" in kinds
assert kinds["node_modules"]["bytes"] >= 300_000

dl = cleanup.download_candidates(db, cfg)
print("downloads:", [(d["name"], d["extracted"]) for d in dl])
assert {d["name"] for d in dl} == {"SteamSetup.exe", "fonts.zip"}
assert next(d for d in dl if d["name"] == "fonts.zip")["extracted"]

empty = cleanup.empty_folders(db, cfg)
print("empty:", [e["path"] for e in empty])
assert any(e["path"].endswith("sub") for e in empty)

groups = cleanup.group_duplicates(db, cfg)
for g in groups: print("DUP", g["location"], g["folder"], g["files"], g["whole_folder"], g["reason"])
dup_ids = [i for g in groups for i in g["ids"]]
assert any(g["whole_folder"] and g["folder"].endswith("Vacation 2024 copy") for g in groups), "whole duplicate folder"

big = cleanup.big_and_old(db, cfg)
print("folders:", [(f["path"], f["size"]) for f in big["folders"][:3]])

risk_before = coverage.summary(db, cfg)["risk_items"]
# remove all duplicates + junk + downloads + empty
all_ids = dup_ids + [i for g in junk for i in g["ids"]] + [d["id"] for d in dl] + [e["id"] for e in empty]
res = cleanup.move_to_trash(db, cfg, all_ids)
print("trash:", {k: v for k, v in res.items() if k != "problems"}, res["problems"][:3])
assert res["refused"] == 0
assert not os.path.exists(f"{FAKE}/C/programming/stagehand/node_modules")
assert os.path.exists(f"{FAKE}/C/programming/stagehand/src/main.py")
# coverage didn't get worse
scanner.full_scan(db, cfg)
risk_after = coverage.summary(db, cfg)["risk_items"]
print("risk before/after:", risk_before, risk_after)
assert risk_after <= risk_before

# refuse removing a protected only-copy file
only = db.one("SELECT f.id FROM files f WHERE f.rel LIKE '%Screenshot 0.png'")
r = cleanup.move_to_trash(db, cfg, [f"f:{only['id']}"])
assert r["refused"] == 1, r
r = cleanup.move_to_trash(db, cfg, [f"f:{only['id']}"], allow_only_copy=True)
assert r["moved"] == 1

# restore one batch, purge the rest
batches = cleanup.trash_list(db, cfg)
print("batches:", [(b["batch"], b["n"]) for b in batches])
rr = cleanup.restore(db, batch=batches[0]["batch"])
assert rr["restored"] == 1 and os.path.exists(next(f"{FAKE}/C/{p}" for p in ["Users/me/Pictures/Screenshots/Screenshot 0.png"]))
pr = cleanup.purge(db, everything=True)
print("purged", pr["count"], pr["freed"], pr["problems"][:2])
assert not pr["problems"]
assert not any(os.listdir(os.path.join(FAKE, d, ".atlas-trash")) for d in "CDES" if os.path.isdir(os.path.join(FAKE, d, ".atlas-trash")))
print("CLEANUP OK")
