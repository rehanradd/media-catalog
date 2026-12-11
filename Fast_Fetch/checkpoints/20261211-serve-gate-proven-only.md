# 2026-12-11 — Serve gate: proven titles only (branch `fix/serve-gate-proven-only`)

Owner order 21:02 PKT: perfection, full speed. v4 publishes the full
merged catalog, but only proven titles are shown; unproven stay hidden
until the checker proves them, then appear automatically.

- New `serve_gate.py`: flag `app_remote_config.feature_serve_gate`
  (default OFF, fail-open config; `RADD_SERVE_GATE=1` forces on for a
  dry-run side-port test), proven rule, `refresh_proven`, work/post
  clauses, detail check.
- Proven = core metadata (title, year, guard-clean poster — shared
  poster on >= 10 works excluded) AND >= 1 link `state='active'`,
  playability stream/both/resolve_required, playable kind, ledger id,
  on a non-`identity_suspect` print. Same link is the download path.
- `cat_works.proven` precomputed (partial index `idx_cat_works_proven`):
  projection `_finalize` recomputes all; `link_state._sync_updates`
  refreshes touched works so proof appears without re-projection.
  Per-request EXISTS rejected: 1-CPU Mumbai, 238k posts.
- Wired: v2 browse/search/suggest/detail/season/episode/release
  (play+prepare flow through release_detail), api_v2 `adult_scope`
  (rails/counts/sync/feed/ladders), v1 `post_visibility_clause`
  (posts search/browse/rails/counts), catalog_state counts.
  `include_adult`/operator bypasses; adult/denylist unchanged.
- Flag field in `admin_panel.MONETIZATION_FIELDS` (default 0,
  v1 read-only). AdminV2 toggle wiring NOT done — flip by SQL at the
  v4 gate or wire panel later.
- Tests: `test_serve_gate.py` 14 (proven definition per rule, gate
  off = current behaviour, gate on browse/search/suggest/detail/play/
  v1 posts/counts, operator bypass, config fail-open, env override),
  added to backend CI. Local: serve_gate 14 OK, link_state 57 OK,
  docs invariants OK; test_redact stream-route timeouts reproduce on
  clean main locally (egress), CI judges.
- NOT merged/deployed by this lane; parent merges after poster repair.
  Before flipping ON at v4: run projection or `refresh_proven` once so
  the column is populated, verify shown count, then flip.
