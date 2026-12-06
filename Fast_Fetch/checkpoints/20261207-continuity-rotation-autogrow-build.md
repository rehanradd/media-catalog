## 2026-12-07 - Auto-grow build: dub_status migration (feature/autogrow-dub-status)
- `cat_works.dub_status` TEXT (values 'dual'/'hindi_dubbed'/'not_hindi_dubbed', enforced in code, no CHECK) in DDL; guarded ALTER in `_migrate_projection_columns` (director/cast_names pattern). Not published to the API.
- Backfill `backfill_dub_status.py`: title tags (Dual Audio → dual, Hindi Dubbed → hindi_dubbed, any-dual wins) + Bollywood/India rule + page-Language label; bare "Hindi"/no evidence stays NULL (never guessed). --dry-run default; skips is_18_plus=1; idempotent.
- Tests: 11 new `DubStatusMigrationTests` (test_catalog_v2.py): DDL + CHECK, migrate + idempotent, 7 derivation cases, backfill apply + dry-run. Local: 11/11 OK, full module 170/170 OK.
- Branch + both CIs only — NO merge (own backend gate later). Pipeline scripts are workspace tooling in `~/workspace/launch-db/`, not repo code. TMDb key is an owner decision; pipeline starts keyless.
