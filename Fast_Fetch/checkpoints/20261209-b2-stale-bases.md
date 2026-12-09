# 2026-12-09 — B2 branch 7: stale bases / counts (rank 21)

Branch `fix/b2-stale-bases`, from main `78f2dd1d`. No resolver files touched.

## 5movierulz (`import_5movierulz.py`)

- Base `.green` → `.hospital`: `BASE_URL = "https://www.5movierulz.hospital"`
  (verified 2026-12-09, Frankfurt: `.green` 301s to `.hospital`, which
  answers 200).
- Registry resolution added (castle/megacartoons pattern): the module now
  bootstraps `Fast_Fetch` onto `sys.path` and imports `get_active_base_url`
  from `domain_resolver` (try/except fallback returns the hardcoded default
  offline); new `_resolve_base(base_url, registry_path)`; `sync_catalog`
  resolves the base once and threads it through `_iter_year_posts(year,
  base)`; an explicit `base_url` still wins. The next rotation no longer
  silently kills the harvest.
- Registry entry added for `5movierulz` (live, `http_200`, tld_history
  green → hospital, rotation_history recorded).
- Tests: `test_5movierulz_import.py` 50 OK (was 48; new: the year shelves
  are fetched from `.hospital` never `.green`; the registry base wins over
  the hardcoded default and an explicit base wins over the registry).
  The old hostname assertion (`www.5movierulz.green`) updated to `.hospital`.

## moviesflix (`import_moviesflix.py`)

- Base `.casa` → `moviesflix11.com`: `BASE_URL`, the module docstring, and
  `MOVIE_URL_RE` all moved (the regex would otherwise reject the
  importer's own detail URLs). `.casa` 301s to `moviesflix11.com`
  (verified 2026-12-09).
- Registry entry added for `moviesflix` (live, `http_200`).
- No test file exists for this importer; verified by import + regex check
  (new host matches, old host rejected). No registry resolution wired here
  (per the lane spec — base move + registry entry only).

## pagalmovies (`import_pagalmovies.py`)

- Base `.casa` → `.garden`: `BASE_URL = "https://www.pagalmovies.garden"`
  (verified 2026-12-09). `SITE_HOST_RE` already matches any
  `pagalmovies.<tld>`, so old-origin queued URLs still belong.
- Registry entry added for `pagalmovies` (live, `http_200`, tld_history
  fit → casa → garden).
- Tests: `test_pagalmovies_import.py` 65 OK (the live-origin test now pins
  `.garden` and accepts `.garden` + `.casa` + `.fit` hosts).

## levidia (`import_levidia.py`)

- The dead sitemap fetch is gone: `sync_catalog` no longer calls
  `_iter_sitemap_locs(SITEMAP_URL)` (one wasted 404 per run — the site
  answers 404 for `/sitemap.xml`, verified 2026-12-09) and enumerates
  straight from the homepage + `/?tab=top&v=all&page=N` fallback
  (`max_pages=3` kept). `SITEMAP_URL` is kept as a retired constant with a
  comment; the generic `_iter_sitemap_locs` walker stays (tested, and the
  house rule is never to delete a parser). Docstring updated.
- Tests: `test_levidia_import.py` 40 OK (the old "sitemap preferred when
  present" test is replaced by one pinning that `/sitemap.xml` is never
  fetched and the first fetch is the homepage).
- Playback stays browser-only (go.php single-use tokens) — no resolver
  built, per the lane spec.

## Counts

- `import_filmyhit.py` docstring: sitemap 20,997 → **22,547** URLs
  (re-counted 2026-12-09, Frankfurt); the 2026-10-29 breakdown is now
  explicitly marked as the old-count breakdown.
- `import_filmywap.py` docstring 1,584 → 2,886 was done on branch 6
  (`fix/b2-subtitles`), not repeated here.
- Tests: `test_filmyhit_import.py` 32 OK.
- Registry site count 33 → 36 (`test_domain_resolver.py` count test
  updated `33` → `36` and renamed).

## What this does NOT capture

- moviesflix/pagalmovies: no registry resolution wired (5movierulz only,
  per spec) — a future rotation still needs a one-line base move in those
  two files, though the registry now records the live base.
- levidia: nothing new — enumeration route fixed, playback unchanged.

## Verification

- Local: 5movierulz 50 OK, pagalmovies 65 OK, levidia 40 OK, filmyhit
  32 OK, `test_domain_resolver.py` 103 OK (re-run after the count update),
  `test_docs_invariants.py` OK (see lane report).
- Backend CI on the branch tip: see the lane report
  (`~/workspace/scraper-fix-backfill/lane-B2-existing-importer-fixes.md`).
