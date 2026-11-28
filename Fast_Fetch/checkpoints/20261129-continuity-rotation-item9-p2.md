# CONTINUITY.md rotation — 2026-11-29 (item 9 P2 lane)

The oldest session entry rotated out of `Fast_Fetch/CONTINUITY.md` verbatim to
bring the index back under its 12,000-byte budget (11,993 bytes before the
item-9 P2 entry). Nothing was reworded.

## 2026-11-29 - Backend-loop item 9: sitemap backlog + parse_error triage
- Live (read-only, 02:52 PKT): backlog 71,384 (plan 67,595); failures 935 — parse_no_releases 617, parse_error 315 (33.7%, plan ~28%), sqlite_locked 3. 26,845 backlog rows lack lastmod (filmyzilla 24,777, feed carries none) and starve under ORDER BY lastmod DESC; ~78 attempts/day vs +300/day growth. Fixes: classify_crawl_failure HTTPError → code dispatch + validator no-title/no-site/bad-URL → not_a_post; 5 adapter bridge guards bank the bridge row instead of failing the page. New test_sitemap_parse.py 25/25 + CI step (233→234). Note + parked items: checkpoints/20261129-item9-sitemap-parse.md. Branch loop-item9-sitemap-parse from 4d1dbd7.
