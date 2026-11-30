# Screenshot pass 3 — player-timeout diagnosis (build 2484, Revyl 30 Nov 2026)

Written BEFORE any fix, from live probes against the production API
(`http://127.0.0.1:8080` on the Oracle VM, 30 Nov 2026 ~14:30–15:00 PKT).
All times measured, not estimated.

## Observed on the device (Revyl Pixel 7, pass 13:53–14:22 PKT)

- Doraemon, Play · 1080p: "Finding your video..." ~50 s, fell back to 720P,
  then "Taking too long to start". Retry also timed out. No video ever played.
- One Piece S1 E1: timed out after ~20 s ("Nothing playable here right now").
- The API was healthy at the same time from the server side (parent-verified
  14:23 PKT: posts 200 in 1.5 s, POST /api/v2/play 200; seasons-gate live
  test got stream 302 with the sweep running). So the failure is in the
  play path, not in the API being down.

## What the probes found (two distinct server-side causes, both backend)

### Cause 1 — dead tier advertised as playable (Doraemon)

- Doraemon movie, post 38280. Its FIRST 1080p release is 3123072
  ("1080p x264 [2.2GB]").
- `POST /api/v2/play {release_id: 3123072}` → 200 in 0.06 s, tier[0]
  `band=1080p mode=play playable=true kind=cdn_direct state=unchecked`.
- `GET /api/v1/stream?id=<tier-0 token>` → **404 in 0.63 s**.
  `GET /api/v1/download?id=<same token>` → **404 in 0.52 s** with
  `{"success": false, "error": "no_playable_source",
  "message": "That copy didn't play. Try another quality."}`.
- So `/api/v2/play` ranks a link `playable=true` whose handle the redirector
  cannot serve at all. The app trusts the tier, ExoPlayer gets a 404, the
  player-error path hops to the next rank (the 404 fast-hop works), and the
  next rank is a cold resolve (see Cause 2) — the viewer sees ~50 s of
  "Finding your video..." and then the give-up card.
- A different Doraemon 1080p release (3604499) DOES resolve: stream 302 in
  3.09 s on first call, 12.90 s on the second. So the title is playable —
  the app just starts on the dead copy.
- **Backend follow-up (not this branch):** `/api/v2/play` must not rank a
  link playable when its handle has no playable source (state `unchecked`
  cdn_direct links are suspect), or the redirector must fall through to the
  next candidate instead of 404ing. The app cannot fix the ranking; it can
  only fail over faster (it already does — the 404 hops at once).

### Cause 2 — cold resolve slower than the player budgets (One Piece)

- One Piece S1 E1, release 3545588 (720p G-Direct).
- `POST /api/v2/play` → 200 in 0.06 s, tier[0] 1080p `playable=true`.
- `GET /api/v1/stream?id=<token>` → **302 in 47.16 s** (cold), to a Google
  usercontent video URL. A Range probe on that URL: **200 in 2.63 s,
  64 KB, video/mkv, 2.98 GB file** — the file itself is fine and fast.
- The SAME stream call minutes later → **302 in 0.01 s** (resolved_cache
  hit). Repeat `/api/v2/play` for the same release returns the SAME handle
  every time (verified for 3 releases) — the handle is stable per release.
- The player's budgets, set in Session 153 when the measured resolve
  ceiling was 6–12 s: read timeout 25 s, start watchdog 20 s, give-up
  30 s. A 47 s cold resolve exceeds all three: the watchdog fires at 20 s
  and fails over to the next rank (also cold), the give-up fires at 30 s,
  and the viewer gets "Nothing playable here right now" for a link that
  WOULD have played at 47 s. The failover burns the budget on fresh cold
  resolves instead of letting one finish.
- Session 153's premise ("a repeat press of the same handle costs the same
  again", i.e. no caching) is now STALE: the repeat costs 0.01 s. But a
  retry only helps if the first resolve completed and banked — when the
  client aborts at 20 s the server may abort the resolve too, so the cache
  may never warm. The safe app fix is to raise the budgets to the measured
  ceiling, not to rely on the cache.
- **Backend follow-up (not this branch):** pre-warm the top tier's resolve
  at `/api/v2/play` time (or otherwise cut the cold-resolve cost) — a 47 s
  first play is never "instant" no matter what the app does.

## App-side fixes in this branch (issue 7)

1. Raise the budgets to the measured ceiling, with the measurements cited
   in the code comments: `MEDIA_READ_TIMEOUT_MS` 25 s → 60 s,
   `START_WATCHDOG_MS` 20 s → 50 s, `GIVE_UP_AFTER_MS` 30 s → 60 s.
   Trade-off, stated plainly: a truly dead link now waits up to 50 s
   before failing over and 60 s before the give-up card. The alternative
   (current behaviour) fails playable links. The 47 s resolve is the
   outlier (Google usercontent mint); most resolves are 3–13 s.
2. Keep the S2 rule (never retry the same address on a stalled start) —
   a same-handle retry is NOT added: if the client aborted the first
   resolve the retry pays the full cold cost again, and the watchdog raise
   is the safer fix. The 0.01 s repeat is recorded here for a future
   optimisation, not used now.
3. No change to the 404 fast-hop (it already works) and no change to
   `SEARCH_DEADLINE` / `busy_timeout` (backend constants, out of scope).

## "Back to details" did not navigate — mechanism: CONFIRMED in code, fixed

- The dialog button and the player's back arrow call the SAME function
  (`navController.popBackStack()` via `onBackClick`), so a wiring fault
  cannot explain one working and the other not.
- What the screenshot PROVES: in landscape the give-up dialog overflows —
  "Keep waiting" is clipped at the dialog's bottom edge. The action stack
  is capped at 216 dp and scrolls; "Back to details" sits 2nd-from-last.
