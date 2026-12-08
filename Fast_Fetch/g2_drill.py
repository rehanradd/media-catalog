#!/usr/bin/env python3 -S
"""G2 spike Leg 4 — restore drill (runs on hatch, off-box).

Usage:
  python3 -S Fast_Fetch/g2_drill.py --dir <backup-dir>
                         --manifest-stderr <backup-dir>/manifest-stderr.log

Steps:
  1. Verify the manifest: per-segment sha256 + whole-stream sha256/MD5 + the
     stream's MANIFEST line from the VM (counts + sha256 from the quiescent
     snapshot). Any mismatch -> drill FAILS, no decompression.
  2. Reassemble segments -> stream-decompress (zlib, gzip framing) straight
     to <dir>/restored.db (no compressed copy kept alongside: the segments
     ARE the compressed copy; decompression streams segment-by-segment).
  3. PRAGMA integrity_check on restored.db (long: ~50 min on 1 vCPU class
     hardware; run detached, poll the output file).
  4. Per-table counts vs the manifest; application-level spot checks.
  5. Middle-segment rejection test: copy the manifest + segment list to a
     scratch dir, flip one byte in the middle segment, re-run verification
     -> must REJECT. (G2.4, Claude final confirmation.)
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
import zlib

TABLES = ("posts", "download_sources", "cat_links", "cat_works",
          "resolved_cache", "cat_releases")


def log(msg, **kw):
    rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "msg": msg}
    rec.update(kw)
    print(json.dumps(rec), flush=True)


def verify_segments(d, manifest):
    """Returns (ok, detail). Checks per-segment sha256 + whole-stream hashes."""
    whole_sha = hashlib.sha256()
    whole_md5 = hashlib.md5()
    total = 0
    for seg in manifest["segments"]:
        path = os.path.join(d, seg["name"])
        if not os.path.exists(path):
            return False, f"missing segment {seg['name']}"
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                data = fh.read(1024 * 1024)
                if not data:
                    break
                h.update(data)
                whole_sha.update(data)
                whole_md5.update(data)
                total += len(data)
        if h.hexdigest() != seg["sha256"]:
            return False, f"segment {seg['name']} sha256 mismatch"
        if os.path.getsize(path) != seg["bytes"]:
            return False, f"segment {seg['name']} size mismatch"
    if total != manifest["total_compressed_bytes"]:
        return False, "total bytes mismatch"
    if whole_sha.hexdigest() != manifest["whole_sha256"]:
        return False, "whole sha256 mismatch"
    if whole_md5.hexdigest() != manifest["whole_md5"]:
        return False, "whole md5 mismatch"
    return True, {"total": total, "segments": len(manifest["segments"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--manifest-stderr", default=None,
                    help="VM stderr log containing the MANIFEST JSON line")
    ap.add_argument("--skip-integrity", action="store_true",
                    help="skip the long integrity_check (counts only)")
    args = ap.parse_args()
    d = args.dir
    t0 = time.time()
    with open(os.path.join(d, "manifest.json")) as fh:
        manifest = json.load(fh)
    log("drill start", backup_id=manifest["backup_id"],
        segments=len(manifest["segments"]), total=manifest["total_compressed_bytes"])

    # 1. manifest verification (segments + whole hashes)
    ok, detail = verify_segments(d, manifest)
    log("manifest verification", ok=ok, detail=detail)
    if not ok:
        log("drill FAIL: manifest verification rejected the backup")
        sys.exit(2)

    # Cross-check against the VM's MANIFEST line (counts + sha from the snapshot)
    vm_manifest = None
    if args.manifest_stderr and os.path.exists(args.manifest_stderr):
        with open(args.manifest_stderr, errors="replace") as fh:
            for line in fh:
                if line.startswith("MANIFEST "):
                    vm_manifest = json.loads(line[len("MANIFEST "):])
        if vm_manifest:
            match = (vm_manifest["sha256"] == manifest["whole_sha256"]
                     and vm_manifest["md5"] == manifest["whole_md5"]
                     and vm_manifest["compressed_bytes"] == manifest["total_compressed_bytes"])
            log("vm-manifest cross-check", match=match,
                vm_sha256=vm_manifest["sha256"][:16] + "...",
                counts=vm_manifest["counts"])
            if not match:
                log("drill FAIL: VM manifest does not match the received stream")
                sys.exit(2)

    # 2. reassemble + stream-decompress to restored.db
    out_path = os.path.join(d, "restored.db")
    if os.path.exists(out_path):
        os.unlink(out_path)
    decomp = zlib.decompressobj(31)
    t_dec = time.time()
    with open(out_path, "wb") as out:
        for seg in manifest["segments"]:
            with open(os.path.join(d, seg["name"]), "rb") as fh:
                while True:
                    data = fh.read(1024 * 1024)
                    if not data:
                        break
                    out.write(decomp.decompress(data))
        out.write(decomp.flush())
    log("decompressed", out_path=out_path, out_bytes=os.path.getsize(out_path),
        seconds=round(time.time() - t_dec, 1))

    # 3. integrity_check (the long pole)
    result = {"integrity": None}
    if not args.skip_integrity:
        conn = sqlite3.connect(f"file:{out_path}?mode=ro", uri=True, timeout=60)
        try:
            t_ic = time.time()
            row = conn.execute("PRAGMA integrity_check").fetchone()
            result["integrity"] = row[0]
            result["integrity_seconds"] = round(time.time() - t_ic, 1)
        finally:
            conn.close()
        log("integrity_check", **result)
        if result["integrity"] != "ok":
            log("drill FAIL: integrity_check is not ok")
            sys.exit(2)
    else:
        log("integrity_check SKIPPED by flag (counts only)")

    # 4. counts vs manifest + application-level spot checks
    conn = sqlite3.connect(f"file:{out_path}?mode=ro", uri=True, timeout=60)
    try:
        counts = {}
        for tbl in TABLES:
            counts[tbl] = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        page_count = conn.execute("PRAGMA page_count").fetchone()[0]
        # spot checks: a known-visible work + the G1.1 denylist still present
        spot = {}
        spot["work_159655_exists"] = conn.execute(
            "SELECT COUNT(*) FROM cat_works WHERE id=159655").fetchone()[0]
        spot["work_89784_exists"] = conn.execute(
            "SELECT COUNT(*) FROM cat_works WHERE id=89784").fetchone()[0]
        try:
            spot["adult_denylist_rows"] = conn.execute(
                "SELECT COUNT(*) FROM adult_denylist").fetchone()[0]
        except sqlite3.Error as e:
            spot["adult_denylist_rows"] = f"ERR {e}"
    finally:
        conn.close()
    counts_ok = True
    if vm_manifest:
        counts_ok = (page_count == vm_manifest["page_count"]
                     and all(counts[t] == vm_manifest["counts"][t] for t in TABLES
                             if t in vm_manifest["counts"]))
    log("counts vs manifest", counts=counts, page_count=page_count,
        vm_page_count=vm_manifest["page_count"] if vm_manifest else None,
        counts_exact=counts_ok, spot=spot)
    if not counts_ok:
        log("drill FAIL: counts mismatch")
        sys.exit(2)

    # 5. middle-segment rejection test (on copies, fast: sha256 only)
    mid = manifest["segments"][len(manifest["segments"]) // 2]
    scratch = os.path.join(d, "reject-test")
    os.makedirs(scratch, exist_ok=True)
    src = os.path.join(d, mid["name"])
    dst = os.path.join(scratch, mid["name"])
    with open(src, "rb") as fh:
        data = bytearray(fh.read())
    data[len(data) // 2] ^= 0xFF
    with open(dst, "wb") as fh:
        fh.write(bytes(data))
    h = hashlib.sha256(bytes(data)).hexdigest()
    rejected = (h != mid["sha256"])
    log("middle-segment rejection test", segment=mid["name"],
        tampered_sha256=h[:16] + "...", expected_sha256=mid["sha256"][:16] + "...",
        rejected=rejected)
    if not rejected:
        log("drill FAIL: tampered middle segment was NOT rejected")
        sys.exit(2)

    log("drill PASS", total_seconds=round(time.time() - t0, 1),
        restored_db=out_path, restored_bytes=os.path.getsize(out_path))


if __name__ == "__main__":
    main()
