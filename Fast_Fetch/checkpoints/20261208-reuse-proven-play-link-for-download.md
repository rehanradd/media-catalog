# Reuse the proven play link for download: one tap cost two metadata asks + prepare was blind to IP-bound rows (2026-12-08)

## What was wrong

- A Download tap on the quality the viewer is already watching paid
  **two identical metadata asks**: Detail's `keep()` resolved the
  handle once (`resolveKeepChoice` → `catalogRepository.resolveStream`)
  to decide which download system owns the copy, then
  `DeviceDownloadsRepository.enqueue()` resolved the same handle again
  (`apiProvider.resolveStream(handle, "0")`) before it would start.
  Play and download target the same winner link (same tier link, same
  ledger row, same opaque `stream_id` handle — the tier even carries
  `download_url`), so the second ask re-proved a link the first ask
  had just proved.
- Prepare Phase 1 was blind to **IP-bound** banked rows: 13 of the
  275 bank rows are `ip_bound=1` file rows, and `_prepare_cache_hit`
  called `lookup_cache(want="download")` with no `client_ip` and no
  `allow_ip_bound`, so a file row a play press had just banked for
  this client was invisible to the same client's download prepare —
  forcing a second live resolve for the same link.
- HLS plays can never yield a file URL, and nothing here tries:
  `resolve_live_source` returns exactly one url + one kind,
  `want="watch"` accepts playlist-or-file while `want="download"`
  accepts file-only, and no `file_url` field exists. A playlist row
  banked by a play stays refused by the kind law; the download
  press's `want="download"` live resolve (and the app's keep-via-engine
  segment path) remain the correct fallbacks for HLS.

## Fix

- Server (`api_v2.py`): `_prepare_cache_hit` takes `client_ip` and
  passes `allow_ip_bound=True, client_ip=client_ip` to `lookup_cache`;
  `route_download_prepare` threads `redact.client_ip(handler)` into
  Phase 1. An IP-bound file row banked by a play press is now a
  Phase-1 hit for the same client; a bound row for another IP still
  reads as a miss (`lookup_cache` compares the minting IP itself).
  No verified-only law is weakened: reverify_after, fail_count < 3,
  the H4-R7 recently-failed guard, kind='file' for download, and the
  viewer-shape refusal all still apply.
- App (`DetailViewModel.kt`): a Download tap on the rung the viewer
  is already streaming takes a fast path — `playingKeepChoice`
  (pure) builds the choice from the player's own values (handle,
  kind, mime, protocol, resumable) plus the rung's known facts from
  prepare (size + decrypt), so the tap costs **zero** metadata asks.
  The player is streaming the handle right now, which is the proof.
  An HLS playing handle routes to `keepViaEngine` with the same
  handle, so the watched prefix is adopted from the committed-range
  ledger instead of re-fetched (no new mechanism — `keepViaEngine`
  already adopts by `CacheSessionKey(renditionKey = handle)`).
  The fast path stands down when the tap is not on the playing
  handle, when the rung's facts are unknown, or when the copy is
  ciphertext (`decrypt` non-null: the download needs the decrypt
  node + key the resolve answer carries, which the player never
  holds) — the normal resolve runs then, as before.
- App (A2): `chooseKeepDownload` now carries the chosen descriptor
  (`KeepDownloadChoice.meta` — the primary's, or the winning
  runner-up's), and it rides through `PendingKeep.meta` into
  `deviceDownloads.enqueue(resolvedMeta = …)`, which skips its own
  ask when a descriptor is given. A non-playing tap now costs **one**
  metadata ask instead of two. The same threading covers the batch
  keep path and the season keep path (each already fetched the
  descriptor for its handle). Callers that never asked pass null and
  keep the old ask. The pairing is the caller's contract: the
  descriptor must name the enqueued handle — the server mints fresh
  handles per resolve, so the descriptor carries no field naming the
  asked handle, and a mismatched descriptor would download the wrong
  file; the substitution check is the backstop for server-named
  substitutions only.

## Tests

- Server (`test_api_v2.py`, `V2DownloadPrepareTests`): 4 new —
  `test_ip_bound_banked_file_serves_only_the_minting_ip` (matching
  `X-Real-IP` lists the quality with the never-resolve stub),
  `test_ip_bound_banked_file_is_a_miss_for_another_ip` (foreign IP
  reads a miss, live resolve fails, qualities `[]`),
  `test_prepare_cache_hit_serves_a_banked_file_row` (a banked file
  row is a Phase-1 hit), `test_playlist_banked_row_is_refused_by_prepare`
  (an HLS-banked playlist row never lists a download quality).
  `V2DownloadPrepareTests` 33 OK, `test_resolved_cache` 144 OK.
- App (`DetailKeepRoutingTest.kt`): 12 new pure-function tests —
  the choice carries its descriptor (file primary, resumable
  runner-up win, playlist substitution win, failed primary → null);
  the playing fast path (file handle needs no resolve, another
  handle / no playback / unknown facts / ciphertext all stand it
  down); HLS routing (hls protocol, dash protocol, playlist kind
  with no protocol → keep engine, never a device file). No
  ViewModel is instantiated in tests — none exists today, and the
  13-dependency constructor has no fake harness — so the decisions
  are pinned as pure functions exactly like `chooseKeepDownload`
  is today; the wiring in `keep()` / `startKeep()` / `enqueue()` is
  a small reviewable change. Android CI is the gate for the app
  (no local Gradle).

## Branch

`fix/reuse-proven-play-link-for-download` (from main `000288ce`).
Do NOT merge here — the parent merges.
