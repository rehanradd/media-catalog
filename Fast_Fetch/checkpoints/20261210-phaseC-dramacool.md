# Phase C — dramacool harvest prep (2026-12-10)

Lane: Phase C harvester, dramacool only. Branch `fix/phaseC-dramacool`,
from main `c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full report: `~/workspace/scraper-fix-backfill/phaseC-H3-20261210.md`.

## What the dry run proved (Frankfurt, 2026-12-10 01:25–01:31 UTC)

- Enumeration live and reconciled three ways:
  - Sitemap index: post-sitemap1..4 (201 + 200 + 200 + 119 = **720 locs**)
    and series-sitemap1..4 (also 720 locs). Sub-sitemap 5s are 404 both
    sides — the index grew from 3+3 (Oct) to 4+4.
  - WP-JSON `/wp-json/wp/v2/posts`: **X-WP-Total 719**, all 719 links inside
    the post sitemaps, 0 WP-only.
  - The one post-sitemap loc outside WP-JSON is the homepage
    (`https://dramacool.li/`, correctly dropped by the sync filter).
- **The series sitemaps add ZERO new works — the "new enumeration route"
  is a duplicate route.** Series locs are `/series/<slug>-<year>/` while
  post locs are `/<slug>-watch-full-.../`; URL sets are disjoint, but the
  3-pair live check proves they are the same 720 works: identical h1
  title+year on the series page and the watch page, and the series page
  carries NO `cs-player` `data-post-id` (the player lives only on the watch
  page). The importer's existing decision to queue post sitemaps only is
  correct and is already pinned by `test_only_watch_pages_are_queued`.
  No enumeration code was changed — changing it would file every work twice.
- Crawl 60 (post-sitemap order): **60 pages, 60 posts, 1,104 releases
  (18.4/post — one release per episode), 1,104 sources, 0 failed, 0
  subtitle sources**. Every source is service `csplayer`, playback type
  embed: the per-episode player bridge (`data-post-id` + player script).
  `player_post_id` stored in raw_meta on **60/60** crawled posts.
- Subtitles are 0 as documented: the player's subtitle config ships
  placeholder base URLs and no .vtt/.srt/.ass URL appears in the server
  HTML. The subtitle tracks live on the Blogger feed (see below), not on
  the watch page — nothing is invented to paper over that.
- 90 live slugs carry non-ASCII CJK/Thai characters (percent-encoded in the
  sitemap, decoded by the importer). The decoded slug join is what
  reconciles held vs live (see §Projected harvest).

## Code changes in this branch

1. Docstring: sitemap counts 3+3 → 4+4, 720 locs, WP-JSON 719 agreement,
   series-sitemap verdict (same works, zero new), and the cracked stream
   route (below).
2. New `blogger_feed_url(blog_id, post_id)` pure helper + `BLOGGER_FEED_URL`
   template + `CONFIRMED_BLOGGER_BLOG_IDS` — the URL shape for the
   harvester that follows. No feed is fetched here: no blogId is published
   on the watch page itself (it comes from the hls01 css.js Config array).

**Stream route — CRACKED 2026-12-10 (cf-crack lane C, recorded, NOT
re-cracked):** watch page → `<div id="cs-player"
data-post-id="<19-digit>">` → Blogger JSON feed
`https://www.blogger.com/feeds/<blogId>/posts/default/<postId>?alt=json`
(no key; blogId from the hls01 css.js Config — try each id in the array,
the right one returns 200; confirmed blog `4725670833272127576`) → entry
content lists one direct file per episode + subtitle `.vtt` files on
`dramasub.top` (per episode, per language). Proven: The Boy Next World —
12 MP4s on `hugh.cdn.rumble.cloud`, E01/E06/E12 Range 206, no token/expiry;
Who's The Boss (2026) — sooplive HLS manifest, 20,938 B, 433 segments.
The harvester needs only this helper plus the stored `player_post_id`.

**Tests (local, HATCH):** `test_dramacool_import.py` **34 tests OK** (was
33, +1: Blogger feed URL shape, int + str ids, confirmed blog listed).
Neighbours OK: `test_docs_invariants.py` (22 tests — required the
CONTINUITY.md session-file bump 450 → 451 for this checkpoint).

## Projected harvest (with this branch)

- Queued: 719 works. Held now (Mumbai, mode=ro): **507 posts / 10,432
  releases**. Decoded-slug join: all 507 held slugs still live, 0 gone,
  **212 new works** (719 − 507). (A naive join says 80 held-gone — that is
  an encoding artifact: the held slugs are percent-encoded, the live ones
  decoded. The decoded join is the true one.)
- Expected parsable ~719 (100% on the 60-sample; 0 failures). Releases
  ~13,200 (18.4/post) — one per episode, each carrying the cs-player
  bridge; sources the same count until the Blogger harvester lands, which
  turns each bridge into direct MP4/HLS files + subtitle tracks.
- The Blogger-feed follow-up is a separate harvester lane: per post, fetch
  the css.js Config blog ids (with the watch page as Referer — the player
  JS 403s without one), try each blog id against the stored
  `player_post_id`, store the Rumble/sooplive file per episode + the
  dramasub.top .vtt tracks. Do not re-crack what lane C already proved.

## Merge-time verification owed (NOT fixed here)

- **Adult-flag coverage: nothing to catch.** 0 `(18+)` / `(18＋)` markers
  in all 719 slugs; the 4 adult-word slugs are all `uncut` editions
  (the-sign-uncut, queendom-uncut-ver, eye-contact-uncut-ver,
  b-friend-uncut — `uncut` is an edition label, correctly unflagged by
  both the importer and merge-time `is_adult_title()`). Crawled 60 titles:
  0 flagged. The mp4moviez full-width trap does not reproduce here.
  No flag rule was changed.
- Harvest run itself is NOT done — dry-run-only by task order. The real run
  is `sync` (queue 719) + `crawl` (staging DB `dramacool.db`) +
  `export_staging` + merge, on Frankfurt, with the Phase C §3 hard stops.

## What was NOT done

- No live DB writes, no API/panel restarts, no merges, no `/opt/radd-stream`
  contact, no Frankfurt checker contact, no JAV work. No resolver files
  touched. No Blogger feed fetched (the route is recorded + keyed, not
  built — that is the follow-up harvester lane).
- No adult-flag rule changed. No enumeration change: the series-sitemap
  route was measured and is a duplicate, not a gap.
