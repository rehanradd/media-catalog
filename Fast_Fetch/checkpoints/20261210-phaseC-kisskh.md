# Phase C — kisskh harvest prep (2026-12-10)

Lane: Phase C harvester, kisskh only. Branch `fix/phaseC-kisskh`, from main
`c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full report: `~/workspace/scraper-fix-backfill/phaseC-H3-20261210.md`.

## What the dry run proved (Frankfurt, 2026-12-10 01:29 UTC)

- Enumeration live: WP-JSON `X-WP-Total: 757` (was 755 on 9 Dec), 8 pages.
  Full sync queued **757 dramas**.
- Crawl 40: **40 dramas, 39 posts, 753 releases (18.8/drama), 9,224 sources,
  0 failed, 1 declined**. The declined drama is `escape` — player-data
  returns 200 with no blob yet (published, nothing aired); the importer
  requeues it (`scraped = 2`), it is not lost.
- Sources split: **941 stream + 8,283 subtitle = 11.0 subtitle tracks per
  release** — the eleven-language claim (tl, km, en, id, ms, pt, ar, hi, de,
  fr, es) holds live.
- Stream services in the 40-drama sample: res.cloudinary.com 6,765
  (subtitle tracks), sub.cdnauto.xyz 1,518, **hugh.cdn.rumble.cloud 481**
  (preferred — rumble ranks first), **chat.imostatic.com 187**,
  cloudstorage.naver.com 165, hlscdn.vip 108.
- **The "DROP stored imostatic URLs (404, 0 in live pages)" instruction in
  the task brief is wrong, and this dry run is the second proof.** The Dec 9
  re-probe already corrected it in the importer (fresh live pages carry
  `bigf.imostatic.com`; a live-page URL answered 206, 377,663,990 B); this
  dry run finds **187 live imostatic stream sources in 40 dramas**.
  Imostatic stays: kept as sources, marked `is_temporary=1` (re-minted at
  play time), never dropped by a host rule. A stale stored imostatic URL is
  still dropped by its own 404 when probed — that is per-URL evidence, not
  a host verdict. Do not re-raise the drop without a fresh live measurement.
- Year from the WP post date (B2 fix) is in the code; dramas-only scope
  holds (countries in the sample: China 16, Korean 12, Thailand 9).

## Code changes in this branch

Docstring only: counts 675 → 755 → **757** (X-WP-Total re-measured
2026-12-10) and the dry-run measurements above. **No importer logic was
changed: no code gap was found.** The rumble preference, the 11-language
subtitle capture, the imostatic-alive handling, and the year-from-date fix
are all already in the code and already pinned by tests (11-language
assertions in 4 places; `test_a_live_imostatic_host_becomes_a_source`;
`test_rumble_is_preferred_over_hlscdn_and_imostatic_ranks_last`).

**Tests (local, HATCH):** `test_kisskh_import.py` **143 tests OK**
(unchanged count — docstring-only change). Neighbours OK:
`test_docs_invariants.py` (22 tests — required the CONTINUITY.md
session-file bump 450 → 451 for this checkpoint).

## Projected harvest (with this branch)

- Queued: 757 dramas. Held now (Mumbai, mode=ro): **544 posts / 9,956
  releases**. Slug join: all 544 held slugs still live, 0 gone,
  **213 new dramas** (757 − 544).
- Expected parsable ~756 (the 40-sample was 39/40 posts with 1 requeued,
  0 failed; `escape` should parse once its player data airs). Releases
  ~14,200 (18.8/drama); sources ~174,000 at the sampled rates
  (941 stream + 8,283 subtitle per 40 dramas → ~23.5 stream and ~207
  subtitle sources per drama). The subtitle count dominates because every
  episode carries 11 tracks.

## Merge-time verification owed (NOT fixed here)

- **Adult-flag coverage: one title.** ADULT_RE flags **1/757** titles:
  "Long Time No Sex" (via `\bsex\b`). The 5 adult-word titles are all
  `Uncut` editions (Pit Babe: Uncut Seasons 1, Pit Babe Season 2: Uncut,
  Be My Player Two (Uncut Ver.), Khom Khlang (Uncut Ver.), Shine: Uncut
  Version) — correctly UNflagged: `uncut` is an edition label, not an adult
  marker (per the Adult Title Law; `uncut`/`unrated` were removed from the
  patterns 2026-10-29). Zero `(18+)` / `(18＋)` markers in all 757 titles —
  the mp4moviez full-width trap does not reproduce here.
- **The 1 flagged title would be LOST at merge:** merge-time
  `is_adult_title('Long Time No Sex')` returns **0** (no strong token —
  `sex` is not in `ADULT_TITLE_PATTERNS`). Verify at merge time whether the
  staging `is_18_plus=1` is preserved or re-derived from the title; if
  re-derived, this title enters the catalog unflagged. Do not silently
  re-derive it away — and do not change any flag rule in this lane
  (owner-sensitive).
- Harvest run itself is NOT done — dry-run-only by task order. The real run
  is `sync` (queue 757) + `crawl` (staging DB `kisskh.db`) +
  `export_staging` + merge, on Frankfurt, with the Phase C §3 hard stops.

## What was NOT done

- No live DB writes, no API/panel restarts, no merges, no `/opt/radd-stream`
  contact, no Frankfurt checker contact, no JAV work. No resolver files
  touched. No imostatic URLs dropped (see above — the drop instruction was
  measured wrong twice). No adult-flag rule changed.
