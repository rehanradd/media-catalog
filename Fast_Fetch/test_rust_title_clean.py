"""Tests for title_clean_fast (Rust gradual replacement #2).

The wrapper must be a no-op by default: flag off (or Rust extension
missing) means the untouched Python title_clean answers, byte for byte.
When the extension IS built and the flag is on, every function must
match the Python twin on the fixture set below. Offline, stdlib only;
the Rust half is skipped (not failed) when no .so is present, because
Backend CI is stdlib-only by law and never builds Rust — parity on
>=10k real titles is proven on Frankfurt before any live enable.
"""

import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import title_clean
import title_clean_fast

TITLES = [
    ("Salaar - Part 1 (2023) Multi Audios [Tel + Tam + Mal + Kan] NF WeB-DL", None),
    ("Download Dhurandhar (2025) Hindi Dubbed 1080p WEB-DL", None),
    ("Wednesday Season 1 Complete Hindi Dubbed | Rogmovies Official", None),
    ("Avatar - 2 Guns Edition 720p [700MB]", None),
    ("Peaky Blinders - Season 6 Hindi Dubbed", None),
    ("Tom &amp; Jerry &#8217;s Big Chase (2021) 480p", None),
    ("Spider-Man: No Way Home (2021) English 2160p 4K UHD", None),
    (None, "Clean Title Wins (2024) Hindi"),
    ("", None),
    (None, None),
    ("Salaar Cease Fire Part 1)", None),
    ("Movie Name - Hindi Dubbed", None),
    ("Movie Name - Part 2", None),
    ("  Spaces   Everywhere   1080p  ", None),
    # 2026-12-12 Mumbai shadow edges: semicolon-less entity, Devanagari
    # combining marks in work_core.
    ("Ash &amp Dust (2024) Hindi", None),
    ("Tom &ampx Jerry &notit; Chase", None),
    ("हिन्दी Movie (2023) Hindi Dubbed", None),
]

SYNOPSES = ["/PLOT:", "/PLOT: The story begins.\n\n\nSecond para.", None, "Plain text.",
            # CRLF is one splitlines boundary, not a blank line.
            "First para.\r\nSecond line.\r\n\r\nNext para.", "a\rb", "a\x1cb"]
RATINGS = [None, True, "", "7.8", "7.8/10", "100", "25", "101", "0", "-3", "abc", 8.25]


class WrapperFallbackTests(unittest.TestCase):
    def test_default_off_matches_python(self):
        # This process imported the wrapper without the flag (CI law):
        # every answer must be the Python twin's, exactly.
        if os.environ.get("RADD_RUST_TITLE_CLEAN") == "1":
            self.skipTest("flag on in this process; parity class covers it")
        self.assertFalse(title_clean_fast.rust_active())
        for title, clean in TITLES:
            self.assertEqual(
                title_clean_fast.clean_display_title(title, clean),
                title_clean.clean_display_title(title, clean))
        self.assertEqual(
            title_clean_fast.work_cores([t or "" for t, _ in TITLES]),
            [title_clean.work_core(t or "") for t, _ in TITLES])

    def test_flag_on_without_extension_still_falls_back(self):
        # A fresh interpreter with the flag on but no importable .so must
        # still answer via Python (kill-switch / rollback proof). If the
        # .so happens to be built beside us, Rust answers instead — the
        # outputs must match Python either way.
        code = (
            "import sys; sys.path.insert(0, %r)\n"
            "import title_clean, title_clean_fast\n"
            "titles = %r\n"
            "for t, c in titles:\n"
            "    assert title_clean_fast.clean_display_title(t, c) == "
            "title_clean.clean_display_title(t, c), (t, c)\n"
            "    assert title_clean_fast.work_core(t or '') == "
            "title_clean.work_core(t or ''), t\n"
            "print('rust_active=', title_clean_fast.rust_active())\n"
        ) % (os.path.dirname(os.path.abspath(__file__)), TITLES)
        env = dict(os.environ, RADD_RUST_TITLE_CLEAN="1")
        out = subprocess.run(
            [sys.executable, "-S", "-c", code],
            capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)


class RustParityFixtureTests(unittest.TestCase):
    def test_rust_matches_python_when_built(self):
        try:
            import radd_title_clean_rs as rs
        except Exception:
            self.skipTest("Rust extension not built (expected in Backend CI)")
        for title, clean in TITLES:
            self.assertEqual(
                rs.clean_display_title(title, clean),
                title_clean.clean_display_title(title, clean), (title, clean))
            self.assertEqual(
                rs.work_core(title or ""), title_clean.work_core(title or ""), title)
        for text in SYNOPSES:
            self.assertEqual(
                rs.clean_synopsis(text), title_clean.clean_synopsis(text), text)
        for value in RATINGS:
            text = None if value is None or isinstance(value, bool) else str(value)
            self.assertEqual(
                rs.normalize_rating(text), title_clean.normalize_rating(value), value)
            self.assertEqual(
                rs.valid_rating(text), title_clean.valid_rating(value), value)
        for content_type in ["series", "complete_season", "movie", "", "SERIES"]:
            self.assertEqual(
                rs.work_family(content_type), title_clean.work_family(content_type))


if __name__ == "__main__":
    unittest.main(verbosity=2)
