# Phase C — mp4moviez harvest prep (2026-12-10)

Lane: Phase C harvester, mp4moviez only. Branch `fix/phaseC-mp4moviez-detail-re`,
from main `c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full report: `~/workspace/scraper-fix-backfill/phaseC-mp4moviez-20261210.md`.

## What the dry run proved (Frankfurt, 2026-12-10 00:48–01:10 UTC)

- Sitemap live: robots.txt on .si → index → 2 sub-sitemaps, 30,000 + 2,966
  = 32,966 raw locs. Distinct posts (`/c<id>/`): 16,079. Bare `-hd-<id>.html`
  locs are the same posts' variant pages, not extra posts.
- Live base moved: `.mobi` homepage 301s to `www.mp4moviez.software`
  (sitemap/post/dl.php all resolve there via 301; urllib follows).
- Chain works end to end for live posts: post → `-hd-` variant → `dl.php`
  302 → fastxmp4 200, real MP4 (Marshals id 60944: 4 releases / 4 sources;
  ids 317, 50000, 60000 with exact titles: 200, 452–683 MB files).
  `dl.php` mint is title-sensitive — a wrong title mints a URL that 404s;
  always store the href verbatim from the `-hd-` page, never construct it.
- 1080p still dead: links4mad.com 301s to links4mad.online, which does not
  resolve from Frankfurt. No working 1080p route; none stored.
- Random 400-post sample of the old queue: 386 OK (96.5%), 14 no-links
  (3.5%), 0 transport failures; 1,526 releases / 1,526 sources (3.95/post).
  No-links posts are unrecoverable via this route: the `-hd-` page serves
  the post page again (0 dl.php anchors, verified on 4 samples + Survive).

## Code changes in this branch

1. `DETAIL_RE` slug charset `[A-Za-z0-9._()-]` → `[^/]+?` — the old charset
   silently dropped 2,183 /c posts (slugs with `:`, full-width `＋`, accented
   and small-caps letters). Queued with fix: 16,079 (was 13,896).
2. New `_quote_url()` in `_request()` (and the Referer header): percent-encode
   non-ASCII in fetch URLs. Without it, 67 of 100 newly-queued posts failed
   as `UnicodeEncodeError` transport errors; with it the same sample is
   98 OK / 2 no-links / 0 transport failures (392 releases / 392 sources).
3. `BASE_URL` `.mobi` → `.software` (live base moved); docstring updated
   with the 10 Dec measurements. `DL_HOST` kept at `.locker` (301s fine;
   the play-time unwrapper keys on it — do not move without checking it).

## Projected harvest (with this branch)

- Queued: 16,079 posts. Expected parsable ~15,549; expected new posts
  ~11,786 (12,182 sitemap ids not held); expected releases/sources
  ~61,500 each (1 source per release, 240/360/480/720p). Expected no-links
  failures ~530 (emptied old posts). Held now (Mumbai, mode=ro): 4,125 posts
  / 21,121 releases / 23,385 sources; all 3,897 held title ids still in the
  sitemap, 0 gone.

## Merge-time verification owed (NOT fixed here)

- **Adult-flag coverage for the `(18＋)` marker.** 1,280 of the 2,183
  newly-queued posts (59%) carry the site's `(18＋)` / `[18＋]` marker, but
  the importer's `ADULT_RE` flags only 77 of 2,183 (3.5%) — the full-width
  `＋` (U+FF0B) is not an ASCII `+`. Before these rows merge, verify that
  merge-time flag derivation (`is_adult_title()` / `audit_adult_flags.py`)
  catches the full-width marker, or ~1,200 adult-marked titles enter the
  catalog unflagged. Do not merge this branch's harvest until that check
  is done.
- Stored `dl.php` source URLs for non-ASCII titles carry raw Unicode in the
  `title=` query (the importer stores hrefs verbatim, never fetches them).
  The play-time unwrapper must quote them before fetching, or those titles
  fail the same `UnicodeEncodeError` at play time.

## Tests

- `test_mp4moviez_live_import.py`: 20 tests, all OK (2 new: punctuated /
  non-ASCII sitemap + slug; `_quote_url` encoding + ASCII passthrough).
- Neighbours OK: `test_mp4moviez_import.py`, `test_convert_mp4moviez.py`,
  `test_unwrap_mp4moviez.py`, `test_ci_manifest.py` (10 tests).

## Merge-blocker resolution (2026-12-10, merge coordinator)

The "Merge-time verification owed" section above is FIXED on this branch:

- `fast_fetch.ADULT_TITLE_PATTERNS`: `\b18\s*\+` → `\b18\s*[+\uFF0B]`
  (U+FF0B FULLWIDTH PLUS SIGN). Same token, not a new one — the site's
  marker is `(18＋)`, and the merge-time derivation (`is_adult_title()` /
  `audit_adult_flags.py`, which both read this list) now catches it.
- Importer `ADULT_RE`: added the `|\b18\s*[+\uFF0B]` alternative, so
  harvest-time flagging matches too.
- `unwrap_mp4moviez.py`: `_quote_url()` added and used in
  `resolve_mp4moviez_dl` (raw-Unicode `title=` no longer dies as a
  swallowed UnicodeEncodeError at play time); `DL_HOSTS` gains
  `mp4moviez.software` / `www.mp4moviez.software` (live base moved
  `.mobi` → `.software` 2026-12-10; new harvests store dl.php hrefs there).
- Registry: `domain_registry.json` on this branch is now the live 56-site
  content (was the stale 36-site file on main, which had no mp4moviez
  entry at all) with mp4moviez `active_base_url` corrected to
  `https://www.mp4moviez.software/` (+ rotation/tld/notes). The live file
  itself was NOT edited — the fix lands via this branch's merge; the live
  tree picks it up on the next fast-forward.
- Tests pinning it: `test_mp4moviez_live_import.py`
  (`test_full_width_18_plus_title_flagged`), `test_unwrap_mp4moviez.py`
  (`.software` host + raw-Unicode resolve),
  `test_database.py::AdultPatternSplitDecisionTests.test_full_width_18_plus_flags_like_ascii`.
