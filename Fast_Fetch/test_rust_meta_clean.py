"""Tests for meta_clean_fast (Rust gradual replacement #4).

Wrapper must be a no-op by default: flag off (or extension missing)
means untouched Python redact/metadata_backfill answer exactly. When
the extension IS built and flag on, batch twins must match Python on
fixture + fuzz sets. Offline, stdlib only; Rust half skipped (not
failed) when no .so present — Backend CI never builds Rust; >=10k
parity + benchmark are proven on Frankfurt before any live enable.
"""

import os
import random
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import meta_clean_fast as fast
import metadata_backfill as mb
import redact

LIST_VALUES = [
    '["Action", "NETFLIX", "Hindi Dub", "Sci-Fi", "Animes", "Unknown"]',
    '["English", "Hindi", "Unknown", "Tamil"]',
    "Hindi, Unknown; Action",
    "Action|Drama/Sci-Fi;Comedy",
    '["Côte d\'Ivoire", "wp-content", "image.tmdb.org", "Drama"]',
    '["Adapted From A Manga", "Action & Adventure", "a-b-c", "X"]',
    "[NaN, Infinity, -Infinity, 5, true, null, \"Action\"]",
    '[[nested], {"a": 1}, "Action"]',
    "[1, 2.5, 100000000000000000000, -0]",
    '["a \\"quoted\\"", "back\\\\slash", "line\\nbreak"]',
    "[]", "{}", "", "   ", "Unknown", "unknown print", None,
    ["Action", "action", "ACTION", "Sci-Fi"] * 5,
    ["  English  ", "", "Unknown", None, 5, True],
    42, 3.5, True,
    '["İstanbul", "Ｋelvin", "Straße", "ﬀ", "①Action"]',
    "Amazon   Prime, Hindi  Dub",
    '{"genres": ["Action"]}',
    '["Action",]',
    "not json [at all",
    '["\\ud83d\\ude00 Smile", "Action"]',
]

TEXT_VALUES = [
    "  Some Director  ", "Unknown", " UNKNOWN ", "unknown print", "N/A",
    "", "   ", None, "India", "n.a.", "Not   Available", 0, 2026,
    "A  long   synopsis with\n\nnewlines\tand tabs " * 10,
    "ﬀ ﬁ ﬂ", "İstanbul", "Ｕｎｋｎｏｗｎ",
]

NAMES_VALUES = [
    '["A One", "B Two", "Unknown", "A One"]',
    "A One, B Two / C Three | D Four; E Five",
    "['Quoted Name', \"Dq Name\"]",
    "", None, "Unknown", "[]", ["X Y", " X  Y ", "Z"],
    '"Single Name"',
]

TITLE_VALUES = [
    "Dune: Part Two (2024) Hindi Dubbed 1080p",
    "Salaar - Part 1 (2023) Dual Audio WEB-DL",
    "İstanbul (2024)", "Ｋelvin Story", "Movie ( 1999 ) Uncut 4K",
    "One Piece Season 1", "", None, "A" * 50, "Title (20245)",
    "Film hindi-dubbed english dubbed web dl",
]

DATE_VALUES = [
    "2026-12-12", "12 Dec 2026", "1 Dec 2026", "01  Dec   2026",
    "December 1, 2026", "Dec 1, 2026", "01-Dec-2026", "29 Feb 2024",
    "29 Feb 2026", "31 Apr 2026", "1st Nov 2026", "2028-01-01",
    "1899-01-01", "12 december 2026", "12 DEC 2026", "2026-02-30",
    "May 5, 2017 (United States)", "", None, True, 20261212,
    "5 May 2017", "May 5,2017", "Sept 5, 2026", "Sep 5, 2026",
    "2027-12-31", "2028-12-31", "31 Dec 2027", "31 Dec 2028",
]

YEAR_VALUES = [
    2026, "2026", "2026-03-02", "Movie (2024)", "x2024", "20245",
    "1899", "2101", None, True, "Season 2023 Episode", "_2024_",
    "2024a", "a 2024 b",
]

SCRUB_VALUES = [
    "Action", "Dune Part Two 2024 Hindi Dubbed",
    "Watch on Rogmovies Official", "Movie – vegamovies.is",
    "OfficialRogmovies", "HDHub4uIndia presents", "All Direct Links",
    "Direct Links", "Google Drive", "Server", "Stream Server",
    "Prahaar Stream Server Cineverse", "Title S01E01 Server 03",
    "JoJo&#8217;s Bizarre Adventure", "&amp;#8217; escaped",
    "Ra.One", "Mr.Fang", "B.Tech", "The.Shadow.Effect.2017..XviD.AC3",
    "Movie | .is", "Free on .", "Kidnapping Inc.", "C.I.D.",
    "From", "Rush Hour", "Check In", "Title: The Movie",
    "उपलब्ध सिर्फ़ पर | Dual Audio", "Movie () [] {}",
    "Title - - Hindi", "Title | | Hindi", "x264 | .is",
    "Download from 7starhd", "bestx.stream presents Movie",
    "Movie and vegamovies.com", "Movie - someunknownsite.xyz",
    "Online Stream 2", "watch online", "Single Server Links",
    "Title = Direct Link", "A &amp; B", "Tom &amp;amp; Jerry",
    "&#x1F600; Smile", "Caf&eacute; Society", "Naïve &ndash; Test",
]

