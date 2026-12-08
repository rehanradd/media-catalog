#!/usr/bin/env python3 -S
"""G2 daily-backup driver (runs on hatch, the off-box host).

Drives the whole daily G2 backup pipeline:
  1. VM:  Fast_Fetch/g2_spike.py freeze-stream --level N
          (freeze + WAL checkpoint + gzip stream to stdout)
  2. HATCH: Fast_Fetch/g2_split.py --dir <dir>
          (256 MiB segments + manifest.json written LAST, only on clean EOF)
  3. Verify the manifest: whole-stream sha256/MD5 vs the VM MANIFEST line.
  4. Optional (--drill): scp the segments + manifest to the drill host
     (animepeak0) and run Fast_Fetch/g2_drill.py there (restore drill).

Real mode runs a live freeze on the production DB. It refuses to start when:
  * free disk on the VM is below 15 GiB (the gate-backup floor), or
  * a backup_manager.py is already running (never two backups at once), or
  * /tmp/fast-probe-sweep.stop already exists (another gate owns the sweep).

--dry-run proves the whole pipeline on a SYNTHETIC stream with no SSH, no
live DB, no sweep stop: it builds a small SQLite DB locally, gzips it,
splits it, verifies the manifest, and runs the drill on it. Use it to prove
the driver works before ever running a real backup.

Usage (real, detached — the stream runs ~20 min):
  nohup python3 -S Fast_Fetch/g2_daily_backup.py --dir ~/backups/g2-20261208 \
      --drill > ~/backups/g2-20261208/driver.log 2>&1 &

Usage (dry-run, safe anywhere):
  python3 -S Fast_Fetch/g2_daily_backup.py --dry-run --dir /tmp/g2-dryrun

Stdlib only. No pip. No credentials in argv, files, or logs.
"""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
VM_HOST = "raddstream.duckdns.org"
DRILL_HOST = "130.61.40.202"  # animepeak0-a1, Frankfurt (official drill location)
SSH_KEY = os.path.expanduser("~/.ssh/id_ed25519")
VM_SPIKE = "/opt/radd-stream/Fast_Fetch/g2_spike.py"
VM_DB = "/home/ubuntu/radd-stream-data/merged_catalog_20261025.db"
STOP_FILE = "/tmp/fast-probe-sweep.stop"
MIN_FREE_GB = 15.0
TABLES = ("posts", "download_sources", "cat_links", "cat_works",
          "resolved_cache", "cat_releases")


def log(msg, **kw):
    rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "msg": msg}
    rec.update(kw)
    print(json.dumps(rec), file=sys.stderr, flush=True)


def sh(cmd, check=False, inp=None):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                       input=inp, timeout=600)
    if check and r.returncode != 0:
        raise RuntimeError(f"cmd failed ({r.returncode}): {cmd}\n{r.stdout}\n{r.stderr}")
    return r


def vm_free_gb():
    r = sh(f"ssh -i {SSH_KEY} -o UserKnownHostsFile=/home/hatch/.ssh/known_hosts "
           f"ubuntu@{VM_HOST} 'df -B1 / | tail -1'")
    parts = r.stdout.split()
    if len(parts) >= 4:
        return int(parts[3]) / (1024 ** 3)
    return -1.0


def vm_backup_running():
    r = sh(f"ssh -i {SSH_KEY} -o UserKnownHostsFile=/home/hatch/.ssh/known_hosts "
           f"ubuntu@{VM_HOST} 'pgrep -f \"[b]ackup_manager\" || true'")
    return bool(r.stdout.strip())


def vm_stop_file_exists():
    r = sh(f"ssh -i {SSH_KEY} -o UserKnownHostsFile=/home/hatch/.ssh/known_hosts "
           f"ubuntu@{VM_HOST} 'test -f {STOP_FILE} && echo yes || echo no'")
    return r.stdout.strip() == "yes"


def build_synthetic_db(path):
    """A tiny SQLite DB with the tables the drill counts (for --dry-run)."""
    conn = sqlite3.connect(path)
    try:
        for tbl in TABLES:
            conn.execute(f"CREATE TABLE {tbl} (id INTEGER PRIMARY KEY, v TEXT)")
        for tbl in TABLES:
            for i in range(3):
                conn.execute(f"INSERT INTO {tbl} (v) VALUES (?)", (f"{tbl}-{i}",))
        conn.execute("CREATE TABLE adult_denylist (id INTEGER PRIMARY KEY, v TEXT)")
        conn.execute("INSERT INTO adult_denylist (v) VALUES ('x')")
        conn.commit()
        conn.execute("PRAGMA journal_mode=WAL")
        conn.commit()
    finally:
        conn.close()
    return {"page_count": sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            .execute("PRAGMA page_count").fetchone()[0]}


