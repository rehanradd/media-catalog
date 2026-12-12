#!/usr/bin/env python3
"""Rust release_descriptor twin (gradual #6): wrapper fallback + parity.

Flag OFF (default / CI): wrapper must answer exactly like Python.
Flag ON with .so present: batch parity on fuzz + edge rows.
"""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import release_descriptor as rd
import release_desc_fast as fast

ROWS = [
    ("Inception 2010 1080p BluRay x264 DTS-HD MA 5.1 -GROUP", "1080p", "x264",
     "12.5 GB", "", "", "English", ""),
    ("Wednesday S01E05 720p WEB-DL DD5.1 H.264 ESub -PEAK", "720p", "",
     "1.2 GB", "", "", "Hindi English", ""),
    ("Movie 2024 2160p UHD BluRay REMUX DV HDR10+ TrueHD Atmos 7.1 10bit HEVC",
     "2160p", "HEVC", "45 GB", "", "", "", ""),
    ("Show Season 2 Episode 01-08 Complete Pack 480p HDTV x265 AAC Dual Audio",
     "480p", "", "900 MB/E", "", "", "Hindi", ""),
    ("Film 2023 HDRip 720p x264 AAC [1.4GB] ESubs Watermarked", "720p", "",
     "", "", "", "", "hdhub4u"),
    ("Show Episode 01 - 720p", "", "", "", "", "", "", ""),
    ("One Piece (2026) 1080P [3.9GB] WEB-DL", "", "", "", "", "", "", ""),
    ("", "", "", "", "", "", "", ""),
    ("Télé Movie 1080p", "", "", "", "", "", "", ""),
    (None, 1080, None, None, None, None, None, None),
]


class WrapperTests(unittest.TestCase):
    def test_batch_matches_python(self):
        got = fast.describe_batch(ROWS)
        for row, g in zip(ROWS, got):
            self.assertEqual(g, rd.describe(*row), row)

    def test_single_describe(self):
        self.assertEqual(fast.describe("Movie 1080p WEB-DL", quality="1080p"),
                         rd.describe("Movie 1080p WEB-DL", quality="1080p"))

    @unittest.skipUnless(fast.rust_active(), "rust extension not active")
    def test_rust_fuzz_parity(self):
        random.seed(42)
        words = ("Movie Show Season Episode Complete Pack 1080p 720p 480p "
                 "2160p BluRay WEB-DL WEBRip HDTV CAM x264 x265 HEVC 10bit "
                 "HDR10+ DV Atmos DDP5.1 ESub Dual Audio Hindi English "
                 "S01E05 EP12 1.4GB REPACK v2 -PEAK [GROUP] PSA 2024 "
                 "Mini Series Finale mkv").split()
        rows = []
        for _ in range(3000):
            title = " ".join(random.choice(words)
                             for _ in range(random.randint(0, 14)))
            rows.append((title, random.choice(["1080p", "720p", ""]),
                         random.choice(["x264", ""]), "1.4 GB", "", "",
                         "Hindi", ""))
        got = fast.describe_batch(rows)
        for row, g in zip(rows, got):
            self.assertEqual(g, rd.describe(*row), row)


if __name__ == "__main__":
    unittest.main()
