# Atlas

Indexes every drive you own, makes sure the files that matter live on at least two different physical drives, and finds anything instantly, even with typos or spoken input.

## What it does

- **Backup coverage, regardless of folder layout.** Files are matched by content, not path. `C:\programming\stagehand\logo.png` and `\\server\share\old stuff\logo.png` count as two copies. Two copies on the *same* disk only count once.
- **You choose what's important.** By default: code (every file inside a project folder, `.git` included), photos and home video, documents and work, creative projects. You can also add "always protect" and "never protect" folders.
- **Approve-then-copy.** At-risk files are grouped into folders such as projects or `Pictures\Vacation`. You tick what to copy and review the plan. Atlas copies into `<backup drive>\Atlas Backup\<source drive>\…` and reads each copy back to verify it. Copying never overwrites or removes anything.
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

Nightly scan without the window: Task Scheduler → `Atlas.exe --scan`.

## First-time setup

1. **Drives & rules:** click each suggested drive, then add the server share as `\\server\share` (or its mapped letter).
2. Set roles: C: and the 500 GB → `primary`; 6 TB HDD and the server share → `backup`; Steam SSD → `games`.
3. **Save and scan.** The first scan reads names everywhere. Only same-size files get hashed, so it's much faster than hashing everything.
4. **Backups** tab: tick folders → Review copy plan → Approve and copy.

## Design notes

- Python standard library only (no dependencies), local server on `127.0.0.1` with a per-launch token on every API call.
- Rescans only re-hash files whose size or modified time changed. If a drive is offline, its last-known files are kept rather than wiped.
- Skipped from indexing: `node_modules`, venvs, `steamapps`, Windows/system folders, plus `bin/obj/target/dist/build` inside code projects. You can edit this list in settings.

## Releases and merging

- `.github/workflows/ci.yml` runs on every pull request: engine tests, then builds `Atlas.exe` and attaches it to the run so you can try it. When the checks pass, a ready (non-draft) PR from this repo merges itself. Keep a PR as a draft until you've tried it.
- `.github/workflows/release.yml` runs for every change on `main`: tests, picks the next version (last tag + 1 patch, or `__version__` in `atlas/__init__.py` if that's higher), builds `Atlas.exe` with that version and publishes it as release `vX.Y.Z`. Installed copies then offer the update.

Tests: `python tests/test_engine.py <temp folder>` builds five fake drives and checks scan → coverage → search → copy → rescan. `python tests/test_cleanup.py <temp folder>` checks junk detection, duplicate safety, trash, restore and purge.
