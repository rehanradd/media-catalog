# CONTINUITY rotation — 2026-12-10 (recipe transcribers: moviesdrive + animetoonhindi)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` to stay under the 12,000-byte
budget, so the recipe-transcriber session entry could land. Nothing was
reworded or summarized.

- **2026-12-10:** cm7 ingest gap fixed — `import_bolly4u.parse_bolly4u_content` dropped `cm7.online/download/*` links at ingest (neither gateway allowlist named cm7); added `"cm7."` to both allowlists (section + fallback). 2 new tests (`Cm7IngestTests`); bolly4u suite 20/20, classifier 89/89, invariants OK. Branch `fix/cm7-ingest-allowlist`.
- **2026-12-10:** Mover staging cleanup — new `Fast_Fetch/cleanup_mover_staging.py` keeps the latest 2 `launch-v3.autogrow-*.db` staging DBs (dry-run default, `--apply` deletes + sidecars); live DB, pool source, rollback and gate backups never candidates; files <1h old skipped. 16 tests, wired into Backend CI (274 suites). Branch `fix/mover-staging-cleanup`. Scheduling after each mover run is a deploy-time decision.
