"""Tests for search_group_fast (Rust gradual replacement #5).

Wrapper must be a no-op by default: flag off (or extension missing /
too old) means untouched Python title_clean answers exactly. When the
extension IS built and flag on, grouping must match Python exactly —
same groups, same member order, same group order — on fixture + fuzz
sets. Offline, stdlib only; Rust half skipped (not failed) when no
.so present — Backend CI never builds Rust; >=10k parity + benchmark
are proven on Frankfurt before any live enable.
"""

import os
import random
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import search_group_fast as fast
import title_clean

FIXTURE = [
    {"id": 1, "clean_title": "Salaar", "year": 2023,
     "content_type": "movie", "release_count": 5, "source_count": 2},
    {"id": 2, "clean_title": "Salaar: Part 1 – Ceasefire (2023) Hindi Dubbed",
     "year": 2023, "content_type": "movie",
     "release_count": 9, "source_count": 3},
    {"id": 3, "clean_title": "Dune", "year": 1984,
     "content_type": "movie", "release_count": 4, "source_count": 1},
    {"id": 4, "clean_title": "Dune", "year": 2021,
     "content_type": "movie", "release_count": 20, "source_count": 8},
    {"id": 5, "clean_title": "Dune", "year": None,
     "content_type": "movie", "release_count": 1, "source_count": 0},
    {"id": 6, "clean_title": "Avatar", "year": 2009,
     "content_type": "movie", "release_count": 7, "source_count": 2},
    {"id": 7, "clean_title": "Avatar: The Way of Water", "year": 2022,
     "content_type": "movie", "release_count": 11, "source_count": 4},
    {"id": 8, "clean_title": "Spider Man Homecoming", "year": 2017,
     "content_type": "movie", "release_count": 6, "source_count": 2},
    {"id": 9, "clean_title": "Spider-Man: Homecoming 1080p WEB-DL",
     "year": 2017, "content_type": "movie",
     "release_count": 6, "source_count": 2},
    {"id": 10, "clean_title": "Dark S01E05", "year": 2017,
     "content_type": "series", "release_count": 3, "source_count": 1},
    {"id": 11, "clean_title": "Dark", "year": 2017,
     "content_type": "movie", "release_count": 3, "source_count": 1},
    {"id": 12, "clean_title": "", "year": 2020,
     "content_type": "movie", "release_count": 1, "source_count": 0},
    {"id": 13, "clean_title": "1080p Hindi Dubbed", "year": 2020,
     "content_type": "movie", "release_count": 2, "source_count": 0},
    {"id": 14, "title": "İstanbul &amp; Co (2024)", "year": "2024",
     "content_type": "complete_season",
     "release_count": "4", "source_count": 1.9},
    {"id": 15, "clean_title": "Chain Film", "year": 2020,
     "content_type": "movie", "release_count": 1, "source_count": 0},
    {"id": 16, "clean_title": "Chain Film", "year": 2021,
     "content_type": "movie", "release_count": 1, "source_count": 0},
    {"id": 17, "clean_title": "Chain Film", "year": 2022,
     "content_type": "movie", "release_count": 1, "source_count": 0},
]


def _ids(groups):
    return [[int(c["id"]) for c in group] for group in groups]


def _fuzz_candidates(count, seed=20261212):
    rng = random.Random(seed)
    words = ("love story night city king dark heart dream star moon "
             "river fire shadow secret journey revenge hero magic "
             "dragon tiger iron gold crystal velvet crimson azure "
             "salaar dune avatar spider iron man cease fire").split()
    out = []
    for i in range(count):
        title = " ".join(rng.choice(words).title()
                         for _ in range(rng.choice([1, 2, 2, 3, 3, 4])))
        if rng.random() < 0.2:
            title += f" Part {rng.randint(1, 4)}"
        if rng.random() < 0.15:
            title += f" ({rng.randint(1980, 2026)})"
        if rng.random() < 0.1:
            title += rng.choice(
                [" Hindi Dubbed", " 1080p WEB-DL", " [English]", " S01E05"])
        out.append({
            "id": i + 1,
            "clean_title": title,
            "year": rng.choice([None, 1984, 1999, 2015, 2020, 2021, 2024]),
            "content_type": rng.choice(
                ["movie", "movie", "series", "complete_season", ""]),
            "release_count": rng.randint(0, 50),
            "source_count": rng.randint(0, 20),
        })
    # Duplicate prints of the same work (~10%).
    for j in range(count // 10):
        dup = dict(out[rng.randrange(count)])
        dup["id"] = count + j + 1
        out.append(dup)
    rng.shuffle(out)
    return out


class CallerSwitchTests(unittest.TestCase):
    def test_serve_callers_use_wrapper(self):
        # viewer/catalog_api/panel_feed group through the wrapper
        # (flag off = Python answers); dedup_fold stays Python.
        import catalog_api
        import panel_feed
        import viewer

        for module in (viewer, catalog_api, panel_feed):
            self.assertIs(module.title_clean, fast, module.__name__)


class DefaultOffTests(unittest.TestCase):
    def test_flag_off_means_python(self):
        if os.environ.get("RADD_RUST_SEARCH_GROUP") == "1":
            self.skipTest("flag on in this process")
        self.assertFalse(fast.rust_active())
        self.assertEqual(_ids(fast.group_work_rows(FIXTURE)),
                         _ids(title_clean.group_work_rows(FIXTURE)))

    def test_flag_on_without_so_still_answers(self):
        code = (
            "import sys; sys.path.insert(0, %r);"
            "import search_group_fast as f, title_clean as t;"
            "rows=[{'id':1,'clean_title':'Dune','year':2021},"
            "{'id':2,'clean_title':'Dune','year':2021}];"
            "print([[c['id'] for c in g] for g in f.group_work_rows(rows)]"
            "== [[c['id'] for c in g] for g in t.group_work_rows(rows)])"
            % os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ, RADD_RUST_SEARCH_GROUP="1")
        out = subprocess.run([sys.executable, "-S", "-c", code],
                             capture_output=True, text=True, env=env,
                             timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "True")


@unittest.skipUnless(fast.rust_active(),
                     "Rust extension not built / flag off")
class RustParityTests(unittest.TestCase):
    def test_fixture_parity(self):
        self.assertEqual(_ids(fast.group_work_rows(FIXTURE)),
                         _ids(title_clean.group_work_rows(FIXTURE)))

    def test_fuzz_parity_10k(self):
        # 10k candidates in search-sized batches (cap is 1000) plus
        # one whole 10k grouping for the quadratic path.
        cands = _fuzz_candidates(10_000)
        for start in range(0, len(cands), 1000):
            batch = cands[start:start + 1000]
            self.assertEqual(
                _ids(fast.group_work_rows(batch)),
                _ids(title_clean.group_work_rows(batch)),
                f"batch at {start}")
        self.assertEqual(_ids(fast.group_work_rows(cands)),
                         _ids(title_clean.group_work_rows(cands)))


if __name__ == "__main__":
    unittest.main()