def gzip_bytes(data, level=6):
    comp = zlib.compressobj(level, zlib.DEFLATED, 31)
    return comp.compress(data) + comp.flush()


def run_splitter(stream_bytes, out_dir):
    """Run g2_split.py as a subprocess on the given gzip bytes. Returns (rc, manifest or None)."""
    split_py = os.path.join(HERE, "g2_split.py")
    os.makedirs(out_dir, exist_ok=True)
    r = subprocess.run([sys.executable, "-S", split_py, "--dir", out_dir],
                       input=stream_bytes, capture_output=True, timeout=300)
    manifest_path = os.path.join(out_dir, "manifest.json")
    manifest = None
    if os.path.exists(manifest_path):
        with open(manifest_path) as fh:
            manifest = json.load(fh)
    return r.returncode, manifest, r.stderr.decode("utf-8", "replace")


def run_drill(backup_dir, vm_manifest=None, skip_integrity=True):
    """Run g2_drill.py as a subprocess on a backup dir. Returns (rc, stdout)."""
    drill_py = os.path.join(HERE, "g2_drill.py")
    cmd = [sys.executable, "-S", drill_py, "--dir", backup_dir]
    if skip_integrity:
        cmd.append("--skip-integrity")
    if vm_manifest:
        stderr_path = os.path.join(backup_dir, "manifest-stderr.log")
        with open(stderr_path, "w") as fh:
            fh.write("MANIFEST " + json.dumps(vm_manifest) + "\n")
        cmd += ["--manifest-stderr", stderr_path]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    return r.returncode, r.stdout + r.stderr


