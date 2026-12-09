# harpalgeo Google sitemaps enumeration — robots re-check §2 F6 (2026-12-09)

Branch `fix/harpalgeo-google-sitemaps`, from main `6496fba5`. Builds
robots re-check queue item Q10: the harpalgeo Google sitemaps enumerate
500 programs + 465 blog/detail pages. Own code from the report's call
shape — no copied code. The player URL is NOT built here (prior
assignment stands).

## Live proofs (2026-12-09, VM curl, browser UA)

- `GET https://harpalgeo.tv/assets/uploads/google_videos.xml` → 200,
  441,353 B, **500 `<loc>`**; `.../google_blog.xml` → 200, 176,473 B,
  **465 `<loc>`**. Same paths on `www.` also 200.
- CORRECTION to the report's shorthand: the live paths are
  `/assets/uploads/google_videos.xml` and `/assets/uploads/google_blog.xml`
  (bare domain). The root paths `/google_videos.xml` and
  `/google_blog.xml` 307-loop to themselves (plain curl, `-L`, cookie
  jar, Obscura `--stealth`, Referer/Accept headers, bare domain — all
  loop), exactly like `/sitemap.xml`'s 303 self-loop. The importer
  fetches only the `/assets/uploads/` paths and never `/sitemap.xml`.
- Homepage 200 (322 KB) and `/program/Bano` 200 (306 KB) at the same
  time — the site is up; only the sitemap roots loop.

## Code

`Fast_Fetch/import_harpalgeo.py`: `GOOGLE_VIDEOS_SITEMAP_PATH` /
`GOOGLE_BLOG_SITEMAP_PATH` (`/assets/uploads/...`), `BLOG_SITE_NAME =
"harpalgeo-blog"`; `parse_google_sitemap(xml)` — news-sitemap entries
`{loc, title, publication_date, keywords}` (CRLF-tolerant);
`program_url_from_episode_loc(loc, base_url)` —
`/program/<slug>/<id>` → `<base>/program/<slug>` (re-based onto the
registry live domain so the queue holds one origin); `programs_from_video_entries`
dedupes with the latest publication date; `sync_google_sitemaps_to_db`
fetches both files — video entries resolve to program URLs queued as
site='harpalgeo' (scraped=0, the queue the program scraper reads),
blog `/detail/<id>` pages inventoried as site='harpalgeo-blog' (never
in the program queue). Episode locs themselves are NOT stored as rows —
the sitemap file stays the episode inventory. Non-200 yields 0, never a
raise. `--sync-google-sitemaps` CLI flag (with the resolve_if_dead
retry on an empty sync, like --sync-programs).

## Tests

7 new tests in `Fast_Fetch/test_harpalgeo_import.py`
(`TestHarPalGeoGoogleSitemaps` — videos/blog parse from live-shaped
excerpts, entry without loc dropped, episode→program mapping incl.
re-basing and non-program None, dedupe + latest date, sync queues
programs + inventories blog rows with lastmod and asserts only the
`/assets/uploads/` paths are fetched, non-200 yields zero rows).
Full suite: 27 tests OK (20 existing + 7 new).

## Caveat

The 500/465 counts are the live `<loc>` counts at probe time. Backend
CI on the branch (run id in the parent report).
