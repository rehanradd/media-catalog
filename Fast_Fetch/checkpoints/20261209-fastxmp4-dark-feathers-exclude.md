# fastxmp4 720p Dark Feathers (id 41356) — do NOT serve (2026-12-09)

Branch `fix/fastxmp4-dark-feathers-exclude`, from main `dbc8a899`.
Re-verify report §4 item 3 (Lane A §3).

## What the evidence said

fastxmp4 tokens live exactly 24 h (`e` = mint + 86,400 s). The 720p
Dark Feathers file (id 41356) is GONE — 404 on 4 fresh mints across
dl1/dl7/dl8; the file was 535,058,426 B in the trace. 480p/240p/360p
of the same title are live. Only 720p is excluded.

## What changed

`Fast_Fetch/importers/unwrap_mp4moviez.py`:

- `DEAD_FILES = frozenset({("41356", "720")})` — `(id, quality)`
  pairs, keyed exactly as `parse_dl_url` returns them, with the
  evidence in the comment. A pair excludes one quality only, never
  the title. There was no existing per-file dead-exclusion mechanism
  in the repo (only `adult_denylist.py`, a work-level table), so this
  module-level set is the mechanism.
- `is_dead_file(parsed)` helper — True for an exact pair, False for
  anything else (including a partial dict — `.get`, never a KeyError).
- The guard runs in BOTH `unwrap_mp4moviez` and
  `resolve_mp4moviez_dl`, before any network: an excluded file costs
  zero requests and can never be served. `fast_fetch.py` calls
  `_um.unwrap_mp4moviez(...)` on the serve path, so the guard covers
  serving.
- Module docstring fact corrected: the signed `e`/`st` expiry "was
  not measured" — it was, 2026-12-09: exactly 24 h.

`Fast_Fetch/importers/test_unwrap_mp4moviez.py`: `DeadFileTests` (4
tests) — the excluded file returns `[]`/`None` with zero requests
seen by the canned server; the same id at 480p/240p/360p still
resolves; the same quality on another id still resolves;
`is_dead_file` matches the pair only.

## Tests

`python3 -S Fast_Fetch/importers/test_unwrap_mp4moviez.py`: 15 OK
(11 baseline + 4 new). `python3 -S
Fast_Fetch/test_docs_invariants.py`: OK.
