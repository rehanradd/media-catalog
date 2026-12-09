#!/usr/bin/env python3
"""Mover staging-file cleanup — keep the latest N staging DBs, delete older ones.

The mover (``autogrow_move.py``, run on the Mumbai VM) builds one staging
copy per run named ``launch-v3.autogrow-<stamp>.db`` in the data dir
(default ``/home/ubuntu/radd-stream-data``). Each staging copy is ~2.8 GB,
and at up to 4 runs/day the directory leaks ~11 GB/day unless old staging
files are removed. This module is the rotation: it keeps the latest
``--keep`` (default 2) staging DBs and deletes the rest.

Safety rules — all enforced in :func:`plan_cleanup`, before any delete:

  * Only files matching the mover staging pattern
    ``launch-v3.autogrow-*.db`` are ever candidates. Nothing else in the
    directory is touched: not the pool source (``launch-v2.adder-*.db``),
    not the rollback (``launch-v3.yearfold-*.db`` / ``launch-v3.pathc-*.db``),
    not gate backups (``gate-backup-*.db``), not the work DB (``autogrow.db``).
  * The LIVE database — the file the ``fast_fetch.db`` symlink points at —
    is never deleted, even if it is older than the keep window. (The live
    file is itself usually a ``launch-v3.autogrow-*.db`` file, so without
    this rule the rotation could delete the running database.)
  * A staging file modified within the last hour is never deleted — a mover
    run may still be building it. The active staging file is also always
    the newest, so the keep window protects it twice over.
  * Sidecar files (``-shm`` / ``-wal``) are removed only alongside their
    own ``.db`` file.
  * Dry-run is the default: without ``--apply`` the script only logs what
    it WOULD delete and deletes nothing. ``--apply`` performs the deletes.

Wiring (deploy-time, parent only): run after each mover run, or once a day,
from the live tree::

    python3 -S Fast_Fetch/cleanup_mover_staging.py --dry-run
    python3 -S Fast_Fetch/cleanup_mover_staging.py --apply

Read the dry-run log before the first apply. It is safe to run while a
mover run is active: the active staging file is the newest and recently
modified, so both guards keep it.

Stdlib only. No network, no DB access — it only lists and unlinks files.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

DEFAULT_DATA_DIR = "/home/ubuntu/radd-stream-data"
STAGING_PREFIX = "launch-v3.autogrow-"
STAGING_SUFFIX = ".db"
LIVE_SYMLINK_NAME = "fast_fetch.db"
# A staging file this fresh may still be written by a running mover.
MIN_AGE_SECONDS = 3600
DEFAULT_KEEP = 2


def is_staging_db(path: Path) -> bool:
    """True only for mover staging files: ``launch-v3.autogrow-*.db``."""
    name = path.name
    return (
        name.startswith(STAGING_PREFIX)
        and name.endswith(STAGING_SUFFIX)
        and len(name) > len(STAGING_PREFIX) + len(STAGING_SUFFIX)
    )


def resolve_live_db(data_dir: Path) -> Path | None:
    """Absolute path of the live DB, via the ``fast_fetch.db`` symlink.

    Returns None when the symlink is absent or broken — the caller then
    simply has no live file to protect.
    """
    link = data_dir / LIVE_SYMLINK_NAME
    try:
        if not link.is_symlink():
            return None
        target = link.resolve()
    except OSError:
        return None
    return target


def list_staging_dbs(data_dir: Path) -> list[Path]:
    """Staging DBs in the dir, newest first (mtime desc, name desc tiebreak)."""
    found = [
        p
        for p in data_dir.iterdir()
        if p.is_file() and is_staging_db(p)
    ]
    found.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return found


def plan_cleanup(
    data_dir: Path,
    keep: int = DEFAULT_KEEP,
    min_age_seconds: int = MIN_AGE_SECONDS,
    now: float | None = None,
) -> dict[str, list[Path]]:
    """Decide what to keep and what to delete. Deletes nothing.

    Returns ``{"kept": [...], "delete": [...], "skipped_live": [...],
    "skipped_recent": [...]}``. The live DB and recently-modified files
    are never in ``delete``, even when they fall outside the keep window.
    """
    if keep < 1:
        raise ValueError("keep must be >= 1")
    if not data_dir.is_dir():
        raise FileNotFoundError(f"data dir does not exist: {data_dir}")
    now = time.time() if now is None else now
    live = resolve_live_db(data_dir)
    staging = list_staging_dbs(data_dir)

    kept = list(staging[:keep])
    delete: list[Path] = []
    skipped_live: list[Path] = []
    skipped_recent: list[Path] = []
    for candidate in staging[keep:]:
        if live is not None and candidate.resolve() == live:
            skipped_live.append(candidate)
            kept.append(candidate)
            continue
        if now - candidate.stat().st_mtime < min_age_seconds:
            skipped_recent.append(candidate)
            kept.append(candidate)
            continue
        delete.append(candidate)
    # Keep the kept list newest-first for a stable log order.
    kept.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return {
        "kept": kept,
        "delete": delete,
        "skipped_live": skipped_live,
        "skipped_recent": skipped_recent,
    }


def sidecars(db_path: Path) -> list[Path]:
    """Existing ``-shm`` / ``-wal`` sidecars of a staging DB."""
    return [
        Path(str(db_path) + suffix)
        for suffix in ("-shm", "-wal")
        if Path(str(db_path) + suffix).is_file()
    ]


def run_cleanup(
    data_dir: Path,
    keep: int = DEFAULT_KEEP,
    apply: bool = False,
    min_age_seconds: int = MIN_AGE_SECONDS,
    log=print,
) -> dict[str, list[Path]]:
    """Plan, log, and (only with ``apply=True``) delete old staging DBs.

    Dry-run (default) logs ``would delete`` lines and deletes nothing.
    Returns the plan plus ``"deleted"`` (actually unlinked) or
    ``"would_delete"`` (dry-run) lists.
    """
    plan = plan_cleanup(data_dir, keep=keep, min_age_seconds=min_age_seconds)
    for path in plan["kept"]:
        log(f"keep: {path.name}")
    for path in plan["skipped_live"]:
        log(f"keep (live db, never deleted): {path.name}")
    for path in plan["skipped_recent"]:
        log(f"keep (modified within the last hour): {path.name}")
    deleted: list[Path] = []
    would_delete: list[Path] = []
    for path in plan["delete"]:
        targets = [path] + sidecars(path)
        if apply:
            for target in targets:
                target.unlink()
                log(f"deleted: {target.name}")
            deleted.append(path)
        else:
            for target in targets:
                log(f"would delete: {target.name}")
            would_delete.append(path)
    plan["deleted"] = deleted
    plan["would_delete"] = would_delete
    return plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rotate mover staging DBs: keep the latest N, delete older ones."
    )
    parser.add_argument(
        "--data-dir",
        default=DEFAULT_DATA_DIR,
        help=f"directory holding the staging DBs (default: {DEFAULT_DATA_DIR})",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=DEFAULT_KEEP,
        help="how many newest staging DBs to keep (default: 2, minimum: 1)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply",
        action="store_true",
        help="actually delete old staging DBs (default is dry-run: log only)",
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="log what would be deleted, delete nothing (this is the default)",
    )
    args = parser.parse_args(argv)
    if args.keep < 1:
        parser.error("--keep must be >= 1")
    data_dir = Path(args.data_dir)
    try:
        plan = run_cleanup(data_dir, keep=args.keep, apply=args.apply)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.apply:
        print(f"deleted {len(plan['deleted'])} staging DB(s), "
              f"kept {len(plan['kept'])}")
    else:
        print(f"dry-run: would delete {len(plan['would_delete'])} staging DB(s), "
              f"kept {len(plan['kept'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
