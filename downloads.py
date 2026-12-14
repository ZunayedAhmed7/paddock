import io
import os
import stat
import zipfile
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from fastapi.responses import StreamingResponse

from core import CONTENT, MAX_EXPANDED, Problem, db, safe_id, track_layouts, valid_car
from mods import ARCHIVE_TYPES, JOURNAL, MAX_FILES, member_parts, mod_lock, original_record


@dataclass(frozen=True)
class ArchiveFile:
    path: Path
    name: str
    snapshot: os.stat_result


def signature(snapshot):
    return snapshot.st_dev, snapshot.st_ino, snapshot.st_size, snapshot.st_mtime_ns


def archive_files(root):
    files = []
    size = 0
    resolved = root.resolve()

    def check(path, directory=False):
        info = path.lstat()
        if (path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(resolved)
                or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))):
            raise Problem("This mod contains an unsafe file or folder and cannot be downloaded.")
        return info

    def failed(_error):
        raise Problem("The mod files could not be read. Try again shortly.")

    try:
        for current, directories, names in os.walk(root, followlinks=False, onerror=failed):
            for name in sorted(directories):
                path = Path(current) / name
                check(path, directory=True)
                member_parts(zipfile.ZipInfo(path.relative_to(root).as_posix()))
            for name in sorted(names):
                path = Path(current) / name
                info = check(path)
                relative = path.relative_to(root).as_posix()
                member_parts(zipfile.ZipInfo(relative))
                if path.suffix.lower() not in ARCHIVE_TYPES:
                    raise Problem("This mod contains an unsupported file type and cannot be downloaded.")
                size += info.st_size
                if len(files) >= MAX_FILES or size > MAX_EXPANDED:
                    raise Problem("This mod exceeds the archive limits.")
                files.append(ArchiveFile(path, relative, info))
    except OSError as error:
        raise Problem("The mod files could not be read. Try again shortly.") from error
    if not files:
        raise FileNotFoundError("Uploaded mod unavailable.")
    return files


class ZipBuffer:
    def __init__(self):
        self.pending = deque()
        self.position = 0

    def write(self, data):
        if data:
            self.pending.append(bytes(data))
            self.position += len(data)
        return len(data)

    def tell(self):
        return self.position

    def seek(self, *_args):
        raise io.UnsupportedOperation("This ZIP is streamed.")

    def flush(self):
        pass

    def drain(self):
        while self.pending:
            yield self.pending.popleft()


def stream_archive(kind, identifier, files):
    output = ZipBuffer()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as archive:
        for entry in files:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            descriptor = os.open(entry.path, flags)
            with os.fdopen(descriptor, "rb") as source:
                if signature(os.fstat(source.fileno())) != signature(entry.snapshot):
                    raise Problem("This mod changed during the download. Try downloading it again.")
                with archive.open(f"content/{kind}/{identifier}/{entry.name}", "w", force_zip64=True) as target:
                    yield from output.drain()
                    remaining = entry.snapshot.st_size
                    while chunk := source.read(64 * 1024):
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise Problem("This mod changed during the download. Try downloading it again.")
                        target.write(chunk)
                        yield from output.drain()
                    if remaining or signature(os.fstat(source.fileno())) != signature(entry.snapshot):
                        raise Problem("This mod changed during the download. Try downloading it again.")
                yield from output.drain()
    yield from output.drain()


class ModDownloadResponse(StreamingResponse):
    def __init__(self, kind, identifier, files, lease):
        self.archive = stream_archive(kind, identifier, files)
        self.lease = lease
        super().__init__(self.archive, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{identifier}.zip"',
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        })

    def close(self):
        try:
            self.archive.close()
        finally:
            self.lease.close()

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.close()


def download_mod(kind, identifier):
    safe_id(identifier)
    with db() as connection:
        if not original_record(connection, kind, identifier):
            raise FileNotFoundError("Only uploaded mods can be downloaded here.")
    lease = ExitStack()
    try:
        lease.enter_context(mod_lock(kind, identifier, shared=True))
        if JOURNAL.exists():
            raise Problem("A mod update is in progress. Try again shortly.")
        with db() as connection:
            if not original_record(connection, kind, identifier):
                raise FileNotFoundError("Uploaded mod unavailable.")
        root = CONTENT / kind / identifier
        if (root.is_symlink() or root.is_junction() or not root.is_dir()
                or not root.resolve().is_relative_to(CONTENT.resolve())):
            raise FileNotFoundError("Uploaded mod unavailable.")
        if kind == "cars" and not valid_car(root) or kind == "tracks" and not track_layouts(root):
            raise FileNotFoundError("Uploaded mod unavailable.")
        return ModDownloadResponse(kind, identifier, archive_files(root), lease)
    except BaseException:
        lease.close()
        raise
