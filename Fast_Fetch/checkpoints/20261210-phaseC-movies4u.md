# Phase C — Movies4U harvest prep (2026-12-10)

Dry-run-only lane. No live DB writes, no restarts, no merges (parent merges).
Branch `fix/phaseC-movies4u-wiring`, from main `c618b3ae`.

## 1. Route proof (Frankfurt, live 10 Dec 2026)

- WP-JSON live: `GET /wp-json/wp/v2/posts?per_page=1` → 200,
  `X-WP-Total: 10999` (registry said 10,993 on 9 Dec; +6 posts in a day).
- Post bodies carry the `mdrive.sbs/mdisk/<id>` bridge: 47 bridges across a
  5-post sample (avg ~9.4/post). IMDb rating text, storyline, per-quality
  sizes all present in `content.rendered` (Bouma: IMDb 8.4/10, sizes
  600MB/1.3GB/2.3GB/6.4GB/11.6GB).
- Mirror `movies4u.tc` 301s to `.fly`. No fetch ever ran from Mumbai.

## 2. Importer approach: extend, don't rebuild

The B1 importer already exists on main (`Fast_Fetch/importers/import_movies4u.py`,
1206 lines, 9 tests, Backend CI SUCCESS on `fix/b1-movies4u` run 48220609209)
and is wired into `backend-ci.yml`. What was missing was the *wiring*:
movies4u was in no `SITE_CHOICES`, no `fleet_worker` table, no panel fleet
list, and not in the repo's `domain_registry.json` — so `fast_fetch.py sync
--site movies4u` was rejected and the fleet timer could never pick it.

Wiring added on this branch (B3 pattern, no new machinery):

- `Fast_Fetch/domain_registry.json`: movies4u entry (37 sites, was 36),
  from the merged registry (base `https://movies4u.fly`, WP-JSON API,
  mirror `.tc`, notes carry the re-measured counts).
- `Fast_Fetch/fast_fetch.py` SITE_CHOICES: `"movies4u"` after
  `"pagalmovies"` (38 choices incl. `bollyshares` + `all`) — so
  `sync --site movies4u` delegates via `sync_sitemaps` §10 to
  `_run_importer_sync`, i.e. the fleet argv.
- `Fast_Fetch/fleet_worker.py`: `IMPORTER_SITES` += movies4u (9 importers,
  34 runnable). `fleet_command` special-cases it like moviesflix: sync mode
  → `import_movies4u.py sync --limit N` (enumerate), crawl mode →
  `import_movies4u.py crawl --limit N` (fetch the queue). The other
  importer sites take `sync` for both modes because their sync IS the whole
  harvest; movies4u's sync only queues, so a plain `sync` for crawl mode
  would have harvested nothing.
- `Fast_Fetch/admin_panel.py`: `FLEET_SITES` += movies4u as `crawler-31`
  (handles 01–30 unchanged).
- Tests updated to the new counts: `test_fleet_worker.py` (34/9 + new
  movies4u command test), `test_admin_panel.py` (31 crawlers, crawler-31,
  incl. the second hardcoded `range(1, 31)` in the Requests test),
  `test_fast_fetch_domains.py` (37 registry sites / 38 choices).

## 3. Importer extension: the hub DOES fan out (B1 correction corrected)

B1 (9 Dec) recorded that the mdrive page "does NOT fan out to the 6 known
hosts — it links ziobox.net once per episode". That was true for the 3 pages
sampled that day and false in general. Measured live from Frankfurt 10 Dec:

- Bouma 720p bridge (`mdisk/114766`, 200, 117 KB): 2 downstream links —
  `hubcloud.mov/drive/jrnjaa9npqjjzug`, `gdflix.vip/file/wdr3WJ9W4ACNI2e`.
- Dark S1 bridge (`mdisk/113985`, 200, 123 KB): **24 downstream links** —
  hubcloud ×7, gdflix ×7, fastdl ×2, filebee ×2, vcloud ×2, vegadrive ×2.
