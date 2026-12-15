import errno
import json
import os
import shutil
import stat
import tempfile
import time
import zipfile
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath

from core import (CONTENT, DATA, FLOOR, ID, KINDS, MAX_EXPANDED, QUOTA, ROOT, STAGING, TOKEN,
                  TRASH, Problem, atomic_json, db, file_exists, safe_id, track_layouts, upload_path, valid_car)

if os.name == "nt":
    import msvcrt
else:
    import fcntl

MAX_FILES = 20_000
ARCHIVE_TYPES = {
    ".acd", ".ai", ".dds", ".ini", ".json", ".kn5", ".lut", ".png", ".jpg", ".jpeg",
    ".bank", ".txt", ".md", ".rto", ".vao", ".csv", ".xml", ".ksanim", ".knh", ".tga", ".webp",
}
JOURNAL = DATA / "mod-transaction.json"


@contextmanager
def file_lock(path, message, shared=False):
    with path.open("a+b") as file:
        try:
            if os.name == "nt":
                # The Windows development server serializes readers as well.
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(file, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise Problem(message) from error
        yield


@contextmanager
def upload_lock(identifier):
    if not TOKEN.fullmatch(identifier):
        raise Problem("Upload unavailable.")
    with file_lock(STAGING / f"{identifier}.lock", "This upload is busy. Wait and retry."):
        yield


@contextmanager
def mod_lock(kind, identifier, shared=False):
    if kind not in KINDS:
        raise Problem("Unknown mod type.")
    safe_id(identifier)
    directory = DATA / "mod-locks"
    directory.mkdir(mode=0o700, exist_ok=True)
    with file_lock(directory / f"{kind}-{identifier}.lock",
                   "This mod is being downloaded or changed. Try again shortly.", shared):
        yield


@contextmanager
def mod_locks(items):
    with ExitStack() as locks:
        for kind, identifier in sorted(set(items)):
            locks.enter_context(mod_lock(kind, identifier))
        yield


def reserve_remaining(connection, except_id=None):
    return connection.execute(
        """SELECT COALESCE(SUM(total-offset), 0) FROM uploads
           WHERE state = 'uploading' AND (? IS NULL OR id != ?)""",
        (except_id, except_id),
    ).fetchone()[0]


def member_parts(item):
    if "\\" in item.filename or "\x00" in item.orig_filename or ":" in item.filename:
        raise Problem("Archive contains an unsafe path.")
    segments = item.filename.rstrip("/").split("/")
    if any(part in ("", ".", "..") or part.startswith(".") and part != ".DS_Store" for part in segments):
        raise Problem("Archive contains an unsafe path.")
    if len(segments) > 16 or any(len(part.encode()) > 240 for part in segments):
        raise Problem("Archive paths are too long.")
    mode = stat.S_IFMT(item.external_attr >> 16)
    if item.flag_bits & 1 or mode not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise Problem("Use an archive containing ordinary, unencrypted files.")
    return segments


def parse_members(archive):
    members = archive.infolist()
    if len(members) > MAX_FILES:
        raise Problem("Archive contains too many files.")
    files = []
    for item in members:
        parts = member_parts(item)
        if parts[0] == "__MACOSX" or parts[-1] in (".DS_Store", "Thumbs.db") or item.is_dir():
            continue
        files.append((item, parts))
    # Accept standard game folders, optionally inside one wrapper folder.
    structured = any(any(p in KINDS for p in parts[:3]) for _, parts in files)
    if not structured:
        roots = {parts[0] for _, parts in files if len(parts) >= 2}
        if len(roots) != 1:
            raise Problem("Put the mod under content/cars or content/tracks in the ZIP.")
        root = roots.pop()
        safe_id(root)
        car = any(parts[:2] == [root, "data.acd"] or parts[:3] == [root, "data", "car.ini"] for _, parts in files)
        track = any(len(parts) == 2 and parts[0] == root and parts[1].startswith("models")
                    and parts[1].endswith(".ini") for _, parts in files)
        if car == track:
            raise Problem("Could not identify this folder as a car or track.")
        files = [(item, ["cars" if car else "tracks", *parts]) for item, parts in files if parts[0] == root]

    mapped = []
    seen = set()
    total = 0
    for item, parts in files:
        if len(parts) == 1:
            if PurePosixPath(parts[0]).suffix.lower() not in (".txt", ".md"):
                raise Problem("Archive root contains a file outside a car or track folder.")
            continue
        kind_index = next((i for i, part in enumerate(parts[:3]) if part in KINDS), None)
        if kind_index is None or len(parts) <= kind_index + 2:
            raise Problem("Archive contains files outside car and track folders.")
        relative = parts[kind_index:]
        safe_id(relative[1])
        suffix = PurePosixPath(relative[-1]).suffix.lower()
        if suffix not in ARCHIVE_TYPES:
            raise Problem(f"Archive file type {suffix or '(none)'} is unsupported.")
        normalized = "/".join(relative).casefold()
        if normalized in seen:
            raise Problem("Archive contains duplicate filenames.")
        seen.add(normalized)
        total += item.file_size
        if total > MAX_EXPANDED:
            raise Problem("Expanded archive exceeds the 12 GiB limit.")
        mapped.append((item, relative))
    if not mapped:
        raise Problem("The archive contains no car or track.")
    return mapped, total


def extract(archive_path, destination, upload_id):
    with zipfile.ZipFile(archive_path) as archive:
        mapped, total = parse_members(archive)
        with db() as connection:
            reserved = reserve_remaining(connection, upload_id)
        if shutil.disk_usage(ROOT).free - reserved - FLOOR < total:
            raise Problem("The Dell does not have enough space to unpack this archive.")
        sizes = {}
        for item, relative in mapped:
            target = destination.joinpath(*relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            remaining = item.file_size
            with archive.open(item) as source, target.open("xb") as output:
                while chunk := source.read(1024 * 1024):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise Problem("Archive entry exceeded its declared size.")
                    output.write(chunk)
            if remaining:
                raise Problem("Archive entry was truncated.")
            key = tuple(relative[:2])
            sizes[key] = sizes.get(key, 0) + item.file_size
    for kind, identifier in sizes:
        folder = destination / kind / identifier
        if kind == "cars" and not valid_car(folder):
            raise Problem(f"{identifier} is missing Assetto Corsa car data.")
        if kind == "tracks" and not track_layouts(folder):
            raise Problem(f"{identifier} is missing validated track layout data.")
    return sizes


def active_content(controller, kind, identifier):
    if controller.process and controller.process.poll() is None:
        info = controller.probe()
        if info is None:
            return True
        if kind == "cars":
            return identifier in info.get("cars", [])
        track = info.get("track", "")
        return track == identifier or track.startswith(identifier + "-")
    return False


def original_record(connection, kind, identifier):
    row = connection.execute("SELECT * FROM mods WHERE kind=? AND id=?", (kind, identifier)).fetchone()
    return dict(row) if row else None


def recover_mods(*, locked=False):
    if not JOURNAL.exists():
        return
    journal = json.loads(JOURNAL.read_text())
    if journal.get("committed"):
        JOURNAL.unlink()
        return
    items = [] if locked else [(item["kind"], item["id"]) for item in journal["entries"]]
    with mod_locks(items):
        with db() as connection:
            for item in reversed(journal["entries"]):
                kind, identifier = item["kind"], item["id"]
                if kind not in KINDS:
                    raise Problem("Invalid mod recovery record.")
                target = CONTENT / kind / safe_id(identifier)
                backup = TRASH / safe_id(item["backup"])
                if backup.is_dir():
                    if target.is_dir() and not target.is_symlink():
                        shutil.rmtree(target)
                    backup.rename(target)
                elif not item["existed"] and target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target)
                connection.execute("DELETE FROM mods WHERE kind=? AND id=?", (kind, identifier))
                if item["original"]:
                    record = item["original"]
                    connection.execute(
                        "INSERT INTO mods(kind,id,size,uploader,added) VALUES(:kind,:id,:size,:uploader,:added)", record,
                    )
        JOURNAL.unlink()


def install_mods(controller, identifier, username):
    archive_path = upload_path(identifier)
    with upload_lock(identifier), db() as connection:
        upload = connection.execute(
            "SELECT * FROM uploads WHERE id=? AND username=? AND state='queued'", (identifier, username),
        ).fetchone()
        if not upload or not file_exists(archive_path) or archive_path.stat().st_size != upload["total"]:
            raise Problem("Upload unavailable or incomplete.")
        connection.execute("UPDATE uploads SET state='installing' WHERE id=?", (identifier,))

    with tempfile.TemporaryDirectory(dir=STAGING, prefix="extract-") as extracted:
        staging = Path(extracted)
        sizes = extract(archive_path, staging, identifier)
        with mod_locks(sizes):
            entries = []
            with db() as connection:
                used = connection.execute("SELECT COALESCE(SUM(size),0) FROM mods").fetchone()[0]
                for index, (kind, mod_id) in enumerate(sizes):
                    target = CONTENT / kind / mod_id
                    if target.is_symlink() or target.exists() and not target.is_dir():
                        raise Problem("An unsafe destination exists.")
                    existed = target.is_dir()
                    original = original_record(connection, kind, mod_id)
                    if existed and (not upload["replace_files"] or not original):
                        raise Problem(f"{mod_id} already exists. The owner can replace previously uploaded mods.")
                    if existed and active_content(controller, kind, mod_id):
                        raise Problem(f"{mod_id} is in the current session.")
                    used += sizes[(kind, mod_id)] - (original["size"] if original else 0)
                    entries.append({
                        "kind": kind, "id": mod_id, "backup": f"{identifier}-{index}",
                        "existed": existed, "original": original,
                    })
                if used > QUOTA:
                    raise Problem("Installing this archive would exceed the mod quota.")
            atomic_json(JOURNAL, {"entries": entries})
            try:
                for item in entries:
                    kind, mod_id = item["kind"], item["id"]
                    target = CONTENT / kind / mod_id
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if item["existed"]:
                        target.rename(TRASH / item["backup"])
                    (staging / kind / mod_id).rename(target)
                with db() as connection:
                    for (kind, mod_id), size in sizes.items():
                        connection.execute(
                            "INSERT OR REPLACE INTO mods(kind,id,size,uploader,added) VALUES(?,?,?,?,?)",
                            (kind, mod_id, size, username, int(time.time())),
                        )
                atomic_json(JOURNAL, {"committed": True})
            except Exception:
                recover_mods(locked=True)
                raise
            for item in entries:
                old = TRASH / item["backup"]
                if old.is_dir():
                    shutil.rmtree(old, ignore_errors=True)
            JOURNAL.unlink(missing_ok=True)
    archive_path.unlink(missing_ok=True)
    with db() as connection:
        connection.execute("UPDATE uploads SET state='done' WHERE id=?", (identifier,))
    return f"Installed {len(entries)} mod folder{'s' if len(entries) != 1 else ''}."


def remove_mod(controller, kind, identifier):
    if kind not in KINDS:
        raise Problem("Unknown mod type.")
    with mod_lock(kind, identifier):
        return _remove_mod(controller, kind, identifier)


def _remove_mod(controller, kind, identifier):
    target = CONTENT / kind / safe_id(identifier)
    with db() as connection:
        original = original_record(connection, kind, identifier)
    if not original or not target.is_dir() or target.is_symlink():
        raise Problem("This mod cannot be removed from the panel.")
    if active_content(controller, kind, identifier):
        raise Problem("This mod is in the current session.")
    backup = "removed-" + os.urandom(16).hex()
    item = {"kind": kind, "id": identifier, "backup": backup, "existed": True, "original": original}
    atomic_json(JOURNAL, {"entries": [item]})
    try:
        target.rename(TRASH / backup)
        with db() as connection:
            connection.execute("DELETE FROM mods WHERE kind=? AND id=?", (kind, identifier))
        atomic_json(JOURNAL, {"committed": True})
    except Exception:
        recover_mods(locked=True)
        raise
    shutil.rmtree(TRASH / backup, ignore_errors=True)
    JOURNAL.unlink(missing_ok=True)
    return "Mod removed."
