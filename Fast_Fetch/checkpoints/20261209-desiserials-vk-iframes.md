# desiserials VK iframes — trace §1.2.33 / lane-J (2026-12-09)

Branch `fix/desiserials-vk-iframes`, from main `6496fba5`. The
deliverable is iframe-src extraction (already there) + vkspeed embed
handling that stops honestly at the headless limit.

## What was already there

`import_desiserials.py` already extracts iframe srcs
(`players_from_page`, allow-listed `PLAYER_HOST_RE`) and stores them as
`playback_type: "iframe"` rows, `playable=false`. It deliberately does
not fetch embeds at crawl time. A new test pins the live Anupama
1 Dec 2026 pair (upbolt `emb-0rcbfxpczw4c` + vkspeed
`embed-szie0zx4uvis.html`, in that order).

## What this branch adds

- `Fast_Fetch/importers/host_resolvers.py`: `unwrap_vkspeed` (+
  `is_vkspeed_embed`, `vkspeed_dl_url`, `SERVICE_VKSPEED`), wired into
  `SERVICE_RESOLVERS` and `RESOLVER_BY_SERVICE`. Chain: GET the embed
  page, read its /dl hop, GET the hop with Referer: the embed page.
  The hop is expected to answer 200 with an empty body — that is
  "unknown", never "dead". `dl_url` carries the hop so browser
  assignment J-B8 starts from the exact link. A hop that DOES answer
  with a redirect to media, or a body carrying a media URL, is followed
  and Range-probed like any other unwrapper.
- `Fast_Fetch/fast_fetch.py`: a serve-path branch routes
  `service == vkspeed` (or a vkspeed-shaped URL) to `unwrap_vkspeed`
  — `resolve_service` is called nowhere in the serve path (see the
  doodstream comment), so the branch is the wiring that matters.
- `Fast_Fetch/host_classifier.py`: `vkspeed.com` -> Category B
  (HLS embed), backend `vkspeed`; label-only fallback in
  `_SERVICE_TABLE`.
- `Fast_Fetch/importers/import_desiserials.py`: docstring corrected —
  vkspeed IS now implemented in host_resolvers; the old note expecting
  a Dean-Edwards packer on the embed page was WRONG (the live page
  carries no packed script; the /dl link sits in a `$.get('...&adb='+
  adb, ...)` JS call). Upbolt stays unimplemented (JS challenge).
- Tests: 11 new tests in `test_host_resolvers.py`
  (`TestUnwrapVkspeed`), 1 in `test_desiserials_import.py`, 1 in
  `test_host_classifier.py`. Suites: test_host_resolvers 364 OK,
  test_desiserials_import 60 OK, test_host_classifier 86 OK.

## Live proofs (2026-12-09, Mumbai VM)

- Embed `https://vkspeed.com/embed-szie0zx4uvis.html` 200, 7,041 B
  (direct; one attempt connection-reset — direct fetch is flaky).
- The /dl hop is inside a JS `$.get('https://vkspeed.com/dl?op=view
  &file_code=yaxbaqe34zpq&hash=374825-95-192-1561558545-17dbb57b7627
  215b30f6c335aaf17e37&embed=1&adb='+adb, ...)` call — the first
  version of the regex missed it because it only matched a bare /dl
  href; fixed to match the absolute form too (and a bare /dl path).
- /dl GET answers 200 with a 0-byte body for adb empty, 0 and 1
  (Referer: embed, direct). The new code itself, run on the VM
  against the branch code, returns status `unknown` with
  `dl_url` set and the note "/dl answers 200 with an empty body
  headlessly — the file step needs a browser play (J-B8)" — twice in
  a row. One run answered "embed page HTTP 0" (transient reset);
  the next two runs answered as above.

## Open / not done here

- The /dl hop does NOT yield a file headlessly — per the task, the
  deliverable stops at the embed URL + /dl link. Browser assignment
  J-B8 still owed (play the embed, find the file).
- Upbolt embed 403 direct AND via WARP; NOT in scope (browser proof
  needed).
