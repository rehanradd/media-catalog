# rogmovies nexdrive 8-server fan-out — trace §1.2.29 / lane-F (2026-12-09)

Branch `fix/rogmovies-nexdrive-fanout`, from main `6496fba5`. The
nexdrive extraction already existed; the gap was one server.

## What was already there

`import_rogmovies.py` already extracts nexdrive links from the post
HTML and resolves each nexdrive page's server anchors in
`_resolve_anchors`.

It has explicit branches for fastdl, vcloud, vegadrive.

Plus filebee and filepress, gofile.

Plus vikingfile, megaup, gdtot.

Plus MEGA and dropgalaxy. A standalone `unwrap_nexdrive` function
does not exist and is not needed — the importer IS the nexdrive
extraction, and the task's "build it (or the nexdrive extraction in
the importer)" allows that reading; the missing piece was the 8th
server.

## What this branch adds

- `Fast_Fetch/import_rogmovies.py`: explicit `1fichier` branch in
  `_resolve_anchors` — service `1fichier`, source name with the
  lightning mark plus `1-Fichier`, `playback_type` `download`. The
  file id lives in the BARE query string (the live link is
  1fichier.com with query `edinqlp63jpb09kp7xgo` — no key, no path),
  so the last-path-segment rule the generic `else` branch uses
  yields an empty resource_id; this branch reads the query token
  instead. No unwrap: the link is the file page, served as-is for
  download. Before this branch 1fichier fell to the generic branch
  (service happened to be "1fichier" from the domain, but
  `playback_type` was "url" and the resource_id empty).
- Tests: the movie fixture gains the live 1fichier anchor; the
  movie test now asserts 9+ sources incl. `1fichier` with its row
  shape (name, download, resource_id `edinqlp63jpb09kp7xgo`). New
  test `test_extract_series_three_server_links_batch_zip_is_a_pack`
  models the Jo Bachay S01 shape from lane-F: 3 nexdrive links
  directly on the post (G-Direct / V-Cloud / Batch-Zip), no
  per-episode list — 3 releases, episodes [None, None, "Batch"],
  the Batch release carrying fastdl + 1fichier.
  `test_rogmovies_import.py` 11 OK.

## Live proofs (2026-12-09, Mumbai VM)

- The Maatrubhumi 480p nexdrive page (genxfm784776524589) 200,
  49,212 B; still carries the live 1fichier link with query
  `edinqlp63jpb09kp7xgo` — the exact shape the new branch handles.
  fastdl to G-Drive re-verified by lane-F (200, 452,144,263 B).

## Open / not done here

- MegaUp HEAD 200 is a FILE PAGE, not the file itself (lane-F
  correction) — do not treat it as a verified file; download is
  page-JS-gated. VikingFile is Turnstile-gated per prior trace.
  Browser assignment F-B5 still owed (click Go-File / ViKing-File /
  1-Fichier on the Maatrubhumi nexdrive page).
- No watch-online player on the sampled rogmovies posts; the
  nexdrive servers are download rows.
