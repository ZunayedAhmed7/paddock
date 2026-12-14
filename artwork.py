"""Transfer previews and UI metadata from a full Assetto Corsa installation."""

import argparse
import os
import shutil
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from core import (CONTENT, DATA, ID, IMAGE_EXTENSIONS, KINDS, MAX_EXPANDED, Problem, db,
                  media_file, read_metadata, track_layouts, valid_car)
from mods import MAX_FILES, member_parts


IMAGE_SUFFIX = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
LABEL_FILE = {"cars": "ui_car.json", "tracks": "ui_track.json"}
MEDIA_NAMES = {"cars": ("preview", "badge"), "tracks": ("preview", "outline", "badge")}
VALLELUNGA_LAYOUTS = {"club_circuit": "club", "classic_circuit": "classic"}


def content_directory(path):
    for candidate in (path / "content", path):
        if all((candidate / kind).is_dir() for kind in KINDS):
            return candidate.resolve()
    raise Problem("Choose the Assetto Corsa folder that contains content/cars and content/tracks.")


def ui_files(kind, folder, layout=None):
    relative = Path(kind) / folder.name / "ui"
    if layout:
        relative /= layout
    metadata = folder / "ui" / (layout or "") / LABEL_FILE[kind]
    if metadata.resolve().is_relative_to(folder.resolve()) and read_metadata(metadata):
        yield relative / metadata.name, metadata
    for asset in MEDIA_NAMES[kind]:
        found = media_file(kind, folder, asset, layout)
        if found is not None:
            filename = asset + IMAGE_SUFFIX[found[1]]
            yield relative / filename, found[0]


def export_artwork(source, output):
    content = content_directory(source)
    count = 0
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as pack:
        for kind in KINDS:
            for folder in sorted((content / kind).iterdir()):
                if not folder.is_dir() or folder.is_symlink() or not ID.fullmatch(folder.name):
                    continue
                layouts = [None] if kind == "cars" and valid_car(folder) else []
                if kind == "tracks":
                    installed = track_layouts(folder)
                    if installed:
                        layouts = ["", *(identifier for identifier, _ in installed if identifier)]
                for layout in layouts:
                    for path, original in ui_files(kind, folder, layout):
                        pack.write(original, path.as_posix())
                        count += 1
    return count


def artwork_members(pack):
    items = pack.infolist()
    if len(items) > MAX_FILES or sum(item.file_size for item in items) > MAX_EXPANDED:
        raise Problem("Artwork archive is too large.")
    seen = set()
    for item in items:
        parts = member_parts(item)
        if item.is_dir():
            continue
        if len(parts) not in (4, 5) or parts[0] not in KINDS or parts[2] != "ui":
            raise Problem("Artwork archives must contain car or track UI files only.")
        kind, identifier, _, *rest = parts
        filename = rest[-1]
        layout = rest[0] if len(rest) == 2 else ""
        stem, extension = os.path.splitext(filename)
        metadata = filename == LABEL_FILE[kind]
        if (not ID.fullmatch(identifier) or layout and (kind != "tracks" or not ID.fullmatch(layout))
                or not (metadata or stem in MEDIA_NAMES[kind] and extension in IMAGE_EXTENSIONS)
                or not 1 <= item.file_size <= (128_000 if metadata else 6_000_000)
                or item.filename in seen):
            raise Problem("Artwork archive contains an unsupported, oversized, or duplicate file.")
        seen.add(item.filename)
        yield item, kind, identifier, layout, filename


def installed_stock(content, uploaded):
    for kind in KINDS:
        for folder in (content / kind).iterdir():
            if not folder.is_dir() or folder.is_symlink() or (kind, folder.name) in uploaded:
                continue
            if kind == "cars" and valid_car(folder):
                yield (kind, folder.name), {""}
            elif kind == "tracks" and (layouts := track_layouts(folder)):
                yield (kind, folder.name), {"", *(identifier for identifier, _ in layouts)}


def add_missing_file(target, data):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=target.parent, delete=False)
    temporary_path = Path(temporary.name)
    try:
        with temporary:
            temporary.write(data)
        os.link(temporary_path, target)
    except FileExistsError:
        return False
    finally:
        temporary_path.unlink(missing_ok=True)
    return True


def install_artwork(source, content=CONTENT):
    content = content_directory(content)
    with db() as connection:
        uploaded = {(row["kind"], row["id"]) for row in connection.execute("SELECT kind,id FROM mods")}
    stock = dict(installed_stock(content, uploaded))
    counts = {"added": 0, "existing": 0, "unmatched": 0}
    with ZipFile(source) as pack:
        pending = {}
        for item, kind, identifier, layout, filename in artwork_members(pack):
            layouts = stock.get((kind, identifier), set())
            if layout not in layouts and kind == "tracks" and identifier == "ks_vallelunga":
                layout = VALLELUNGA_LAYOUTS.get(layout, layout)
            if layout not in layouts:
                counts["unmatched"] += 1
                continue
            target = content / kind / identifier / "ui" / layout / filename
            if target.resolve() != target:
                raise Problem("The destination UI path must stay inside its installed content folder.")
            if target.exists():
                counts["existing"] += 1
                continue
            if target in pending:
                raise Problem("The artwork archive maps multiple files to the same UI path.")
            pending[target] = item
        if sum(item.file_size for item in pending.values()) > shutil.disk_usage(content).free:
            raise Problem("The Dell does not have enough space for this artwork.")
        for target, item in pending.items():
            added = add_missing_file(target, pack.read(item))
            counts["added" if added else "existing"] += 1
    return counts


def import_command(filename):
    try:
        with ExitStack() as files:
            source = sys.stdin.buffer if filename == "-" else filename
            if filename == "-" and not source.seekable():
                temporary = files.enter_context(TemporaryFile(dir=DATA))
                while chunk := source.read(1024 * 1024):
                    if temporary.tell() + len(chunk) > MAX_EXPANDED:
                        raise Problem("Artwork archive is too large.")
                    temporary.write(chunk)
                temporary.seek(0)
                source = temporary
            result = install_artwork(source)
    except BadZipFile as error:
        raise Problem("Choose a ZIP created by artwork.py.") from error
    print(f"Added {result['added']} UI files. Kept {result['existing']} existing files. "
          f"Skipped {result['unmatched']} files without a matching stock car, track, or layout.")


def main():
    parser = argparse.ArgumentParser(description="Export artwork from the Assetto Corsa game installation.")
    parser.add_argument("source", type=Path, help="The full Assetto Corsa Steam game folder.")
    parser.add_argument("output", type=Path, help="Path for the new artwork ZIP.")
    args = parser.parse_args()
    try:
        count = export_artwork(args.source, args.output)
    except (OSError, Problem) as error:
        parser.exit(1, f"{error}\n")
    print(f"Exported {count} UI files to {args.output}.")


if __name__ == "__main__":
    main()