TOKEN_LISTS = [
    ["Action", "action", "Sci-Fi", "NETFLIX", "Animes", 5, 2.5, True,
     None, ["nested"], {"a": 1}, "Côte d'Ivoire", "a-b-c", "X",
     "Adapted From Manga", "wp-content"],
    ["Action"] * 20,
    [],
]


def _fuzz_list_values(n, seed=20261212):
    rng = random.Random(seed)
    tokens = ["Action", "Drama", "Sci-Fi", "NETFLIX", "Hindi Dub",
              "Unknown", "Animes", "English", "Tamil", "wp-content",
              "Adapted From A Novel", "Comedy", "Côte d'Ivoire",
              "Action & Adventure", "a-b-c-d", "X", "Completed",
              "İstanbul", "Ｋorea", "ﬀilm", "Straße", "2024", "S01",
              "image.tmdb.org", "Ongoing", "Dual Audio", "Thriller"]
    out = []
    for _ in range(n):
        picked = [rng.choice(tokens) for _ in range(rng.randint(0, 6))]
        shape = rng.randint(0, 3)
        if shape == 0:
            out.append('["' + '", "'.join(picked) + '"]' if picked else "[]")
        elif shape == 1:
            out.append(", ".join(picked))
        elif shape == 2:
            out.append(picked)
        else:
            out.append("; ".join(picked))
    return out


def _fuzz_dates(n, seed=7):
    rng = random.Random(seed)
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug",
              "Sep", "Sept", "Oct", "Nov", "Dec", "January", "December",
              "Smarch"]
    out = []
    for _ in range(n):
        y = rng.choice([1899, 1900, 1999, 2024, 2026, 2027, 2028, 2100])
        m = rng.randint(1, 13)
        d = rng.randint(0, 32)
        shape = rng.randint(0, 4)
        if shape == 0:
            out.append(f"{y:04d}-{m:02d}-{d:02d}")
        elif shape == 1:
            out.append(f"{d} {rng.choice(months)} {y}")
        elif shape == 2:
            out.append(f"{rng.choice(months)} {d}, {y}")
        elif shape == 3:
            out.append(f"{d:02d}-{rng.choice(months)}-{y}")
        else:
            out.append(f"{d} {rng.choice(months)} {y} junk")
    return out


def _check_all(case, list_values, text_values, dates):
    case.assertEqual(fast.public_list_batch(list_values),
                     [redact.public_list(v) for v in list_values])
    case.assertEqual(fast.curate_genres_batch(list_values),
                     [redact.curate_genres(v) for v in list_values])
    case.assertEqual(fast.clean_text_list_batch(list_values),
                     [redact.clean_text_list(v) for v in list_values])
    case.assertEqual(fast.is_placeholder_batch(text_values),
                     [redact.is_placeholder_value(v) for v in text_values])
    case.assertEqual(fast.clean_text_value_batch(text_values),
                     [redact.clean_text_value(v) for v in text_values])
    case.assertEqual(fast.mb_clean_text_batch(text_values),
                     [mb.clean_text(v) for v in text_values])
    case.assertEqual(fast.mb_clean_text_batch(text_values, max_len=10),
                     [mb.clean_text(v, max_len=10) for v in text_values])
    case.assertEqual(fast.mb_split_names_batch(NAMES_VALUES),
                     [mb.split_names(v) for v in NAMES_VALUES])
    case.assertEqual(fast.mb_parse_genres_batch(list_values),
                     [mb.parse_genres(v) for v in list_values])
    case.assertEqual(fast.mb_normalize_title_batch(TITLE_VALUES),
                     [mb.normalize_title(v) for v in TITLE_VALUES])
    case.assertEqual(fast.mb_normalize_release_date_batch(dates),
                     [mb.normalize_release_date(v) for v in dates])
    case.assertEqual(fast.mb_parse_year_batch(YEAR_VALUES),
                     [mb.parse_year(v) for v in YEAR_VALUES])
    case.assertEqual(fast.scrub_text_batch(SCRUB_VALUES),
                     [redact.scrub_text(v) for v in SCRUB_VALUES])
    case.assertEqual(fast.clean_tokens_batch(TOKEN_LISTS),
                     [redact._clean_tokens(list(t)) for t in TOKEN_LISTS])


