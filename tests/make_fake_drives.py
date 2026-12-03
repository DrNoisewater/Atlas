"""Builds a fake multi-drive setup for testing: C, D (500GB), E (6TB backup), F (Steam), and a server share."""
import os, random, sys, time
root = sys.argv[1]
random.seed(7)
def w(path, data, age_days=0):
    p = os.path.join(root, path); os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f: f.write(data)
    t = time.time() - age_days*86400; os.utime(p, (t, t))
def blob(n, seed): r = random.Random(seed); return bytes(r.getrandbits(8) for _ in range(n))

# C: programming projects
for proj in ["stagehand", "undertone", "quill"]:
    w(f"C/programming/{proj}/.git/HEAD", b"ref: refs/heads/main\n")
    w(f"C/programming/{proj}/.git/config", f"[core]\n{proj}".encode())
    w(f"C/programming/{proj}/README.md", f"# {proj}\n".encode()*20)
    w(f"C/programming/{proj}/src/main.py", f"print('{proj}')\n".encode()*50, 3)
    w(f"C/programming/{proj}/node_modules/junk/index.js", b"x"*100)
    w(f"C/programming/{proj}/assets/{proj}_logo.png", blob(90_000, proj))
w("C/programming/stagehand/src/psarc_reader.py", blob(20_000, "psarc"))
# a stray stagehand copy somewhere random
w("C/Users/me/Downloads/stagehand-old/stagehand_logo.png", blob(90_000, "stagehand"))
w("C/Users/me/Downloads/stagehand-old/package.json", b"{}")
# photos
for i in range(12):
    w(f"C/Users/me/Pictures/Vacation 2024/IMG_{1000+i}.jpg", blob(150_000 + i, f"vac{i}"), 400)
for i in range(5):
    w(f"C/Users/me/Pictures/Screenshots/Screenshot {i}.png", blob(40_000 + i, f"ss{i}"), 5)
w("C/Users/me/Documents/Taxes 2025.pdf", blob(60_000, "tax"), 200)
w("C/Users/me/Documents/Resume.docx", blob(30_000, "resume"), 50)
# D: 500GB work drive with some duplicates of C
w("D/Work/Resume.docx", blob(30_000, "resume"), 50)
w("D/Work/Client Proposal.docx", blob(33_000, "prop"), 10)
w("D/Work/Budget.xlsx", blob(12_000, "budget"), 10)
# E: 6TB backup: old backup of vacation photos (half), with different structure
for i in range(6):
    w(f"E/Backups/Old PC/photos/trip/IMG_{1000+i}.jpg", blob(150_000 + i, f"vac{i}"), 400)
w("E/Backups/Old PC/docs/Taxes 2025.pdf", blob(60_000, "tax"), 200)
w("E/Backups/Old PC/docs/Taxes 2025 (copy).pdf", blob(60_000, "tax"), 200)
w("E/Old Scans/grandma_letter.pdf", blob(70_000, "letter"), 900)   # only copy lives on backup drive
# F: Steam drive with personal stuff mixed in
w("F/SteamLibrary/steamapps/common/Game/game.exe", blob(200_000, "game"))
w("F/random/Undertone notes.txt", b"whisper flow notes\n"*100, 20)
w("F/random/stagehand ideas.md", b"ideas\n"*100, 20)
# Server share
for i in range(12):
    w(f"S/Photos/2024/Vacation/IMG_{1000+i}.jpg", blob(150_000 + i, f"vac{i}"), 400)
w("S/Media/Movies/Some Movie (2020).mkv", blob(500_000, "movie"))
w("S/Code backups/quill/src/main.py", b"print('quill')\n"*50, 3)
print("ok")

# ---- cleanup material
w("C/programming/stagehand/node_modules/react/index.js", blob(300_000, "react"))
w("C/programming/rusty/Cargo.toml", b"[package]\nname='rusty'\n")
w("C/programming/rusty/src/main.rs", b"fn main(){}\n"*20)
w("C/programming/rusty/target/debug/rusty.exe", blob(400_000, "rustexe"))
w("C/Users/me/AppData/Local/Temp/setup_log.tmp", blob(50_000, "tmp1"), 30)
w("C/Users/me/AppData/Local/Temp/abc/cache.bin", blob(80_000, "tmp2"), 30)
w("C/Users/me/AppData/Local/CrashDumps/game.dmp", blob(120_000, "dmp"), 40)
w("C/Users/me/Documents/~$Resume.docx", b"lock", 40)
w("C/Users/me/Downloads/SteamSetup.exe", blob(200_000, "steamsetup"), 90)
w("C/Users/me/Downloads/fonts.zip", blob(100_000, "fontszip"), 90)
w("C/Users/me/Downloads/fonts/Font-Regular.ttf", blob(40_000, "font"), 90)
w("C/Users/me/Downloads/new-installer.exe", blob(100_000, "newinst"), 1)   # too recent
w("C/Users/me/Videos/old capture.mp4", blob(600_000, "oldcap"), 1000)
os.makedirs(os.path.join(root, "D/Empty Project Folder/sub"), exist_ok=True)
# same photo three times on the same backup drive + on C and server = extra copies
for k in ("dupe A", "dupe B"):
    w(f"E/Sorting/{k}/IMG_1003.jpg", blob(150_003, "vac3"), 400)
for i in range(3):   # a whole folder that's just a copy of photos already on this drive
    w(f"C/Users/me/Pictures/Vacation 2024 copy/IMG_{1000+i}.jpg", blob(150_000 + i, f"vac{i}"), 400)
