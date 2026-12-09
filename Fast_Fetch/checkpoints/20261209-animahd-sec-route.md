# Animahd sec_route + gdrive_tracks — exhaustive trace §4 item 11 (2026-12-09)

Branch `fix/animahd-sec-route`, from main `6496fba5`. This item was
NOT "already done": the sec_route → player → Workers mp4 chain was
covered, but two live gaps were found while verifying it, and both
are fixed here. Own code from the technique description — no copied
code.

## Gap 1 — subtitles via gdrive_tracks were never surfaced

`unwrap_animahd` extracted only `<source>` tags; `import_animahd.py`
only set a `subtitle_present` flag. The secure page's only subtitle
source is a `tracksManifestUrl` JS const naming a `gdrive_tracks`
JSON manifest (`{"subtitles": […], "audio_tracks": […]}`) — the page
carries no `<track>` tags and no subtitle text of its own.

- `animahd_tracks_manifest_url(page)`: reads the const out of the
  secure page (the host varies per file, so the URL is never
  rebuilt).
- `animahd_track_entries(entries)`: defensive parse — URL from any
  of `url` / `src` / `file` / `track` / `href`, label/language from
  `label` / `name` / `lang` / `language` / `code`, raw entry kept.
  Defensive because the only live sample so far returns both lists
  empty (see below), so non-empty entry field names are unproven.
- `unwrap_animahd` now fetches the manifest (secure page as
  Referer, the same page a browser's own fetch comes from) and
  returns `subtitles` / `audio_tracks`. Best-effort and
  status-neutral: a missing const spends no request, an unreadable
  manifest or empty lists are recorded in the notes and change
  nothing else. `verify=True` now spends at most four requests
  (player, secure, Range probe, manifest).

## Gap 2 — the secure host's TLD rotates per load

`ANIMAHD_TARGET_RE` only matched `.fun`. Measured 2026-12-09 on the
same player URL across four loads: `animefansviewingzone.animahd.fun`,
`animewatchinghubonline.animahd.online`,
`latestanimeepisodesonline.animahd.online` — label AND TLD rotate.
The regex now matches any TLD and the whole host is copied out of
the page; only the `?id=<file id>` shape is structural. (A first
live run of the fixed resolver hit exactly this: the page answered
`.online` and the old regex returned `unknown`.)

## Live proofs (2026-12-09, Mumbai VM, read-only)

- `unwrap_animahd` run live from the VM against the A Condition
  Called Love ep 0 player page (urllib + browser UA; Obscura gets a
  "Protected Stream — AnimaHD" interstitial on the secure host, so
  it is the wrong fetcher here):
  - **status active, 206 video/x-matroska, 195,219,764 bytes**;
    bridge `animewatchinghubonline.animahd.online`, final Workers
    mp4 `cdndirectstreamwithoutbreaking.animahd011.workers.dev/
    ?eid=…&token=…&v=0&ext=.mp4`.
  - `gdrive_tracks` fetched live: 200 `application/json`,
    `{"subtitles": [], "audio_tracks": []}` — the endpoint works,
    this episode has no tracks; recorded as
    "gdrive_tracks returned no subtitle or audio tracks for this
    episode".
  - The Workers mp4 re-probed directly with curl: 206
    `video/x-matroska`, `Content-Range bytes 0-511/195219764`.
- The `.online` secure page fetched directly (97,990 B) carries the
  same shape as the `.fun` one: one Workers `<source>` + a
  `tracksManifestUrl` on its own host. No `<track>` tags anywhere.

## Tests

8 new tests in `Fast_Fetch/importers/test_host_resolvers.py` (6
`TestAnimahdTracks`: manifest URL read/absent, defensive entry
parsing incl. the live empty shape, subtitles+audio on the verdict
with 4 requests and the manifest Referer, empty manifest as a real
answer, unreadable manifest leaves the file alone, no const → no
extra request; 1 TLD test in `TestAnimahdPageReading`; 1 full
`.online` chain test in `TestAnimahdTracks`). Full suite: 360 tests
OK (was 352). `test_animahd_import.py`: 48 OK, untouched.
