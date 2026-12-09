# filesdl resolver (exhaustive trace §4.13)

Date: 2026-12-09 (05:32 PKT) · Branch: `fix/filesdl-resolver` · Base: main `6496fba5`

## What the trace proved (live, VM probes 04:50 + 05:30 PKT, read-only)

- `GET https://new6.filesdl.top/cloud/3jwaZ6JStR` → 200, mirror page with
  10 mirrors (lane I §6): fffast Direct Download, Pixeldrain ×2 (via
  `aws_amzdlbuket.iwebp.store/u/<id>`), HubCloud, GDFLIX, SlowCloud MF,
  SlowCloud DL (workers.dev), Drivenext, GoFile, Buzz (fuckingfast.net),
  Telegram.
- Pixeldrain confirmed end to end on the traced id: the page carries
  `aws_amzdlbuket.iwebp.store/u/dVxS7fAr`; `pixeldrain.dev/api/file/dVxS7fAr`
  Range 0–1023 → **206 video/x-matroska, 652,015,503 B**. The iwebp hop
  itself answers 0 from the VM, so the resolver mints the api URL from
  the id and never follows iwebp. A second Pixeldrain id (`YWwy8Fft`)
  was on the same page.
- Front domains rotate (`new1/2/5/6` × `.co/.in/.site/.top`); the entry
  front 302s to the `.top` mirror page. fffast returned 000 from the VM
  in the trace — unproven, never preferred.

## Changes

- `Fast_Fetch/importers/host_resolvers.py`: new `unwrap_filesdl` (bfdl
  style: `unwrap_x(url, fetch=None, verify=True, referer=None)` via
  `_new_result`, `probe_range` for verification):
  - `is_filesdl_url` accepts any `*.filesdl.(co|in|site|top)` URL with
    `/cloud/`, `/drive/` or `/xfile.php` — no front is hardcoded.
  - Fetches the mirror page (redirects followed), parses the mirror list,
    prefers Pixeldrain (iwebp id → `/api/file/<id>` → Range probe, tries
    each Pixeldrain id in page order), returns the verified api URL as
    `final_url` with `status` active.
  - The rest of the mirror set (HubCloud, GoFile, GDFLIX, fffast, Drivenext,
    workers.dev, Telegram, …) is returned unprobed in `sources` for the
    unwrappers that know those hosts. Only the mirror page's own host is
    skipped — other filesdl subdomains (fffast, gdflix, bmf) ARE mirrors.
  - `SERVICE_FILESDL = "filesdl"` + registration in `SERVICE_RESOLVERS`
    (after bfdl) and `RESOLVER_BY_SERVICE`.
- `Fast_Fetch/importers/test_host_resolvers.py`: new `TestUnwrapFilesdl`
  (8 tests, `scripted_fetch` fixtures mirroring the live probe):
  full chain active (Pixeldrain first, mirror set in page order, no
  self-link), first Pixeldrain dead → second, no Pixeldrain → unknown
  with mirror set, page-failure shapes (404/410 dead, 403/429 blocked,
  500 unknown), verify=False stops before the probe (1 call), non-filesdl
  URL refused with no request, front variants accepted, dispatch routing
  by shape + service.

## Tests

- `test_host_resolvers.py`: 360 tests OK (352 existing + 8 new).
- `test_docs_invariants.py`: OK (after the session-log bookkeeping below).

## Notes for the merger

- Item 16 (linkshub) also adds a resolver to `host_resolvers.py`; this
  branch placed `unwrap_filesdl` right after `unwrap_bfdl`, with its
  dispatch entries in the bfdl-adjacent positions, to minimise merge
  conflicts — the coordinator resolves any that remain.
- `host_classifier.py` still says filesdl "answers urllib with a
  Cloudflare JS challenge" — the VM probes (plain urllib, 200, twice)
  disprove that for the .top front; the classifier text is left alone
  (out of scope, its tests may pin it).
- `import_filmiyin.py` already extracts `filesdl.*/cloud/` URLs; this
  resolver is what those stored rows were missing.
