# B2 megacartoons — 2026-12-09

Phase B lane B2, branch `fix/b2-megacartoons`. The importer staged only
the newest 200 posts and captured no synopsis, no year, no size, and only
the first mp4 per post page.

## What changed

- Default sync limit 200 → 3,000 (`DEFAULT_LIMIT`; CLI `--limit` default
  too). The site holds 2,823 posts (WP-JSON `X-WP-Total`, verified
  2026-12-09); the old default left the catalog holding 12 of 2,823.
- WP-JSON `_fields` now includes `content`: the series synopsis is the
  earliest episode's `content.rendered` (tags stripped, capped at 2,000
  chars) and the year is its post date. Genres stay NULL — the site
  publishes no genre taxonomy (the only category is "Cartoons"); nothing
  is invented.
- `parse_post_page` returns `mp4_urls` (every direct mp4 on the page,
  deduped, in page order) alongside the first-only `mp4_url`;
  `build_series_records` writes one source per mp4 on the same release,
  each Range/ffprobe-probed.
- `probe_range` returns `size_bytes` from the `Content-Range` total
  (`bytes 0-4095/<total>`), or the Content-Length on a 200. The 206's
  Content-Length is the 4,096-byte range length, never the file size.

## Tests

`test_megacartoons_import.py`: 17 OK (was 13). New: mp4_urls lists every
mp4, synopsis/year/size/multi-mp4 on a built record, probe_range reads
the Content-Range total, CLI default limit is 3,000.
`test_docs_invariants.py`: 22 OK.

## Not captured

- Genres (no source exists on the site).
- A series synopsis when the earliest episode's `content.rendered` is
  empty (falls back to NULL, not invented).
