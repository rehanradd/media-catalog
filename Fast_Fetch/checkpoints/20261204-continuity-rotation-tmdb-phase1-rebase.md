## 2026-12-04 - urlparse hardening (backend-urlparse-hardening, unlanded)
- After the poster-guard gate (c4b12f95): the remaining bare `urlparse`/`urljoin`/`Request` sites reachable from stored/fetched URLs. `urljoin`/`Request` raise the same `ValueError: Invalid IPv6 URL` on a bracket in the netloc — wrapping only `urlparse` leaves the crash in place.
- Fixed (per-module `_safe_urlparse`, None on ValueError): `fast_fetch._tls_context` (default context; unparseable cannot match a verified host); `domain_resolver._host_of` ("") + scheme reads 556/929; `backfill_durations.probe_one` (host None); `bridge_tracer` hop host (""), `urljoin` (raw Location), `_get` (Request inside try); `site_scout.classify_href` ("unknown"), sitemap push (skip), `classify_links` tally (""), `absolute` (href as-is).
- Ruled out: `_request_clearance_reearn`, `source_site_from_url`, `backfill_sourceless_bridges` — already try/except Exception; `SiteScout.__init__` raises by design. Out of scope: ~40 more bare sites (fast_fetch resolve paths, importers, viewer) + ~20 `_host_of` copies — audit owed.
- Tests: 16 new, all fail pre-fix with the exact crash signature — domain_resolver 6, fast_fetch 3, duration_backfill +2, site_scout +5. Local: all 4 files green after the fix, test_docs_invariants 22/22.
- Backend CI pending on the exact tip. Do NOT merge - parent gates.

- **2026-12-04 — rotated out:** the oldest session entry (Sweep DB-lock fail-soft) + the three oldest rotation pointers — verbatim in `checkpoints/20261204-continuity-rotation-poster-guard-bracket-urls.md`.
- **2026-12-04 — rotated out:** the oldest session entry (Poster-guard bracket URLs) + the three oldest rotation pointers — verbatim in `checkpoints/20261204-continuity-rotation-urlparse-hardening.md`.
- **2026-12-04 — rotated out:** the oldest session entry (Poster-guard bracket URLs) + the three oldest rotation pointers — verbatim in `checkpoints/20261204-continuity-rotation-tmdb-phase1-release-date.md`.
