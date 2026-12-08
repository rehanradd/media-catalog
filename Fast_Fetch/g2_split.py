#!/usr/bin/env python3 -S
"""G2 spike hatch-side splitter: stdin (gzip stream) -> 256 MiB segments + manifest last.

Usage (detached on hatch, so the ~280 s SSH-session limit cannot kill it):
  nohup bash -c "ssh -i ~/.ssh/id_ed25519 -o UserKnownHostsFile=/home/hatch/.ssh/known_hosts \
    ubuntu@raddstream.duckdns.org 'python3 -S /opt/radd-stream/Fast_Fetch/g2_spike.py freeze-stream --level 6' \
    2> <backup-dir>/manifest-stderr.log \
    | python3 -S Fast_Fetch/g2_split.py --dir <backup-dir>" \
    > <backup-dir>/pipeline.log 2>&1 &

Or drive the whole daily pipeline with Fast_Fetch/g2_daily_backup.py
(--dry-run proves the pipeline on a synthetic stream, no live DB).

The manifest is written LAST by atomic rename, and ONLY if the gzip stream
reached a clean EOF (zlib.decompressobj.eof). A killed/interrupted stream
leaves partial segments + an INCOMPLETE.txt marker and NO manifest:
no manifest == not a backup. The drill cross-checks the whole-stream sha256
against the VM's MANIFEST line as well.
"""
import argparse
import hashlib
import json
import os
import sys
import time
import zlib

SEG = 256 * 1024 * 1024


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--prefix", default="seg")
    args = ap.parse_args()
    os.makedirs(args.dir, exist_ok=True)
    t0 = time.time()
    seg_idx = 0
    seg_fh = None
    seg_sha = None
    seg_bytes = 0
    segments = []
    whole_sha = hashlib.sha256()
    whole_md5 = hashlib.md5()
    total = 0
    decomp = zlib.decompressobj(31)
    decompressed = 0

    def open_seg(i):
        path = os.path.join(args.dir, f"{args.prefix}-{i:03d}.gzpart")
        return open(path, "wb"), hashlib.sha256(), 0, path

    seg_fh, seg_sha, seg_bytes, seg_path = open_seg(0)
    inp = sys.stdin.buffer
    while True:
        data = inp.read(1024 * 1024)
        if not data:
            break
        total += len(data)
        whole_sha.update(data)
        whole_md5.update(data)
        out = decomp.decompress(data)
        decompressed += len(out)
        off = 0
        while off < len(data):
            room = SEG - seg_bytes
            take = min(room, len(data) - off)
            seg_fh.write(data[off:off + take])
            seg_sha.update(data[off:off + take])
            seg_bytes += take
            off += take
            if seg_bytes == SEG:
                seg_fh.close()
                segments.append({"name": os.path.basename(seg_path), "bytes": seg_bytes,
                                 "sha256": seg_sha.hexdigest()})
                print(f"segment {seg_idx}: {seg_bytes} bytes sha256={seg_sha.hexdigest()[:16]}...",
                      file=sys.stderr, flush=True)
                seg_idx += 1
                seg_fh, seg_sha, seg_bytes, seg_path = open_seg(seg_idx)
    if seg_bytes > 0 or not segments:
        seg_fh.close()
        segments.append({"name": os.path.basename(seg_path), "bytes": seg_bytes,
                         "sha256": seg_sha.hexdigest()})
        print(f"segment {seg_idx}: {seg_bytes} bytes sha256={seg_sha.hexdigest()[:16]}...",
              file=sys.stderr, flush=True)
    else:
        seg_fh.close()
        os.unlink(seg_path)
    # gzip completeness: the stream must end with a valid gzip trailer.
    complete = bool(decomp.eof) and not decomp.unused_data
    summary = {
        "backup_id": "g2-spike-20261206",
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "segment_bytes": SEG,
        "segments": segments,
        "total_compressed_bytes": total,
        "decompressed_bytes": decompressed,
        "whole_sha256": whole_sha.hexdigest(),
        "whole_md5": whole_md5.hexdigest(),
        "gzip_eof": bool(decomp.eof),
        "seconds": round(time.time() - t0, 1),
    }
    if not complete:
        with open(os.path.join(args.dir, "INCOMPLETE.txt"), "w") as fh:
            json.dump(summary, fh, indent=2)
        print(f"INCOMPLETE stream: gzip_eof={decomp.eof} total={total} "
              f"segments={len(segments)} - NO manifest written",
              file=sys.stderr, flush=True)
        sys.exit(3)
    tmp = os.path.join(args.dir, "manifest.json.tmp")
    final = os.path.join(args.dir, "manifest.json")
    with open(tmp, "w") as fh:
        json.dump(summary, fh, indent=2)
    os.rename(tmp, final)  # manifest LAST: a backup counts only when it exists
    print(f"MANIFEST written: {len(segments)} segments, {total} compressed bytes, "
          f"{decompressed} decompressed bytes, sha256={whole_sha.hexdigest()}",
          file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
