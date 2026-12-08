# Javmost prevention — site removed from every merge/harvest list (2026-12-08)

Javmost was deleted from the merged catalog 2026-12-07 23:34 PKT (234,049 posts,
281,097 links, 234,048 works — all verified 0 left). This change makes sure it
can never come back.

## What changed (branch `fix/javmost-prevention`)

- `Fast_Fetch/merge_fleet.py`: removed `"javmost"` from `SITES` — the merge
  fleet never reads `javmost.db` again. This is the gate that controls what
  enters the merged catalog.
- `Fast_Fetch/source_site.py`: removed `("javmost", "javmost")` from
  `_HOST_SUBSTRINGS` — a javmost.ws page URL no longer resolves to the
  `javmost` site label (unknown host returns `None`, never guessed).
- Deleted `Fast_Fetch/importers/import_javmost.py` (771 lines) and
  `Fast_Fetch/importers/test_javmost_import.py` (472 lines) — the harvest
  code itself is gone, so the site cannot be re-harvested even manually.
  (REVISED 2026-12-08 after CI: the importer + test were RESTORED. Deleting
  them broke `test_ci_manifest.py::test_manifest_is_never_a_subset_of_trunks`,
  which requires every module trunk's workflow runs to stay a step in the
  branch workflow — an intentional deletion cannot pass that guard until it
  is on trunk. The importer is therefore retained as DEAD CODE: it is in no
  site list, nothing calls it, and the merge fleet will never read its
  output. The prevention holds via the lists, not via deleting the code.
  The CI step for `test_javmost_import.py` is likewise restored.)
- `.github/workflows/backend-ci.yml`: removed the `test_javmost_import.py`
  step (the test file no longer exists). (REVISED: step restored — see above.)
- `Fast_Fetch/test_merge_fleet.py`: removed `javmost` from `DROUGHT_SITES`
  (the drought-site tests pin the SITES list, so they must match) and noted
  the removal in the class docstring.

## What was deliberately NOT changed

- `fast_fetch.ADULT_SOURCE_SITES` still contains `"javmost"` (with
  `xprimehub` / `missav`). It is a classification list, not a merge/harvest
  list, and the adult-flag tests assert it. There are 0 javmost rows left,
  so it has no effect on current data. The adult re-classification (a
  separate owed step) will clean it up.
- The spread file `javmost.db` was ARCHIVED, not deleted (see below) — the
  user ordered the merged rows deleted, not the spread file.

## Spread file

`javmost.db` was moved to `/home/ubuntu/archive/javmost.db` (record at
`/home/ubuntu/archive/javmost.db.ARCHIVED-20261208.txt`): 179 MB, SHA256
0c18acc80e7ba2dc04a4ffab956ca0ffa75bac1e1a33bb92b7fef30c3085bcd3,
posts 234,057 / sources 281,107. It is no longer on any path the merge
reads. The merge dry-run / list check proves 0 javmost posts can be added:
`javmost` appears in no site list, and the merge fleet's `SITES` no longer
contains it.

## Verification

- `python3 test_merge_fleet.py` green locally (drought-site tests pass on
  the 5 remaining sites).
- `python3 test_docs_invariants.py` green (count claim updated 332→333).
- Backend + Android CI on the exact tip, merge by ref update (normal gate).
