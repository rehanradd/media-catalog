# vidxone server-list poll (re-verify §5 item 11)

Date: 2026-12-09 (06:40 PKT) · Branch: `fix/vidxone-server-list` · Base: main `6496fba5`

## What the re-verify proved (live, VM probe 06:12–06:25 PKT, read-only)

- Fresh katmoviehd Sinners 480p `/go/` link (`kmhd-279196-480p-links-647mb`)
  → vidxone session `PFR6-O_TXz_sRhl-xr5kj9WEGTWDUiQj` ("Select Server",
  15-minute life).
- Poll `GET /session/<id>/servers` (session cookies + Referer +
  `X-Requested-With: XMLHttpRequest`): poll 0 → `{"ready": false}`,
  poll 1 → `{"ready": true, "html": ...}` with 6 server forms:
  KatDrive, SendCM, HubCloud, GDFlix, 1fichier, FuckingFast, each a POST
  to `/session/<id>/select/<long-token>` with a 40-char CSRF `_token`.
- The "Watch Online" gateway mints a session whose list holds only
  "Watch Online" — the 480p download gateway is the one with the 6
  servers; the client takes whatever gateway URL it is given and returns
  whatever list that session serves.
- The FindEdition journey after a HubCloud select is NOT built here: the
  CSRF token is cookie-bound (a curl replay of the extracted token gets
  HTTP 419 "Page Expired") and the journey itself is JS-driven — it needs
  a real browser (Lane D §3a, Lane B §25).

## Changes

- `Fast_Fetch/vidxone.py` (new): stdlib-only `VidxoneClient`.
  - `mint_session(entry_url)` — GETs a katmoviehd `/go/` link or vidxone
    URL, follows the redirects to `/session/<id>`, returns
    `{"session_url", "session_id", "expires"}` (falls back to the
    `serversPath` in the page JS when the URL carries no session id).
  - `poll_servers(session_url, attempts=4, interval=3.0)` — polls the
    `/servers` endpoint with the page's own XHR headers until `ready`
    (the first poll is usually not ready — expected, not a failure);
    returns [] when the list never becomes ready.
  - `parse_server_forms(html)` — one row per server:
    `{"name", "select_url", "token"}`.
  - `list_servers(entry_url)` — mint + poll in one call. It NEVER POSTs
    a select form: the select URLs + tokens are returned for the caller's
    browser session to submit. Sessions are minted fresh per call and
    never stored.
- `Fast_Fetch/test_vidxone.py` (new): 12 offline tests with a scripted
  client (canned session page + poll JSON; synthetic ids/tokens in the
  live shape, never live values): mint from redirect URL and from
  `serversPath`, non-200 mints nothing, not-ready-then-ready poll, never
  ready → [], malformed poll → [], bad session URL never polls,
  end-to-end mocked list of 6, and a guard asserting no select/post
  method exists on the client.
- `.github/workflows/backend-ci.yml`: one step for `test_vidxone.py`
  (after `test_vidmoly_unwrap.py`).

## Tests

- `test_vidxone.py`: 12 tests OK.
- `test_docs_invariants.py`: OK (after the session-log bookkeeping below).

## Notes for the merger

- No registry change: vidxone is a gateway, not a registry host; the
  session id comes from the live redirect, never hardcoded.
- The 6-server set is per session, not a constant — the client parses it
  fresh every mint; do not hardcode the names.
