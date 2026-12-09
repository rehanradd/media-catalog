# Archive.org resolver — exhaustive trace §4 item 12 (2026-12-09)

Branch `fix/archive-org-resolver`, from main `6496fba5`. Builds the
trace §1.1.13 / lane-H item: `archive.org/metadata/<id>` → pick
`.mp4` → `archive.org/download/<id>/<file>` (direct, resumable, no
token, no expiry). Own code from the technique description — no
copied code.

## Live proofs (2026-12-09, Mumbai VM, read-only)

- `unwrap_archive` run live from the VM, both input shapes:
  - `sex_madness` → **active**, title "Sex Madness", license
    `publicdomain` (old PD dedication URL), final URL
    `https://archive.org/download/sex_madness/sex_madness.mp4`
    (Range 206 video/mp4).
  - `https://archive.org/details/sex_madness` → identical result.
- The result carries the module's review flag: "needs manual review
  (matched 'sex')" — a flag, not a block; the title token matches
  the importer's own review law.
- Search API shape re-confirmed live (probe part 4):
  `advancedsearch.php?q=collection:feature_films+AND+NOT+title:(Jesus)`
  → 200, `numFound: 29425`.

## Code

`Fast_Fetch/importers/import_archive.py`:

- `identifier_from_url(value)`: a bare id or any Archive URL shape
  (`/details/`, `/metadata/`, `/download/`) → the identifier; any
  other host or malformed value → `""`, so a mistyped caller cannot
  make this resolver fetch an unrelated site.
- `unwrap_archive(identifier_or_url, json_get=None, range_probe=None)`:
  metadata → the same HARD gates as the harvester's `build_record`
  (dark item refused; `classify_license` must allow — a BY-NC item is
  `blocked` with a `license_not_allowed` note before any probe runs)
  → best `.mp4` from `_mp4_files` → candidates tried best-first,
  the first whose Range probe answers 206 + video/* wins; a refused
  candidate is skipped, never served. ffprobe is deliberately NOT in
  the play-time path — it is a harvest-time gate, not something a
  player waits on. Without a probe the best candidate is returned
  `unverified`. Returns `{site, identifier, title, license,
  license_kind, files, final_url, status, needs_review, notes}`.

## Tests

12 new tests in `Fast_Fetch/importers/test_archive_import.py` (3
`TestIdentifierFromUrl`: every URL shape + refusals; 9
`TestUnwrapArchive`: unverified without probe, details-URL input +
probe active, best-file refusal falls back to the 512kb file, all
probes refused → dead/not served, license gate blocks before any
probe, dark blocked, empty metadata dead, no mp4 unknown, off-site
URL refused without a request, metadata fetch failure unknown).
Full suite: 76 tests OK (was 64).

## Harvester note (NOT built here — parent)

Expansion beyond the 19 captured posts is the Archive search API,
already used by this importer's `harvest`: `GET
/advancedsearch.php?q=collection:feature_films AND NOT
title:(Jesus)&fl[]=identifier&rows=100&page=N&output=json`, sorted
by downloads desc (`numFound: 29425` measured 2026-12-09). The
resolver above is the deliverable; no re-crawl is built in this
branch.
