#!/usr/bin/env python3 -S
"""G2 spike Leg 3 — HTTP PUT leg tests (hatch-local + httpbin).

Proves the *client* code paths the real backup would use over a PAR PUT:
  1. chunked transfer encoding PUT (http.client, no Content-Length)
  2. Content-Length PUT (pre-computed length)
  3. segmented PUT: N segments + manifest object LAST; reassembly + manifest
     verification; a missing/corrupt middle segment is REJECTED.
  4. the same chunked + Content-Length PUTs against https://httpbin.org/put
     (real internet egress; small payloads only — proves the http.client paths
     work outside localhost, NOT that OCI accepts them).

What this does NOT prove (stated honestly): OCI Object Storage accepting
chunked or Content-Length PUTs on a real PAR — no bucket/PAR exists yet.
That acceptance is the remaining unproven item, for the parent to close
once the bucket + PAR are created by console.

Server: a tiny PUT recorder on 127.0.0.1:18099 (stdlib only).
"""
import hashlib
import http.client
import http.server
import json
import os
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(HERE, "http-leg-store")
PORT = 18099


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep the server quiet
        pass

    def do_PUT(self):
        length = self.headers.get("Content-Length")
        chunked = self.headers.get("Transfer-Encoding", "")
        name = self.path.lstrip("/").replace("/", "_") or "obj"
        path = os.path.join(STORE, name)
        os.makedirs(STORE, exist_ok=True)
        sha = hashlib.sha256()
        total = 0
        with open(path, "wb") as fh:
            if length is not None:
                remaining = int(length)
                while remaining > 0:
                    data = self.rfile.read(min(65536, remaining))
                    if not data:
                        break
                    fh.write(data)
                    sha.update(data)
                    total += len(data)
                    remaining -= len(data)
            else:
                # chunked: parse chunk framing ourselves (BaseHTTPRequestHandler
                # does not decode it for PUT)
                while True:
                    line = self.rfile.readline(65536).strip()
                    try:
                        n = int(line.split(b";")[0], 16)
                    except ValueError:
                        break
                    if n == 0:
                        self.rfile.readline(65536)  # trailing CRLF
                        break
                    got = 0
                    while got < n:
                        data = self.rfile.read(min(65536, n - got))
                        if not data:
                            break
                        fh.write(data)
                        sha.update(data)
                        total += len(data)
                        got += len(data)
                    self.rfile.readline(65536)  # trailing CRLF
        rec = {"path": path, "bytes": total, "sha256": sha.hexdigest(),
               "chunked": "chunked" in chunked.lower(),
               "content_length": length}
        with open(path + ".meta.json", "w") as fh:
            json.dump(rec, fh)
        body = json.dumps({"ok": True, "bytes": total}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run_server():
    with socketserver.TCPServer(("127.0.0.1", PORT), Handler) as httpd:
        httpd.serve_forever()


def put_chunked(url_path, data_iter, total_hint=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    conn.putrequest("PUT", url_path)
    conn.putheader("Transfer-Encoding", "chunked")
    conn.putheader("Content-Type", "application/octet-stream")
    conn.endheaders()
    sent_sha = hashlib.sha256()
    sent = 0
    for chunk in data_iter:
        sent_sha.update(chunk)
        sent += len(chunk)
        conn.send(b"%x\r\n" % len(chunk))
        conn.send(chunk)
        conn.send(b"\r\n")
    conn.send(b"0\r\n\r\n")
    resp = conn.getresponse()
    resp.read()
    conn.close()
    return resp.status, sent, sent_sha.hexdigest()


def put_content_length(url_path, data):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    conn.putrequest("PUT", url_path)
    conn.putheader("Content-Type", "application/octet-stream")
    conn.putheader("Content-Length", str(len(data)))
    conn.endheaders()
    conn.send(data)
    resp = conn.getresponse()
    resp.read()
    conn.close()
    return resp.status, len(data), hashlib.sha256(data).hexdigest()


def verify_object(name, expect_sha, expect_bytes):
    with open(os.path.join(STORE, name + ".meta.json")) as fh:
        meta = json.load(fh)
    return (meta["sha256"] == expect_sha and meta["bytes"] == expect_bytes, meta)


def main():
    results = {"started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    # Deterministic compressible payload (5 MiB), gzip it like the real backup.
    raw = (b"radd-stream backup spike payload - row %08d\n" % 0) * 1
    raw = b"".join(b"radd-stream backup spike payload - row %08d\n" % i for i in range(120000))
    payload = zlib.compress(raw, 6, wbits=31)
    print(f"payload: {len(raw)} raw -> {len(payload)} gzipped", flush=True)

    server = threading.Thread(target=run_server, daemon=True)
    server.start()
    time.sleep(0.5)

    # 1. chunked PUT
    def chunks():
        for i in range(0, len(payload), 65536):
            yield payload[i:i + 65536]
    st, sent, sha = put_chunked("/chunked-test.gz", chunks())
    ok, meta = verify_object("chunked-test.gz", sha, sent)
    results["chunked_put"] = {"http_status": st, "sent_bytes": sent,
                              "server_bytes_match": ok, "server_saw_chunked": meta["chunked"]}
    print("1. chunked PUT:", results["chunked_put"], flush=True)

    # 2. Content-Length PUT
    st, sent, sha = put_content_length("/content-length-test.gz", payload)
    ok, meta = verify_object("content-length-test.gz", sha, sent)
    results["content_length_put"] = {"http_status": st, "sent_bytes": sent,
                                     "server_bytes_match": ok,
                                     "server_saw_content_length": meta["content_length"]}
    print("2. Content-Length PUT:", results["content_length_put"], flush=True)

    # 3. segmented PUT (3 x ~1/3) + manifest LAST + reassembly + rejection tests
    seg_size = (len(payload) + 2) // 3
    seg_names, seg_shas = [], []
    for i in range(3):
        part = payload[i * seg_size:(i + 1) * seg_size]
        name = f"seg-test-{i}.gzpart"
        st, sent, sha = put_content_length("/" + name, part)
        ok, meta = verify_object(name, sha, sent)
        assert ok and st == 200, f"segment {i} upload failed"
        seg_names.append(name)
        seg_shas.append(sha)
    manifest = {"segments": [{"name": n, "bytes": os.path.getsize(os.path.join(STORE, n)),
                              "sha256": s} for n, s in zip(seg_names, seg_shas)],
                "whole_sha256": hashlib.sha256(payload).hexdigest(),
                "whole_bytes": len(payload)}
    mb = json.dumps(manifest).encode()
    st, sent, sha = put_content_length("/seg-test-manifest.json", mb)
    ok, meta = verify_object("seg-test-manifest.json", sha, sent)
    # Reassembly check (what the drill does): concat segments, compare whole sha.
    joined = b"".join(open(os.path.join(STORE, n), "rb").read() for n in seg_names)
    reassembly_ok = hashlib.sha256(joined).hexdigest() == manifest["whole_sha256"]
    # Missing middle segment -> manifest check must reject.
    missing_ok = False
    try:
        names2 = [seg_names[0], seg_names[2]]
        joined2 = b"".join(open(os.path.join(STORE, n), "rb").read() for n in names2)
        missing_ok = hashlib.sha256(joined2).hexdigest() != manifest["whole_sha256"]
    except FileNotFoundError:
        missing_ok = True  # segment absent -> verification cannot pass
    # Corrupt middle segment -> manifest check must reject.
    with open(os.path.join(STORE, seg_names[1]), "rb") as fh:
        seg1 = bytearray(fh.read())
    seg1[len(seg1) // 2] ^= 0xFF
    joined3 = (open(os.path.join(STORE, seg_names[0]), "rb").read() + bytes(seg1)
               + open(os.path.join(STORE, seg_names[2]), "rb").read())
    corrupt_ok = hashlib.sha256(joined3).hexdigest() != manifest["whole_sha256"]
    results["segmented_put"] = {
        "segments_uploaded": len(seg_names), "manifest_uploaded_last": ok and st == 200,
        "reassembly_sha_match": reassembly_ok,
        "missing_middle_segment_rejected": missing_ok,
        "corrupt_middle_segment_rejected": corrupt_ok}
    print("3. segmented PUT:", results["segmented_put"], flush=True)

    # 4. httpbin (real internet egress, small payloads only)
    for mode in ("chunked", "content-length"):
        try:
            req = urllib.request.Request("https://httpbin.org/put", method="PUT")
            if mode == "chunked":
                # urllib does not do chunked; use http.client against httpbin:443
                conn = http.client.HTTPSConnection("httpbin.org", 443, timeout=30)
                conn.putrequest("PUT", "/put")
                conn.putheader("Transfer-Encoding", "chunked")
                conn.putheader("Content-Type", "application/octet-stream")
                conn.endheaders()
                small = payload[:1024 * 1024]
                conn.send(b"%x\r\n" % len(small))
                conn.send(small)
                conn.send(b"\r\n0\r\n\r\n")
                resp = conn.getresponse()
                body = resp.read()
                conn.close()
                results[f"httpbin_{mode}"] = {"http_status": resp.status,
                                              "echo_bytes_ok": len(body) > 0}
            else:
                small = payload[:1024 * 1024]
                req.add_header("Content-Type", "application/octet-stream")
                req.data = small
                with urllib.request.urlopen(req, timeout=30) as resp:
                    body = resp.read()
                results[f"httpbin_{mode}"] = {"http_status": resp.status,
                                              "echo_bytes_ok": len(body) > 0}
        except Exception as e:  # noqa: BLE001
            results[f"httpbin_{mode}"] = {"error": f"{type(e).__name__}: {e}"}
        print(f"4. httpbin {mode}:", results[f"httpbin_{mode}"], flush=True)

    results["finished_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(os.path.join(HERE, "g2-http-leg-results.json"), "w") as fh:
        json.dump(results, fh, indent=2)
    print("RESULTS:", json.dumps(results, indent=2), flush=True)


if __name__ == "__main__":
    main()
