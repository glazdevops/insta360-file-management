# Insta360 File Management

Small macOS utilities for managing Finder tags on Insta360 files.

## Scripts

- `copy_insta360_tags.py` — copy Finder tags from matching `.lrv` files to `.insv` files.
  - typical workflow:
    1. view footage via low resolution video (.lrv), add appropriate tags for organization
    2. run `copy` to replicate those tags to the high-resolution .insv files
- `delete_insta360_tagged_files.py` — find files tagged `delete`.
- `sync_insta360_tagged_files.py` — back up tagged media while preserving Finder tags. By default, it scans `/Volumes/Untitled/DCIM/Camera01` and backs up to `/Volumes/Mini/Insta360_Backup`.

All commands default to a dry run. Add `--apply` to copy tags or delete files, or `--sync` to copy backup files:

```bash
python3 copy_insta360_tags.py --apply
python3 delete_insta360_tagged_files.py --apply
python3 sync_insta360_tagged_files.py --sync
```

The backup script uses a fast filename/size/modified-time check by default. Add `--verify-content` for slower, byte-for-byte comparison.
