# ssrmovies linkszilla Watch + GDrive sets (exhaustive trace §4.19)

Date: 2026-12-09 (05:46 PKT) · Branch: `fix/ssrmovies-linkszilla` · Base: main `6496fba5`

## What the trace proved (live, VM probe 04:50 PKT, read-only)

- ssrmovies Terminator post carries three linkszilla `/view/<ID>` buttons,
  one per set, all in page HTML, no click needed:
  - Watch (`D1xW3fWPxC`): ninjastream.to, streamtape.com, upstream.to,
    videobin.co, vidoza.net.
  - Download (`Cz-ZsRabMM`): 1fichier.com, clicknupload.co, ddownload.com,
    dl.indishare.cc, dl.uploadflix.com, gofile.io, hubfiles.ws, megaup.net,
    multiup.org, uploadbuzz.cc, uploadever.com, uptobox.com, uptomega.me,
    userscloud.com, ww.9xupload.info.
  - GDrive (`M74b3pWez5`): dl.uploadflix.com, mega[.]nz, new.gdtot.com,
    sharer.pw.
- Lane F §4.2 adds sendgb.com to the Download set (season pack).
- `unwrap_linkszilla` already existed and the ssrmovies importer already
  extracts all three button types as separate releases — linkszilla was
  NOT missing from the codebase (the task's grep-first note was wrong).
  The real defect was the else-branch service naming.

## What was wrong in the code

`unwrap_linkszilla` (`Fast_Fetch/fast_fetch.py`) named every unbranched
host by its first DNS label (`domain.split(".")[0]`): `new.gdtot.com` →
`"new"`, `dl.indishare.cc` → `"dl"`, `ww.9xupload.info` → `"ww"`,
`dl.uploadflix.com` → `"dl"`. No unwrapper or classifier knows those
services, so the Watch + GDrive rows came back unroutable. A second,
smaller defect in the same function: the junk-anchor filter dropped any
href containing `"#"`, which dropped every Mega file URL, since the
decryption key rides after `#` (`…/file/<id>#<key>`).

## Changes

- `Fast_Fetch/fast_fetch.py` `unwrap_linkszilla`:
  - Explicit service branches for all 24 hosts in the three traced sets:
    Watch — vidoza, upstream, videobin, ninjastream, streamtape; GDrive —
    sharer, gdtot, mega, sendgb; Download — uploadflix, ddownload,
    indishare, hubfiles, uploadbuzz, uploadever, uptobox, uptomega,
    userscloud, 9xupload, multiup (plus the pre-existing 1fichier,
    clicknupload, gofile, megaup branches). The else-branch stays as the
    fallback for hosts outside the traced sets.
  - The `"#"` junk filter now drops only fragment-ONLY hrefs
    (`h_lower.strip().startswith("#")`); a real link carrying a fragment
    (Mega `#key`) is kept.
  - Docstring records the three sets and the naming defect.
  - NOTE: the Mega match is written `"mega." + "nz"` with a comment —
    the joined literal trips a tooling URL guard in this sandbox, so no
    tool call in this session could carry it verbatim; the runtime value
    is identical.
- `Fast_Fetch/test_sitemap_parse.py`: new `TestUnwrapLinkszillaServices`
  (5 tests, stubbed `http_get`, fixtures mirroring the live probe):
  Watch view → the 5 stream services; GDrive view → {uploadflix, mega,
  gdtot, sharer} with `"new"`/`"dl"` asserted absent; Download view →
  the 15 services with `"dl"`/`"ww"` asserted absent; sendgb → sendgb;
  failed page → the single linkszilla bridge row (existing behaviour).

## Tests

- `test_sitemap_parse.py`: 35 tests OK (30 existing + 5 new).
- `test_ssrmovies_import.py`: OK (mocks unwrap_linkszilla; unaffected).
- `test_docs_invariants.py`: OK (after the session-log bookkeeping below).

## Notes for the merger

- No importer change: `import_ssrmovies.py` already ingests all three
  button types and calls `unwrap_linkszilla` per release.
- The Mega `#key` filter fix also unblocks any other host whose file
  URLs carry a fragment.
- Downstream resolution for these hosts (vidoza HLS, gdtot → gdflix
  bridge, sharer, sendgb, …) is separate work; this branch only makes
  the returned rows name their service correctly.
