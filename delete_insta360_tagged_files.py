#!/usr/bin/env python3
"""Find Insta360 files tagged as "delete" and optionally remove them.

Default behavior is safe: it only reports matching files and shows what would be deleted.
Pass --apply to actually delete the files from the mounted SD card volume.

Recommended safe usage on macOS:
  1) Eject the SD card from the camera before unplugging the card reader.
  2) Use the mounted volume path such as /Volumes/Untitled/DCIM/Camera01.
  3) Dry-run first with this script.
  4) Only then run with --apply after verifying the file list.

This script intentionally only targets files with the Finder tag "delete".
It does not touch any non-tagged files.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

ATTR_NAME = "com.apple.metadata:_kMDItemUserTags"


def normalize_tag(value: object) -> str | None:
    if value is None:
        return None
    tag = str(value).replace("\x00", "").strip()
    if not tag:
        return None
    if "\n" in tag:
        first_line = tag.splitlines()[0].strip()
        if first_line:
            tag = first_line
    tag = re.sub(r"[^A-Za-z0-9 _\-]", "", tag).strip()
    return tag or None


def flatten_tag_values(value: object) -> list[str]:
    tags: list[str] = []
    if isinstance(value, list):
        for item in value:
            tags.extend(flatten_tag_values(item))
        return tags
    if isinstance(value, tuple):
        for item in value:
            tags.extend(flatten_tag_values(item))
        return tags
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and "tag" in key.lower():
                tags.extend(flatten_tag_values(item))
                return tags
        for item in value.values():
            tags.extend(flatten_tag_values(item))
        return tags
    normalized = normalize_tag(value)
    if normalized:
        tags.append(normalized)
    return tags


def parse_tag_list(raw_value: str) -> list[str]:
    text = raw_value.strip()
    if not text:
        return []

    if text.startswith("<?xml") or "<plist" in text:
        try:
            data = plistlib.loads(text.encode("utf-8"))
            return flatten_tag_values(data)
        except Exception:
            pass

    hex_clean = re.sub(r"\s+", "", text)
    if re.fullmatch(r"[0-9a-fA-F]+", hex_clean):
        try:
            data = plistlib.loads(bytes.fromhex(hex_clean))
            return flatten_tag_values(data)
        except Exception:
            pass

    matches = re.findall(r'"((?:[^"\\]|\\.)*)"', text)
    tags: list[str] = []
    seen: set[str] = set()
    for match in matches:
        tag = match.encode("utf-8").decode("unicode_escape")
        normalized = normalize_tag(tag)
        if normalized and normalized not in seen:
            seen.add(normalized)
            tags.append(normalized)
    return tags


def read_tags(path: Path) -> list[str]:
    for cmd in (["xattr", "-px", ATTR_NAME, str(path)], ["xattr", "-p", ATTR_NAME, str(path)]):
        result = subprocess.run(cmd, capture_output=True, check=False)
        if result.returncode != 0:
            continue
        raw = result.stdout + result.stderr
        if not raw:
            continue

        try:
            text_value = raw.decode("utf-8")
        except UnicodeDecodeError:
            text_value = ""

        if text_value.strip():
            tags = parse_tag_list(text_value)
            if tags:
                return tags

        try:
            plist_data = plistlib.loads(raw)
            tags = flatten_tag_values(plist_data)
            if tags:
                return tags
        except Exception:
            pass

    mdls_result = subprocess.run(
        ["mdls", "-raw", "-name", "kMDItemUserTags", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if mdls_result.returncode == 0:
        tags = parse_tag_list(mdls_result.stdout + mdls_result.stderr)
        if tags:
            return tags

    return []


def resolve_target(path_value: str) -> Path:
    candidate = Path(path_value)
    if candidate.exists():
        return candidate
    if not candidate.is_absolute():
        mounted = Path("/Volumes") / candidate
        if mounted.exists():
            return mounted
        if candidate.parts and candidate.parts[0] == "Untitled":
            alt = Path("/Volumes") / candidate.relative_to("Untitled")
            if alt.exists():
                return alt
    if candidate.is_absolute():
        return candidate
    fallback = Path("/Volumes/Untitled") / candidate
    if fallback.exists():
        return fallback
    return candidate


def is_delete_tag(tags: list[str]) -> bool:
    return "delete" in {t.lower() for t in tags}


def list_delete_tagged_files(root: Path) -> list[Path]:
    matches: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.name.startswith("._"):
            continue
        suffix = path.suffix.lower()
        if suffix not in {".lrv", ".insv", ".insp", ".jpg", ".jpeg", ".png", ".mp4", ".mov", ".heic"}:
            continue
        tags = read_tags(path)
        if is_delete_tag(tags):
            matches.append(path)
    return matches


def safe_delete_file(path: Path) -> None:
    if not path.exists():
        raise FileNotFoundError(f"Missing file: {path}")

    if not path.is_file():
        raise IsADirectoryError(f"Not a file: {path}")

    # Safety: refuse to delete from a non-removable filesystem / non-/Volumes path by default.
    try:
        resolved = path.resolve(strict=True)
    except Exception:
        resolved = path

    if "/Volumes/" not in str(resolved):
        raise PermissionError(f"Refusing to delete outside /Volumes: {resolved}")

    # Protect the filesystem root and ensure the file is a normal file before deletion.
    os.remove(path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Find files tagged 'delete' on an Insta360 SD card and optionally remove them.")
    parser.add_argument("path", nargs="?", default="Untitled/DCIM/Camera01", help="SD card root to scan, e.g. /Volumes/Untitled/DCIM/Camera01")
    parser.add_argument("--apply", action="store_true", help="Delete the files with the 'delete' tag instead of dry-running.")
    parser.add_argument("--debug", action="store_true", help="Print debug output while scanning.")
    args = parser.parse_args()

    if sys.platform != "darwin":
        raise SystemExit("This script is intended for macOS-only SD card tagging workflows.")

    target = resolve_target(args.path)
    if not target.exists():
        raise SystemExit(f"Folder not found: {target}. Use a directory such as /Volumes/Untitled/DCIM/Camera01")

    candidates = list_delete_tagged_files(target)
    if args.debug:
        print(f"Scanning {target} for files tagged 'delete'...")

    if not candidates:
        print(f"No files tagged 'delete' found under {target}")
        return 0

    print(f"Files tagged 'delete' ({len(candidates)}):")
    for path in candidates:
        print(f"  {path}")

    if not args.apply:
        print("Dry run only. No files deleted. Re-run with --apply to delete them.")
        return 0

    print("Deleting tagged files...")
    for path in candidates:
        if args.debug:
            print(f"Removing {path}")
        safe_delete_file(path)
        print(f"Deleted {path}")

    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
