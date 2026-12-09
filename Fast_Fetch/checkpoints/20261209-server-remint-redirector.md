# Server half — mid-play / mid-download re-mint (2026-12-09)

Branch `fix/server-remint-redirector`, based on main `d42efc59`. App side:
`fix/mid-play-mid-download-remint` @ `e4307b18` (Android CI 48212006467 SUCCESS) —
the app re-presses the SAME `/api/v1/stream?id=<handle>` / `/api/v1/download?id=<handle>`
on expiry and resumes from the last position (3 re-mints per rendition per session,
800/1600/3200 ms backoff). This lane is the server half.

## What the server did before (measured, not assumed)

A redirector press served the banked URL via `_servable_banked_hit` →
`resolved_cache.lookup_cache` (servable while `now < reverify_after`) and only
live-resolved on a cache miss. Three holes replayed a dead mint:

1. `_compute_reverify_after`'s 120 s floor (`MIN_USABLE_REVERIFY_SECONDS=120`)
   kept a row lookup-servable up to 120 s past a short mint's death.
2. NULL-expiry rows got 6 h (temporary ceiling) / 24 h (permanent) heuristic
   horizons, so an opaque-token URL dying in 20–60 min was replayed dead for
   hours (`expiry_bank.py` docstring: `expires_at` NULL on 99.97% of
   `download_sources`).
3. The watch path served aging rows at once with only a background re-probe,
   so the triggering press already got the possibly-dead URL.

Proven by failing tests before the fix: press 2 across an expiry boundary
returned the same `mint=1` Location.

## Fix 1 — (a) fresh mint per redirector press (`Fast_Fetch/viewer.py`)

Design decision (report to the merge coordinator): the literal reading —
every redirect=1 press live-resolves — was REJECTED. It would regress every
first press to a cold resolve (seconds; FilePress prepare ~2 min exceeds the
press budget, so banked slow-unwrap hosts would 404) and destroy the
warm/pool instant-302 architecture. Instead the **fresh-window rule**: a
redirector press serves the banked hit only while the mint is provably live —
banked within the fresh-verdict window AND inside its known expiry. This
preserves the instant 302 for first presses (banked seconds/minutes ago) and
forces a fresh mint exactly on re-presses (mid-play re-presses are
minutes–hours after banking). The parent may still order the literal version.

- New helper `_redirector_mint_is_fresh(hit, *, now=None)` just above
  `_servable_banked_hit`. Refuse when `now >= expires_at − 60 s`
  (`resolved_cache.REVERIFY_MARGIN_SECONDS`) if `expires_at` is known; refuse
  when age > 600 s (`serve_verify.VERIFIED_FRESHNESS_S`) unless category A
  with no expiry (a permanent direct file — the stored URL IS the file, a
  re-resolve would return the same address); a row with no timestamp fails
  open (serve), matching `recheck_banked`'s unaged rule, but an expired mint
  is still refused.
- `_servable_banked_hit` gained keyword param `redirector=False`. When True
  and the hit is not fresh it returns None (reads as a cache miss;
  `diagnosis["lookup"] = "stale_mint"`), before the aging/async-recheck
  branch — no background recheck is scheduled for a refused hit.
- Stream handler passes `redirector=redirect_flag in ("1", "true", "yes")`.
  Download handler: `redirect_flag` parse moved up to before the hit block
  (later duplicate parse removed) and the same `redirector=` is passed.
  `redirect=0` descriptor presses leave `redirector=False` and serve the bank
  as before. Live-TV branch and operator port (`full=True`) untouched (they
  never consult the bank).

## Fix 2 — (b) handle re-resolvable after its mint expires (`Fast_Fetch/fast_fetch.py`)

In `resolve_live_source`, the "Bank defect (a)" block: a past measured ledger
expiry proves the negative record names the expired token, not the source —
for ANY copy with a bridge. Added
`_expired_mint = (observed_expiry["expires_in"] is not None and
observed_expiry["expires_in"] <= 0)` and changed `_remintable` to
`(bool(src["is_temporary"]) or _expired_mint) and (is_bridge_url(source_u) or
(source_url distinct from final_url))`. A permanent copy with no measured
expiry (or one still in the future) keeps the pinned skip, preserving both
existing pinned tests. `observed_expiry` is stable at that point
(`src["expires_at"]` assignments only occur at lines 13374+);
`_expiry_fields` clamps `expires_in` at 0.0, so a past expiry yields exactly
0.0 and `<= 0` means "past". No handler change was needed: the handler
already banks a successful live resolve on the descriptor path. The handle
token itself keeps its 24 h TTL (`redact.TOKEN_TTL_SECONDS = 86400`) — that
is a deliberate security bound, not changed; "expired handle" here means the
upstream mint, not the signed handle token.

