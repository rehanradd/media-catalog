# CONTINUITY.md rotation — verdict-state fix (2026-12-02)

The two oldest session entries, moved verbatim out of `Fast_Fetch/CONTINUITY.md` while fixing the admin-panel test pin on the verdict-state branch, to bring the index back under its 12,000-byte budget.

## 2026-12-01 - Deadart re-rebase4 onto 43ce34ea (play-ranking merge-fix gate + re-pin landed)
- Rebased `sweep-catalog-deadart-20261130` (6e8b0361) onto main 43ce34ea; `test_backfill_tmdb.py` union (+131 lines, 0 removed vs main, verified), `CONTINUITY.md` union + rotation into `20261201-continuity-rotation-deadart-rerebase4.md`; count claim 287→292 / 284→289 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched, repair script never opened/read/run (parent runs the staging step). Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-12-01 - Deadart re-rebase5 onto c7de90bb (registry-hdri gate + re-pin landed; data gate landed first)
- Rebased `sweep-catalog-deadart-20261130` (6cc22af3) onto main c7de90bb; `CONTINUITY.md` union + rotation into `20261201-continuity-rotation-deadart-rerebase5.md` (5 oldest rotation pointers out); count claim 292→295 / 289→292 dated (verified against `ls checkpoints/*.md` minus README; +2 was a stale claim — main's registry rotation files). Data gate LANDED 22:02 first (staging repair 752 works verified, swap attempt 5, live 0 dead-host posters, API PID 2640202); code landing follows (fresh Backend + Android CI on the new tip, then PATCH + ff, no API restart — script + tests + docs only). No workflow files touched.
