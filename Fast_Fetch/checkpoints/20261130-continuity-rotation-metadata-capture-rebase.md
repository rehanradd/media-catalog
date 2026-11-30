# CONTINUITY.md rotation — metadata-capture rebase onto a6c32205 (2026-11-30)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` during the rebase of
`dataflag-metadata-capture` onto main a6c32205 (t5-tmdb-fallback landed), to bring
the index back under its 12,000-byte budget. Nothing was reworded.

## 2026-11-30 - Metadata capture: crawl now reads cast / director / release date / duration
- Root cause (user's catch, proven live): the source pages carry all four fields in a visible info block, but `parse_post_metadata` returned only 17 fields and the per-site extractors returned none of them — so new crawls stored NULL while the bulk `import_*.py` importers stored the same values (live coverage: cast 23%, director 11%, duration 2%, release_date 3%). Evidence: `checkpoints/20261130-metadata-capture-evidence.md` (1 live page per top site, fetched from the Oracle VM; 10xflix unreachable — hair + beer + wp-json all 404, domain update owed separately).
- Change: `_extract_info_fields()` (visible-text info block first, script bodies second for katmoviehd's SvelteKit payload, Movie-type JSON-LD third; visible wins; `<style>` stripped; WebPage LD datePublished never counts as a release date; year-only kept raw, never fabricated) feeds `parse_post_metadata` + 7 per-site extractors (multimovies keeps its own richer cast grid); `save_scraped_data` already upserts all four columns. 14 new tests in `test_source_site_helper.py` (already CI-registered), 27/27 green; 17 existing fields byte-identical on all 8 real pages. No workflow files touched. Gate-ready; backfill (newest-first re-crawl) is a separate gated operation, not in this branch.