## (c) SKIPPED — expires_at on the play bundle / longer-lived handles

- `cat_links.expires_at` exists as a column (`catalog_v2.py:399`) but is
  never written: the projection INSERT does not set it, it is only "preserved"
  across re-projections (`catalog_v2.py:2045`), and `apply_evidence()` never
  writes it. Populating it properly is a projection change = scope creep.
- The app DOES consume it (`PlayBundle.kt`: `PlaybackRendition.expiresAt:
  Long?`, epoch seconds, null = durable, with `isExpired(nowEpochMillis)`;
  also `CatalogV2.kt:205`, `V2CatalogWire.kt:343`), so the field is live on
  the app side — it is just always null from the server.
- The minimal in-scope option (one batched
  `SELECT id, expires_at FROM download_sources WHERE id IN (...)` in
  `catalog_api.play_bundle`, keyed by `ledger_link_id`) was considered and
  NOT built: the ledger value is the last measured expiry of the STORED url,
  which for bridged rows is the bridge (not playable) — stale versus the URL
  a fresh resolve would mint — so it would mis-fire the app's pre-load
  `isExpired` check. The correct source is the resolve bank (ops DB), which
  the bundle path does not read (G3 boundary).
- "Longer-lived handles" was also not built: lengthening the 24 h handle TTL
  weakens the harvested-handle bound — a security tradeoff needing an owner
  decision, not a lane call.
- Follow-up pointer: populate `cat_links.expires_at` from the bank at resolve
  time (or a batched ledger lookup in `play_bundle`) as a separate lane, with
  app-side verification of the pre-load check. The 403/410 re-mint path (this
  lane) is what makes mid-play recovery work today; the pre-load check is an
  optimisation on top of it.

## Tests (stdlib unittest, run from repo root as `python3 -S <test file>`)

- `Fast_Fetch/test_server_remint.py` (new, 14 tests): 7 pure-function tests
  for `_redirector_mint_is_fresh`; 5 handler tests through a real loopback
  `/api/v1/stream` + `/api/v1/download` socket server (stubbed
  `_resolve_coalesced` minting distinct `https://cdn.example/film.mp4?mint=N`
  URLs per call; expiry boundary built by editing the banked row in place —
  never sleeps, no fake clock): stream re-press across expiry → mint #2;
  fresh-window control → same Location, stub called once; aging-row re-press
  → mint #2; download re-press across expiry → mint #2 + Content-Disposition;
  descriptor-press scope guard (redirect=0 keeps serving banked). 2
  resolver-level handler tests with the real resolver + sbbrisk packer
  harness: redirect=0 on an expired-but-alive handle → 200 + bank refreshed
  to fresh master + ledger `final_url` updated + failure cleared;
  genuinely-gone bridge → 404 + bank keeps old row. Class structure matters:
  `RemintServerBase` (harness only) → `RemintHandlerTests` (a-tests) and
  `ResolveExpiredHandleTests` (b-tests, own corpus) — the (b) fixture's fresh
  negative record poisons the (a) control via the H4 R7 `recently_failed`
  guard, so the classes must NOT inherit each other's tests.
- `Fast_Fetch/test_bank_defects.py` extended with 3 tests reusing its sbbrisk
  packer harness: `test_negative_hit_remints_permanent_copy_with_past_ledger_expiry`
  (b — RED before fix: 404 `stale_probe_failed`; green after),
  `test_negative_hit_still_skips_permanent_copy_without_measured_expiry`
  (scope-guard control, green both),
  `test_negative_hit_still_404s_when_bridge_is_genuinely_gone` (b2 — embed
  404s; green after: attempt runs, still 404 `no_playable_source`).
- Registered `test_server_remint.py` in `.github/workflows/backend-ci.yml`
  (header list + 🧪 step after `test_bundle_handles.py`).

Red first (against unmodified code): `test_bank_defects.py` 12 tests, 2
failures; `test_server_remint.py` 14 tests, 7 errors (helper missing) + 3 (a)
failures (press 2 returned `mint=1`) + 1 (b) failure (404). Guards passed on
old code.

Green after fixes: `test_bank_defects.py` 12 tests OK;
`test_server_remint.py` 14 tests OK; `test_bundle_handles.py` 8 tests OK;
`test_resolved_cache.py` 144 tests OK; `test_serve_verify.py` OK;
`test_download_endpoint.py` 32 tests OK (first run showed 6 errors under
concurrent load; clean re-run 32/32 OK — flake, not a regression);
`test_api_v2.py` 195 tests OK; `test_docs_invariants.py` 22 tests OK
(count claim updated 353→354 / 350→351 dated; rotation below).