class WrapperFallbackTests(unittest.TestCase):
    def test_default_off_matches_python(self):
        if os.environ.get("RADD_RUST_META_CLEAN") == "1":
            self.skipTest("flag on in this process; parity class covers it")
        self.assertFalse(fast.rust_active())
        _check_all(self, LIST_VALUES, TEXT_VALUES, DATE_VALUES)

    def test_flag_on_without_extension_still_answers(self):
        code = (
            "import meta_clean_fast as f;"
            "print(f.public_list_batch(['[\"Action\", \"NETFLIX\"]']))"
        )
        env = dict(os.environ, RADD_RUST_META_CLEAN="1")
        out = subprocess.run([sys.executable, "-S", "-c", code],
                             cwd=os.path.dirname(os.path.abspath(__file__)),
                             env=env, capture_output=True, text=True,
                             timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "['[\"Action\"]']")


@unittest.skipUnless(fast.rust_active(),
                     "Rust extension not built/enabled in this process")
class RustParityTests(unittest.TestCase):
    def test_fixture_parity(self):
        _check_all(self, LIST_VALUES, TEXT_VALUES, DATE_VALUES)

    def test_fuzz_parity_10k(self):
        _check_all(self, _fuzz_list_values(10_000), TEXT_VALUES * 50,
                   _fuzz_dates(10_000))


class DedupeMemoTests(unittest.TestCase):
    """Repeats cross once and memoize; needle change invalidates."""

    def test_repeats_exact_and_mutable_copy(self):
        values = ['["Action", "NETFLIX"]'] * 50 + ['["Drama"]'] * 50
        out = fast.curate_genres_batch(values)
        self.assertEqual(out, [redact.curate_genres(v) for v in values])
        out[0].append("MUTATED")
        again = fast.curate_genres_batch(values[:1])
        self.assertNotIn("MUTATED", again[0])

    def test_needle_change_invalidates_memo(self):
        before = fast.scrub_text_batch(["Movie Zzzbrandx"] * 3)
        self.assertEqual(before, [redact.scrub_text("Movie Zzzbrandx")] * 3)
        old = redact.needles()
        try:
            redact.set_needles(set(old) | {"zzzbrandx"})
            after = fast.scrub_text_batch(["Movie Zzzbrandx"] * 3)
            self.assertEqual(
                after, [redact.scrub_text("Movie Zzzbrandx")] * 3)
            self.assertNotEqual(after, before)
        finally:
            redact.set_needles(old)


class CallerSwitchTests(unittest.TestCase):
    """redact.project/project_many/scrub + catalog list fields ride the
    batch boundary; answers identical flag off (Python) or on (Rust)."""

    ROWS = [
        {"id": 1, "title": "Inception Rogmovies", "clean_title": "Inception",
         "genres": '["Action", "NETFLIX"]', "language": "English, Unknown",
         "country": "Unknown", "industry": "Hollywood",
         "synopsis": "A thief. /PLOT", "source_site": "rogmovies"},
        {"id": 2, "title": "Dune – vegamovies.is", "clean_title": "Dune",
         "genres": '["Sci-Fi", "Animes"]', "language": '["Hindi", "Unknown"]',
         "country": "India", "industry": "Unknown", "synopsis": None},
    ]

    def test_project_many_matches_single(self):
        many = redact.project_many([dict(r) for r in self.ROWS], "post_brief")
        single = [redact.project(dict(r), "post_brief") for r in self.ROWS]
        self.assertEqual(many, single)
        self.assertNotIn("source_site", many[0])
        self.assertEqual(many[0]["genres"], '["Action"]')

    def test_scrub_tree_batch(self):
        tree = {"title": "A Vegamovies", "genres": ["Action", "NETFLIX"],
                "languages": "Hindi, Unknown", "source_site": "x",
                "nested": [{"label": "B HubCloud", "country": None}]}
        self.assertEqual(
            redact.scrub(tree),
            {"title": "A", "genres": ["Action"], "languages": "Hindi",
             "nested": [{"label": "B", "country": ""}]})

    def test_catalog_cleaned_fields(self):
        import catalog_api
        works = [{"genres": '["Action", "NETFLIX"]',
                  "languages": "Hindi, Unknown", "country": "Unknown",
                  "industry": "Bollywood"},
                 {"genres": None, "languages": None, "country": "India",
                  "industry": None}]
        self.assertEqual(catalog_api._cleaned_work_fields(works), [
            {"genres": ["Action"], "languages": ["Hindi"],
             "country": None, "industry": "Bollywood"},
            {"genres": [], "languages": [], "country": "India",
             "industry": None}])

    def test_flag_off_never_imports_wrapper(self):
        code = ("import sys, redact;"
                "redact.project({'id': 1, 'title': 'X',"
                " 'genres': '[\"Action\"]'}, 'post_brief');"
                "print('meta_clean_fast' in sys.modules)")
        env = {k: v for k, v in os.environ.items()
               if k != "RADD_RUST_META_CLEAN"}
        out = subprocess.run([sys.executable, "-S", "-c", code],
                             cwd=os.path.dirname(os.path.abspath(__file__)),
                             env=env, capture_output=True, text=True,
                             timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "False")


if __name__ == "__main__":
    unittest.main()
