# Vidmoly via trembed — trace §1.2.27 / lane-G (2026-12-09)

Branch `fix/vidmoly-trembed`, from main `6496fba5`. `unwrap_vidmoly`
already handled the embed -> m3u8 step; the missing hop was the trembed
route. New `unwrap_vidmoly_trembed(post_url)` reads the post id from the
post HTML (literal trembed href, else `postid-<id>`, else `data-id`),
builds `?trembed=0&trid=<id>&trtype=1` on the post's own host, takes the
vidmoly iframe from the trembed page, and returns `unwrap_vidmoly`'s
verdict with `post_id` and `trembed_url` added. A trembed page naming
Movieshub/short.ink answers "unknown", never a guess. The probe read cap
is 4 KB (was 1 KB) so the audio renditions at the top of the ~1.9 KB
master are visible, and `vidmoly_audio_tracks()` exposes them as
`{language, name, default, uri}`. Own code from the technique
description — no copied code.

## Live proofs (2026-12-09, Mumbai VM)

- Post `hindidubbedmovies.pk/movies/orijinal/` 200, 76,089 B, `postid-7837`
  in the HTML; trembed `/?trembed=0&trid=7837&trtype=1` 200, 992 B;
  iframe `vidmoly.org/embed-5gtvmhdkdem4.html` 200, 71,567 B; master m3u8
  200, 1,861 B, valid `#EXTM3U`, 1280x534 + 864x360, 12 h expiry.
- The new code itself, run on the VM against a copy of the branch:
  status `active`, post_id 7837, embed as above, master m3u8 200,
  `expires_in` 43200, audio tracks Hindi `hi` default + Malayalam `ml`.
  (From HATCH the post fetch fails — HTTP 0 — so the live confirmation
  is VM-side, where the resolver runs.)
- The trembed URL is NOT literal in the fetched post HTML (only the
  postid is), so the resolver builds it from the id; the literal-href
  path is kept for pages that do print it.

## Code

- `Fast_Fetch/fast_fetch.py`: `unwrap_vidmoly_trembed`,
  `hindidubbedmovies_trembed_url`, `extract_vidmoly_embed_from_trembed`,
  `vidmoly_audio_tracks`; `_vidmoly_probe_playlist` reads 4097 bytes and
  returns `audio_tracks`; `unwrap_vidmoly` surfaces them in the result.
- `Fast_Fetch/test_database.py`: 6 new offline tests in
  `TestVidmolyTrembed` (full chain, audio parsing, `data-id` fallback,
  non-vidmoly trembed, missing id, m3u8-less embed). Full suite 267 OK
  (261 existing + 6 new).

## Open / not done here

- Adding hindidubbedmovies to the catalog (0 posts today; sitemap 1,963
  movies) is a parent/registry decision — the TREMBED RESOLVER is the
  deliverable here, not the catalog add.
- Movieshub (`/api/public/resolve` 404s headlessly) and short.ink (VM
  curl 000) still need the browser assignments G-B1/G-B2.