- Full crawl 1 (old code): ziobox on only **3 of 37,514** bridges
  (Akka 5, Bigg Boss S20E95 33, The Greatest 8 = 46 links). The old code
  dropped every hubcloud/gdflix/fastdl/filebee/vcloud/vegadrive link on the
  hub page — the common case — so it staged 37,560 sources where ~274k
  were harvestable.

Fix (`import_movies4u.py`, +157/−49 with the wiring):

- New `hub_downstream_links(hub_html)`: one TOKEN_RE walk returning every
  downstream file-host anchor (page order, deduped by URL) with service,
  resource id (path segment; fastdl `?download=` token), episode for
  ziobox only, and label text. Self links / assets dropped. Host matched
  by substring, same shape as `import_moviecok._service_for`.
- `ziobox_links()` is now a thin wrapper over it (keeps `code` key; existing
  tests untouched).
- `build_record` appends one source per downstream link after the mdrive
  bridge source; `raw_meta` gains `downstream_links: {service: count}`.
  `MDRIVE_NOTE` and the module docstring now state the measured shape.
- `DETAIL_RE` accepts `%` in slugs: 5 live posts carry percent-encoded
  slugs (Hindi text / ½ fraction) and were skipped; the 5 `__trashed*`
  slugs still fail the first-char class and stay excluded. Live-proved:
  `sample` on the Always Home encoded-slug post → 1 release / 3 sources.

Service names follow the rest of the tree (`hubcloud`, `gdflix`, `fastdl`,
`filebee`, `vcloud`, `vegadrive`, `ziobox` — as in `fast_fetch.py` and
`host_resolvers.SERVICE_HUBCLOUD`).

## 4. Dry-run harvest — exact numbers (Frankfurt scratch DB only)

Two full runs, both `sync` + `crawl --workers 8 --delay 0.4` against
`/tmp/m4u-dryrun*.db` on Frankfurt. Nothing was written to any live DB;
the scratch DBs were never merged. Already-held counts are read-only
(`mode=ro`) against the Mumbai merged catalog
(`/home/ubuntu/radd-stream-data/merged_catalog_20261025.db`, 228,500 posts).

### Crawl 2 — final, new code (1111 s, ~18.5 min)

| | |
|---|---|
| X-WP-Total | 10,999 |
| Post URLs enumerated (`sync`) | **10,994** (5 `__trashed` excluded) |
| Posts staged (`crawl`) | **10,898** (movies 8,643 / series 2,255) |
| Failed rows | **96** (all `no-links`, HTTP 200, retryable; 0 dead, 0 parked) |
| Releases | **37,519** |
| Sources | **274,375** (all `unverified`, 0 `active` — staging, unprobed) |
| Already held in merged catalog | **0 posts / 0 links** |
| New posts on merge | **10,898** (all staged posts are new) |
| Expected new links on merge | **274,375** (pre-merge; twin-fold may fold some) |

Sources by service: vcloud 77,932 · fastdl 59,312 · filebee 57,333 ·
mdrive 37,519 (one per release) · gdflix 21,542 · hubcloud 16,103 ·
vegadrive 4,588 · ziobox 46 (3 releases only).

Field coverage on staged posts: synopsis 10,898/10,898 (100%) · IMDb
rating 7,350/10,898 (67%) · canonical_key distinct = posts (10,898 =
10,898, no dupes) · `is_18_plus=1` on 23 posts (sampled titles: Cosmic
Sex, Dying for Sex, Friends Sex and Games, Hardcore Henry — the flag is
sensible; the adult law hides them publicly).

### Crawl 1 — old code (1420 s, for the record)

