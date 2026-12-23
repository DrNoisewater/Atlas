# Status

Working notes for whoever picks this up next. Keep it short; what the app does is in README.md.

## Done in pull request 2
- Dedicated backup (`backup.py`), daily schedule (`schedule.py`), Same files (`matches.py`), Organize + undo (`organize.py`),
  file name checks (`naming.py`), one-job-at-a-time lock (`lock.py`), their pages (`ui/files.js`).
- Fixed in the existing code: nested/aliased locations counted twice and offered as duplicates, projects backed up incomplete,
  small files hashed differently by scan and copy, unreadable folders treated as deleted, stale matches after copying a changed file.

## Decisions
- Loose files match by content; projects must be whole in one place. A project missing one "duplicate" file can't be opened.
- The backup never overwrites or deletes. Changed files push the old one into `.atlas-versions`.
- Files inside `Atlas Backup` are never "originals" and never offered by Clean up.
- Combining a code project never touches the working project; differing files go to "<name> - other versions" beside it.
- Results that read the whole index are cached until `meta.rev` changes (`DB.bump`). About 10 s for 400,000 files uncached.
- Index upgrade: `hash_scheme` 2 re-reads files under 128 KB once, on the first scan after updating.

- Setting an older version aside repoints other files that shared that copy (`copier.set_aside`), then `run` copies them again.
  "Delete old versions" keeps a version that is still some file's only backup.

## Update check
- 0.1.0 said "Couldn't reach GitHub" on the owner's PC; the cause isn't known, because it hid the reason. `updater.fetch` now retries
  through PowerShell when Python can't connect, and the banner shows the reason, the raw error and a download link.

## Not tried yet
- On real Windows: the daily scheduled task, following a drive that changes letter, paths over 260 characters.
