#!/usr/bin/env python3 -S
"""G2 backup spike — manual freeze + checkpoint + stream. Stdlib only.

Modes:
  probe-compress <file> [--sample-mb N]   Leg 1: compress to /dev/null, measure.
  abort-demo                               Hold a read snapshot, checkpoint -> busy=1,
                                           release, checkpoint -> busy=0. (G2.2 evidence.)
  freeze-stream                            Full freeze + checkpoint + stream to stdout.
                                           Logs go to /tmp/g2-spike.log and stderr ONLY;
                                           stdout is the binary gzip stream. Never print
                                           anything else to stdout in this mode.

Runbook: Fast_Fetch/g2_runbook_manual_freeze.md (repo; deployed to
/opt/radd-stream/Fast_Fetch/ on the VM). Daily-backup tool: this script is
the VM-side half of the daily G2 backup (freeze + checkpoint + stream);
Fast_Fetch/g2_split.py is the off-box half, Fast_Fetch/g2_drill.py is the
restore drill, Fast_Fetch/g2_daily_backup.py drives the whole pipeline.
Time-box: 6h wall-clock from freeze to report (01:12-07:12 PKT 6 Dec 2026).
"""
import argparse
import fcntl
import hashlib
import json
import os
import resource
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import zlib

DB = "/home/ubuntu/radd-stream-data/merged_catalog_20261025.db"
LOG = "/tmp/g2-spike.log"
STOP_FILE = "/tmp/fast-probe-sweep.stop"
FLOCK_FILE = "/tmp/radd-spike-freeze.lock"
API_POSTS = "http://127.0.0.1:8080/api/v1/posts"
CHUNK = 1024 * 1024  # 1 MiB reads
WRITER_PATTERNS = [
    "[f]ast_probe", "[l]ink_state_runner", "[m]erge_fleet", "[m]erge_catalogs",
    "[a]uto_crawl", "[p]refetch_worker", "[i]mport_", "[c]atalog_v2.py",
    "[m]erge_site_db", "[f]ast_fetch.py sync",
]

_log_fh = None


def log(msg, **kw):
    rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
           "pkt": time.strftime("%H:%M:%S PKT", time.localtime()),
           "msg": msg}
    rec.update(kw)
    line = json.dumps(rec)
    global _log_fh
    if _log_fh is None:
        _log_fh = open(LOG, "a", buffering=1)
    _log_fh.write(line + "\n")
    print(line, file=sys.stderr)


def sh(cmd, check=False):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=120)
    if check and r.returncode != 0:
        raise RuntimeError(f"cmd failed ({r.returncode}): {cmd}\n{r.stdout}\n{r.stderr}")
    return r


def pgrep_writers():
    pat = "|".join(WRITER_PATTERNS)
    r = sh(f"pgrep -af '{pat}'")
    out = []
    for line in r.stdout.splitlines():
        # drop our own ssh / shell wrappers that merely mention the pattern
        if "g2-spike.py" in line or "pgrep -af" in line:
            continue
        # drop kernel threads: pgrep lists them as "[kworker/...]" etc.
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[1].startswith("["):
            continue
        out.append(line)
    return out


def disk_free_gb(path="/"):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize / (1024 ** 3)


def api_ok():
    try:
        with urllib.request.urlopen(API_POSTS, timeout=10) as resp:
            return resp.status
    except Exception as e:  # noqa: BLE001 - record, don't crash
        return f"ERR {e}"


def wal_size():
    try:
        return os.path.getsize(DB + "-wal")
    except FileNotFoundError:
        return 0


def db_stat():
    st = os.stat(DB)
    return {"size": st.st_size, "mtime": st.st_mtime}


def manifest_counts():
    uri = "file:" + DB + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        cur = conn.cursor()
        page_count = cur.execute("PRAGMA page_count").fetchone()[0]
        counts = {}
        for tbl in ("posts", "download_sources", "cat_links", "cat_works",
                    "resolved_cache", "cat_releases"):
            try:
                counts[tbl] = cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            except sqlite3.Error as e:
                counts[tbl] = f"ERR {e}"
        return {"page_count": page_count, "counts": counts}
    finally:
        conn.close()


