# 2026-12-09 — hindianimeszone haz-accounts/v1/posts batch lookup (robots re-check Q8)

**Branch:** `fix/haz-accounts-batch-lookup` — **Base:** main `dbc8a899`
(rebased per the parent's rebase instruction; main had advanced from
`6496fba5` with the harpalgeo merge).

**Source:** robots re-check `~/workspace/robots-recheck-20261209.md` §2 F3 /
§4 Q8, lane-B §4. Live evidence re-probed from the VM this session
(read-only curl): `GET /wp-json/haz-accounts/v1/posts?ids=12677` → 200
`{"items":[{"id":12677,"title":"The Laid-Off Cheat-Granting Mage …",
"url":"https://hindianimeszone.com/the-laid-off-cheat-granting-mage-…/",
"image":"https://i.ibb.co/27RWBM5k/…"}]}`; WP-JSON itself → 200,
`X-WP-Total: 860`. The report's batch shape reproduces exactly.

**Built:**
- `Fast_Fetch/haz_accounts.py` (new): `batch_lookup_url(base, ids)`
  builds `/wp-json/haz-accounts/v1/posts?ids=<id,…>` (ValueError on
  empty / non-int / non-positive IDs, or >24 — the server's own limit,
  from its 400 `haz_ids` message); `parse_batch_response(data)` →
  `(items, error)` with `{id, title, url, image}` items, malformed
  items skipped, missing image → None; `ids_from_wpjson_posts(posts)`
  extracts the feed IDs from WP-JSON enumeration; `lookup_posts(ids,
  fetch, base)` chunks into ≤24-ID calls with an injected fetch,
  skips non-200/exception chunks (a 2-ID call returning 1 valid item
  is the live behaviour), dedupes by ID in first-seen order.
- `Fast_Fetch/test_haz_accounts.py` (new, 16 tests, offline): URL
  building + limits, live-shape parse (fixture is the real 12677
  response), 2-IDs-1-valid-item, `haz_ids` error body, missing-image,
  ID extraction, single lookup, 25-ID chunking (24+1), non-200 chunk
  skipped, fetch exception skipped, cross-chunk dedupe, empty IDs.
- `.github/workflows/backend-ci.yml`: new 🧪 step for
  `test_haz_accounts.py` (the docs-invariants gate enforces every test
  module is registered or recorded as debt).

**Tests:** `python3 -S Fast_Fetch/test_haz_accounts.py` → 16 tests OK.
`python3 -S Fast_Fetch/test_docs_invariants.py` → 22 tests OK.
CONTINUITY.md under 12,000 B, count claim 350 (347 dated) matches the
directory listing firsthand.

**Deliberately NOT built:** `haz-auto/v1/*` (403 — needs a WP Application
Password; owner-credentials decision if ever pursued) and the
`haz-donors` download-policy (Turnstile policy shape only — the download
itself still needs a Turnstile solve).

**Not done / notes:** no live batch run (offline unit proof + live
endpoint shape only); the parent/merge coordinator fixes cross-branch
CONTINUITY count drift at merge time.
