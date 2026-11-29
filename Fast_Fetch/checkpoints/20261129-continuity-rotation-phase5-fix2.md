# CONTINUITY.md rotation (phase5-fix2 lane) — 2026-11-29

The Phase 5 CI regression fix entry was rotated out of `Fast_Fetch/CONTINUITY.md`
verbatim (as it stood after the rebase onto main d82cfc4f) to bring the index
back under its 12,000-byte budget. Nothing was reworded. Count claim updated
193→194 / 190→191 dated (+1 rotation note).

## 2026-11-29 - Phase 5 CI regression fix (backend-loop)
- CI 46254634286: 6 routing tests failed: the doodstream elif reads hr.SERVICE_DOODSTREAM / hr.is_doodstream_url, which _FakeResolvers lacked — the swallowed AttributeError aborted every later branch (4/4 pass on main, 4/4 fail on branch).
- Fix: _FakeResolvers mirrors the new API + 2 routing tests; production guard `!= source_u` dropped — unwrap_direct_media is the identity function, so it skipped the success return.
- Tests: test_database 245/245, host_resolvers 325/325. No live writes/gate; embedpk prep-only.

## 2026-11-29 - Phase 5 fix round 2 (backend-loop)
- CI 46256606209: 1 failure, gdrive test (test_fix1_dispatch): round-2 guard lift also succeeded the Drive byte URL (= stored URL); test pins it.
- Fix: identity success scoped to direct-media via _direct_media_identity; guard adds `or _direct_media_identity`.
- Tests: database 245/245, host_resolvers 325/325, fix1_dispatch 7/7, docs 22/22, ci_manifest 10/10. No live writes/gate; embedpk prep-only.
