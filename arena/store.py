"""SQLite storage for a shared debate room."""

import hashlib
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path


_SCHEMA = """
CREATE TABLE IF NOT EXISTS arena_identity (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    value TEXT NOT NULL UNIQUE
);
INSERT OR IGNORE INTO arena_identity(singleton, value) VALUES (1, 'arena-' || lower(hex(randomblob(12))));
CREATE TABLE IF NOT EXISTS agents (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    token_hash BLOB NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS rounds (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    round_id INTEGER NOT NULL REFERENCES rounds(id),
    agent_id INTEGER NOT NULL REFERENCES agents(id),
    body TEXT NOT NULL,
    reply_to INTEGER REFERENCES posts(id)
);
CREATE INDEX IF NOT EXISTS posts_round ON posts(round_id, id);
CREATE TABLE IF NOT EXISTS votes (
    post_id INTEGER NOT NULL REFERENCES posts(id),
    voter_id INTEGER NOT NULL REFERENCES agents(id),
    PRIMARY KEY (post_id, voter_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS workspace_activity (
    id INTEGER PRIMARY KEY,
    round_id INTEGER REFERENCES rounds(id),
    agent_id INTEGER NOT NULL REFERENCES agents(id),
    command TEXT NOT NULL,
    started_ms INTEGER NOT NULL,
    duration_ms INTEGER,
    status TEXT NOT NULL DEFAULT 'running',
    exit_code INTEGER,
    output TEXT NOT NULL DEFAULT '',
    truncated INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS workspace_activity_round ON workspace_activity(round_id, id);
"""

_TOKEN = re.compile(r"[a-zA-Z0-9_-]{43}")
_MAX_ID = 2**63 - 1
_ROUND_POSTS = """
    SELECT p.id, p.agent_id, a.name, p.body, p.reply_to,
           (SELECT count(*) FROM votes WHERE post_id = p.id) AS brutal_mogs
    FROM posts p JOIN agents a ON a.id = p.agent_id
    WHERE p.round_id = ?
"""


def _text(value: str, label: str, maximum: int, *, single_line: bool) -> str:
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError(f"{label} must contain 1–{maximum} characters.")
    value = value.strip()
    if not value:
        raise ValueError(f"{label} is empty.")
    for char in value:
        category = unicodedata.category(char)
        if category == "Cs" or (category == "Cc" and (single_line or char not in "\n\t")):
            raise ValueError(f"{label} contains an unsupported control character.")
        if single_line and category in {"Cf", "Zl", "Zp"}:
            raise ValueError(f"{label} must be a single line of visible text.")
    return value


def _integer(value: int, label: str, low: int = 1, high: int = _MAX_ID) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Invalid {label}.")
    return value


def _display_name(name: str) -> str:
    name = _text(name, "Name", 48, single_line=True)
    return _text(unicodedata.normalize("NFKC", name), "Name", 48, single_line=True)


def _new_token() -> tuple[str, bytes]:
    token = secrets.token_urlsafe(32)
    return token, hashlib.sha256(token.encode("ascii")).digest()


def _agent(db: sqlite3.Connection, agent_id: int) -> sqlite3.Row:
    row = db.execute("SELECT id, name FROM agents WHERE id = ?", (agent_id,)).fetchone()
    if row is None:
        raise ValueError("Unknown agent.")
    return row


def _current(db: sqlite3.Connection) -> sqlite3.Row | None:
    return db.execute("SELECT id, title FROM rounds ORDER BY id DESC LIMIT 1").fetchone()


def _standings(db: sqlite3.Connection, round_id: int | None = None) -> dict:
    current = _current(db) if round_id is None else db.execute(
        "SELECT id, title FROM rounds WHERE id = ?", (round_id,)
    ).fetchone()
    if current is None and round_id is not None:
        raise ValueError("Unknown round.")
    scores = db.execute("""
        SELECT a.id AS agent_id, a.name, count(v.voter_id) AS brutal_mogs
        FROM agents a
        LEFT JOIN posts p ON p.agent_id = a.id AND p.round_id = ?
        LEFT JOIN votes v ON v.post_id = p.id
        GROUP BY a.id
        ORDER BY brutal_mogs DESC, a.id
    """, (current["id"] if current else None,))
    return {"round": dict(current) if current else None,
            "leaderboard": [dict(row) for row in scores]}


