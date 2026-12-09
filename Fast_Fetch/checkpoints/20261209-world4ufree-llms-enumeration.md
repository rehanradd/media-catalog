# 2026-12-09 — world4ufree llms.txt single-file enumeration (robots re-check Q4)

**Branch:** `fix/world4ufree-llms-enumeration` — **Base:** main `6496fba5`.

**Source:** robots re-check `~/workspace/robots-recheck-20261209.md` §2 F9 / §4 Q4,
lane-A §2 F5. Live evidence re-probed from the VM this session (read-only curl):
`new6.world4ufree.watch/llms.txt` → 200, 280,045 B, 1,027 `- [` post lines —
the report's count reproduces exactly.

**Built:**
- `Fast_Fetch/import_world4ufree.py`: `parse_llms_txt(text)` parses the
  AIOSEO llms.txt shape (`## Posts` / `## Pages` sections, `- [title](url): tags`
  lines, BOM-tolerant, deduped by URL, junk lines skipped) into
  `{title, url, tags, section, kind}`; `sync_llms_txt(client, db_path,
  max_items=None)` fetches one `<base>/llms.txt` and queues only the "post"
  entries into `sitemap_cache` (scraped=0, slug from the URL path, raw_json =
  the parsed entry), skipping rows already cached; CLI `--sync-llms` flag
  (with the same dead-domain retry-once as `--sync-api`). WP-JSON stays the
  full-catalog route (24.7k titles); llms.txt is the cheap newest-1,027
  enumeration. Pages entries are navigation, never queued.
- `Fast_Fetch/test_world4ufree_import.py`: new `LlmsTxtEnumerationTests`
  (5 tests, fixtures reuse the live file's real first lines): live-shape
  parse (2 posts + 1 page, duplicate + junk skipped), empty/BOM input,
  offline sync queues posts only with the right slugs, re-run skips the
  already-cached post, HTTP 404 queues nothing.

**Tests:** `python3 -S Fast_Fetch/test_world4ufree_import.py` → 17 tests OK
(12 existing + 5 new). `python3 -S Fast_Fetch/test_docs_invariants.py` → 22
tests OK. CONTINUITY.md 11,539 B / 91 lines, count claim 349 (346 dated)
matches the directory listing firsthand.

**Live proof (VM curl, read-only):** llms.txt 200 / 280,045 B / 1,027 posts;
first lines match the test fixtures verbatim.

**Not done / notes:** no live sync run against the staging DB (offline
unit proof + live file shape only); the parent/merge coordinator fixes
cross-branch CONTINUITY count drift at merge time.
