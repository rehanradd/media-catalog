# URLFlix link-protector unwrapper — get-everything §2B item 4 (2026-12-09)

Branch `fix/urlflix-protector`, from main `dbc8a899`. Builds
get-everything queue item 14 (urlflix.xyz). Own code from the
report's call shape + live page shapes — no copied code, no
hardcoded tokens, no rotating hosts. This branch does NOT depend on
the ModPro branch: it unwraps a urlflix URL on its own, and the
ModPro resolver returns urlflix hrefs as plain next-hop links for
the importer to expand with this unwrapper.

## Live proofs (2026-12-09, Mumbai VM curl)

- `GET https://urlflix.xyz/gets/zqweSJy5hM` (Ultraviolet 2006,
  from MoviesMod archives/3700) → **302 → `/views/k5mG5jd5VD`**
  → 200, 5,460 B. The views page says "Unlocked" and lists the
  protected links in plain HTML inside `<div id="text-url">` — **8
  links**: anonfiles, bayfiles, gofile (`?c=qtT62K`), racaty,
  files.im, clicknupload, dosya.tc
  (`s7.dosya.tc/server16/.../ltraviolet.2006.BRRip.480p.Hindi-Eng..MoviezFlix.In.mkv.html`),
  1fichier (`?zrh4d4al143wzokinc61`). No captcha fired (the
  reCAPTCHA script loads but no challenge renders).
- Second sample `gets/4CEbBRdUNk` (Triassic World 2018,
  archives/4351) → same shape, 302 → `/views/0DBDxVaOdu`, same 8
  hosts with per-title codes. The chain to the file hosts is
  proven — this closes the report's "one shortener-follow short of
  proven" caveat for urlflix.
- Final-host liveness (HEAD, first sample): gofile 200, dosya.tc
  301, 1fichier 404 (that file dead — the host answers).

## Code

`Fast_Fetch/fast_fetch.py` (after `unwrap_linkszilla`):
`extract_urlflix_links(html)` — `#text-url` anchor hrefs in page
order, deduped; a gated page (password/captcha form, no #text-url
div) yields []; `unwrap_urlflix(url, _fetch=None)` — fetch
(http_get follows the 302) + extract → one dict per link
(`source_name` / `service` / `resource_id` / `source_url` /
`final_url` / `is_temporary`), falling back to the single URLFlix
protector row (the linkszilla shape) on non-urlflix URL (refused
without a fetch), non-200, fetch error, or no #text-url links.
Service by host table (gofile / 1fichier / dosya / anonfiles /
bayfiles / racaty / filesim / clicknupload), else first DNS label
(`s7.dosya.tc` → `dosya`).

## Tests

12 new tests in `Fast_Fetch/test_urlflix_unwrap.py` (live-shaped
fixtures with fake codes; offline via the `_fetch` seam):
unlocked page 8 links in order, gated/empty/no-div → [], dedupe,
unwrap returns 8 dicts with services + resource ids (gofile `c=`,
1fichier query), `/views/` URL directly, non-urlflix refused
without fetch, non-200 / exception / gated → bridge row,
subdomain host mapping. Full suite: 12 OK. Registered in
`.github/workflows/backend-ci.yml` after `test_vidmoly_unwrap.py`.

## Caveats

- No `resolve_live_source` dispatch, deliberately: the unwrapped
  links are share/file pages for other hosts' resolvers (gofile,
  1fichier), not direct files, so a stored urlflix row expands at
  import time into one row per final host (the linkszilla pattern),
  and those rows resolve through their own branches. The
  MoviesMod/TopMovies importer wiring belongs to the scraper-fix
  coordinator.
- A password/captcha-gated urlflix link has not been seen live
  (both samples unlocked without a challenge); the gated fixture
  is the documented shape (password input + g-recaptcha div), and
  the unwrapper banks the protector row for it.
