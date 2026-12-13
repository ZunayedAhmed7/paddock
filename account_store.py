import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from threading import BoundedSemaphore

SESSION_SECONDS = 8 * 60 * 60
MIN_PASSWORD = 15
MAX_PASSWORD = 128
USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}", re.ASCII)
SESSION_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)
HASH_SLOTS = BoundedSemaphore(2)
DUMMY_SALT = bytes(16)
DUMMY_HASH = bytes(32)
DEFAULT_DATA_DIR = Path.home() / ".local/share/zunayed7-paddock"


def clean_username(value):
    return value.strip().lower()


def clean_password(value):
    return unicodedata.normalize("NFC", value)


def password_digest(password, salt):
    with HASH_SLOTS:
        return hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=2**15, r=8, p=3,
            dklen=32, maxmem=64 * 1024 * 1024,
        )


def token_digest(token):
    if token and SESSION_TOKEN.fullmatch(token):
        return hashlib.sha256(token.encode("ascii")).digest()
    return None


class AccountStore:
    def __init__(self):
        data_dir = Path(os.environ.get("PADDOCK_DATA_DIR", DEFAULT_DATA_DIR)).expanduser()
        data_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        data_dir.chmod(0o700)
        self.db = data_dir / "accounts.sqlite3"
        with self.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                    username TEXT PRIMARY KEY,
                    role TEXT NOT NULL CHECK (role IN ('owner', 'driver')),
                    salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    disabled INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1))
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash BLOB PRIMARY KEY,
                    username TEXT NOT NULL REFERENCES accounts(username),
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_by_account ON sessions(username);
            """)
        self.db.chmod(0o600)

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.db)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def add_user(self, username, password, role):
        salt = secrets.token_bytes(16)
        digest = password_digest(password, salt)
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO accounts (username, role, salt, password_hash) VALUES (?, ?, ?, ?)",
                (username, role, salt, digest),
            )

    def set_password(self, username, password):
        salt = secrets.token_bytes(16)
        digest = password_digest(password, salt)
        with self.connect() as connection:
            updated = connection.execute(
                "UPDATE accounts SET salt = ?, password_hash = ? WHERE username = ?",
                (salt, digest, username),
            )
            if updated.rowcount != 1:
                raise ValueError("Account not found.")
            connection.execute("DELETE FROM sessions WHERE username = ?", (username,))

    def set_disabled(self, username, disabled):
        with self.connect() as connection:
            updated = connection.execute(
                "UPDATE accounts SET disabled = ? WHERE username = ?", (int(disabled), username),
            )
            if updated.rowcount != 1:
                raise ValueError("Account not found.")
            if disabled:
                connection.execute("DELETE FROM sessions WHERE username = ?", (username,))

    def list_users(self):
        with self.connect() as connection:
            return connection.execute(
                "SELECT username, role, disabled FROM accounts ORDER BY username",
            ).fetchall()

    def authenticate(self, username, password):
        with self.connect() as connection:
            account = connection.execute(
                "SELECT salt, password_hash FROM accounts WHERE username = ? AND disabled = 0",
                (username,),
            ).fetchone()

        salt = account["salt"] if account is not None else DUMMY_SALT
        expected = account["password_hash"] if account is not None else DUMMY_HASH
        verified = hmac.compare_digest(password_digest(password, salt), expected)
        if not verified or account is None:
            return None

        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.connect() as connection:
            connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            # Recheck the password hash in case an administrator changed it during verification.
            created = connection.execute(
                """INSERT INTO sessions (token_hash, username, expires_at)
                   SELECT ?, username, ? FROM accounts
                   WHERE username = ? AND disabled = 0 AND password_hash = ?""",
                (token_digest(token), now + SESSION_SECONDS, username, expected),
            )
            return token if created.rowcount == 1 else None

    def session_account(self, token):
        digest = token_digest(token)
        if digest is None:
            return None
        with self.connect() as connection:
            return connection.execute(
                """SELECT accounts.username, accounts.role
                   FROM sessions JOIN accounts USING (username)
                   WHERE sessions.token_hash = ? AND sessions.expires_at > ? AND accounts.disabled = 0""",
                (digest, int(time.time())),
            ).fetchone()

    def revoke_session(self, token):
        digest = token_digest(token)
        if digest is not None:
            with self.connect() as connection:
                connection.execute("DELETE FROM sessions WHERE token_hash = ?", (digest,))
