# imostatic — do NOT soft-delete (2026-12-09)

Branch `fix/imostatic-not-dead`, from main `dbc8a899`. Re-verify
report §4 item 1 (Lane A §9).

## What the evidence actually said

The report's dead verdict was on STALE stored imostatic URLs (they
404). A live-page imostatic URL answers 206 — 377,663,990 B — with
AND without a Referer. The host is alive; only the stored file moved.

## What the repo actually had — CORRECTED at merge time

At branch time (main `dbc8a899`) a repo-wide grep found imostatic on NO
delete/deny/drop list. That stopped being true when branch 5 (kisskh
resolver, merged `e6481eba`) added `DEAD_VIDEO_HOSTS =
("imostatic.com",)` to `Fast_Fetch/importers/import_kisskh.py` on the
trace's stale-URL evidence. So the correction at merge time IS a removal:
`"imostatic.com"` leaves `DEAD_VIDEO_HOSTS` (the list is now empty, the
mechanism stays for future measured-dead hosts), plus the docstring
correction and the regression pins on the classification that must stay:

## Fresh re-probe at merge time (2026-12-09, VM, multiple samples)

- `bigf.imostatic.com` — present on 7 of the 12 newest kisskh posts'
  player-data — answers **204** (with Referer). Host alive and serving.
- `chat.imostatic.com/asia_live/V4s1/a.mp4` — **401** (auth-gated path,
  not dead); `/media/V4s1/b.m3u8` and the stale `/asia_live/V4s0/old.mp4`
  — **404** (per-file staleness). Bare `imostatic.com` has no web service
  (000) — it was never a serving host; the serving hosts are the
  subdomains. No sample returned "cannot connect" for a serving host.
- Verdict stands: ALIVE. A stale stored URL 404ing says that file moved,
  never that the host is dead.

- `VIDEO_HOST_RE` accepts `imostatic.<TLD>` — a live-page
  `…/asia_live/…mp4` or `…/media/…m3u8` URL classifies `video`.
- `TEMPORARY_URL_RE` marks `imostatic.<TLD>/(asia_live|media)/` as
  temporary (`is_temporary=1`) — the URL is re-minted per play, never
  treated as permanent.
- `NEEDS_REFERER_HOSTS` is `("hlscdn.vip",)` — imostatic is absent,
  correctly: only hlscdn.vip needs the Referer.

## What changed

`Fast_Fetch/importers/import_kisskh.py`: the module docstring quoted
player.js — *"hlscdn.vip needs our Referer (403 without it),
imostatic answers 204 with it"* — which is wrong about imostatic.
It now quotes only the hlscdn.vip half and records the measured
truth: a live-page imostatic URL answers 206 with AND without a
Referer; a stale stored URL 404ing says that file moved, never that
the host is dead; live-page URLs stay, only stale stored ones are
dropped by their own 404.

`Fast_Fetch/importers/test_kisskh_import.py`: `TestImostaticNotDead`
(4 tests) — live-page URL is `video`, temporary, needs no Referer,
on no deny list; a stale stored URL classifies exactly like a live
one (the 404 is per-URL staleness, not a host verdict).

## Tests

`python3 -S Fast_Fetch/importers/test_kisskh_import.py`: 133 OK
(129 baseline + 4 new). `python3 -S
Fast_Fetch/test_docs_invariants.py`: OK.
