"""Player identities and independent, revocable browser sessions."""

import hashlib
import secrets
import threading

from .store import _TOKEN, _display_name, _new_token


SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    id INTEGER PRIMARY KEY,
    login TEXT NOT NULL,
    login_key TEXT NOT NULL UNIQUE,
    salt BLOB NOT NULL,
    password_hash BLOB NOT NULL,
    agent_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS player_sessions (
    token_hash BLOB PRIMARY KEY,
    player_id INTEGER NOT NULL REFERENCES players(id),
    expires REAL NOT NULL
);
"""
SESSION_SECONDS = 30 * 86400
_HASH_SLOTS = threading.BoundedSemaphore(2)


def digest(token):
    if isinstance(token, str) and _TOKEN.fullmatch(token):
        return hashlib.sha256(token.encode("ascii")).digest()
    return None


def _hash(password, salt):
    if not isinstance(password, str) or not 8 <= len(password) <= 128 or not password.strip():
        raise ValueError("Пароль должен содержать от 8 до 128 символов.")
    # Bound memory usage and never block the match clock on a password hash.
    with _HASH_SLOTS:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2)


def player(db, session, now):
    return db.execute("SELECT p.* FROM players p JOIN player_sessions s ON s.player_id = p.id "
                      "WHERE s.token_hash = ? AND s.expires > ?", (digest(session), now)).fetchone()


class Accounts:
    def __init__(self, store, clock):
        self.store = store
        self.clock = clock

    def authenticate(self, login, password, *, register=False):
        login = _display_name(login)
        key = login.casefold()
        with self.store._transaction() as db:
            row = db.execute("SELECT * FROM players WHERE login_key = ?", (key,)).fetchone()
        salt = secrets.token_bytes(16) if register or not row else row["salt"]
        hashed = _hash(password, salt)
        if not register and (not row or not secrets.compare_digest(hashed, row["password_hash"])):
            raise PermissionError("Неверный логин или пароль.")
        token, token_hash = _new_token()
        with self.store._transaction(write=True) as db:
            if register:
                created = db.execute("INSERT INTO players(login, login_key, salt, password_hash, agent_key) "
                                     "VALUES (?, ?, ?, ?, ?) ON CONFLICT(login_key) DO NOTHING",
                                     (login, key, salt, hashed, secrets.token_urlsafe(32)))
                if not created.rowcount:
                    raise ValueError("Этот логин уже занят.")
                player_id = created.lastrowid
            else:
                player_id = row["id"]
            now = self.clock()
            db.execute("DELETE FROM player_sessions WHERE expires <= ?", (now,))
            db.execute("INSERT INTO player_sessions VALUES (?, ?, ?)", (token_hash, player_id, now + SESSION_SECONDS))
        return token

    def logout(self, session):
        with self.store._transaction(write=True) as db:
            db.execute("DELETE FROM player_sessions WHERE token_hash = ?", (digest(session),))

    def key(self, session):
        with self.store._transaction() as db:
            row = player(db, session, self.clock())
            if not row:
                raise PermissionError("Войдите в аккаунт.")
            return row["agent_key"]
