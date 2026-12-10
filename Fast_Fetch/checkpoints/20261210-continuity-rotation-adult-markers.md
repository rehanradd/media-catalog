# CONTINUITY rotation — 2026-12-10 (adult markers: vivamax/mastram/hot-web-series/uncensored)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` to stay under the 12,000-byte
budget, so the adult-marker session entry could land. Nothing was
reworded or summarized.

- **2026-12-10:** Phase C movies4u harvest prep — WP-JSON live (X-WP-Total 10,999); full dry-run crawl from Frankfurt staged 10,898 posts / 37,519 releases / 274,375 sources (mdrive 37,519 + vcloud 77,932 + fastdl 59,312 + filebee 57,333 + gdflix 21,542 + hubcloud 16,103 + vegadrive 4,588 + ziobox 46; 0 held in merged catalog). Importer extended: hub pages fan out to hubcloud/gdflix/fastdl/filebee/vcloud/vegadrive (Dark S1 bridge: 24 links; ziobox on only 3/37,514 bridges) — now one source per downstream link; DETAIL_RE accepts %-encoded slugs (+5 posts, trashed still out). Wiring: movies4u into domain_registry.json (37 sites), SITE_CHOICES (38), fleet_worker IMPORTER_SITES (34 runnable), panel fleet (crawler-31). Branch `fix/phaseC-movies4u-wiring`. Full note: `checkpoints/20261210-phaseC-movies4u.md`.