def checkpoint_once():
    """Returns (busy, log_frames, checkpointed_frames)."""
    conn = sqlite3.connect(DB, timeout=5)
    try:
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return int(row[0]), int(row[1]), int(row[2])
    finally:
        conn.close()


def cmd_probe_compress(args):
    path = args.file
    size = os.path.getsize(path)
    log("probe-compress start", file=path, size=size)
    try:
        os.nice(10)
    except OSError:
        pass
    # Full file at level 6 -> /dev/null
    for level in (6,):
        t0 = time.time()
        sha = hashlib.sha256()
        comp = zlib.compressobj(level, zlib.DEFLATED, 31)
        total_in = total_out = 0
        with open(path, "rb") as fh:
            fd = fh.fileno()
            while True:
                data = fh.read(CHUNK)
                if not data:
                    break
                total_in += len(data)
                out = comp.compress(data)
                if out:
                    sha.update(out)
                    total_out += len(out)
                # don't flush the cache we depend on for the safety lookup
                try:
                    os.posix_fadvise(fd, total_in - len(data), len(data),
                                     os.POSIX_FADV_DONTNEED)
                except (AttributeError, OSError):
                    pass
        tail = comp.flush()
        sha.update(tail)
        total_out += len(tail)
        dt = time.time() - t0
        ru = resource.getrusage(resource.RUSAGE_SELF)
        log("probe-compress done", level=level, in_bytes=total_in, out_bytes=total_out,
            ratio=round(total_out / total_in, 4), seconds=round(dt, 1),
            mb_per_s=round(total_in / dt / 1e6, 1), sha256=sha.hexdigest(),
            peak_rss_mb=round(ru.ru_maxrss / 1024, 1), disk_free_gb=round(disk_free_gb(), 2))
    # Level samples on the first N MiB (speed/ratio tradeoff)
    sample_mb = args.sample_mb
    for level in (1, 6, 9):
        with open(path, "rb") as fh:
            sample = fh.read(sample_mb * 1024 * 1024)
        t0 = time.time()
        out = zlib.compress(sample, level, wbits=31)
        dt = time.time() - t0
        log("probe-compress sample", level=level, sample_mb=sample_mb,
            out_bytes=len(out), ratio=round(len(out) / len(sample), 4),
            seconds=round(dt, 2), mb_per_s=round(len(sample) / dt / 1e6, 1))


def cmd_abort_demo(args):
    log("abort-demo start: waiting for WAL frames, then holding a read snapshot")
    # A TRUNCATE checkpoint only contends when WAL frames exist: with an empty
    # WAL it returns busy=0 even with a reader holding a snapshot. So wait
    # until the sweep has written frames (poll up to 300 s), then hold the
    # snapshot and checkpoint -> busy=1 is expected.
    waited = 0
    while wal_size() == 0 and waited < 300:
        time.sleep(5)
        waited += 5
    log("abort-demo WAL present", wal_size=wal_size(), waited_s=waited)
    if wal_size() == 0:
        log("abort-demo INCONCLUSIVE: WAL stayed 0 for 300 s (no frames to contend over)")
        return
    holder = sqlite3.connect(DB, timeout=5)
    try:
        holder.execute("BEGIN")
        holder.execute("SELECT COUNT(*) FROM download_sources").fetchone()
        busy, frames, ckpt = checkpoint_once()
        log("abort-demo checkpoint with snapshot held", busy=busy, log_frames=frames,
            checkpointed=ckpt, wal_size=wal_size(),
            expected="busy=1 -> abort path demonstrated" if busy else "UNEXPECTED busy=0")
        demonstrated = (busy == 1)
        holder.execute("ROLLBACK")
    finally:
        holder.close()
    # Drain: retry until busy=0 and WAL=0
    for attempt in range(1, 61):
        busy, frames, ckpt = checkpoint_once()
        w = wal_size()
        log("abort-demo checkpoint after release", attempt=attempt, busy=busy,
            log_frames=frames, checkpointed=ckpt, wal_size=w)
        if busy == 0 and w == 0:
            log("abort-demo done", result="busy=0 WAL=0 after release",
                abort_path_demonstrated=demonstrated)
            return
        time.sleep(1)
    log("abort-demo FAILED: checkpoint never reached busy=0/WAL=0")
    sys.exit(2)


