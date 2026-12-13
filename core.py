import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from account_store import DEFAULT_DATA_DIR

ID = re.compile(r"[a-zA-Z0-9_-]{1,100}", re.ASCII)
TOKEN = re.compile(r"[0-9a-f]{32}", re.ASCII)
ROOT = Path(os.environ.get("PADDOCK_ROOT", "/srv/paddock")).resolve()
DATA = Path(os.environ.get("PADDOCK_DATA_DIR", DEFAULT_DATA_DIR)).expanduser().resolve()
GAME = ROOT / "game"
CONTENT = GAME / "content"
STAGING = DATA / "staging"
TRASH = DATA / "trash"
GIB = 1024**3
QUOTA = int(os.environ.get("PADDOCK_MOD_QUOTA_GIB", "40")) * GIB
FLOOR = 10 * GIB
MAX_UPLOAD = 5 * GIB
MAX_EXPANDED = 12 * GIB
CHUNK = 50_000_000
KINDS = ("cars", "tracks")


class Problem(ValueError):
    pass


def safe_id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise Problem("Invalid content ID.")
    return value


@contextmanager
def db():
    connection = sqlite3.connect(DATA / "paddock.sqlite3", timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize():
    for path in (DATA, STAGING, TRASH):
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
    with db() as connection:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS uploads (
                id TEXT PRIMARY KEY, username TEXT NOT NULL, filename TEXT NOT NULL,
                total INTEGER NOT NULL, offset INTEGER NOT NULL DEFAULT 0,
                replace_files INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'uploading',
                updated INTEGER NOT NULL, job TEXT
            );
            CREATE TABLE IF NOT EXISTS mods (
                kind TEXT NOT NULL, id TEXT NOT NULL, size INTEGER NOT NULL,
                uploader TEXT NOT NULL, added INTEGER NOT NULL, PRIMARY KEY (kind, id)
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
                username TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
                message TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS presets (
                username TEXT NOT NULL, name TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY (username, name)
            );
            CREATE TABLE IF NOT EXISTS upload_permissions (
                username TEXT PRIMARY KEY, allowed INTEGER NOT NULL
            );
        """)


def add_job(connection, kind, payload, username):
    identifier = secrets.token_hex(16)
    connection.execute(
        "INSERT INTO jobs (id, kind, payload, username, created) VALUES (?, ?, ?, ?, ?)",
        (identifier, kind, json.dumps(payload), username, int(time.time())),
    )
    return identifier


def enqueue_control(kind, payload, username):
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        pending = connection.execute(
            """SELECT 1 FROM jobs WHERE kind IN ('launch', 'start', 'stop')
               AND state IN ('queued', 'running')"""
        ).fetchone()
        if pending:
            raise Problem("A server change is already queued.")
        return add_job(connection, kind, payload, username)


def can_upload(account):
    if account["role"] == "owner":
        return True
    with db() as connection:
        row = connection.execute(
            "SELECT allowed FROM upload_permissions WHERE username = ?", (account["username"],),
        ).fetchone()
        return bool(row and row["allowed"])


def atomic_bytes(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def atomic_json(path, data):
    atomic_bytes(path, json.dumps(data).encode())


def read_metadata(path):
    try:
        if path.is_symlink() or path.stat().st_size > 128_000:
            return {}
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
        data = json.loads(raw, strict=False)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def label(value, fallback):
    return value[:120].strip() if isinstance(value, str) and value.strip() else fallback.replace("_", " ").strip().title()


def file_exists(path):
    return path.is_file() and not path.is_symlink()


def track_layouts(root):
    layouts = []
    if file_exists(root / "models.ini") and file_exists(root / "data/surfaces.ini"):
        layouts.append(("", read_metadata(root / "ui/ui_track.json")))
    for model in sorted(root.glob("models_*.ini")):
        layout = model.stem.removeprefix("models_")
        if ID.fullmatch(layout) and file_exists(model) and file_exists(root / layout / "data/surfaces.ini"):
            layouts.append((layout, read_metadata(root / "ui" / layout / "ui_track.json")))
    return layouts


def valid_car(root):
    return file_exists(root / "data.acd") or file_exists(root / "data/car.ini")


def capacity(metadata):
    try:
        slots = int(metadata.get("pitboxes", 0))
    except (ValueError, TypeError):
        return None
    return slots if 1 <= slots <= 100 else None


def media_file(kind, root):
    if kind == "tracks":
        options = [root / "ui/preview.png", root / "ui/outline.png", root / "preview.png", root / "outline.png"]
        options.extend(sorted((root / "ui").glob("*/preview.png"))[:25])
        options.extend(sorted((root / "ui").glob("*/outline.png"))[:25])
    else:
        options = sorted((root / "skins").glob("*/preview.jpg"))[:30]
        options.extend([root / "ui/preview.png", root / "ui/badge.png"])
    for option in options:
        try:
            if not option.resolve().is_relative_to(root.resolve()) or not file_exists(option):
                continue
            if not 1 <= option.stat().st_size <= 6_000_000:
                continue
            with option.open("rb") as file:
                magic = file.read(12)
            if magic.startswith(b"\x89PNG\r\n\x1a\n"):
                return option, "image/png"
            if magic.startswith(b"\xff\xd8\xff"):
                return option, "image/jpeg"
        except OSError:
            pass
    return None


def catalog():
    with db() as connection:
        installed = {(r["kind"], r["id"]): dict(r) for r in connection.execute("SELECT * FROM mods")}
    catalog_items = {}
    for kind in KINDS:
        entries = []
        for root in sorted((CONTENT / kind).glob("*")):
            if not ID.fullmatch(root.name) or root.is_symlink() or not root.is_dir():
                continue
            info = installed.get((kind, root.name))
            if kind == "cars":
                if not valid_car(root):
                    continue
                meta = read_metadata(root / "ui/ui_car.json")
                layouts = []
            else:
                choices = track_layouts(root)
                if not choices:
                    continue
                meta = choices[0][1]
                layouts = [
                    {"id": layout, "name": label(data.get("name"), layout or "Default"), "pitboxes": capacity(data)}
                    for layout, data in choices
                ]
            entries.append({
                "id": root.name, "name": label(meta.get("name"), root.name), "layouts": layouts,
                "image": f"/api/media/{kind}/{root.name}" if media_file(kind, root) else None,
                "upload": info,
            })
        catalog_items[kind] = sorted(entries, key=lambda item: item["name"].lower())
    return catalog_items


def storage(owner=False):
    disk = shutil.disk_usage(ROOT)
    with db() as connection:
        used = connection.execute("SELECT COALESCE(SUM(size),0) FROM mods").fetchone()[0]
        pending = connection.execute(
            "SELECT COALESCE(SUM(total),0) FROM uploads WHERE state IN ('uploading','queued','installing')",
        ).fetchone()[0]
    return {"used": used, "limit": QUOTA, "staged": pending, "free": disk.free if owner else None}


def upload_path(identifier):
    if not TOKEN.fullmatch(identifier):
        raise Problem("Upload unavailable.")
    return STAGING / f"{identifier}.zip"
