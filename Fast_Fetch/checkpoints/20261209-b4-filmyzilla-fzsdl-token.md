# 2026-12-09 — B4 filmyzilla: fzsdl route + rotating /verified/ token (rank 22)

Branch: `fix/b4-filmyzilla-fzsdl-token` (from main `78f2dd1d`). Phase B lane B4, rank 22.

## Live probes (Frankfurt, 2026-12-09) — two templates, two routes

- filmyzilla95 post Month of Madhu (`/movie/22622/...`, 200, 13,346 B):
  NO fzsdl anchors, NO /verified/ tokens on the post — 4 legacy
  `/server/<id>/<slug>.html` links (40812–40815: 1080p, 720p, HEVC-720p,
  480p). The server page (200, 8,750 B) carries
  `/verified/5ry/server_1..4` — **the token is now `5ry`, not `chqv`**.
  The hard-coded `/verified/chqv/` regex matched NOTHING live.
- mfilmyzilla.in post How to Rob a Bank (200, 16,128 B): **4 fzsdl cloud
  anchors** (`7OMzuVp1qE`, `taIE1tHa1a`, `oX7npRnJc4`, `4FzoMezWmT`),
  labels "Download Download 440Mb {480p-HEVC}" / 730Mb {720p-HEVC} /
  1.1Gb {720p-HD} / 2.7Gb {1080p-HD} (label text doubled, verbatim).
  The old sample post URL on filmyzilla95 now 404s (nginx) — the post
  moved or was removed; the mfilmyzilla copy is the live one.
- Sitemap `https://www.filmyzilla95.com/sitemap.xml` → 200, 933,880 B
  (first locs are category pages — a naive first-pick grabs a category,
  not a movie post).

## What changed (`Fast_Fetch/import_filmyzilla.py`)

- The `/verified/` token is parsed live from the server page with a
  generic `/verified/<token>/server_N/` regex — `chqv` is gone from the
  code. A rotated token resolves the same way (stubbed test with `5ry`).
- New `extract_fzsdl_cloud_links(html_text, page_url)` — the mfilmyzilla
  `<div class="dlink dl">` anchors, one per quality (cap 8, deduped by
  cloud id), with quality/resolution/codec/size from the label.
  `parse_filmyzilla_movie_page` returns them as `fzsdl_links`, and a post
  with ONLY fzsdl anchors is no longer dropped as `None`.
- New fzsdl block in `extract_post_data_filmyzilla`: one release per
  quality. With `resolve_direct`, each cloud URL is resolved via
  `_resolve_fzsdl_cloud` — a lazy import of `importers.unwrap_fzsdl`
  (sibling branch `fix/fzsdl-r2-resolver`: R2 Cloud Direct / fffast →
  GDrive). That module has NOT merged, so the import fails soft and the
  cloud URL is stored as a bridge (service `fzsdl`, `is_temporary` 0)
  until it lands — no double-build, no fabricated row, no crash.
- The `/verified/` → `/dl/` hop still 403s headlessly (needs JS — the
  sibling's checkpoint says the same), so a filmyzilla95 post keeps its
  gateway rows and no fabricated file. That hop is browser work, not
  this branch.

## Tests (`Fast_Fetch/test_filmyzilla_import.py`, 20 → 26)

New `FzsdlAndVerifiedTokenTests` (6 tests): live-shape fzsdl extraction
(4 anchors, ids, qualities, sizes incl. 440MB and 2.7GB), empty without
anchors, a stubbed fzsdl post → 4 bridge releases, the rotated-`5ry`
token resolving to gdflix through the fake client, and
`_resolve_fzsdl_cloud` passing through stubbed resolver rows plus `[]`
on resolver failure (offline, mocked).

Rebase fix 2026-12-09: `importers.unwrap_fzsdl` merged onto main as
659427cc, so the old "module absent → []" test failed locally (the real
7OMzuVp1qE id resolves live). The test now stubs the resolver; the
docstring/comment claims of "not merged yet" are corrected.

Local: `test_filmyzilla_import.py` **26 OK**, `test_docs_invariants.py` **22 OK**.

## Backend CI

Push-triggered run **48221978785** on tip `82fc42cd`: **success**.

## Live verification (Frankfurt, new code over a main clone)

- Month of Madhu, `resolve_direct=True`: **4 releases**, services only
  `filmyzilla_server` (gateways) — the `5ry` links were followed, the
  `/dl/` hop 403s as documented, no fabricated file.
- How to Rob a Bank, `resolve_direct=False`: **4 releases**, all service
  `fzsdl`, qualities 480p / 720p / 720p / 1080p.

## What it does NOT capture

- The file behind a `/verified/<token>/server_N/` button headlessly —
  the `/dl/` hop needs JS (browser). The gateway rows are kept.
- The file behind an fzsdl cloud URL until `importers.unwrap_fzsdl`
  merges — the bridge rows are kept and the lazy import picks the
  resolver up with no code change after the merge.