def cmd_dry_run(args):
    t0 = time.time()
    out_dir = args.dir
    os.makedirs(out_dir, exist_ok=True)
    log("dry-run start", out_dir=out_dir)
    # 1. Synthetic DB + gzip stream (stands in for the VM freeze-stream).
    tmp = tempfile.mkdtemp(prefix="g2-dryrun-")
    try:
        db_path = os.path.join(tmp, "synthetic.db")
        info = build_synthetic_db(db_path)
        with open(db_path, "rb") as fh:
            raw = fh.read()
        stream = gzip_bytes(raw, level=args.level)
        vm_manifest = {
            "backup_id": "g2-dryrun",
            "zlib_level": args.level,
            "source_db": db_path, "source_size": len(raw),
            "page_count": info["page_count"],
            "counts": {t: 3 for t in TABLES},
            "compressed_bytes": len(stream),
            "sha256": hashlib.sha256(stream).hexdigest(),
            "md5": hashlib.md5(stream).hexdigest(),
            "stream_seconds": 0.0, "quiescent_after_stream": True,
        }
        log("dry-run synthetic stream built", raw_bytes=len(raw),
            compressed_bytes=len(stream), sha256=vm_manifest["sha256"][:16] + "...")
        # 2. Split.
        rc, manifest, split_err = run_splitter(stream, out_dir)
        log("split done", rc=rc, manifest=bool(manifest))
        if rc != 0 or not manifest:
            log("dry-run FAIL: splitter did not produce a manifest", rc=rc,
                stderr_tail=split_err[-500:])
            return 2
        # 3. Manifest cross-check vs the synthetic VM MANIFEST line.
        match = (manifest["whole_sha256"] == vm_manifest["sha256"]
                 and manifest["whole_md5"] == vm_manifest["md5"]
                 and manifest["total_compressed_bytes"] == len(stream))
        log("manifest cross-check", match=match,
            segments=len(manifest["segments"]),
            total=manifest["total_compressed_bytes"])
        if not match:
            log("dry-run FAIL: manifest does not match the stream")
            return 2
        # 4. Drill (counts + rejection test; integrity skipped for speed on
        #    the synthetic DB — the full integrity_check is the drill's job
        #    on a real backup, and it is proven by the Dec 6 animepeak0 run).
        rc, drill_out = run_drill(out_dir, vm_manifest=vm_manifest,
                                  skip_integrity=True)
        log("drill done", rc=rc)
        if rc != 0:
            log("dry-run FAIL: drill rejected the synthetic backup",
                drill_tail=drill_out[-800:])
            return 2
        log("dry-run PASS", seconds=round(time.time() - t0, 1), out_dir=out_dir,
            segments=len(manifest["segments"]),
            compressed_bytes=manifest["total_compressed_bytes"])
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def cmd_real(args):
    t0 = time.time()
    out_dir = args.dir
    os.makedirs(out_dir, exist_ok=True)
    log("daily-backup start", out_dir=out_dir, level=args.level,
        drill=bool(args.drill))
    # Guards (refuse rather than compete with another backup or gate).
    free = vm_free_gb()
    log("guard: VM free disk", free_gb=round(free, 2))
    if free < MIN_FREE_GB:
        log("REFUSED: VM free disk below the 15 GiB gate-backup floor")
        return 2
    if vm_backup_running():
        log("REFUSED: a backup_manager.py is already running on the VM")
        return 2
    if vm_stop_file_exists():
        log("REFUSED: /tmp/fast-probe-sweep.stop exists — another gate owns the sweep")
        return 2
    # 1+2. VM freeze-stream piped over SSH straight into the local splitter.
    # The splitter writes segments + manifest; the VM stderr (log + MANIFEST
    # line) is captured to manifest-stderr.log.
    stderr_path = os.path.join(out_dir, "manifest-stderr.log")
    split_py = os.path.join(HERE, "g2_split.py")
    ssh_cmd = (f"ssh -i {SSH_KEY} -o UserKnownHostsFile=/home/hatch/.ssh/known_hosts "
               f"ubuntu@{VM_HOST} 'python3 -S {VM_SPIKE} freeze-stream "
               f"--level {args.level}'")
    log("freeze-stream starting (VM) -> splitter (hatch)", ssh_cmd=ssh_cmd)
    with open(stderr_path, "wb") as err_fh:
        ssh_proc = subprocess.Popen(ssh_cmd, shell=True,
                                    stdout=subprocess.PIPE, stderr=err_fh)
        split_proc = subprocess.run(
            [sys.executable, "-S", split_py, "--dir", out_dir],
            stdin=ssh_proc.stdout, capture_output=True, timeout=7200)
        ssh_proc.stdout.close()
        ssh_rc = ssh_proc.wait()
    log("pipeline done", ssh_rc=ssh_rc, split_rc=split_proc.returncode,
        split_stderr_tail=split_proc.stderr.decode("utf-8", "replace")[-500:])
    manifest_path = os.path.join(out_dir, "manifest.json")
    if split_proc.returncode != 0 or not os.path.exists(manifest_path):
        log("FAIL: splitter did not produce a manifest — no backup exists")
        return 2
    with open(manifest_path) as fh:
        manifest = json.load(fh)
    # 3. Manifest cross-check vs the VM MANIFEST line.
    vm_manifest = None
    with open(stderr_path, errors="replace") as fh:
        for line in fh:
            if line.startswith("MANIFEST "):
                vm_manifest = json.loads(line[len("MANIFEST "):])
    if not vm_manifest:
        log("FAIL: no MANIFEST line in the VM stderr — the stream is unverified")
        return 2
    match = (vm_manifest["sha256"] == manifest["whole_sha256"]
             and vm_manifest["md5"] == manifest["whole_md5"]
             and vm_manifest["compressed_bytes"] == manifest["total_compressed_bytes"])
    log("manifest cross-check", match=match,
        segments=len(manifest["segments"]),
        total=manifest["total_compressed_bytes"],
        vm_sha256=vm_manifest["sha256"][:16] + "...")
    if not match:
        log("FAIL: VM manifest does not match the received stream")
        return 2
    # 4. Optional drill on the drill host.
    if args.drill:
        drill_dir = "/home/ubuntu/g2-drill/backup-daily"
        log("drill: copying segments to the drill host", host=DRILL_HOST)
        r = sh(f"scp -i {SSH_KEY} -o UserKnownHostsFile=/home/hatch/.ssh/known_hosts "
               f"-r {out_dir} ubuntu@{DRILL_HOST}:{drill_dir}.new "
               f"&& ssh -i {SSH_KEY} -o UserKnownHostsFile=/home/hatch/.ssh/known_hosts "
               f"ubuntu@{DRILL_HOST} 'rm -rf {drill_dir} && mv {drill_dir}.new {drill_dir} "
               f"&& python3 -S /opt/radd-stream/Fast_Fetch/g2_drill.py --dir {drill_dir} "
               f"--manifest-stderr {drill_dir}/manifest-stderr.log'")
        log("drill done", rc=r.returncode, tail=(r.stdout + r.stderr)[-800:])
        if r.returncode != 0:
            log("FAIL: drill did not pass — the backup is not verified")
            return 2
    log("daily-backup PASS", seconds=round(time.time() - t0, 1), out_dir=out_dir,
        segments=len(manifest["segments"]),
        compressed_bytes=manifest["total_compressed_bytes"],
        sha256=manifest["whole_sha256"])
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True, help="backup output dir (segments + manifest)")
    ap.add_argument("--level", type=int, default=6, help="zlib level for the stream")
    ap.add_argument("--dry-run", action="store_true",
                    help="prove the pipeline on a synthetic stream; no SSH, no live DB")
    ap.add_argument("--drill", action="store_true",
                    help="copy segments to the drill host and run the restore drill there")
    args = ap.parse_args()
    if args.dry_run:
        sys.exit(cmd_dry_run(args))
    sys.exit(cmd_real(args))


if __name__ == "__main__":
    main()
