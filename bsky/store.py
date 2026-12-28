"""Local storage for the collector. Everything here stays on your machine (data/raw is gitignored).

Accounts are never stored by handle or DID: each DID is hashed with a random salt that is created
once and kept in data/raw/salt, so the same account gets the same number within this dataset but
can't be looked up. Only aggregated results ever leave this folder.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
from pathlib import Path

RAW = Path("data/raw")
SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (id INTEGER PRIMARY KEY, h TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS edges (hour INTEGER, src INTEGER, dst INTEGER, kind TEXT, n INTEGER,
                                  PRIMARY KEY (hour, src, dst, kind)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS posts (hour INTEGER, author INTEGER, langs TEXT, tags TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS events (hour INTEGER PRIMARY KEY, posts INTEGER, likes INTEGER,
                                   reposts INTEGER, replies INTEGER, likes_kept INTEGER);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


def salt(raw: Path = RAW) -> bytes:
    path = raw / "salt"
    if not path.exists():
        raw.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32))
    return bytes.fromhex(path.read_text().strip())


def connect(raw: Path = RAW) -> sqlite3.Connection:
    raw.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(raw / "events.db")
    con.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;" + SCHEMA)
    return con


class Accounts:
    """DID -> small integer, via a salted hash. Keeps a cache so the stream stays fast."""

    def __init__(self, con: sqlite3.Connection, salt_bytes: bytes):
        self.con, self.salt = con, salt_bytes
        self.cache: dict[str, int] = {}

    def id(self, did: str) -> int:
        if did in self.cache:
            return self.cache[did]
        h = hashlib.blake2b(did.encode(), key=self.salt, digest_size=12).hexdigest()
        row = self.con.execute("SELECT id FROM accounts WHERE h = ?", (h,)).fetchone()
        if row is None:
            cur = self.con.execute("INSERT INTO accounts (h) VALUES (?)", (h,))
            row = (cur.lastrowid,)
        if len(self.cache) > 2_000_000:
            self.cache.clear()
        self.cache[did] = row[0]
        return row[0]
