"""SQLite index. One row per file per location; FTS5 trigram index over names and folders."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS files (
    id        INTEGER PRIMARY KEY,
    loc       TEXT NOT NULL,
    rel       TEXT NOT NULL,          -- path relative to the location root
    name      TEXT NOT NULL,
    dir       TEXT NOT NULL,          -- relative parent folder
    ext       TEXT NOT NULL,
    size      INTEGER NOT NULL,
    mtime     REAL NOT NULL,
    category  TEXT NOT NULL,
    project   TEXT,                   -- relative path of the code project this file belongs to
    protected INTEGER NOT NULL DEFAULT 0,
    hidden    INTEGER NOT NULL DEFAULT 0,  -- e.g. inside .git: counted for coverage, not shown in search
    qhash     TEXT,                   -- quick hash: size + first/last 64 KB
    fhash     TEXT,                   -- full content hash
    ckey      TEXT,                   -- content identity used for coverage
    seen      INTEGER NOT NULL DEFAULT 0,
    UNIQUE(loc, rel)
);
CREATE INDEX IF NOT EXISTS ix_files_size  ON files(size);
CREATE INDEX IF NOT EXISTS ix_files_ckey  ON files(ckey);
CREATE INDEX IF NOT EXISTS ix_files_qhash ON files(qhash);
CREATE INDEX IF NOT EXISTS ix_files_loc_dir ON files(loc, dir);
CREATE INDEX IF NOT EXISTS ix_files_mtime ON files(mtime);

CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
    name, dir, content='files', content_rowid='id', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS files_ai AFTER INSERT ON files BEGIN
    INSERT INTO files_fts(rowid, name, dir) VALUES (new.id, new.name, new.dir);
END;
CREATE TRIGGER IF NOT EXISTS files_ad AFTER DELETE ON files BEGIN
    INSERT INTO files_fts(files_fts, rowid, name, dir) VALUES ('delete', old.id, old.name, old.dir);
END;

-- words that appear in file and folder names, for typo correction
CREATE TABLE IF NOT EXISTS vocab (token TEXT PRIMARY KEY, n INTEGER NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS vocab_fts USING fts5(token, tokenize='trigram');

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS loc_state (
    loc TEXT PRIMARY KEY, last_scan REAL, online INTEGER, files INTEGER, bytes INTEGER, error TEXT);
-- rebuildable folders (node_modules, build output, caches) and empty folders found while scanning
CREATE TABLE IF NOT EXISTS junk (
    id INTEGER PRIMARY KEY, loc TEXT NOT NULL, rel TEXT NOT NULL, kind TEXT NOT NULL,
    dir_mtime REAL, size INTEGER, files INTEGER, measured_mtime REAL, seen INTEGER,
    UNIQUE(loc, rel));
-- everything Atlas moved out of the way, so it can be put back
CREATE TABLE IF NOT EXISTS trash (
    id INTEGER PRIMARY KEY, batch TEXT, ts REAL, loc TEXT, orig TEXT, trash_path TEXT, size INTEGER,
    is_dir INTEGER, reason TEXT, state TEXT DEFAULT 'trashed');   -- trashed | restored | purged
CREATE TABLE IF NOT EXISTS copy_log (
    id INTEGER PRIMARY KEY, ts REAL, src TEXT, dst TEXT, size INTEGER, ok INTEGER, message TEXT);
"""


class DB:
    """Thin wrapper; one connection per thread, shared file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.conn.executescript(SCHEMA)

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=30000")
            c.execute("PRAGMA cache_size=-65536")
            self._local.conn = c
        return c

    def q(self, sql: str, args=()):
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, args=()):
        return self.conn.execute(sql, args).fetchone()

    def meta_get(self, key: str, default=None):
        r = self.one("SELECT value FROM meta WHERE key=?", (key,))
        return r[0] if r else default

    def meta_set(self, key: str, value) -> None:
        self.conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, str(value)))
        self.conn.commit()
