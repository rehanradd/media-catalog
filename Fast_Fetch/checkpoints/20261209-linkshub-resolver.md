# linkshub resolver (exhaustive trace §4.16)

Date: 2026-12-09 (05:40 PKT) · Branch: `fix/linkshub-resolver` · Base: main `6496fba5`

## What the trace proved (live, VM probe 04:50 PKT, read-only)

- KuttyMovies Monty Bubly 1080p: `linkshub.website/url.php?id=54595ed`
  → 200 → `continue.php?id=2324` → 200 → the server list, in page
  order: araplhn.org, frdl.io, katfile.biz, luluvdoo.com, megaup.net,
  mixdrop.top, send.now, vikingfile.com, vinovo.to, voe.sx. No captcha
  headlessly, no countdown, no page script — the importer's docstring
  ("30-second countdown followed by a 'click to prove you are not a
  robot' gate") was wrong.
- megaup on a fresh hop: the sampled short URL
  `https://megaup.net/4lzF7r26HzM` (no filename in the path, unlike lane
  J's `/<hex>/<filename>.mkv` pattern) connection-resets from the VM —
  liveness unproven from the VM, NOT proven dead.

## Changes

- `Fast_Fetch/importers/host_resolvers.py`: new `unwrap_linkshub`
  (placed after `unwrap_castle`, bfdl/filesdl style via `_new_result`):
  - `is_linkshub_url` accepts `linkshub.website/url.php` and
    `/continue.php`.
  - GET url.php → `continue.php?id=<numeric>` → GET it → parse the
    server anchors (URL + plain label) into `sources`, in page order,
    deduped, linkshub itself excluded. A continue.php URL skips the
    first fetch.
  - Page-level only: `final_url` stays empty and `status` is
    `unverified` — the set is unprobed and downstream resolution follows
    each host's own unwrapper, so `verify` probes nothing here. The
    megaup reset is never treated as a verdict: the link is returned
    unprobed like the rest.
  - `SERVICE_LINKSHUB = "linkshub"` + registration in `SERVICE_RESOLVERS`
    (after castle) and `RESOLVER_BY_SERVICE`.
- `Fast_Fetch/importers/import_kuttymovies.py`: the stale docstring
  (countdown + robot check) rewritten to the traced plain-GET chain;
  `bridge_gate` raw_meta value updated the same way; the "Not followed"
  comment now points at `unwrap_linkshub`. The importer's behaviour is
  unchanged: it still stores the bridge URL as the unverified download
  source and does not follow it — the resolver is what follows it.
- `Fast_Fetch/importers/test_host_resolvers.py`: new `TestUnwrapLinkshub`
  (7 tests, `scripted_fetch` fixtures mirroring the live probe):
  full chain returns the 10-server set with labels (2 calls), continue
  URL skips the first fetch (1 call), url.php without a continue link →
  unknown, page-failure shapes, empty server list → unknown, non-linkshub
  URL refused with no request, dispatch routing by shape + service.

## Tests

- `test_host_resolvers.py`: 359 tests OK (352 existing + 7 new).
- `test_kuttymovies_import.py`: 45 tests OK (importer behaviour unchanged).
- `test_docs_invariants.py`: OK (after the session-log bookkeeping below).

## Notes for the merger

- Item 13 (filesdl) also adds a resolver to `host_resolvers.py`; this
  branch placed `unwrap_linkshub` after `unwrap_castle` (a different
  anchor from filesdl's post-bfdl spot) and its dispatch entries after
  castle's, to minimise merge conflicts — the coordinator resolves any
  that remain.
- The `.db` totals: linkshub 2,918 — ALL captured kuttymovies links go
  through linkshub, so this resolver unblocks the whole site's
  downstream resolution.
- Lane J's `araplhn.org` vs the probe's `arapln.org`: the live continue
  page's host list is used; the label in the fixture follows the host.
