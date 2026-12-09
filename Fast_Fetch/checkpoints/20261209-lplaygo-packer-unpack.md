# lplaygo P.A.C.K.E.R. unpack → Lulustream HLS (2026-12-09)

Branch `fix/lplaygo-packer-unpack`, from main `6496fba5`. Re-verify
report §5 item 4 (Lane C §20).

## What was built

`Fast_Fetch/importers/host_resolvers.py`: `is_lplaygo_url`,
`unwrap_lplaygo` (`SERVICE_LPLAYGO = "lplaygo"`), dispatch entries
in `SERVICE_RESOLVERS` and `RESOLVER_BY_SERVICE`, plus a one-line
fix to the shared `PACKER_FILE_RE`.
`Fast_Fetch/importers/test_host_resolvers.py`: `TestUnwrapLplaygo`,
12 new tests (suite 352 → 364 OK).

## The fix the lane evidence forced

The page is a Lulustream embed holding one P.A.C.K.E.R. block; the
repo's own unpacker (`find_packed_config`) opens it fine — but
`unwrap_packer_hls` then returned "unpacked config carries no hls2 /
hls4 / file URL". Cause: Lulustream's jwplayer setup spells the key
bare (`file:"https://…master.m3u8"`) while every `PACKER_*_RE`
required it double-quoted (`"file":`). `PACKER_FILE_RE` is now
`(?:"file"|\bfile)\s*:\s*"([^"]+)"` — the bare alternative is
word-boundary anchored so a longer key ending in "file" (e.g.
`profile`) never matches (pinned by a test). Full suite stays green,
so no other packer host changed behaviour.

`unwrap_lplaygo` is a thin wrapper over `unwrap_packer_hls` with the
lplaygo host check, plus one correction: the master carries both the
issue epoch (`s`) and the lifetime (`e=28800`), so the exact
remaining window is `s + e - now` (`duration_expiry_from_url`) — the
generic fallback counts the lifetime from now and overstates it by
the mint's age.

## Live confirmation (VM, shipped code)

The worktree's `host_resolvers.py` was copied to the VM and
`unwrap_lplaygo("https://lplaygo.com/4v27fnuzdulk")` run against the
live page: **active**, fresh master
`https://2tyhftyutxn1.tnmr.org/hls2/02/04901/4v27fnuzdulk_h/master.m3u8`
(new token, `s=1796780357`), HTTP 200,
`application/vnd.apple.mpegurl`, 292 B — the same 292 B master the
lane measured — `expires_in` 28799 (~8 h). The test file embeds the
real packed block from that page as `LP_PACKED_BLOCK` and asserts the
same master URL offline.

## Tests

`python3 -S Fast_Fetch/importers/test_host_resolvers.py`: 364 OK
(352 baseline + 12 new). `python3 -S
Fast_Fetch/test_docs_invariants.py`: OK.
