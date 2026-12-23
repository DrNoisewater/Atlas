# Atlas

Indexes every drive you own, makes sure the files that matter live on at least two different physical drives, and finds anything instantly, even with typos or spoken input.

## What it does

- **One backup, one button.** Pick a drive or server share as *the* backup and press **Back up now**. Atlas scans, then copies everything important that isn't there yet, from every other drive, and reads each copy back to verify it. It can also run after every scan, or daily through Windows Task Scheduler even when Atlas is closed.
- **Folder layout doesn't matter.** Files are matched by content, not path or name. `C:\programming\stagehand\logo.png` and `\\server\share\old stuff\logo.png` count as two copies, and a photo that's already on the backup under another name isn't copied again. Two copies on the *same* disk only count once. Code projects are kept whole (`.git` and empty files included), so they open after a restore.
- **Older versions.** When a backed-up file changes, the earlier one moves to a dated versions folder. Nothing in the backup is overwritten or deleted by a backup run.
- **Get files back.** Search the backup, tick folders, restore them anywhere. Includes files you deleted by mistake. Works on a new PC with just the backup drive.
- **Same files.** Shows folders that are the same thing in different places, whatever they're called: which one is newest, what's identical, what's only in one of them. Bring the unique files together, then retire the leftovers safely.
- **Organize.** Suggests a tidy place for loose files (photos by date taken, documents by subject and year, projects in one Code folder), fixes messy names, and can undo every move. Includes a short guide to storing and naming, and creates the starter folders.
- **You choose what's important.** By default: code (every file inside a project folder, `.git` included), photos and home video, documents and work, creative projects. You can also add "always protect" and "never protect" folders.
- **Search.** Uses a SQLite FTS5 trigram index and a vocabulary of the words on your drives, so `stagehnd`, `stage hand` and `Find my stage hand logo.` all work. It understands phrases like "photos from 2024 on the server", "big videos", "code not backed up" and "resume dot pdf".
- **Undertone-friendly.** The search box reacts to injected text (not only keystrokes), takes focus whenever the window does, and strips dictation punctuation and filler words.
- **Clean up.** Shows what can go, with sizes:
  - **Duplicates:** repeats on the same drive, plus copies beyond 3 drives. Whole folders that are nothing but copies are flagged. Atlas keeps the best copy on each drive (working drive first), never touches files inside code projects, and re-reads a kept copy before moving anything.
  - **Rebuildable & temp:** `node_modules`, build output (`target`, .NET `bin/obj`, `dist/build` only when the project files prove it), Python venvs and caches, old temp files, crash dumps and Office lock files.
  - **Old downloads:** installers and archives older than 30 days, with archives you've already unpacked marked.
  - **Empty folders**, and **Big & old:** the biggest folders, the biggest files and files untouched for 2+ years, each showing how many drives it's on.
  - **Trash:** removed items go to a hidden `.atlas-trash` folder on the same drive (an instant move, works on the server share too). You can put them back per batch, delete permanently, or empty everything. The Windows Recycle Bin can be emptied from here too.
  - Important files can't drop below the required number of drives. Removing the last copy takes an explicit "remove anyway".
- **Storage plan.** Shows full drives, originals sitting only on a backup drive, personal files on the Steam drive, duplicates on the same disk and projects scattered across several folders. It also includes disk health (SMART via Windows Storage cmdlets) and a generated Kopia script for versioned snapshots.

## Run it

- **Release build:** download `Atlas.exe` from the repo's Releases. Every change merged into `main` builds and publishes a new release automatically.
- **From source:** install Python 3.11+, then double-click `Atlas.bat` (or `python -m atlas`).

It opens as its own window (Edge app mode). The index lives in `%LOCALAPPDATA%\Atlas`. Closing the window quits Atlas, but a copy that's already running finishes first.

**Updates.** Atlas checks GitHub for a newer release at start-up and every 6 hours (set `ATLAS_NO_UPDATE_CHECK=1` to turn this off). When one exists, a bar appears under the header: **Update and restart** downloads the new `Atlas.exe`, checks it against the release's SHA-256, closes Atlas, swaps the exe and reopens it. Click the version badge next to the name to check now. Running from source, it only tells you a new version exists.

Without the window: `Atlas.exe --backup` scans and backs up, `Atlas.exe --scan` only scans. The daily backup switch on the Backups page sets this up in Task Scheduler for you.

## First-time setup

1. **Drives & rules:** click each suggested drive, then add the server share as `\\server\share` (or its mapped letter).
2. Set roles: C: and the 500 GB → `primary`; 6 TB HDD and the server share → `backup`; Steam SSD → `games`.
3. **Save and scan.** The first scan reads names everywhere. Only same-size files get hashed, so it's much faster than hashing everything.
4. **Backups** tab: choose your backup drive → **Back up now** → turn on the daily backup.

## What's on the backup drive

```
Atlas Backup\
  C_ System\programming\stagehand\…     one folder per drive, original folders inside
  .atlas-versions\2026-01-31 020000\…   earlier versions of files that changed (hidden)
  Atlas catalog.csv                       where every file is, opens in Excel
  READ ME - Atlas Backup.txt
```

Everything is a normal file, so it's usable without Atlas.

## Safety rules

- **The right drive.** The backup folder carries an ID. If another drive shows up in its place, or the share isn't mounted, Atlas stops instead of starting a second backup.
- **Mass changes pause it.** If over 25% (and more than 100) of the backed-up files changed or vanished at once, the backup waits for you to look. That pattern is ransomware or a broken sync.
- **Self-check.** After every backup some copies are re-read, longest unchecked first. Damaged ones are replaced. A full check is one click.
- **Interruptions.** A full or unplugged drive stops the run cleanly and the next one carries on. Folders that can't be read, or a drive that suddenly looks empty, never count as deleted.
- **One file is one copy.** A folder inside another location, or one share under two names, isn't counted twice.
- **Removing needs proof.** A file only counts as a duplicate if the other copy is there right now and reads back identical.
- **One job at a time**, also between the window and the nightly run.

## Design notes

- Python standard library only (no dependencies), local server on `127.0.0.1` with a per-launch token on every API call.
- Rescans only re-hash files whose size or modified time changed. If a drive is offline, its last-known files are kept rather than wiped.
- Skipped from indexing: `node_modules`, venvs, `steamapps`, Windows/system folders, plus `bin/obj/target/dist/build` inside code projects. You can edit this list in settings.

## Releases and merging

- `.github/workflows/ci.yml` runs on every pull request: engine tests, then builds `Atlas.exe` and attaches it to the run so you can try it. When the checks pass, a ready (non-draft) PR from this repo merges itself. Keep a PR as a draft until you've tried it.
- `.github/workflows/release.yml` runs for every change on `main`: tests, picks the next version (last tag + 1 patch, or `__version__` in `atlas/__init__.py` if that's higher), builds `Atlas.exe` with that version and publishes it as release `vX.Y.Z`. Installed copies then offer the update.

Tests: `python tests/test_engine.py <temp folder>` builds five fake drives and checks scan → coverage → search → copy → rescan. `python tests/test_cleanup.py <temp folder>` checks junk detection, duplicate safety, trash, restore and purge. `python tests/test_backup.py [temp folder]` checks the dedicated backup, same-file matching and Organize, including wrong, full, damaged and missing drives. `python tests/test_updater.py` checks the update check and its Windows fallback against a local server.
