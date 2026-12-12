"""Tests for link_rank_fast (Rust gradual replacement #3).

Wrapper must be a no-op by default: flag off (or extension missing)
means untouched Python tiers/link_health answer exactly. When the
extension IS built and flag on, batch twins must match Python on the
fixture + fuzz sets. Offline, stdlib only; Rust half skipped (not
failed) when no .so present — Backend CI never builds Rust; >=10k
parity + benchmark are proven on Frankfurt before any live enable.
"""

import os
import random
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import link_health
import link_rank_fast
import tiers

LINKS = [
    {"kind": "direct", "state": "active", "http_status": 206, "resumable": 1,
     "rank_score": 930, "speed_mbps": 25.0, "latency_ms": 120,
     "service": "fsl_r2", "last_checked_at": "2026-12-11 10:00:00",
     "size_bytes": 1_500_000_000, "content_type": "video/mp4"},
    {"kind": "url", "state": "active", "content_type": "text/html",
     "service": "hubcloud"},
    {"kind": "direct", "state": "dead", "rank_score": 900},
    {"kind": "direct", "state": "quarantined"},
    {"kind": "hls_manifest", "state": "expired"},
    {"kind": "iframe", "state": "active"},
    {"playback_type": "resolve", "status": "ok", "mime_type": "video/mp4"},
    {"kind": "direct", "state": "active",
     "content_type": "application/vnd.apple.mpegurl"},
    {},
    {"kind": "download", "state": "active", "is_temporary": 1,
     "speed_mbps": -3.5, "latency_ms": -50, "rank_score": -10},
]
BANDS = ["2160p", "1080p", "720p", "480p", "sd", "unspecified"]
PKEYS = [None, "1080p", "hd", "hevc", "auto", "360p", "240p", "unspecified"]
TEXTS = [
    ("1080p BluRay", "x264"), ("720p HDRip",), ("HDR10+",), ("HD",),
    ("HDTV",), ("2160p 4K UHD",), ("480p SDRip",), ("360p CAM",),
    ("240p",), ("auto",), ("1080p HEVC x265",), ("", None), ("FHD",),
    ("400p HDTS",), ("720", 720), ("sd rip",),
]


def _fuzz_links(n, seed=20261212):
    rng = random.Random(seed)
    kinds = ["direct", "url", "resolve", "download", "iframe", "embed",
             "external", "hls_manifest", "dash_manifest", "weird", "", None]
    states = ["active", "live", "ok", "dead", "broken", "gone", "expired",
              "unreachable", "quarantined", "unchecked", "", None]
    mimes = ["video/mp4", "video/x-matroska", "text/html",
             "application/vnd.apple.mpegurl", "application/dash+xml",
             "application/octet-stream", "", None, "VIDEO/MP4; codecs=x"]
    services = ["fsl_r2", "vidbolt", "hubcloud", "mp4moviez", "sooplive",
                "vod-normal-global-cdn-z02.sooplive.com", "unknown", "", None]
    now = datetime.now(timezone.utc)
    links = []
    for _ in range(n):
        age_days = rng.choice([0, 1, 13, 15, 89, 91, 400, -1])
        stamp = now - timedelta(days=age_days, hours=rng.randint(1, 23))
        fmt = rng.choice(["%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"])
        links.append({
            "kind": rng.choice(kinds),
            "state": rng.choice(states),
            "content_type": rng.choice(mimes),
            "http_status": rng.choice([0, 200, 206, 301, 403, 404, 500, None]),
            "resumable": rng.choice([0, 1, True, False, None]),
            "rank_score": rng.choice([0, 1, 400, 930, 5000, -40, None]),
            "speed_mbps": rng.choice([0, 0.5, 7.25, 100, 999.9, -2.5, None]),
            "latency_ms": rng.choice([0, 50, 999, 5000, 99999, -10, None]),
            "is_temporary": rng.choice([0, 1, None]),
            "service": rng.choice(services),
            "last_checked_at": rng.choice(
                [stamp.strftime(fmt), "", None, "junk", "2026-02-30 10:00:00"]),
            "size_bytes": rng.choice([0, 10**8, 1_500_000_000, 4 * 10**10, None]),
            "playable": rng.choice([True, False, None, 1]),
            "streamable": rng.choice([True, False, None]),
            "decrypt": rng.choice(["aes-ctr", "AES-CTR", "", None]),
        })
    return links


def _fuzz_results(n, seed=7):
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        out.append(link_health.ProbeResult(
            url="https://x/f", ok=rng.random() < 0.7,
            protocol=rng.choice(["progressive", "hls", "dash", "embed", "unusable"]),
            accepts_ranges=rng.random() < 0.5, cors_open=rng.random() < 0.5,
            latency_ms=rng.choice([0, 100, 150, 1575, 3000, 9000, -5]),
            download_speed_mbps=rng.choice([0, 1.5, 10, 20, 55.5, -1]),
            streamable=rng.random() < 0.6, downloadable=rng.random() < 0.6))
    return out


