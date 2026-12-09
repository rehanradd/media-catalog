# Download ledger parse off the main thread — G9 / A-17 (2026-12-09)

Branch `fix/download-ledger-off-main-thread`, from main `dbc8a899`. App
item 7 of 8 (after the current 7 app items, smallest first; user order
07:11 PKT 9 Dec). Player-universality §4C row A-17; the Revyl ANR
finding is `player-downloader-capability-20261209.md` §6.

## What it does

Moves the download-ledger parse off the main thread at both entry
points named in the brief:

- `DownloadService.onStartCommand` — every ledger touch now runs in
  the service's existing IO scope (`CoroutineScope(SupervisorJob() +
  Dispatchers.IO)`): `ensureForeground` (it reads the entry to build
  the notification), `pump`, the ACTION_PAUSE stamp, the
  ACTION_CANCEL cleanup, and the redelivered-intent
  (`intent == null`) `autoResumeInterrupted` + `nextQueued`. What
  stays on the main thread is in-memory only: the queue add/remove
  (also the duplicate guard — a second start for the same id sees it
  in the queue synchronously and is dropped) and, for a cancel, the
  call/job cancel that stops bytes at once. Same order as before,
  only the thread changed.
- `BootReceiver.onReceive` — the resume runs in a mirrored IO scope,
  held alive by `goAsync` until it finishes. The repo is injected as
  a `javax.inject.Provider`: the repo parses the ledger in its init,
  so injecting the repo itself would do the parse on the injecting
  (main) thread, while the provider defers construction until
  `Provider.get()` runs on the IO scope. A second boot event while
  one resume is in flight cannot start a duplicate download:
  `autoResumeInterrupted` only re-queues rows (a second run finds
  nothing left DOWNLOADING), and the service it starts dedupes by
  its in-memory queue before anything pumps.

## Ordering kept

The pause stamp still lands before the job is cancelled, so the
cancelled job's own catch re-marks with the exact byte count while
preserving USER (`downloadSingle`'s catch) — cancelling first and
stamping after would let the catch stamp STOPPED with the exact
count and the handler then overwrite it with the throttled
snapshot, losing the resume offset (the 2815-class regression).
That is why the call cancel moves into the launch too, after the
stamp, instead of staying on the main thread.

## What it does NOT do

- **This is the code move, not ANR proof.** Whether the Revyl
  download ANRs came from the ledger parse, the player, or
  elsewhere is unproven from static code — it needs the Revyl ANR
  stack traces / `traces.txt` from the live test. Nothing here
  claims the ANRs are fixed, only that the only main-thread I/O
  candidate in the download path is gone from these entry points.
- The repo's one-time ledger load in its `init` still runs at Hilt
  injection in the service's `onCreate` (main thread) when the
  service process starts cold — the entry-point accesses are off
  main, the construction-time parse is not moved. The boot path
  avoids it: the receiver constructs the repo on IO, so the
  service's later injection reuses the warm singleton. A full move
  of the init load would need a lazy-init refactor of the repo,
  which is out of scope for this item.
- No behaviour change apart from threading: same resume decisions,
  same ordering, same ledger content. No new threading model, no
  other app item (no C1 bare pairs, no A-21/A-22 device proof).

## Tests

- `BootReceiverTest.kt` gains `BootReceiverOffMainThreadTest`
  (Robolectric, same harness shape as
  `DeviceDownloadLedgerHardeningTest` — real repo, ledger seeded as
  JSON): the boot resume runs off the main looper thread, the call
  returns while the resume is still blocked, and the resume still
  recovers the DOWNLOADING row to QUEUED and starts the service for
  it (first QUEUED row in ledger order); a non-boot broadcast never
  touches the repo.
- The service side has no service-instance test: no Hilt service
  test infra exists in this repo, and the dispatch is structural
  (all repo touches inside `scope.launch`), verified by CI compile
  + the existing download suite.

## CI failure + fix (same branch, second commit)

- Android CI run 48213995604 on tip af143b96 FAILED — 1 of 3,919
  tests: `BootReceiverOffMainThreadTest > boot resume runs off the
  main thread and still starts the service` (`resume never started
  off the main thread` — the provider's `get()` was never called
  within 5 s of `onReceive`). Everything else green: the debug APK
  built (app-debug-3102 uploaded) and lintDebug passed. A real
  test failure, not a flake: the receiver-level test could not
  observe the resume through the Hilt-managed injected field at
  all, so no re-run of the same test would pass.
- Fix: the dispatch moved into the internal top-level function
  `resumeDownloadsOffMainThread(repoProvider, pendingResult, scope)`
  in `BootReceiver.kt`; the receiver only filters the action, takes
  the `goAsync` hold, and delegates. The test now pins the
  dispatch on that function directly (same fake provider, same
  latches, same assertions) — no receiver instance, no Hilt in the
  test path. Production behaviour unchanged: same scope shape, same
  `goAsync` hold, same resume.

## Verification

**Local runs:** none — CI is the gate (no local Gradle on this VM,
owner order). Verification is Android CI on the new tip. Not merged
by this lane — awaiting the parent's gate (merge, fresh APK from
the merge-tip CI run on main).
