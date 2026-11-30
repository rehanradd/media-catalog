# Adult content on Home — the 2026-11-30 leak (build 2493 pass)

## What the user saw

The 2493 screenshot pass found 18+ content on the Home screen: the hero
backdrop was "Ex Darlings" and the Recently added rail showed "Personal
Checkup" and "My Studio FamilySt…". The user asked why the app shows 18+
content at all. Answer: two posts were never flagged, and the Home feed reads
the posts table directly, so they surfaced.

## The two rows (verified live 2026-11-30)

| post | title | is_18_plus | source_site | created_at |
|------|-------|-----------|-------------|------------|
| 462059 | Personal Checkup OopsFamily | 0 | 9xmovies | 2026-11-29 21:57:08 |
| 462063 | Ex Darlings | 0 | 9xmovies | 2026-11-29 21:57:12 |

Both are served by `/api/v1/posts?q=Personal%20Checkup` / `?q=Ex%20Darlings`
(total 1 each, live). The bundled seed is CLEAN — all 32 works in
`App/app/src/main/assets/bundled_home.json` are mainstream titles; the leak is
the live catalog, not the seed.

## How they escaped — two layers

### Layer 1: the ingest-time flag never saw the evidence

The 9xmovies checker (`import_9xmovies.is_adult_content`, title + slug only)
missed both, for different reasons:

* **462059** — the title carries "OopsFamily", an adult-short studio brand on
  no list anywhere; and the extracted genres said `["Drama", "Romance",
  "Erotic"]`, but the flag was decided *before* the metadata parse, so the
  genre evidence was never consulted.
* **462063** — the bare title "Ex Darlings" carries no adult token at all; the
  evidence is the slug (`...-neha-hindi-hot-short-video-...`), and "hot" as a
  bare word is on no list (only "hotshots").

The same gaps exist in the shared rule (`fast_fetch.is_adult_title`, used by
10xflix, hindilinks4u, hdhub4u, katmoviehd and others), in filmyzilla's own
list, and in 7starhd's flag (which checks genres + "[18+]" + categories but
never the title tokens).

### Layer 2: the projection lags ingest, and the v1 feed has no work row to hide behind

Both posts have valid `canonical_key`s (`personal-checkup-oopsfamily_2026`,
`ex-darlings_2026`) but **no `cat_works` row** — no `cat_work_sites` entry.
They were ingested 2026-11-29, after the 28 Nov projection rebuild, and the
projection is a full `catalog_v2.project()` rebuild (hours of one CPU), never
run on ingest. 514 posts are work-less right now (413 from 11-29, 93 from
11-28, 8 from 11-30); 492 of them unflagged, 102 of them matching the adult
rule (repair-script dry-run).
rule below. No work-level protection (v2 API, `backfill_adult_key` roll-up,
`audit_adult_flags`) can see a work-less post — the v1 feed, which reads
`posts` directly, is the only surface that serves them, guarded only by layer 1.

## The feed is NOT broken (verified live)

`redact.adult_clause("posts")` excludes flagged rows from `/api/v1/posts`
(operator `full` mode excepted). Live 2026-11-30: a flagged "Ullu" title
search returns 0 rows, its detail 404s, while unflagged 462059's detail 200s.
No API change is needed; flagging the rows is the whole fix. (The v2 API
filters on `cat_works.is_18_plus`, which the repair re-rolls for linked rows.)

## The rule — measured, not guessed (live ledger 2026-11-30)

Included (every sampled title adult):

| rule | unflagged rows | sample |
|------|---------------|--------|
| genre "erotic" (discrete genre value) | 1,311 | "Cute Girl (2025) Hindi Hot Short Film", "Madam Ji HulChul", "Resort TeFlix" |
| "hot short video/film" (title or slug) | 1,736 + 552 | "Bengali Girl Licked Bengali Hot Short Video", "Angry Wife Triflicks Hindi Hot Short Film" |
| oopsfamily | 2 | "Spicy Show With Milky Tits OopsFamily" |
| teflix / niks / hulchul / bullapp / mojflix / fliz | 29 / 56 / 39 / 6 / 2 / 18 | "Resort TeFlix", "Piss Drinks NiksIndian", "Gharwali HulChul", "Chadar Badli BullApp", "Dosti MojFlix", "Teacher BDSM Fliztv" |

Union of all included rules (word-boundary regex, repair-script dry-run on
the live ledger, read-only): **2,591 unflagged rows** — 1,879 on a new brand /
hot-short pattern, 712 only via genre "erotic". (The loose SQL LIKE pre-count
was 2,611; the 20-row gap is titles with a word between "hot" and "short",
which the measured adjacent-compound format does not cover.)
Sites: 9xmovies 1,020, filmyzilla 328, 7starhd 162, 10xflix 160,
hindilinks4u 60, mp4moviez 5, hdhub4u 1 (hot-short bucket).

Excluded on purpose (sampled mainstream):

* Genre "adult"/"xxx" (128 rows): "Sausage Party", "The Boys", "Foe",
  "Soul Mate" — and the single xxx-genre-only row is "Download Common Man",
  a Gujarati movie. "Adult" as a genre is a mainstream label, not evidence.
* Bare "hot": ordinary English ("Hot Fuzz"). Only "hot short video/film"
  together is the adult-short format.
* Bare "ullu" as a substring: "Phullu", "Gullu Dada", "Aatagullu",
  "Dudullu" — word-boundary `\bullu\b` matches 0 unflagged rows, so "ullu"
  adds nothing to the repair (the keyword already works where the checker
  runs).

## The fix (branch `dataflag-adult-home-leak`)

* `fast_fetch.ADULT_TITLE_PATTERNS`: 8 new patterns (oopsfamily, teflix,
  niks-prefix, hulchul, bullapp, mojflix, fliz-prefix, hot-short). Covers
  every importer that calls `is_adult_title`.
* `import_9xmovies`: brand tokens in `ADULT_KEYWORDS` + `ADULT_PATTERNS`
  (niks/fliz prefix, hot-short) + one `is_adult_post(title, slug, genres)`
  verdict used at both call sites, with the genre evidence consulted after
  the metadata parse.
* `import_filmyzilla._ADULT_TITLE_PATTERNS`: same 8 patterns.
* `import_7starhd`: brand + hot-short check added to the flag condition.
* `Fast_Fetch/repair_unflagged_adult.py` (new, dry-run default): flags the
  2,591 rows in `posts`, writes a rollback CSV first, re-rolls `cat_works`
  via `backfill_adult_key.PROJECTION_FLAG_SQL`, reports the work-less share.
  **Not applied — the gate applies it after a backup.**
* Tests: `test_database.py::AdultPatternSplitDecisionTests`
  (home-leak positives + near misses) and
  `test_redact.py::ProjectionTests` (feed SQL hides a flagged row, keeps a
  work-less unflagged one). Seed titles asserted non-adult via
  `is_adult_title` in the same test class.

## Follow-ups (not in this branch)

* The remaining own-list importers (multimovies, desicinemas, moviezguru,
  world4ufree) still lack the brand tokens — no live rows prove a leak there;
  add them when a leak is measured, or fold their lists into the shared rule.
* mp4moviez's 5 rows came through the legacy scrape, which only carries the
  flag forward (`transform_post` copies `post.is_18_plus`) — its flag source
  needs its own audit.
* The 514 work-less posts get work rows at the next full projection rebuild;
  the repair's flags roll up then by construction (`any(post.is_18_plus)`).
* The 20:00 autocrawl cycle (2026-11-30) is running while this branch is
  being built; the gate must not back up until it ends.
