# B2 kuttymovies — 2026-12-09

Phase B lane B2, branch `fix/b2-kuttymovies`. The importer queued only
the first sitemap (905 of 1,808 posts) and stored the linkshub bridge
unfollowed, so every release carried zero playable servers.

## What changed

- Enumeration: `sync_catalog` now fetches both Yoast sitemaps
  (`post-sitemap.xml` 1,001 locs + `post-sitemap2.xml` 808 locs),
  dedupes by loc, and survives one sitemap returning non-200. WP-JSON
  `X-WP-Total: 1,808` (verified 2026-12-09). Docstring counts updated.
- Linkshub unlock, proven headlessly 2026-12-09 on a real post (bridge id
  `04a24a2`): `GET url.php?id=<id>` -> `continue.php?id=<token>` (token
  stable across fetches, differs from the url.php id) -> server list. No
  countdown, no captcha, no script execution. New `unlock_linkshub`
  follows the hop, retries continue.php with the original id when the
  token hop yields no servers, and excludes ad hosts (`abscloud.org`,
  `araplhn.org`) and linkshub's own links.
- `_attach_unlocked_servers` runs at crawl time (best-effort: an unlock
  failure never loses the post — the bridge source stays): one unlock per
  unique bridge id per post, every unlocked server added as an extra
  download source on each release carrying that bridge (service = server
  host, status unverified), `bridge_gate` in `raw_meta` records the
  outcome. The server set varies per fetch, so the unlock happens live
  at crawl time, never banked.

## Tests

`test_kuttymovies_import.py`: 53 OK (was 45). New: both sitemaps queued
+ deduped, one dead sitemap survived, token hop + fallback + no-token +
dead url.php unlock paths, attach adds one source per server and keeps
the bridge, crawl end-to-end writes 12 sources (3 bridge + 9 unlocked).
`test_docs_invariants.py`: 22 OK.

## Not captured

- The unlocked servers are unverified at crawl time (no Range/ffprobe
  probe in this importer — the resolver/play gate decides later).
- A server set is a snapshot of one fetch; the next crawl may see a
  different set (per-fetch variance is the site's behaviour, not a bug).
