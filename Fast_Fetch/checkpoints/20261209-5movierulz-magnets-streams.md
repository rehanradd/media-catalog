# 5movierulz magnets + stream hrefs — trace §1.2.32 / lane-J (2026-12-09)

Branch `fix/5movierulz-magnets-streams`, from main `6496fba5`. The
deliverable is EXTRACTION + ROUTING, not playback: magnets cannot be
played by the app, and the stream embeds need a browser click
(assignments J-B4/J-B5) before any of them is a proven file.

## What was already there

The importer already extracted both halves from the post DOM, and its
tests already pinned them: `harvest_torrents` reads every magnet button
as a quality tier (stored as `service: torrent`, status `active`,
`playback_type: download`), and `harvest_streams` reads the
mirror-link cards plus the player `locations` embeds (7 watch sources on
the fixture: 6 cards + Streamvin, vcdnlare deduped). The test now also
asserts all six stream services explicitly (uperbox, streamwish,
filelions added to the existing streamlare/streamvin/easysyncr
assertions).

## What this branch adds

- `Fast_Fetch/host_classifier.py`: the six stream hosts were
  unclassified (`unknown`), so no routing decision could be made about
  them. They are now Category B (HLS embed) under the backend the
  importer already stamps: `vcdnlare.com` -> streamlare,
  `uperbox.cx` -> uperbox, `easysyncr.me` -> easysyncr,
  `minochinos.com` -> filelions, `streamvin.com` -> streamvin,
  `hglink.to` -> streamwish. Each marker is the single registered
  domain proven live — no bare-label treatment, since no TLD rotation
  is proven for any of them. The six labels are also in
  `_SERVICE_TABLE`, so the label-only fallback agrees with the host
  classification. Streamwish already routes via `unwrap_streamwish`
  (hglink loader); classification is routing, not a play promise.
- `Fast_Fetch/importers/import_5movierulz.py`: `BASE_URL` moves
  `.green` -> `.hospital` (the domain moved; see below) + the docstring
  URL. Nothing else in the importer changed — the extraction already
  worked.
- Tests: 2 new tests in `test_host_classifier.py`
  (`test_5movierulz_stream_hosts`, `test_5movierulz_service_labels_fall_back_without_a_host`);
  `test_host_classifier.py` 87 OK, `test_5movierulz_import.py` 48 OK.

## Live proofs (2026-12-09, Mumbai VM)

- `https://www.5movierulz.green/` -> 200 at
  `https://www.5movierulz.hospital/` (the 301 the trace recorded);
  the Sumo Didi post
  `https://www.5movierulz.hospital/sumo-didi-2026-hdrip-hindi-7636.html`
  answers 200 on the new domain.

## Open / not done here

- Embed -> file for Streamlare (CF-challenged headlessly), Uperbox,
  Easysyncr, Filelions, Streamwish: browser assignments J-B4/J-B5.
  No unwrapper is claimed for any of them until a live file exists.
- Magnets stay download-only rows; the app cannot play torrents.
