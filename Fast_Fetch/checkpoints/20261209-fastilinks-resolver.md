# Fastilinks bridge resolver — standalone promotion + serve-time dispatch (repo-learnings item 4)

## Verdict on the existing code

`World4uFreeClient.unwrap_fastilinks` (`import_world4ufree.py:248`) was
technique-general (takes any fastilinks view URL) but instance-bound
(`self.get_text` / `self.opener` / `self.base_url`) and reachable only
from world4ufree posts (import-time, lines 373 and 834–835). It was NOT
wired into the general dispatcher: no fastilinks branch in
`resolve_live_source`, no `SERVICE_FASTILINKS` in host_resolvers, no
entry in `SERVICE_RESOLVERS` / `RESOLVER_BY_SERVICE`, and "fastilinks"
was not in `_BRIDGE_HOST_MARKERS` — so a stored fastilinks URL could be
served to a player as a stream. Classifier already names it
(`host_classifier.py:230`, bridge/shortener) — no classifier change.

## What changed (branch `fix/fastilinks-resolver`, tip `7fd3fe0b`)

- `Fast_Fetch/importers/host_resolvers.py`: standalone
  `unwrap_fastilinks(url, fetch=None, verify=True, referer=None)` —
  same technique, rewritten for this module: cookie-jar GET of
  `/view/<id>` (session cookie the unlock POST must carry), read the
  form action + hidden inputs, POST them back to the action resolved
  against the FINAL origin, parse the mirror anchors in page order.
  Returns a LIST of source rows like `unwrap_linkszilla` (GDFlix,
  GoFile, MediaFire, DriveHub, 1fichier, BuzzHeavier, Send.now /
  UsersDrive / VikingFile; photolinx expanded into its direct
  Cloudflare Workers file, verdict carried on the row). Plus
  `SERVICE_FASTILINKS`, `is_fastilinks_url` (any TLD, `/view/` path).
  NOT in `SERVICE_RESOLVERS` / `RESOLVER_BY_SERVICE`: those carry
  dict-verdict unwrappers; a list would trip the bad-verdict guard
  (same shape as multiup, which also lives outside them).
- `Fast_Fetch/fast_fetch.py`: a fastilinks branch in
  `resolve_live_source` (after multiup, before filepress) that unwraps
  the bridge and resolves each mirror further (gofile/mediafire via
  `resolve_service`, gdflix via local `unwrap_gdflix`, photolinx rows
  via their carried verdict) and serves the first mirror that proves a
  direct file; mirrors with no resolver are skipped, never served.
  "fastilinks" added to `_BRIDGE_HOST_MARKERS`.
- `Fast_Fetch/test_fastilinks_unwrap.py` (new, 18 tests, CI step
  added): CSRF POST, mirror parsing, photolinx expansion, failure
  paths, temp-DB dispatch (gdflix yields nothing → gofile wins;
  no mirrors → honest `no_playable_source`, not unprobed).

## CI

- Run 48324809296 (tip `6a624112`) FAILED in `test_database.py`
  (22 failures, all `stale_probe_failed`): the new branch reads
  `hr.SERVICE_FASTILINKS` before the streamtape/vidhide/voe branches
  and the `_FakeResolvers` double lacked it — a missing attribute
  aborts the whole dispatch (the chain swallows it as a transport
  failure). Fix: `SERVICE_FASTILINKS` added to the fake (tip
  `7fd3fe0b`); local `test_database.py` 286 OK.
- Run 48328871041 (push, tip `7fd3fe0b`) **SUCCESS**.

## Live proof (Mumbai VM, 2026-12-09 ~19:33 PKT)

Driver in `/tmp/fl-probe` (branch `host_resolvers.py` + VM's own
`warp_proxy.py`; live tree untouched, no DB, no services touched):

- `https://fastilinks.beauty/view/EXtLDnK2Rz` (INSTANT): **2 mirrors**
  — cloudflare_worker
  (`crimson-heart-ccdc.world4ufree-pw.workers.dev/download/aZA-eLH_0NE`,
  photolinx expanded + probed) and mediafire
  (`mediafire.com/file/afb8uo7pw1lonob/Drk.S1E1.108p_w4ufree.site.mkv/file`).
- `https://fastilinks.beauty/view/CO0KEcaM7S` (G-Drive label): **5 mirrors**
  — gdflix (`gdflix.vip/file/eeU1h40ZlIol2UD`), drivehub
  (`new3.drivehub.dad/file/9535244`), gofile (`gofile.io/d/tYYle4zV`),
  sendnow (`send.now/nlej328yac9r`), vikingfile
  (`vikingfile.com/f/lHUO2CC9fq`).

Matches the host-recrack report's fan-out exactly. DONE — not merged,
not deployed, per the item brief.

## Local tests

fastilinks 18 OK; docs_invariants OK; world4ufree 17 OK; multiup 18
OK; fix1_dispatch 7 OK; host_classifier 88 OK; database 286 OK.