def freeze():
    """Stop writers, hold flock. Returns the flock file handle (keep open)."""
    log("freeze start")
    open(STOP_FILE, "a").close()
    log("freeze: stop file created", path=STOP_FILE)
    sh("sudo -n systemctl stop radd-sweep.service")
    log("freeze: sweep stopped")
    sh("sudo -n systemctl stop radd-autocrawl.timer")
    log("freeze: autocrawl timer stopped")
    deadline = time.time() + 600
    while True:
        writers = pgrep_writers()
        if not writers:
            log("freeze: writer list empty")
            break
        log("freeze: writers still live, waiting", writers=writers)
        if time.time() > deadline:
            log("freeze: writers did not clear in 600s, aborting freeze")
            raise RuntimeError("writers did not clear")
        time.sleep(10)
    fh = open(FLOCK_FILE, "a+")
    fcntl.flock(fh, fcntl.LOCK_EX)
    log("freeze: orchestrator flock held", path=FLOCK_FILE)
    return fh


def release():
    log("release start")
    try:
        os.unlink(STOP_FILE)
    except FileNotFoundError:
        pass
    sh("sudo -n systemctl start radd-sweep.service")
    sh("sudo -n systemctl start radd-autocrawl.timer")
    sweep = sh("pgrep -f '[f]ast_probe'").stdout.strip().replace("\n", ",")
    log("release done: stop file removed, sweep + autocrawl timer restarted",
        api_status=api_ok(), sweep_pids=sweep)


