# HDTVB registry remap — hdboss.in → hdhubs4u.pro (2026-11-30, build-only)

Branch `loop-hdtvb-remap` from main `cb0c7f8d`. NOT gated, NOT landed,
NOT run against the live DB. The parent gates + lands it only after
the T5 gate lands (gates stay serial, one branch at a time); rebase
onto the new main first.

## Correction to the task premise (measured, not assumed)

The second-egress re-check (29 Nov) said hdtvb moved from hdboss.in
to hdhubs.in. The 30 Nov re-probe from the Oracle VM followed the
chain one hop further and proved **hdhubs.in is itself only a 301
hop — the live home is hdhubs4u.pro**:

- `hdboss.in/` → 301 → `https://hdhubs.in/` → 301 →
  `https://hdhubs4u.pro/` → 200 (171,751 B, title "HDHub4u 2026 –
  Bollywood, South Hindi Dubbed, Hollywood Movies & Web Series",
  58 `.html` post links). Same chain and same final page (identical
  byte count) from `hdtvb.net/` and `hdutv.com/`.
- `hdhubs.in/sitemap.xml` → 301 → `hdhubs4u.pro/sitemap.xml` → 200
  `application/xml`, 5,883 locs.
- Same-slug check: stored catalog slug
  `kesariya-100-s01-2025-hindi-completed-web-series-hevc-esub.html`
  on hdhubs.in → 301 → hdhubs4u.pro → 200, title matches the catalog
  post, 3 hubcdn.io `/cloud/` refs — the same DLE shape hdboss.in had
  on 23 Nov. Migration, not death (the vCloud pattern).
- Probe: `/tmp/hdhubs-probe.py` (VM, ~00:45 UTC 30 Nov), `http.client`,
  redirect-following hop by hop. (An earlier urllib attempt failed
  methodologically — `NoRedirectHandler` returning None raises
  HTTPError on 301 instead of exposing the Location — and was
  discarded, not quoted.)

So the remap points at **hdhubs4u.pro** and keeps hdhubs.in as a
known mirror (the chain can try it; the probe follows it to the live
home). A remap to hdhubs.in would have pointed the registry at a
redirect hop. The resolver accepts the new home only because of the
new `"hdhubs"` slug alias — without it the final host fails
`host-no-site-slug`, which is exactly what the 28 Nov re-verification
saw ("the slug rule can never accept it without a registry alias").

## Live row counts (read-only, 30 Nov)

The "3,732 hdboss.in rows" premise was also one hop stale: the stored
rows are on the two older hosts, not hdboss.in (0 rows everywhere).

| Table.column | hdtvb.net | hdutv.com | hdboss.in | hdhubs.in | hdhubs4u.pro |
|---|---|---|---|---|---|
| posts.url (source_site='hdtvb') | 3,716 | 16 | 0 | 0 | 0 |
| posts.poster_url | 343 | 0 | 0 | 0 | 0 |
| post_sources.url | 3,850 | 3,870 | 0 | 0 | — |
| download_sources.source_url | 0 | 0 | 0 | 0 | 0 |
| cat_links.url | 0 | 0 | 0 | — | — |

- posts.url: 3,732 rows, all 3,732 slugs distinct, 0 cross-host slug
  twins — the host-only rewrite cannot collide on UNIQUE(url); the
  script checks that anyway and refuses on a collision.
- posts.poster_url: 343 rows (covers joined against the post page
  host, so they moved with it); backdrop_urls 0.
- post_sources.url: 7,720 rows, but 3,850 slugs sit on BOTH old
  hosts — a plain rewrite would collide on PRIMARY KEY
  (source_site, url): 7,720 rows fold to 3,870 distinct new URLs.
  NOT rewritten here; the script reports the count + colliding-slug
  count and leaves the table alone. Gate follow-up: dedupe to one row
  per slug on the new host (drop the twin), or leave to the importer
  re-sync from the new sitemap.
- download_sources: 0 on every old host (hdtvb posts link out to
  hubcdn.io, not to the site domain) — nothing to move.
- cat_links: 0 on the old hosts (projection-derived; a re-projection
  owns it, per the dropgalaxy precedent).

## What the branch does

* `Fast_Fetch/domain_registry.json` (hdtvb) — `active_base_url`
  `https://hdboss.in` → `https://hdhubs4u.pro`;
  `last_verified`/`last_checked` `2026-11-30T00:45:00Z`,
  `verified_by` `hdhubs-probe`; `known_mirrors`
  `[hdhubs4u.pro, hdhubs.in, hdboss.in, hdtvb.net, hdutv.com]`;
  `slug_variants` + `"hdhubs"` (the alias the resolver needs);
  `tld_history` + `"pro"`; `rotation_history` closes hdboss.in
  (`seen_from` 2026-11-23, `seen_until` 2026-11-30, no status — a
  301 is a move, not a proved parked/dead) and opens hdhubs4u.pro
  (`seen_from` 2026-11-30). hdhubs.in is in mirrors only — it never
  served content, so it gets no rotation entry. Status stays `active`.
