# Dropgalaxy remap — dgdrive.pro → dropgalaxy.vip (2026-11-28, build-only)

Branch `dropgalaxy-remap` from main `78afec41`. NOT gated, NOT landed,
NOT run against the live DB. The parent gates + lands it only after the
Detail-crash NPE fix lands (gates stay serial, one branch at a time);
rebase onto the new main first — the NPE landing may move main to a
merge commit (the web-UI fallback route), not a fast-forward.

## Verdict basis (Phase 2 item 8, 28 Nov ~21:50–22:00 PKT, Oracle VM)

Full note: `20261128-phase2-host-verdicts.md`. dropgalaxy: 42,346
`download_sources` rows (42,029 active, 205 expired, 112 unverified).
By domain: dgdrive.pro 16,028 / dropgalaxy.vip 17,158 / dgdrive.site
9,043 (117 rows on other hosts). Probes from datacenter egress: 200s
on dropgalaxy.vip, 429s on dgdrive.site, connection resets — alive but
hostile. **dgdrive.pro does NOT resolve anywhere** (SERVFAIL from
8.8.8.8 and no entry from the VM resolver). Parked-domain check: the
file code `xuiu7grondjf` returns **200 on dropgalaxy.vip**. Verdict:
ALIVE, no deletion — migration, not death (the vCloud pattern).

## What the branch does

* `Fast_Fetch/remap_dropgalaxy.py` — rewrites `download_sources` rows
  whose `source_url` (and `final_url`, where its own host matches)
  host is exactly `dgdrive.pro` to `dropgalaxy.vip`, host-only
  (scheme, port, path, query, fragment preserved). Dry run by default;
  `--apply` writes. Idempotent (second run plans zero rows and the
  count guard refuses). Count guard: refuses when the live
  `source_url` count is outside 16,028 +/- 10% or zero — the gate
  re-measures and passes `--expected` explicitly if the table has
  legitimately drifted. Refuses the live catalog filename unless
  `--i-understand-live` is passed. `status` untouched (the sweep
  re-probes on its normal cycle); `cat_links` untouched
  (projection-derived, a re-projection owns it).
* `Fast_Fetch/test_remap_dropgalaxy.py` — 11 offline tests (temp DBs,
  no network): rewrite cases (scheme/port/query/fragment/userinfo,
  uppercase host), exact-host matching (subdomain, longer name,
  host-in-query all left alone), both columns, status kept,
  idempotency, count guard (zero / drifted / within tolerance), live
  filename refusal, dry-run output. CI registration DEFERRED
  2026-11-29: the push token has no `workflow` scope (3 scope-grant
  codes expired unentered), so backend-ci.yml cannot be touched by
  this push — the module is listed in UNREGISTERED
  (`test_docs_invariants.py`) with this reason; register it as a real
  CI step as a follow-up the moment the scope lands.

## Gate checklist (parent, at gate time — do not run early)

1. Rebase the branch onto the new main (post-NPE-landing tip).
2. Re-measure the live count: `source_url` host `dgdrive.pro` rows in
   `download_sources` (expect ~16,028; pass `--expected` if drifted).
3. Stop the sweep (stop file, wait for wrapper + child to exit).
4. Gate backup via `sqlite3 .backup`; verify page_count + counts
   exact; integrity_check to a VM-side file (may confirm
   retroactively — backup + counts exact before the apply is the bar).
5. Run the script with `--apply --i-understand-live` from the gate
   procedure; verify the post-run scan finds zero rows left.
6. Relaunch the sweep via the wrapper only; live-test posts 200 +
   a press; record a fresh panel marker for the new backup once its
   integrity reads "ok".
7. Second-egress / residential playability check for dropgalaxy is
   still owed (separate item — the remap does not prove playability,
   only that the URLs now point at the live domain).

## Verification done in this lane

* `python3 -S Fast_Fetch/test_remap_dropgalaxy.py` — 11/11 green
  (0.04s, temp DBs only).
* `test_docs_invariants.py` — green after the backend-ci.yml
  registration (see CONTINUITY.md entry).
* The script was NOT run against the live DB or any live data.
  No service was stopped, started or restarted. No sweep action.

## Follow-up 06:29 PKT 29 Nov (parent)
- Backend CI on 82a83d2 failed on exactly one test: test_docs_invariants.py demanded test_remap_dropgalaxy.py be removed from UNREGISTERED (now that it is a real CI step). One-line fix committed + pushed as 72cae9df ("test: drop test_remap_dropgalaxy.py from UNREGISTERED — now a real CI step"); test_docs_invariants.py + test_ci_manifest.py both green locally. Backend run 46211437883 + Android run 46211442661 dispatched on 72cae9df; watcher round 2 watching.