`test_redact.py` full suite (138 tests) does NOT go green locally — on this
branch AND on unmodified base: run 1 on the branch 1 failure + 4 errors,
run 2 on the branch 1 failure + 5 errors; BASELINE on base `d42efc59`
(scratch worktree `/tmp/remint-base-check`, full suite) **1 failure + 4
errors — the identical failure and the identical 4 errors**. The failure
is `PublicEdgeHttpTests.test_stale_refusal_covers_json_mode_and_shows_the_operator_the_truth`
(200 != 404, same descriptor shape on base and branch; the test passes
alone on the branch in 1.3 s). The errors are 10 s loopback-HTTP timeouts
in `test_stream_handle_redirects_and_reports_nothing_extra`,
`test_public_payloads_still_play_the_whole_catalog`,
`test_row_ids_are_not_addresses_the_public_can_walk`,
`test_the_operator_port_is_never_gated` (+ once
`test_a_safe_link_still_plays_on_the_operator_port`, which also errored on
base in the 6-test subset). Verdict: **pre-existing environment flake on
this box, not a regression from this lane** — the same tests fail the same
way with no code change. Backend CI on the hosted runner is the real gate
for this suite; if CI's `test_redact.py` step fails, that is a different
signal and must be investigated as a lane regression.

## Live probe (read-only GETs against the live API)

Run 2026-12-09 ~09:30–09:45 PKT, from HATCH via `https://radd-stream.ccwu.cc`
(duckdns host answered 502 on the descriptor attempt; ccwu.cc answered).

- `GET /api/v1/posts?q=Inception` → post 462517; `GET /api/v1/posts/462517`
  → v1 detail with per-tier `play_url` handles. The v1 detail links carry
  `expires_at: null` on every tier — live confirmation of the (c) finding
  (the server never populates it).
- `POST /api/v2/play {"release_id": 5643770}` (and 5643772/5643774/5643775)
  → 404 `not_found` / "No playable print exists for that target." — the
  legacy release-id translation did not yield a playable print for these
  v1-detail release ids, so the probe used the v1 detail's own `play_url`
  handles instead. (Not a defect in this lane: the v1 detail is the app's
  detail source; the /play 404 on legacy ids is a separate observation for
  the parent.)
- One handle measured: the 480p "Fast direct" tier (temporary) —
  `GET /api/v1/stream?id=<handle>&redirect=0` → 200, descriptor
  `{"kind": "url", "mime_type": "video/mp4", "file_size_bytes": 2414667149,
  "resumable": true, "expires_in": 21600.0}`. The mint lives **6 h**, so the
  expiry boundary is ~6 h out and NOT crossable in-session. A second
  handle (1080p "Fast direct", temporary) returned 502 from the upstream
  on its descriptor attempt (retry owed).
- **Probe verdict: NOT COMPLETED across a boundary.** The live server runs
  old code, so the expected pre-fix behavior is identical Locations on two
  presses across a boundary — but no short-lived mint (20–60 min) was
  found in the sampled handles to cross in-session, and the upstream 502d
  twice. The branch's CI tests are the proof until deploy. Do NOT claim a
  completed live probe for this lane. (Token values redacted throughout;
  only host/path shape and matched/differed are reported.)

## Docs

- This file: `Fast_Fetch/checkpoints/20261209-server-remint-redirector.md`.
- Newest-first entry in `Fast_Fetch/checkpoints/README.md`.
- Count claim in `Fast_Fetch/CONTINUITY.md` updated 353→354 / 350→351
  dated. Adding the session-history line pushed the index over its
  12,000-byte budget, so the 3 oldest pointer lines were rotated verbatim
  into `Fast_Fetch/checkpoints/20261209-continuity-rotation-oldest-pointers.md`
  (shared rotation file; no second rotation file created).

## Backend CI

- Run **48231465041** (workflow 398476976, `workflow_dispatch` on
  `fix/server-remint-redirector`, head `d45a5f39`): **SUCCESS**, completed
  2026-12-09 04:59:11Z. Job "python3 -S offline suites" success (231
  steps); job "admin-v2 panel suites (stdlib)" success (24 steps).
  Steps checked firsthand: 🧪 test_server_remint.py success (new suite),
  🧪 test_bank_defects.py success, 🧪 test_bundle_handles.py success,
  🧪 test_redact.py success — the hosted runner green-lights the suite
  that flakes locally, confirming the local failures were box flake.
- The push itself also triggered run 48231445809, which was cancelled
  (concurrency cancel-in-progress) when the dispatch landed; the dispatch
  run above is the verdict that counts.
- A docs-only follow-up commit records this verdict in this file; it
  changes no code or tests.