* `Fast_Fetch/import_hdtvb.py` — `DEFAULT_BASE_URL` →
  `https://hdhubs4u.pro` (the client already reads the registry first;
  this is the fallback) + docstrings/comments naming the new host and
  the full move chain.
* `Fast_Fetch/current_hosts.py` — hubcdn gateway comments (2):
  hdboss.in → hdhubs4u.pro (the `/cloud/` pages now live there).
* `Fast_Fetch/remap_hdtvb.py` (new) — host-only rewrite of
  `posts.url` (3,732) + `posts.poster_url` (343) from
  `{hdtvb.net, hdutv.com, hdboss.in, hdhubs.in}` to `hdhubs4u.pro`.
  Dry run by default; `--apply` writes. Idempotent (second run plans
  zero rows, guard refuses). Count guards 3732 / 343 ±10%, URL
  collision guard, live-filename refusal without
  `--i-understand-live`. Verification scan after `--apply` must find
  zero rows left. `post_sources` / `download_sources` / `cat_links`
  reported only, never written. Stdlib only.
* `Fast_Fetch/test_domain_resolver.py` — new `RemapHdtvbTests` (12 offline
  tests, temp DBs, no network; folded in from the deleted
  `test_remap_hdtvb.py` on the 2026-12-01 re-rebase so the branch touches
  no workflow file): rewrite cases (all four old hosts, scheme/port/
  query/fragment/userinfo, uppercase host), exact-host matching,
  both columns, collision refusal, count guards, live-filename
  refusal, dry-run output, post_sources report-only (colliding twin
  pair survives the apply).
* `Fast_Fetch/test_domain_resolver.py` — shipped-registry assertions
  updated to hdhubs4u.pro + new `HdtvbRemap20261130Tests` (4 tests):
  shipped entry pinned; `verify_candidate` accepts the hdhubs4u.pro
  sitemap via the alias, rejects it without the alias
  (`host-no-site-slug:hdhubs4u.pro`); `resolve_site` on the old
  cached base follows the hop and promotes hdhubs4u.pro (stub
  fetcher). `test_hdtvb_import.py` updated (default base + poster
  host); `test_current_hosts.py` gateway comment updated.
* `backend-ci.yml` — untouched: the remap tests run inside the
  already-registered `test_domain_resolver.py` step, so no new CI step
  (stays 235 🧪 steps).

## Gate checklist (parent, at gate time — do not run early)

1. Rebase the branch onto the new main (post-T5 tip).
2. Re-measure the live counts: `posts.url` old-host rows (expect
   ~3,732) + `posts.poster_url` (expect ~343); pass `--expected` /
   `--expected-poster` explicitly if drifted.
3. Stop the sweep (stop file, wait for wrapper + child to exit);
   check no `merge_fleet.py` and no `link_state_runner.py`.
4. Gate backup via `sqlite3 .backup`; verify page_count + counts
   exact; integrity_check to a VM-side file (may confirm
   retroactively — backup + counts exact before the apply is the bar).
5. Run the script with `--apply --i-understand-live` from the gate
   procedure; verify the post-run scan finds zero rows left.
6. Decide the `post_sources` dedupe (one row per slug on the new
   host) — separate step, not this script.
7. Relaunch the sweep via the wrapper only; live-test posts 200 +
   a press + an hdtvb post URL serving on hdhubs4u.pro; record a
   fresh panel marker for the new backup once its integrity reads
   "ok".
8. Second-egress / residential playability check for hdtvb is still
   owed (separate item — the remap does not prove playability, only
   that the URLs now point at the live domain).

## Verification done in this lane

* `python3 -S Fast_Fetch/test_domain_resolver.py` — 97/97 green incl. the
  12 folded remap tests (temp DBs).
* `test_hdtvb_import.py` 15/15, `test_domain_resolver.py` 97/97
  (+4 resolver + 12 remap, folded in), `test_current_hosts.py` 91/91 — all local, stdlib only.
* `test_docs_invariants.py` + `test_ci_manifest.py` — green after
  the backend-ci.yml registration (see CONTINUITY.md entry).
* The script was NOT run against the live DB or any live data.
  No service was stopped, started or restarted. No sweep action.
  Two SSH calls timed out at the egress proxy banner and were
  retried once each (transient, not a host failure).