10,989 enumerated (DETAIL_RE dropped the 5 encoded slugs) · 10,893 posts ·
37,514 releases · 37,560 sources (all mdrive + 46 ziobox) · same 96
`no-links` failures. The +5 posts / +5 releases / +236,815 sources in
crawl 2 are exactly the DETAIL_RE fix (+5 posts) and the downstream
extraction (+236,815 links). All counts reconcile: posts + failed =
enumerated; enumerated + 5 trashed = X-WP-Total; sources sum to 274,375;
mdrive sources = releases.

### The 96 `no-links` rows (0.9%)

Every one fetched HTTP 200 but carries no mdrive bridge in static HTML
(all 96 confirmed `no-links`, 0 HTTP failures). Spot-checked Rose (2026):
full metadata (IMDb 3.8/10, sizes, storyline) but 2 hrefs, 0 mdrive links
— the download buttons are missing/JS-gated on these posts (mostly
English-only titles + K-dramas). They stay `retryable` (error_count 1 < 3);
a re-run retries them, but nothing in the importer can fix them — the
links are not in the static page. Not a fetch failure, not a blocker.

### The 10-URL enumeration gap (closed to 5)

Re-counted all 110 WP-JSON pages firsthand: 10,999 items, 10,989 matched
`DETAIL_RE`, 0 dupes. The 10 non-matching links are 5 `__trashed*` slugs
(deleted posts, correctly excluded) + 5 percent-encoded slugs (real posts,
recovered by the DETAIL_RE fix — crawl 2 enumerates 10,994).

## 5. Live proof (Frankfurt, new code, `sample` — no writes)

- Dark S1: 3 releases / **77 sources** (was 3/3 with old code).
- Bouma: 4 releases / **12 sources** (was 4/4; 4 mdrive + 8 downstream).
- Always Home (percent-encoded slug): 1 release / 3 sources (was
  unparseable before the DETAIL_RE fix).

## 6. Local tests (HATCH worktree, before push)

- `importers/test_movies4u_import.py`: **13 OK** (was 9; +4 new:
  downstream extraction all hosts, ziobox episodes kept, encoded-slug /
  trashed slug, series record with downstream hosts, mixed-hub fetch).
  One real bug caught by the new tests: the id regex matched `//host` in
  the scheme — fixed by matching against the URL path only.
- `test_fleet_worker.py`: **25 OK** · `test_fast_fetch_domains.py`:
  **49 OK** · `test_admin_panel.py`: **135 OK** (one failure found and
  fixed during the run: a second hardcoded `range(1, 31)` in the Requests
  test; proven branch-caused by a clean-main baseline run) ·
  `test_docs_invariants.py`: **22 OK**.

## 7. What the real (parent-run) harvest will do

1. Merge this branch; deploy (API restart — `fast_fetch.py` changed).
2. On the fleet host: `import_movies4u.py sync --db
   /home/ubuntu/radd-stream-data/movies4u.db` then `crawl --workers 8`
   (expect ~19 min, ~10,898 posts, ~274k sources; the 96 `no-links` rows
   stay retryable).
3. Merge staging → merged catalog via `merge_catalogs.py` (upsert only,
   match by canonical_key; 0 held today, so no dedup work expected beyond
   the twin-fold on merge).
4. New links enter the pool for the blitz/probes to rank — that is the
   point. Do NOT touch `/tmp/fast-probe-sweep.stop` or the Frankfurt
   checker for this harvest.

## 8. Open / noted, not done here

- The 96 `no-links` posts need a browser/JS look, not an importer fix.
- `admin_panel.FLEET_SITES` (31) still lags `fleet_worker.RUNNABLE_SITES`
  (34): `5movierulz`, `pagalmovies`, `moviesflix` are runnable by the
  timer/CLI but have no panel handle — pre-existing (B2 added them to the
  worker only), out of this lane's scope.
- The repo-registry apply lane runs in parallel (live registry now 56);
  if it also edits `domain_registry.json`, the parent reconciles at merge.
- Scratch DBs live on Frankfurt only (`/tmp/m4u-dryrun.db`,
  `/tmp/m4u-dryrun2.db`); the first is superseded by the second.