def cmd_freeze_stream(args):
    t_start = time.time()
    log("freeze-stream start", timebox_h=6, disk_free_gb=round(disk_free_gb(), 2),
        api_status=api_ok())
    if disk_free_gb() < 5.0:
        log("freeze-stream REFUSED: free disk below 5 GB operational reserve")
        sys.exit(2)
    try:
        os.nice(10)
    except OSError:
        pass
    flock_fh = None
    try:
        flock_fh = freeze()
        # Pre-checkpoint WAL size (peak WAL the backup contends with)
        wal_before = wal_size()
        log("freeze-stream: pre-checkpoint WAL", wal_size=wal_before)
        # Checkpoint loop
        checkpointed = False
        for attempt in range(1, 61):
            busy, frames, ckpt = checkpoint_once()
            w = wal_size()
            log("checkpoint", attempt=attempt, busy=busy, log_frames=frames,
                checkpointed=ckpt, wal_size=w)
            if busy == 0 and w == 0:
                checkpointed = True
                break
            time.sleep(1)
        if not checkpointed:
            log("freeze-stream ABORT: checkpoint never reached busy=0/WAL=0")
            raise RuntimeError("checkpoint abort")
        log("checkpoint verified", attempts=attempt)
        before = db_stat()
        counts = manifest_counts()
        log("manifest counts (quiescent snapshot)", **before, **counts)
        # Stream with quiescence monitor
        stop_monitor = threading.Event()
        monitor_notes = []

        def monitor():
            last = (wal_size(), before["size"], before["mtime"])
            while not stop_monitor.wait(30):
                cur = (wal_size(), os.path.getsize(DB), os.stat(DB).st_mtime)
                if cur != last:
                    monitor_notes.append({"wal": cur[0], "size": cur[1], "mtime": cur[2]})
                    log("quiescence monitor: CHANGE during stream", wal=cur[0],
                        size=cur[1], mtime=cur[2])
                last = cur

        mon = threading.Thread(target=monitor, daemon=True)
        mon.start()
        sha = hashlib.sha256()
        md5 = hashlib.md5()
        comp = zlib.compressobj(args.level, zlib.DEFLATED, 31)
        total_in = total_out = 0
        out = sys.stdout.buffer
        t_stream = time.time()
        with open(DB, "rb") as fh:
            fd = fh.fileno()
            while True:
                data = fh.read(CHUNK)
                if not data:
                    break
                total_in += len(data)
                c = comp.compress(data)
                if c:
                    sha.update(c)
                    md5.update(c)
                    total_out += len(c)
                    out.write(c)
                    out.flush()
                try:
                    os.posix_fadvise(fd, total_in - len(data), len(data),
                                     os.POSIX_FADV_DONTNEED)
                except (AttributeError, OSError):
                    pass
        tail = comp.flush()
        sha.update(tail)
        md5.update(tail)
        total_out += len(tail)
        out.write(tail)
        out.flush()
        stream_s = time.time() - t_stream
        stop_monitor.set()
        mon.join(timeout=5)
        after = db_stat()
        wal_after = wal_size()
        ru = resource.getrusage(resource.RUSAGE_SELF)
        quiescent = (wal_after == 0 and after["size"] == before["size"]
                     and after["mtime"] == before["mtime"] and not monitor_notes)
        log("stream done", zlib_level=args.level, in_bytes=total_in, out_bytes=total_out,
            ratio=round(total_out / total_in, 4), stream_seconds=round(stream_s, 1),
            mb_per_s=round(total_in / stream_s / 1e6, 1),
            sha256=sha.hexdigest(), md5=md5.hexdigest(),
            peak_rss_mb=round(ru.ru_maxrss / 1024, 1),
            user_cpu_s=round(ru.ru_utime, 1), sys_cpu_s=round(ru.ru_stime, 1),
            wal_after=wal_after, db_size_after=after["size"],
            db_mtime_after=after["mtime"], quiescent_after_stream=quiescent,
            monitor_changes=len(monitor_notes),
            total_seconds=round(time.time() - t_start, 1))
        # The manifest is printed to stderr as JSON for the hatch side to capture.
        manifest = {
            "backup_id": "g2-spike-20261206",
            "zlib_level": args.level,
            "source_db": DB, "source_size": before["size"],
            "page_count": counts["page_count"], "counts": counts["counts"],
            "compressed_bytes": total_out, "sha256": sha.hexdigest(),
            "md5": md5.hexdigest(), "stream_seconds": round(stream_s, 1),
            "quiescent_after_stream": quiescent,
        }
        print("MANIFEST " + json.dumps(manifest), file=sys.stderr)
    finally:
        release()
        if flock_fh is not None:
            try:
                fcntl.flock(flock_fh, fcntl.LOCK_UN)
                flock_fh.close()
            except OSError:
                pass
        log("freeze-stream end", total_seconds=round(time.time() - t_start, 1))


def main():
    # SIGTERM's default disposition kills without running finally: install a
    # handler that raises, so the freeze-stream finally: release() always runs.
    import signal

    class FreezeAbort(Exception):
        pass

    def _on_term(signum, frame):
        raise FreezeAbort(f"signal {signum}")

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("probe-compress")
    p.add_argument("file")
    p.add_argument("--sample-mb", type=int, default=256)
    sub.add_parser("abort-demo")
    fs = sub.add_parser("freeze-stream")
    fs.add_argument("--level", type=int, default=6,
                    help="zlib level for the live stream (decided by the Leg 1 probe)")
    args = ap.parse_args()
    if args.cmd == "probe-compress":
        cmd_probe_compress(args)
    elif args.cmd == "abort-demo":
        cmd_abort_demo(args)
    elif args.cmd == "freeze-stream":
        cmd_freeze_stream(args)


if __name__ == "__main__":
    main()
