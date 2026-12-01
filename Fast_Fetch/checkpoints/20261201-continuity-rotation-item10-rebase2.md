# CONTINUITY.md rotation — 2026-12-01 (item-10 re-rebase onto 48a336c8)

The five oldest session entries below were moved verbatim out of `Fast_Fetch/CONTINUITY.md` during the re-rebase of `dataflag-item10-retry` onto main 48a336c8 (crawl-hardening gate landed), to bring the index back under its 12,000-byte budget. Nothing was reworded or summarized.

## 2026-11-30 - Item-10 retry pass (release-less posts/works)

- Branch `dataflag-item10-retry` from `cb0c7f8d` (tip `b64623f3`): audit + requeue script, moviesflix pending-mark fix, 18 tests. Live 1,349 posts / 1,240 works: A 780, B 168+0, D 115, manual 285, stale 4. NOT gated; no live writes. Note: `checkpoints/20261130-item10-retry-audit.md`. T3 entry rotated verbatim into `checkpoints/20261130-continuity-rotation-item10retry.md`.

## 2026-12-01 - Autocrawl lock hardening re-rebase onto 822856fc (bundled-posters gate landed)

- Rebased `sweep-autocrawl-lock-hardening` (f441477f) onto main 822856fc; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the four rotation pointers plus the three oldest session entries (Bundled-posters re-rebase onto 0bfc617b; Bundled-posters re-rebase onto 956f7ccf; Autocrawl lock hardening re-rebase onto 0bfc617b) rotated verbatim into `20261201-continuity-rotation-autocrawl-lock-hardening-rebase2.md`; count claim 272→275 / 269→272 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-12-01 - Metadata-capture re-rebase onto e96387a6 (latest-rows gate landed)

- Rebased `dataflag-metadata-capture` (91f027c9) onto main e96387a6; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the seven oldest rotation pointers plus the two oldest session entries (Metadata-capture re-rebase2; Metadata-capture re-rebase onto 15977be4) rotated verbatim into `20261201-continuity-rotation-metadata-capture-rebase.md`; count claim 262→268 / 259→265 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-12-01 - Item-10 retry rewrite (pushable without workflow files)

- Rewrote `dataflag-item10-retry` so it pushes without touching `.github/workflows/*`: skipped the `5f70c54b` backend-ci.yml registration in the rebase onto main e96387a6, folded the 18 tests from the deleted standalone module into the already-registered `test_backfill_tmdb.py` (`Item10*` classes — no module owned retry/release-less tests; this is the registered home for one-off data-repair scripts' tests), removed the UNREGISTERED entry (net-zero diff on test_docs_invariants.py vs main), repointed the parity comment in retry_release_less.py + the audit checkpoint line. Zero references to the deleted module remain (grep-verified). Local: test_backfill_tmdb 74/74 (56 + 18), test_docs_invariants 22/22; test_ci_manifest reads HEAD so its 10/10 is verified after the commit. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-12-01 - Item-10 retry re-rebase onto 0bfc617b (metadata gate landed)

- Rebased `dataflag-item10-retry` (3c02a347) onto main 0bfc617b; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the four rotation pointers plus the two oldest session entries (2026-11-30 Item-10 retry pass; 2026-11-30 Latest-released rows re-rebase3 onto 317fa455) rotated verbatim into `20261201-continuity-rotation-item10-rebase.md`; count claim 268→272 / 265→269 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
