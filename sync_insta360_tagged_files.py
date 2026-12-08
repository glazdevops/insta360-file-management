#!/usr/bin/env python3
"""Dry-run or copy tagged Insta360 files from Camera01 to a backup directory."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

from copy_insta360_tags import (
    ATTR_NAME,
    ensure_macos,
    read_tags,
    resolve_target,
    write_tags,
)

RAW_VIDEO_EXTENSIONS = {".insv", ".lrv"}
PANORAMA_IMAGE_EXTENSIONS = {".insp"}
REGULAR_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic"}
MEDIA_EXTENSIONS = (
    RAW_VIDEO_EXTENSIONS
    | PANORAMA_IMAGE_EXTENSIONS
    | REGULAR_IMAGE_EXTENSIONS
    | {".mp4"}
)
MEDIA_PREFIXES = ("vid_", "img_")
INDEX_PROGRESS_INTERVAL = 100
SOURCE_PROGRESS_INTERVAL = 10
CONTENT_PROGRESS_INTERVAL = 64 * 1024 * 1024


def is_media_file(path: Path) -> bool:
    return (
        path.suffix.lower() in MEDIA_EXTENSIONS
        or path.name.lower().startswith(MEDIA_PREFIXES)
    )


def destination_category(path: Path) -> Path:
    suffix = path.suffix.lower()
    name = path.name.lower()
    if suffix == ".mp4":
        return Path("Insta360_Reframed") / "Videos"
    if suffix in REGULAR_IMAGE_EXTENSIONS:
        return Path("Insta360_Reframed") / "Photos"
    if suffix in RAW_VIDEO_EXTENSIONS or name.startswith("vid_"):
        return Path("Insta360_Raw") / "Videos"
    if suffix in PANORAMA_IMAGE_EXTENSIONS or name.startswith("img_"):
        return Path("Insta360_Raw") / "Photos"
    raise ValueError(f"Unable to determine destination category for {path}")


def files_equal(left: Path, right: Path) -> bool:
    total_size = left.stat().st_size
    print(f"Verifying {left.name} byte-for-byte (0 / {format_gb(total_size)})", flush=True)
    compared = 0
    next_progress = CONTENT_PROGRESS_INTERVAL
    progress_displayed = False
    with left.open("rb") as left_file, right.open("rb") as right_file:
        while True:
            left_chunk = left_file.read(8 * 1024 * 1024)
            right_chunk = right_file.read(8 * 1024 * 1024)
            if left_chunk != right_chunk:
                if progress_displayed:
                    print()
                print(f"Files differ: {left.name}")
                return False
            if not left_chunk:
                if progress_displayed:
                    print()
                print(f"Files are byte-identical: {left.name}")
                return True

            compared += len(left_chunk)
            if compared >= next_progress:
                print(
                    f"\rVerifying {left.name}: {format_gb(compared)} / "
                    f"{format_gb(total_size)}",
                    end="",
                    flush=True,
                )
                progress_displayed = True
                next_progress = compared + CONTENT_PROGRESS_INTERVAL


def available_space(path: Path) -> int:
    probe = path
    while not probe.exists():
        parent = probe.parent
        if parent == probe:
            raise FileNotFoundError(f"No existing filesystem ancestor for {path}")
        probe = parent
    return shutil.disk_usage(probe).free


def resolve_backup_path(path_value: str) -> Path:
    candidate = Path(path_value).expanduser()
    if candidate.exists():
        return candidate.resolve()

    if candidate.is_absolute() and candidate.parts[1:2] == ("Mini",):
        volume_root = Path("/Volumes/Mini")
        if not os.path.ismount(volume_root):
            raise SystemExit(
                f"Backup volume is not mounted at {volume_root}; "
                "check the backup volume name and mount point."
            )
        candidate = volume_root / candidate.relative_to("/Mini")

    candidate = candidate.resolve()
    if candidate.parts[:2] == ("/", "Volumes") and len(candidate.parts) > 2:
        volume_root = Path("/Volumes") / candidate.parts[2]
        if not os.path.ismount(volume_root):
            raise SystemExit(f"Backup volume is not mounted: {volume_root}")
    return candidate


def walk_files(root: Path) -> Iterator[Path]:
    def raise_walk_error(error: OSError) -> None:
        raise error

    for directory, _, filenames in os.walk(root, onerror=raise_walk_error):
        for filename in filenames:
            path = Path(directory) / filename
            if stat.S_ISREG(path.stat().st_mode):
                yield path


def index_backup_files(root: Path) -> dict[str, list[Path]]:
    files: dict[str, list[Path]] = {}
    try:
        root_mode = root.stat().st_mode
    except FileNotFoundError:
        return files
    if not stat.S_ISDIR(root_mode):
        raise NotADirectoryError(root)

    indexed = 0
    for path in walk_files(root):
        if not path.name.startswith("._"):
            files.setdefault(path.name.casefold(), []).append(path)
            indexed += 1
            if indexed % INDEX_PROGRESS_INTERVAL == 0:
                print(f"\rIndexed {indexed} backup files...", end="", flush=True)
    print(f"\rIndexed {indexed} backup files.")
    return files


def format_gb(size_bytes: int) -> str:
    return f"{size_bytes / 1_000_000_000:.3f} GB"


def format_duration(seconds: float) -> str:
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    remaining_seconds = seconds % 60
    return f"{hours:02}:{minutes:02}:{remaining_seconds:05.2f}"


def copy_finder_tags(source: Path, destination: Path, tags: list[str]) -> None:
    attributes = subprocess.run(
        ["xattr", str(source)], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    if ATTR_NAME not in attributes:
        write_tags(destination, tags)
        return

    tag_hex = subprocess.run(
        ["xattr", "-px", ATTR_NAME, str(source)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    tag_hex = "".join(tag_hex.split())
    bytes.fromhex(tag_hex)
    subprocess.run(
        ["xattr", "-wx", ATTR_NAME, tag_hex, str(destination)], check=True
    )


def run() -> int:
    parser = argparse.ArgumentParser(
        description="Copy tagged Insta360 media files into categorized backup folders."
    )
    parser.add_argument(
        "source",
        nargs="?",
        default="Untitled/DCIM/Camera01",
        help="Source directory (default: mounted Untitled/DCIM/Camera01)",
    )
    parser.add_argument(
        "destination",
        nargs="?",
        default="/Volumes/Mini/Insta360_Backup",
        help="Backup directory (default: /Volumes/Mini/Insta360_Backup)",
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Copy missing files; existing files are never overwritten.",
    )
    parser.add_argument(
        "--verify-content",
        action="store_true",
        help="Compare matching files byte-for-byte instead of using size and modification time.",
    )
    args = parser.parse_args()

    print(
        "Reading the source and backup filesystems to determine what needs to be "
        "synced. Tag checks and file comparisons may take time...",
        flush=True,
    )
    ensure_macos()

    source = resolve_target(args.source).resolve()
    destination = resolve_backup_path(args.destination)
    if not source.is_dir():
        raise SystemExit(f"Source directory not found: {source}")
    if destination.exists() and not destination.is_dir():
        raise SystemExit(f"Backup path is not a directory: {destination}")
    if source == destination:
        raise SystemExit("Source and backup directories must be different.")

    destination_is_inside_source = destination.is_relative_to(source)
    source_free_before = available_space(source)
    destination_free_before = available_space(destination)
    print("Indexing backup files recursively...", flush=True)
    backup_files = index_backup_files(destination)
    indexed_backup_count = sum(len(paths) for paths in backup_files.values())
    missing: list[tuple[Path, Path, list[str]]] = []
    identical = 0
    same_size_unverified = 0
    different = 0
    untagged = 0
    delete_tagged = 0
    untagged_bytes = 0
    delete_tagged_bytes = 0

    if not destination.exists():
        print("Backup directory does not exist yet; no existing files to index.")

    print("Enumerating source files recursively...", flush=True)
    source_files = []
    scanned_source_files = 0
    for source_file in walk_files(source):
        scanned_source_files += 1
        if scanned_source_files % INDEX_PROGRESS_INTERVAL == 0:
            print(
                f"\rScanned {scanned_source_files} source files...",
                end="",
                flush=True,
            )
        if (
            source_file.name.startswith("._")
            or not is_media_file(source_file)
        ):
            continue
        if (
            destination_is_inside_source
            and source_file.resolve().is_relative_to(destination)
        ):
            continue
        source_files.append(source_file)
    print(
        f"\rScanned {scanned_source_files} source files; "
        f"found {len(source_files)} supported media files."
    )

    print(f"Checking tags for {len(source_files)} source media files...", flush=True)
    for source_index, source_file in enumerate(source_files, start=1):
        if (
            source_index == 1
            or source_index % SOURCE_PROGRESS_INTERVAL == 0
            or source_index == len(source_files)
        ):
            print(
                f"\rChecking source files: {source_index}/{len(source_files)} "
                f"({source_file.name})",
                end="",
                flush=True,
            )
        tags = read_tags(source_file)
        if not tags:
            untagged += 1
            untagged_bytes += source_file.stat().st_size
            continue
        if any(tag.casefold() == "delete" for tag in tags):
            delete_tagged += 1
            delete_tagged_bytes += source_file.stat().st_size
            continue

        category_directory = destination / destination_category(source_file)
        target_file = category_directory / source_file.relative_to(source)
        source_size = source_file.stat().st_size
        same_name_files = backup_files.get(source_file.name.casefold(), [])
        same_size_files = [
            path for path in same_name_files if path.stat().st_size == source_size
        ]
        if args.verify_content:
            if any(files_equal(source_file, path) for path in same_size_files):
                identical += 1
                continue
        elif same_size_files:
            source_mtime = source_file.stat().st_mtime_ns
            if any(path.stat().st_mtime_ns == source_mtime for path in same_size_files):
                identical += 1
            else:
                same_size_unverified += 1
            continue

        if target_file.exists() and not target_file.is_file():
            raise SystemExit(f"Backup path exists but is not a file: {target_file}")
        elif target_file.is_file():
            different += 1
        else:
            missing.append((source_file, target_file, tags))
    if source_files:
        print()

    print(f"Source: {source}")
    print(f"Backup: {destination}")
    print(f"Backup files indexed recursively: {indexed_backup_count}")
    print(f"Mode: {'SYNC' if args.sync else 'DRY RUN'}")
    print(
        "Comparison mode: "
        + ("full byte-for-byte" if args.verify_content else "fast size/mtime")
    )
    print("Filesystem free space before sync:")
    print(f"  Source: {format_gb(source_free_before)}")
    print(f"  Backup: {format_gb(destination_free_before)}")
    required_bytes = sum(source_file.stat().st_size for source_file, _, _ in missing)
    print(f"Space required for files to sync: {format_gb(required_bytes)}")

    copied = 0
    if args.sync:
        total_to_copy = len(missing)
        for copy_index, (source_file, target_file, tags) in enumerate(
            missing, start=1
        ):
            print(
                f"Copying file {copy_index}/{total_to_copy}: "
                f"{source_file.name} -> {target_file}",
                flush=True,
            )
            target_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, target_file)
            try:
                copy_finder_tags(source_file, target_file, tags)
            except (OSError, subprocess.CalledProcessError, ValueError):
                target_file.unlink(missing_ok=True)
                raise
            copied += 1
            print(
                f"Finished file {copy_index}/{total_to_copy}: {source_file.name}",
                flush=True,
            )
        print(f"Copied with Finder tags: {copied}")
    else:
        print(f"Would sync (missing): {len(missing)}")

    if args.verify_content:
        print(f"Already present (byte-identical): {identical}")
    else:
        print(f"Already present (size and modification time match): {identical}")
        print(
            "Present (same filename and size; timestamp differs, not verified): "
            f"{same_size_unverified}"
        )
    print(f"Present but different (left unchanged): {different}")
    print(f"Not copied because untagged: {untagged}")
    print(f"Not copied because tagged 'delete': {delete_tagged}")
    print(f"Not copied for those tag reasons (total): {untagged + delete_tagged}")
    print("Potential space reclaimed by deleting source files (no files deleted):")
    print(f"  Untagged: {format_gb(untagged_bytes)}")
    print(f"  Tagged 'delete': {format_gb(delete_tagged_bytes)}")

    if args.sync:
        print("Filesystem free space after sync:")
        print(f"  Source: {format_gb(available_space(source))}")
        print(f"  Backup: {format_gb(available_space(destination))}")
    return 0


def main() -> int:
    started_at = time.perf_counter()
    try:
        return run()
    finally:
        elapsed = time.perf_counter() - started_at
        print(f"Total time: {format_duration(elapsed)} (HH:MM:SS)", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