- What the code documents as a known real failure mode
  (`PlayerScreen.kt`, Samsung RTL retest comment): the Detail underneath
  re-pushes the player on return when its autoplay effect re-fires on a
  fresh composition, "which reads exactly as 'the button did nothing'".
  The existing fix (clear the card state first) only clears the CARD, not
  the re-push.
- **Mechanism confirmed in code this session:** `autoplay` is a
  navigation argument — it survives the trip to the player and back —
  but `autoplayFired` was a plain `remember`, which resets on the fresh
  composition after the pop. So the pop ran, Detail recomposed fresh,
  the latch read false, and the autoplay effect re-pushed the player at
  once. The button worked; the screen underneath undid it instantly.
- Fixes in this branch: (a) "Back to details" moves to 2nd in the action
  stack (right after Retry), always visible without scrolling; (b) the
  actions cap is screen-height-aware now (header reserve 248dp, floor
  120dp, ceiling 216dp), so no action clips in landscape; (c) the latch
  is `rememberSaveable` — it rides the back-stack entry's saved state,
  so it survives the return, and a genuinely new Detail entry still gets
  a fresh latch. This replaces the planned `suppress_autoplay` flag
  (same effect, no NavGraph surgery); (d) a Compose test taps "Back to
  details" in the GiveUpCard and asserts the callback fires, and that
  it sits second after Retry.
- Needs a device retest on the next pass to confirm; if it still fails,
  the mechanism is elsewhere (tap handling in the scrolling column).

## Issue 12 (network 503s) — finding

- `/api/v2/browse?post_id=38280` → **503 in 10.01 s** ("Search took too
  long") from the VM with the sweep running — the 10 s SEARCH_DEADLINE
  aborting, the known sweep-load contention. `/api/v1/posts` and the
  detail endpoint answer in 0.06–1.3 s at the same time.
- The Revyl "247 failed of 521" MIXES our API 503s with external image
  hosts (imgbb 403, wikimedia 403, wsrv.nl errors) — the external ones
  are not chased. App-side in this branch: no new retries on 503s, no
  deadline change; the Home rails keep their error state + Retry (already
  present) instead of hammering a failing endpoint.
- **Process note:** the next screenshot pass should run with the sweep
  STOPPED first, so the API is not under sweep load during the device
  test — the pass-2484 503s may be largely sweep-induced.

## Final state — what landed in this branch (30 Nov 2026)

### Player budgets (final numbers)

- Read timeout 25 s → **60 s** (`PlayerDefaults.MEDIA_READ_TIMEOUT_MS`,
  `MediaDownloadCache.MEDIA_READ_TIMEOUT_MS` 30 s → 60 s — the keep
  engine fetches through the same redirector resolve, and the old 30 s
  fired mid-resolve).
- Give-up 30 s → **60 s** (`StartDeadline.GIVE_UP_AFTER_MS`); start
  watchdog 20 s → **50 s** (`START_WATCHDOG_MS`, stays below give-up).
- The 47.16 s cold resolve is now inside every budget; the 404 fast-hop
  is unchanged (a dead handle still fails at once, no 60 s wait), and the
  S2 rule stands (never retry the same address on a stalled start).
- Session 153's premise ("a repeat press costs the same again", no
  caching) is STALE: repeat stream calls return in 0.01 s
  (`resolved_cache` hit), and the handle is stable per release.

### Issue 12 (network 503s) — finding, confirmed

- There is NO auto-retry/hammering loop: rail retry is manual only
  (one section per tap), pull-to-refresh reloads once. The
  Bollywood/South Indian rail errors were the symptom of the API 503s,
  not an app bug. No code change for (12); the remedy is the process
  note above (stop the sweep before screenshot passes) plus the backend
  follow-ups below.

### Issue 5 (Downloads identity) — provenance

- The exact source of the 4 pass-2484 "Untitled download" rows is
  UNPROVEN: they may be leftovers from an earlier pass on a reused
  Revyl device, or an older build. The fix closes every known gap —
  blank-safe work title at both Detail keep call sites
  (`downloadWorkTitle`), series name on Smart Downloads rows
  (`smartDownloadTitle`: "Series — Episode"), 60 s keep read timeout —
  and the next pass re-verifies with fresh downloads.

### Hero/backdrop black + spinner — mechanism

- `IMAGE_LOADING_DEADLINE_MS` is 30 s: a stalled image shimmers 30 s
  before falling back, which is why the hero and episode thumbs "stayed"
  spinning. The hero's problem was also the scrim: the gradient `Box`
  paints ON TOP of the loading slot (WelcomePoster + shimmer), darkening
  it into a black void. Fix: the scrim is gated on `backdropLoaded`
  (via `onBitmap`, only a real success fires it) with a lighter scrim
  while loading, `fallbackTone = FallbackTone.Hero`, and an 8 s loading
  deadline for the hero and the episode stills (other Detail images keep
  30 s).

### Backend follow-ups owed (not made in this app-only branch)

1. `/api/v2/play` must not rank a link playable when its handle has no
   playable source (Doraemon 1080p release 3123072: tier says playable,
   stream/download 404 `no_playable_source`), or the redirector must
   fall through to the next candidate.
2. Pre-warm the top tier's resolve at `/api/v2/play` time, so the first
   press does not pay the 47 s cold resolve inside the player.
3. Add `title` + `poster_url` to the resolve response, so untitled
   download rows could be healed from the server side.
4. The 10 s SEARCH_DEADLINE aborting under sweep load is the known
   (12) cause — do NOT raise the deadline or `busy_timeout`; stop the
   sweep before device passes instead.
