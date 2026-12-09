# 2026-12-09 — B4 desicinemas: groundbanks chain + trailer (rank 14)

Branch: `fix/b4-desicinemas-groundbanks` (from main `78f2dd1d`). Phase B lane B4, rank 14.

## What the live page actually carries

Dalimb (`https://desicinemas.online/movies/dalimb-hd/`, Frankfurt, 2026-12-09):
**200, 90,183 B; exactly 3 groundbanks anchors**, text "Click Here":
`groundbanks.net/cinemas.php?id=2852032/33/34`. **ZERO trembed** on the
page, **ZERO `tvlogy` string** in post HTML (tvlogy is behind groundbanks —
the file URL appears only on a Play click, browser assignment C-4).
Trailer YouTube embed present (`youtube.com/embed/hrJ6pXLE4Ro`).
Investigation report §15: 3/3 sampled posts use groundbanks only, NO Vidmoly.

## What changed (`Fast_Fetch/import_desicinemas.py`)

- New `extract_groundbanks_links(html_text)` — all `groundbanks.net/
  (cinemas|articles).php?id=<digits>` anchors, page order, deduped.
- New `extract_trailer_youtube_id(html_text)` — first YouTube id (embed /
  short / watch form).
- `scrape_post_item` wires both in: every groundbanks bridge is stored as a
  source (service `groundbanks`, resource_id = the numeric id,
  `is_temporary` 0, final_url = the bridge verbatim — the file behind it is
  browser-gated, so harvest never follows it); `bridge_url` prefers the
  first groundbanks link when no trembed exists (trembed keeps priority
  when present, for older posts); the trailer id goes on the post dict.
- `save_post_to_staging`: `raw_meta` now carries
  `{"loc": ..., "trailer": {"youtube_id": ...}}` when a trailer exists.
  Staging DB only — no live schema change.
- `parse_desicinemas_content`: YouTube iframes are no longer filed as
  "Direct Page Embed" sources — a trailer embed is not a stream (caught by
  the new scrape test: the Dalimb page's trailer iframe had become a bogus
  `embed` source). The trembed unwrap (`unwrap_trembed`) is kept untouched.

## Tests (`Fast_Fetch/test_desicinemas.py`, 17 → 23)

New `TestGroundbanksChain` (6 tests): extraction dedupes in page order,
`articles.php` accepted, empty without bridges, trailer id (embed + short
forms), a stubbed `scrape_post_item` on the live Dalimb shape (3
groundbanks sources, bridge_url = first bridge, trailer id), and a save
test proving the trailer lands in `raw_meta`.

Local: `test_desicinemas.py` **23 OK**, `test_docs_invariants.py` **22 OK**.

## Backend CI

Push-triggered run **48220584321** on tip `29fbd477`: **success**.

## Live verification (Frankfurt, new code over a main clone, Dalimb)

`scrape_post_item` on the live URL: success True; title "Dalimb (HD)";
trailer `hrJ6pXLE4Ro`; bridge_url
`https://groundbanks.net/cinemas.php?id=2852032`; sources exactly
`[groundbanks 2852032, groundbanks 2852033, groundbanks 2852034]`.

## What it does NOT capture

- The file behind a groundbanks bridge. The tvlogy file URL appears only
  on a Play click in a real browser (assignment C-4) — harvest stores the
  bridge; the browser lane resolves it.
- No Vidmoly link exists on current posts (3/3 sampled) — nothing to capture.