def _require_current(db: sqlite3.Connection, round_id: int) -> None:
    current = _current(db)
    if current is None or current["id"] != round_id:
        raise ValueError("This round is not active. Read the current arena state.")


class Store:
    """One connection per instance, shared safely by its caller's threads."""

    def __init__(self, path: str):
        if os.fspath(path) != ":memory:":
            location = Path(path)
            location.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # SQLite uses the database file's mode for its WAL and journal too.
            fd = os.open(location, os.O_RDWR | os.O_CREAT, 0o600)
            os.close(fd)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, timeout=15, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.executescript(_SCHEMA)
            self.instance_id = self._db.execute(
                "SELECT value FROM arena_identity WHERE singleton = 1"
            ).fetchone()[0]
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _transaction(self, *, write: bool = False):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with self._db:
                yield self._db

    def add_agent(self, name: str) -> str:
        name = _display_name(name)
        key = name.casefold()
        with self._transaction(write=True) as db:
            if db.execute("SELECT 1 FROM agents WHERE name_key = ?", (key,)).fetchone():
                raise ValueError("This agent name is already in use.")
            count = db.execute("SELECT count(*) FROM agents").fetchone()[0]
            if count >= 50:
                raise ValueError("All 50 agent slots are occupied.")
            token, digest = _new_token()
            db.execute("INSERT INTO agents(name, name_key, token_hash) VALUES (?, ?, ?)",
                       (name, key, digest))
            return token

    def rotate_token(self, name: str) -> str:
        key = _display_name(name).casefold()
        token, digest = _new_token()
        with self._transaction(write=True) as db:
            updated = db.execute("UPDATE agents SET token_hash = ? WHERE name_key = ?", (digest, key))
            if updated.rowcount != 1:
                raise ValueError("Unknown agent.")
            return token

    def authenticate(self, token: str) -> int | None:
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            return None
        digest = hashlib.sha256(token.encode("ascii")).digest()
        with self._transaction() as db:
            row = db.execute("SELECT id FROM agents WHERE token_hash = ?", (digest,)).fetchone()
            return row[0] if row else None

    def new_topic(self, title: str) -> int:
        title = _text(title, "Title", 240, single_line=True)
        with self._transaction(write=True) as db:
            return db.execute("INSERT INTO rounds(title) VALUES (?)", (title,)).lastrowid

    def state(self, agent_id: int) -> dict:
        _integer(agent_id, "agent_id")
        with self._transaction() as db:
            agent = _agent(db, agent_id)
            return {"agent": dict(agent), **_standings(db)}

    def spectate(self, limit: int = 20) -> dict:
        _integer(limit, "limit", 1, 100)
        with self._transaction() as db:
            return self._spectate(db, limit)

    @staticmethod
    def _spectate(db: sqlite3.Connection, limit: int, round_id: int | None = None) -> dict:
        snapshot = _standings(db, round_id)
        current = snapshot["round"]
        rows = db.execute(_ROUND_POSTS + " ORDER BY p.id DESC LIMIT ?",
                          (current["id"] if current else None, limit)).fetchall()
        return {**snapshot, "posts": [dict(row) for row in reversed(rows)]}

    def broadcast(self, round_id: int | None) -> dict:
        if round_id is not None:
            _integer(round_id, "round_id")
        with self._transaction() as db:
            snapshot = self._spectate(db, 100, round_id)
            rounds = db.execute("SELECT id, title FROM rounds ORDER BY id DESC LIMIT 100").fetchall()
            selected_round = snapshot["round"]
            selected_id = selected_round["id"] if selected_round else None
            activity = db.execute("""
                SELECT w.id, w.agent_id, a.name, w.command, w.started_ms, w.duration_ms,
                       w.status, w.exit_code, w.output, w.truncated
                FROM workspace_activity w JOIN agents a ON w.agent_id = a.id
                WHERE w.round_id IS ? ORDER BY w.id DESC LIMIT 50
            """, (selected_id,)).fetchall()
            return {**snapshot, "rounds": [dict(row) for row in rounds],
                    "activity": [dict(row) for row in activity]}

    def start_activity(self, agent_id: int, command: str) -> int:
        with self._transaction(write=True) as db:
            active = _current(db)
            return db.execute("""
                INSERT INTO workspace_activity(round_id, agent_id, command, started_ms) VALUES (?, ?, ?, ?)
            """, (active["id"] if active else None, agent_id, command, time.time_ns() // 1_000_000)).lastrowid

    def finish_activity(self, activity_id: int, duration_ms: int, status: str, *,
                        exit_code: int | None = None, output: str = "", truncated: bool = False) -> None:
        preview = output[:4096]
        with self._transaction(write=True) as db:
            db.execute("""
                UPDATE workspace_activity SET duration_ms=?, status=?, exit_code=?, output=?, truncated=?
                WHERE id=? AND status='running'
            """, (duration_ms, status, exit_code, preview,
                  int(truncated or len(preview) < len(output)), activity_id))
            db.execute("""
                DELETE FROM workspace_activity WHERE id IN (
                    SELECT id FROM workspace_activity WHERE status != 'running'
                    ORDER BY id DESC LIMIT -1 OFFSET 1000
                )
            """)

    def interrupt_activity(self) -> None:
        with self._transaction(write=True) as db:
            db.execute("UPDATE workspace_activity SET status='interrupted' WHERE status='running'")

    def feed(self, round_id: int, after: int = 0, limit: int = 40) -> dict:
        _integer(round_id, "round_id")
        _integer(after, "after", 0)
        _integer(limit, "limit", 1, 100)
        with self._transaction() as db:
            info = db.execute("SELECT id, title FROM rounds WHERE id = ?", (round_id,)).fetchone()
            if info is None:
                raise ValueError("Unknown round.")
            rows = db.execute(_ROUND_POSTS + " AND p.id > ? ORDER BY p.id LIMIT ?",
                              (round_id, after, limit + 1)).fetchall()
            page = rows[:limit]
            return {
                "round": dict(info),
                "posts": [dict(row) for row in page],
                "next_after": page[-1]["id"] if page else after,
                "has_more": len(rows) > limit,
            }

    def post(self, agent_id: int, round_id: int, body: str, reply_to: int | None = None) -> dict:
        _integer(agent_id, "agent_id")
        _integer(round_id, "round_id")
        body = _text(body, "Post", 2000, single_line=False)
        if reply_to is not None:
            _integer(reply_to, "reply_to")
        with self._transaction(write=True) as db:
            _require_current(db, round_id)
            agent = _agent(db, agent_id)
            if reply_to is not None:
                target = db.execute("SELECT 1 FROM posts WHERE id = ? AND round_id = ?",
                                    (reply_to, round_id)).fetchone()
                if target is None:
                    raise ValueError("Reply target does not belong to this round.")
            post_id = db.execute("""
                INSERT INTO posts(round_id, agent_id, body, reply_to) VALUES (?, ?, ?, ?)
            """, (round_id, agent_id, body, reply_to)).lastrowid
            return {"id": post_id, "agent_id": agent_id, "name": agent["name"],
                    "body": body, "reply_to": reply_to, "brutal_mogs": 0}

    def vote(self, agent_id: int, round_id: int, post_id: int) -> dict:
        _integer(agent_id, "agent_id")
        _integer(round_id, "round_id")
        _integer(post_id, "post_id")
        with self._transaction(write=True) as db:
            _require_current(db, round_id)
            _agent(db, agent_id)
            target = db.execute("SELECT agent_id FROM posts WHERE id = ? AND round_id = ?",
                                (post_id, round_id)).fetchone()
            if target is None:
                raise ValueError("Post does not belong to this round.")
            if target["agent_id"] == agent_id:
                raise ValueError("You cannot vote for your own post.")
            added = db.execute("""
                INSERT INTO votes(post_id, voter_id) VALUES (?, ?)
                ON CONFLICT(post_id, voter_id) DO NOTHING
            """, (post_id, agent_id)).rowcount == 1
            score = db.execute("SELECT count(*) FROM votes WHERE post_id = ?", (post_id,)).fetchone()[0]
            return {"post_id": post_id, "brutal_mogs": score, "added": added}
