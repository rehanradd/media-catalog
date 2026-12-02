"""Background backup job (Block 4) — the detached worker the panel
spawns for its two long-running backup triggers.

The panel NEVER runs a multi-GB .backup or a 35+ minute
integrity_check inside a web request: the service writes a job file
(``<base_dir>/backup_jobs/<job-id>.json`` + ``.log``), spawns this
script detached (own session, output to the job log), and the
operator re-checks the job file for queued/running/done/failed.
The script updates the job file atomically (temp file + os.replace)
and is the only writer of it after spawn.

Two kinds:
* ``integrity`` — PRAGMA integrity_check on the latest recorded
  backup, read-only. Reports ok / the first error lines. It NEVER
  writes a marker: an integrity pass alone is not the gate's
  verification (counts must match too).
* ``gate-backup`` — the gate's verification pipeline, in order:
  refuse if the sweep or an autocrawl merge is running (a backup
  taken mid-sweep thrashes); refuse if the disk cannot hold another
  full copy; sqlite3 .backup of the live database to a new
  timestamped file; counts of the backup compared with the live
  counts read just before the backup; full integrity_check on the
  backup; only when ALL of that passes, record the marker with
  AdminV2/tools/record_backup_verification.py (the same record()
  the gate calls — this script never writes a marker by hand, and
  a failed or mismatched backup leaves no marker behind).

Stdlib only. Run by the panel as:
    python3 -S tools/backup_job.py --kind gate-backup --store catalog \\
        --source /path/to/live.db --marker-dir /path/to/markers \\
        --job-file /path/to/job.json --log-file /path/to/job.log
Exit 0 = job done (or integrity finished with its result in the job
file); exit 2 = job refused/failed, reason in the job file and log.
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CATALOG_COUNT_TABLES = ("posts", "releases", "download_sources", "cat_links")
LEDGER_COUNT_TABLES = ("user_accounts", "payment_transactions")
# The backup needs its own full copy plus headroom; the integrity
# check needs no extra space.
BACKUP_DISK_MARGIN_BYTES = 2 * 1024 * 1024 * 1024
# pgrep patterns whose presence means "do not back up now".
SWEEP_PATTERNS = ("fast_probe.py", "merge_fleet.py")


def _utc_now():
    return datetime.now(timezone.utc)


def _stamp():
    return _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


class Job:
    """The job file + log the panel reads while this script runs."""

    def __init__(self, job_file, log_file):
        self.job_file = job_file
        self.log_file = log_file
        self.data = {}
        try:
            with open(job_file, "r", encoding="utf-8") as fh:
                self.data = json.load(fh)
        except (OSError, ValueError):
            self.data = {}

    def _write(self):
        tmp = self.job_file + ".tmp-%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, self.job_file)

    def log(self, line):
        text = "%s %s\n" % (_stamp(), line)
        try:
            with open(self.log_file, "a", encoding="utf-8") as fh:
                fh.write(text)
        except OSError:
            pass
        print(text, end="")

    def update(self, **fields):
        self.data.update(fields)
        self.data["updated_at"] = _stamp()
        self._write()

    def fail(self, reason, result=None):
        self.log("FAILED: %s" % reason)
        fields = {"status": "failed", "finished_at": _stamp(),
                  "detail": reason}
        if result is not None:
            fields["result"] = result
        self.update(**fields)
        return 2

    def done(self, detail, result=None):
        self.log("DONE: %s" % detail)
        fields = {"status": "done", "finished_at": _stamp(),
                  "detail": detail}
        if result is not None:
            fields["result"] = result
        self.update(**fields)
        return 0


def _read_counts(path, store):
    """Counts straight from a database file (read-only)."""
    tables = (CATALOG_COUNT_TABLES if store == "catalog"
              else LEDGER_COUNT_TABLES)
    conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True,
                           timeout=30.0)
    try:
        present = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [t for t in tables if t not in present]
        if missing:
            raise ValueError("not a %s database (missing tables: %s)"
                             % (store, ", ".join(missing)))
        counts = {}
        for table in tables:
            counts[table] = conn.execute(
                "SELECT COUNT(*) AS n FROM %s" % table).fetchone()[0]
        if store == "catalog":
            counts["page_count"] = conn.execute(
                "PRAGMA page_count").fetchone()[0]
        return counts
    finally:
        conn.close()


def _integrity_check(path, job):
    """Full PRAGMA integrity_check on a database file (read-only).

    Returns ("ok", None) or (first-error-line, all-lines). The check
    takes minutes on a 10 GB file; this script is detached, so the
    web request never waits for it.
    """
    conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True,
                           timeout=30.0)
    try:
        job.log("integrity_check started on %s" % path)
        rows = [r[0] for r in conn.execute("PRAGMA integrity_check")]
    finally:
        conn.close()
    if rows == ["ok"]:
        return "ok", None
    return rows[0] if rows else "integrity_check returned nothing", rows


def _writers_running():
    """Names of backup-forbidden writers currently running, or [].

    pgrep is the same probe the panel's sweep status uses; a missing
    pgrep fails closed (a backup must never start when the sweep
    state cannot be confirmed).
    """
    running = []
    for pattern in SWEEP_PATTERNS:
        try:
            proc = subprocess.run(["pgrep", "-f", pattern],
                                  capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return ["cannot confirm the sweep state (pgrep unavailable)"]
        if (proc.stdout or "").strip():
            running.append(pattern)
    return running


def _run_integrity(job, backup, store):
    if not backup or not os.path.isfile(backup):
        return job.fail("no backup file to check (none recorded for the "
                        "%s store yet — take a gate backup first)" % store)
    job.update(status="running", started_at=_stamp(),
               detail="integrity_check running on %s" % backup)
    job.log("integrity_check on %s (%s store)" % (backup, store))
    try:
        counts = _read_counts(backup, store)
    except (sqlite3.Error, ValueError, OSError) as exc:
        return job.fail("cannot read counts from the backup: %s" % exc)
    result, errors = _integrity_check(backup, job)
    if result != "ok":
        # The job ran; the BACKUP failed the check — that is a
        # failed verification, not a crashed job, and no marker is
        # ever written for it.
        return job.fail(
            "integrity_check FAILED on %s: %s"
            % (os.path.basename(backup), result),
            result={"integrity": result, "counts": counts,
                    "errors": (errors or [])[:5],
                    "note": "no marker written — a failed backup is "
                            "never recorded as verified"})
    return job.done(
        "integrity_check ok on %s" % os.path.basename(backup),
        result={"integrity": "ok", "counts": counts,
                "note": "integrity alone does not refresh the "
                        "verification marker — the gate backup also "
                        "compares counts with the live database"})


def _run_gate_backup(job, store, source, marker_dir):
    if not source or not os.path.exists(source):
        return job.fail("live %s database does not exist: %s"
                        % (store, source))
    if not marker_dir or not os.path.isdir(marker_dir):
        return job.fail("backup marker directory does not exist: %s "
                        "(set RADD_BACKUP_MARKER_DIR)" % marker_dir)
    running = _writers_running()
    if running:
        return job.fail("refused: %s still running — stop the sweep "
                        "(and wait for any autocrawl merge) before "
                        "taking a gate backup, or the backup thrashes"
                        % ", ".join(running))
    try:
        live_bytes = os.path.getsize(source)
    except OSError as exc:
        return job.fail("cannot size the live database: %s" % exc)
    try:
        free = shutil.disk_usage(marker_dir).free
    except OSError as exc:
        return job.fail("cannot read free disk space: %s" % exc)
    if free < live_bytes + BACKUP_DISK_MARGIN_BYTES:
        return job.fail("refused: only %d GB free, but a %s backup "
                        "needs about %d GB plus headroom"
                        % (free // (1024 ** 3), store,
                           (live_bytes + BACKUP_DISK_MARGIN_BYTES)
                           // (1024 ** 3)))
    job.update(status="running", started_at=_stamp(),
               detail="gate backup of the %s store running" % store)
    try:
        live_counts = _read_counts(source, store)
    except (sqlite3.Error, ValueError, OSError) as exc:
        return job.fail("cannot read live %s counts: %s" % (store, exc))
    stamp = _utc_now().strftime("%Y%m%d-%H%M%S")
    name = "gate-backup-%s-panel-%s.db" % (stamp, store)
    backup_path = os.path.join(marker_dir, name)
    job.log("backing up %s (%d bytes) to %s"
            % (source, live_bytes, backup_path))
    src = sqlite3.connect("file:%s?mode=ro" % source, uri=True,
                          timeout=30.0)
    dst = sqlite3.connect(backup_path, timeout=30.0)
    try:
        def _progress(status, remaining, total):
            if total and remaining % max(1, total // 20) == 0:
                job.update(detail="gate backup %d%% copied"
                           % (100 * (total - remaining) // total))
        src.backup(dst, pages=100, progress=_progress)
        dst.commit()
    except sqlite3.Error as exc:
        try:
            os.unlink(backup_path)
        except OSError:
            pass
        return job.fail("backup copy failed: %s" % exc)
    finally:
        dst.close()
        src.close()
    job.log("backup copied; comparing counts with the live database")
    try:
        backup_counts = _read_counts(backup_path, store)
    except (sqlite3.Error, ValueError, OSError) as exc:
        return job.fail("cannot read counts from the new backup: %s"
                        % exc)
    if backup_counts != live_counts:
        return job.fail("counts mismatch — backup %s vs live %s; "
                        "no marker written"
                        % (backup_counts, live_counts))
    result, errors = _integrity_check(backup_path, job)
    if result != "ok":
        return job.fail("integrity_check FAILED on the new backup: %s; "
                        "no marker written" % result)
    # Full gate verification passed: record the marker with the same
    # tool the gate calls (never hand-written here).
    try:
        import record_backup_verification as recorder
    except ImportError as exc:
        return job.fail("cannot load the record tool: %s — the backup "
                        "is verified but no marker was written" % exc)
    try:
        marker_path, _marker = recorder.record(
            backup_path, store, source, "ok", True, "panel-gate-backup",
            marker_dir=marker_dir)
    except ValueError as exc:
        return job.fail("backup verified but the marker was refused: "
                        "%s" % exc)
    return job.done(
        "gate backup verified and recorded: %s"
        % os.path.basename(marker_path),
        result={"integrity": "ok", "counts": backup_counts,
                "backup": os.path.basename(backup_path),
                "marker": os.path.basename(marker_path)})


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Background backup job for the admin panel "
                    "(spawned detached; see the module docstring).")
    parser.add_argument("--kind", required=True,
                        choices=("integrity", "gate-backup"))
    parser.add_argument("--store", required=True,
                        choices=("catalog", "ledger"))
    parser.add_argument("--backup", default=None,
                        help="backup file for --kind integrity")
    parser.add_argument("--source", default=None,
                        help="live database file for --kind gate-backup")
    parser.add_argument("--marker-dir", default=None)
    parser.add_argument("--job-file", required=True)
    parser.add_argument("--log-file", required=True)
    args = parser.parse_args(argv)
    job = Job(args.job_file, args.log_file)
    job.log("job started: %s for the %s store" % (args.kind, args.store))
    if args.kind == "integrity":
        return _run_integrity(job, args.backup, args.store)
    return _run_gate_backup(job, args.store, args.source, args.marker_dir)


if __name__ == "__main__":
    raise SystemExit(main())