class WrapperFallbackTests(unittest.TestCase):
    def test_default_off_matches_python(self):
        if os.environ.get("RADD_RUST_LINK_RANK") == "1":
            self.skipTest("flag on in this process; parity class covers it")
        self.assertFalse(link_rank_fast.rust_active())
        for band in BANDS:
            for pkey in PKEYS:
                self.assertEqual(
                    link_rank_fast.score_batch(LINKS, band, pkey),
                    [tiers.score(l, band, pkey) for l in LINKS])
        self.assertEqual(link_rank_fast.playable_batch(LINKS),
                         [tiers.playable(l) for l in LINKS])
        self.assertEqual(link_rank_fast.band_of_batch(TEXTS),
                         [tiers.band_of(*t) for t in TEXTS])
        self.assertEqual(link_rank_fast.priority_band_key_batch(TEXTS),
                         [tiers.priority_band_key(*t) for t in TEXTS])
        results = _fuzz_results(50)
        self.assertEqual(
            link_rank_fast.score_link_batch(results, [0, 1] * 25, [1, 2, 3, 4, 0] * 10),
            [link_health.score_link(r, is_temporary=t, service_tier=s)
             for r, t, s in zip(results, [0, 1] * 25, [1, 2, 3, 4, 0] * 10)])

    def test_flag_on_without_extension_still_answers(self):
        code = (
            "import link_rank_fast as f;"
            "print(f.score_batch([{'kind':'direct','state':'active'}],'1080p'))"
        )
        env = dict(os.environ, RADD_RUST_LINK_RANK="1")
        out = subprocess.run([sys.executable, "-S", "-c", code],
                             cwd=os.path.dirname(os.path.abspath(__file__)),
                             env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "[140]")


@unittest.skipUnless(link_rank_fast.rust_active(),
                     "Rust extension not built/enabled in this process")
class RustParityTests(unittest.TestCase):
    def test_fixture_parity(self):
        for band in BANDS:
            for pkey in PKEYS:
                self.assertEqual(
                    link_rank_fast.score_batch(LINKS, band, pkey),
                    [tiers.score(l, band, pkey) for l in LINKS],
                    f"band={band} pkey={pkey}")
        self.assertEqual(link_rank_fast.playable_batch(LINKS, mega_decrypt=True),
                         [tiers.playable(l, mega_decrypt=True) for l in LINKS])
        self.assertEqual(link_rank_fast.band_of_batch(TEXTS),
                         [tiers.band_of(*t) for t in TEXTS])
        self.assertEqual(link_rank_fast.priority_band_key_batch(TEXTS),
                         [tiers.priority_band_key(*t) for t in TEXTS])

    def test_fuzz_parity_10k(self):
        links = _fuzz_links(10_000)
        for band, pkey in [("1080p", "1080p"), ("720p", "hd"),
                           ("unspecified", "unspecified"), ("sd", "360p")]:
            self.assertEqual(
                link_rank_fast.score_batch(links, band, pkey),
                [tiers.score(l, band, pkey) for l in links],
                f"band={band} pkey={pkey}")
        self.assertEqual(link_rank_fast.playable_batch(links),
                         [tiers.playable(l) for l in links])
        results = _fuzz_results(10_000)
        temps = [i % 2 for i in range(len(results))]
        tier_seq = [(i % 6) - 1 for i in range(len(results))]
        self.assertEqual(
            link_rank_fast.score_link_batch(results, temps, tier_seq),
            [link_health.score_link(r, is_temporary=t, service_tier=s)
             for r, t, s in zip(results, temps, tier_seq)])


class CallerSwitchTests(unittest.TestCase):
    """tiers.for_release/merge ride the batch boundary (2026-12-12).

    Runs flag-off in CI (Python fallback) and flag-on where the .so is
    built; either way the ladder must be the Python ladder exactly."""

    def test_tiers_batch_matches_python(self):
        for band in BANDS:
            for pkey in PKEYS:
                self.assertEqual(
                    tiers.score_batch(LINKS, band, pkey),
                    [tiers.score(l, band, pkey) for l in LINKS])
        self.assertEqual(tiers.playable_batch(LINKS, mega_decrypt=True),
                         [tiers.playable(l, mega_decrypt=True)
                          for l in LINKS])
        self.assertEqual(tiers.score_batch([], "1080p"), [])
        self.assertEqual(tiers.playable_batch([]), [])

    def test_for_release_and_merge_ladder(self):
        links = [
            {"stream_id": "a", "kind": "url", "state": "active",
             "service": "hubcloud"},
            {"stream_id": "b", "kind": "direct", "state": "active",
             "http_status": 206, "resumable": 1, "rank_score": 900,
             "service": "fsl_r2", "size_bytes": 1_500_000_000},
            {"stream_id": "c", "kind": "direct", "state": "dead",
             "rank_score": 999},
            {"stream_id": "d", "kind": "direct", "state": "active",
             "service": "vidbolt"},
        ]
        ladder = tiers.for_release({"quality": "1080p"}, links)
        tier = ladder["tiers"][0]
        self.assertEqual(tier["link"]["stream_id"], "b")
        self.assertEqual([b["stream_id"] for b in tier["backups"]],
                         ["d", "a"])
        self.assertEqual(tier["copies"], 4)
        merged = tiers.merge([ladder,
                              tiers.for_release({"quality": "720p"}, links)])
        self.assertEqual([t["band"] for t in merged["tiers"]],
                         ["1080p", "720p"])
        self.assertEqual(merged["auto"]["band"], "1080p")

    def test_flag_off_never_imports_wrapper(self):
        if os.environ.get("RADD_RUST_LINK_RANK") == "1":
            self.skipTest("flag on in this process")
        code = (
            "import sys, tiers;"
            "tiers.for_release({'quality':'1080p'},"
            "[{'kind':'direct','state':'active'}]);"
            "print('link_rank_fast' in sys.modules)"
        )
        env = {k: v for k, v in os.environ.items()
               if k != "RADD_RUST_LINK_RANK"}
        out = subprocess.run([sys.executable, "-S", "-c", code],
                             cwd=os.path.dirname(os.path.abspath(__file__)),
                             env=env, capture_output=True, text=True,
                             timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "False")


if __name__ == "__main__":
    unittest.main()
