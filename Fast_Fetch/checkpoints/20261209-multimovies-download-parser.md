# Multimovies /download/ page parser + /api/auto_heal probe — 2026-12-09

Branch: `fix/multimovies-download-parser` (from `mediacatalog/main` 6496fba5).
Source of truth: `~/workspace/multimovies-double-verify-20261209.md` §5 +
`~/workspace/multimovies-full-checkup-20261209.md` (§2 download/mirror
sections). Built from that evidence; live probes only to confirm the
implementation works.

## 1. /download/ page parser — BUILT

New module `Fast_Fetch/multimovies_download.py` (stdlib only):

- `download_page_url(base_url, slug, title_id=None)` — builds
  `/download/<slug>-<id>` (or the slug-only form without an id).
- `parse_download_page(html, page_url)` — one package card per
  quality/print (`dl-package-card` → `dl-package-quality` label +
  `dl-mirrors-grid` of `<a class="dl-mirror-btn">` anchors). Returns
  `{page_url, title, empty, packages, mirrors}`; each mirror is
  `{host, url, label, service, backend, category, package, liveness}`.
  The page source carries literal `\n` escapes between tags; the text
  cleaner strips those before collapsing whitespace. Duplicate URLs are
  dropped; non-HTTP hrefs and non-button anchors (ads) are ignored.
  The empty state ("No download mirrors found for this selection") is
  `empty=True` with zero mirrors — a normal result, never an error. A
  page with no mirrors and no empty state is `empty=False`, so the two
  cases stay distinguishable.
- `probe_mirror(url, timeout=10)` — HEAD first, one retry as a one-byte
  Range GET when HEAD is refused (405/501); redirects followed;
  `alive` only on a final 200/206. No file is ever downloaded.
- `fetch_download_page(...)` — one page fetch; a non-200 status is data
  (status + error), not an exception. Only a transport failure raises.
- `collect_download_mirrors(..., probe=False)` — the one-call path:
  fetch + parse (+ optional per-mirror liveness).
- `resolver_jobs(parsed)` — hands the mirror list to the existing
  resolvers: one `{service, backend, category, url, host, label,
  package, liveness}` job per mirror, with `service` the hostname slug
  (same stamp `import_multimovies.parse_download_mirrors` uses) and
  `backend`/`category` from `host_classifier`.

Deliberately NOT done: no change to `import_multimovies.py`. Its
`parse_download_mirrors` already converts mirrors to releases, and
wiring the direct `/download/<slug>-<id>` build into the import flow
would need the Multimovies title id plumbed through the detail parse
first. The parser stands alone and hands off via `resolver_jobs`; the
parent decides the wiring.

New tests `Fast_Fetch/test_multimovies_download.py` — 20 tests, all
offline (faked openers; fixtures modelled on the live pages, same
class names / empty-state wording / `\n` escapes). Registered in
`.github/workflows/backend-ci.yml` (the step `test_docs_invariants`
requires for every new test module).

Live verification (Mumbai VM, 06:26 PKT 9 Dec, read-only):

- `collect` on Dhurandhar: 200, 23 mirrors, one package
  "HD WEB-DL [Hindi]", per-host 5 GoFile / 5 1Fichier / 5 vikingfile /
  3 mixdrop / 3 MegaUp / 2 dailyuploads — exactly the double-verify
  counts. Empty movie page and series batch page both parse as
  `empty=True`, 0 mirrors.
- Liveness (HEAD/Range only): 13/23 alive after a re-probe — GoFile
  5/5, mixdrop 3/3 (302 to the successor domain), MegaUp 3/3,
  dailyuploads 2/2; dead: all 5 1Fichier (404, including the first
  link the double-verify flagged) and all 5 vikingfile (404). One
  MegaUp probe first returned a transport error and 200 on retry —
  transient, not dead.
- 301 canonicalization verified live:
  `/download/the-substitute-177559` → `/download/the-substitute`.
  Wrong form `/download/movie/how-to-rob-a-bank` → 404 as data.

## 2. /api/auto_heal probe — PROBE ONLY, no build

GET `https://m1.multimovies.bar/api/auto_heal?title_id=<id>` (Mumbai VM,
06:2x PKT 9 Dec):

| title_id | response |
|---|---|
| 177571 (HTRAB 2026) | `{"ok":true,"status":"cooldown"}` |
| 5467 (Godfather) | `{"ok":true,"status":"cooldown"}` |
| 152000 (Dhurandhar) | `{"ok":true,"status":"cooldown"}` |
| 20795 (Stranger Things) | `{"ok":true,"status":"unchanged","updated":[],"backdrop_url":"","overview":"","season":1,"healed_episodes":[]}` |
| 385 (Lucifer) | `{"ok":true,"status":"unchanged",…}` (same shape) |
| 62190 (HTRAB 2024 doc) | `{"ok":true,"status":"unchanged",…}` (same shape) |
| 1 / 99999999 (unknown) | `{"ok":true,"status":"no_tmdb_id"}` |
| (no id) | `{"ok":false,"error":"Missing title ID"}` (400) |

What it appears to heal: metadata from TMDb — the response carries
`updated`, `backdrop_url`, `overview`, `season`, `healed_episodes`,
so a heal would fill a missing backdrop/overview and episode data for
a title that has a TMDb id. No `"healed"` status was observed in 9
probes: titles with nothing missing answer `"unchanged"`, unknown ids
answer `"no_tmdb_id"`. `"cooldown"` is sticky — 177571 answered
`"unchanged"` in the double-verify (~06:0x) and `"cooldown"` on every
probe ~25 minutes later, so the endpoint rate-limits per title after a
recent check/heal. No build is justified yet: a client would need a
title known to be missing a backdrop/overview to observe a real heal,
and the cooldown means a client must also back off per title. Probe
only; no branch, no CI run for this item.

## Tests run locally (from repo root, `python3 -S`)

- `Fast_Fetch/test_multimovies_download.py` — 20 OK
- `Fast_Fetch/test_multimovies_import.py` — 14 OK
- `Fast_Fetch/test_host_classifier.py` — 85 OK
- `Fast_Fetch/test_docs_invariants.py` — OK (failed first on the
  unregistered new test module; fixed by the backend-ci.yml step)

## Housekeeping

- Count claim updated 348→349 / 345→346 dated: +1 new session note.
- The 3 oldest rotation pointers rotated out of `CONTINUITY.md`
  verbatim into the existing shared rotation file
  `Fast_Fetch/checkpoints/20261209-continuity-rotation-oldest-pointers.md`
  (appended; no second rotation file created).
