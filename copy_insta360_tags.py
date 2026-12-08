#!/usr/bin/env python3
"""Copy Finder tags from Insta360 .lrv files to matching .insv files.

Usage:
    python3 copy_insta360_tags.py [--apply] [path-to-DCIM/Camera01]

Defaults to a dry run, so the script reports what would be copied without modifying files.
Use --apply to actually write the tags to the matching .insv files.
"""

from __future__ import annotations

import argparse
import plistlib
import re
import subprocess
import sys
from pathlib import Path

ATTR_NAME = "com.apple.metadata:_kMDItemUserTags"


def log_debug(enabled: bool, message: str) -> None:
    if enabled:
        print(f"[debug] {message}", file=sys.stderr)


def ensure_macos() -> None:
    if sys.platform != "darwin":
        raise SystemExit("This script is intended for macOS only.")

    for cmd in ("mdls", "xattr"):
        if subprocess.run(["which", cmd], capture_output=True, text=True).returncode != 0:
            raise SystemExit(f"Required command not found: {cmd}")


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

    # Some macOS tag payloads include a binary-plist footer/marker after the actual tag text.
    tag = re.sub(r"[^A-Za-z0-9 _\-]", "", tag).strip()
    if not tag:
        return None
    return tag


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
        except Exception:
            return []
        return flatten_tag_values(data)

    hex_clean = re.sub(r"\s+", "", text)
    if re.fullmatch(r"[0-9a-fA-F]+", hex_clean):
        try:
            plist_bytes = bytes.fromhex(hex_clean)
            data = plistlib.loads(plist_bytes)
            return flatten_tag_values(data)
        except Exception:
            pass

    if re.fullmatch(r"([0-9a-fA-F]{2})+", text):
        try:
            plist_bytes = bytes.fromhex(text)
            data = plistlib.loads(plist_bytes)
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


def read_tags(path: Path, debug: bool = False) -> list[str]:
    for cmd in (["xattr", "-px", ATTR_NAME, str(path)], ["xattr", "-p", ATTR_NAME, str(path)]):
        xattr_result = subprocess.run(cmd, capture_output=True, check=False)
        if xattr_result.returncode != 0:
            continue

        raw_data = xattr_result.stdout + xattr_result.stderr
        if not raw_data:
            continue

        try:
            text_value = raw_data.decode("utf-8")
        except UnicodeDecodeError:
            text_value = ""

        if text_value.strip():
            tags = parse_tag_list(text_value)
            if tags:
                log_debug(debug, f"{path.name}: read tags via xattr -> {tags}")
                return tags

        try:
            plist_data = plistlib.loads(raw_data)
            tags = flatten_tag_values(plist_data)
            if tags:
                log_debug(debug, f"{path.name}: read binary plist tags via xattr -> {tags}")
                return tags
        except Exception:
            pass

        if len(raw_data) > 0 and raw_data[:8] == b"bplist00":
            try:
                hex_text = raw_data.hex()
                plist_data = plistlib.loads(bytes.fromhex(hex_text))
                tags = flatten_tag_values(plist_data)
                if tags:
                    log_debug(debug, f"{path.name}: read hex-decoded plist tags via xattr -> {tags}")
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
            log_debug(debug, f"{path.name}: read tags via mdls -> {tags}")
            return tags

    log_debug(debug, f"{path.name}: no tags found in xattr/mdls")
    return []


def write_tags(path: Path, tags: list[str]) -> None:
    if not tags:
        return

    plist_bytes = plistlib.dumps(tags, fmt=plistlib.FMT_XML)
    plist_value = plist_bytes.decode("utf-8")
    subprocess.run(["xattr", "-w", ATTR_NAME, plist_value, str(path)], check=True)


def file_match_key(path: Path) -> str:
    stem = path.stem.lower()
    match = re.search(r"(\d{8}_\d{6})(?:_\d{2})_(\d{3})$", stem)
    if match:
        return f"{match.group(1)}_{match.group(2)}"
    return stem


def find_matching_insv(lrv_path: Path) -> Path | None:
    wanted = file_match_key(lrv_path)
    candidates = [
        p for p in lrv_path.parent.iterdir()
        if p.is_file()
        and not p.name.startswith("._")
        and p.suffix.lower() == ".insv"
        and file_match_key(p) == wanted
    ]

    if not candidates:
        return None
    return sorted(candidates)[0]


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


def main() -> int:
    parser = argparse.ArgumentParser(description="Copy Finder tags from Insta360 .lrv files to matching .insv files.")
    parser.add_argument("path", nargs="?", default="Untitled/DCIM/Camera01", help="Root folder to scan; accepts a mounted SD card name like Untitled or an explicit path")
    parser.add_argument("--apply", action="store_true", help="Actually write the copied tags to the matching .insv files. Default is dry run.")
    parser.add_argument("--debug", action="store_true", help="Print progress and file-by-file tag inspection while scanning.")
    args = parser.parse_args()

    ensure_macos()

    target = resolve_target(args.path)
    if not target.exists():
        raise SystemExit(f"Folder not found: {target}. If your card is mounted as a volume, try /Volumes/Untitled/DCIM/Camera01 or the actual mounted name.")

    print(f"Scanning {target} (dry run: {not args.apply})")
    if args.debug:
        print("[debug] verbose mode enabled")

    mode = "APPLY" if args.apply else "DRY RUN"
    matches = 0
    skipped = 0
    seen_lrv = 0

    for lrv_path in sorted(target.rglob("*")):
        if (
            not lrv_path.is_file()
            or lrv_path.name.startswith("._")
            or lrv_path.suffix.lower() != ".lrv"
        ):
            continue

        seen_lrv += 1
        log_debug(args.debug, f"Checking {lrv_path}")

        tags = read_tags(lrv_path, debug=args.debug)
        if not tags:
            log_debug(args.debug, f"No tags found on {lrv_path.name}")
            skipped += 1
            continue

        insv_path = find_matching_insv(lrv_path)
        if insv_path is None:
            print(f"Skipping {lrv_path.name}: no matching .insv found")
            log_debug(args.debug, f"Matched .insv not found for {lrv_path.name}")
            skipped += 1
            continue

        print(f"Found {lrv_path.name} with tags {tags} -> {insv_path}")
        if args.apply:
            write_tags(insv_path, tags)
            print(f"Copied {tags} -> {insv_path}")
        else:
            print(f"Would copy {tags} -> {insv_path}")
        matches += 1

    action_word = "Updated" if args.apply else "Would update"
    print(f"Done. {action_word} {matches} .insv files in {mode} mode. Saw {seen_lrv} .lrv files. Skipped {skipped} files without tags or with no matching .insv.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
