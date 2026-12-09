# vsembed resolver — Multimovies §2.6 (2026-12-09)

Branch: `fix/vsembed-resolver`. Base: main `6496fba5`.

## What was built

New standalone resolver in `Fast_Fetch/importers/host_resolvers.py`:

- `vsembed_parse_url` / `is_vsembed_embed` — accepts the bare page
  `vsembed.com/<code>` and the Cineverse proxy hop
  `proxy.php?p=vsembed&c=<code>` (the shape the Multimovies Cineverse
  embed actually links; the hop is skippable, the bare page answers the
  same code).
- `unwrap_vsembed` — `GET vsembed.com/api/download/tiers?s=<code>` (Referer
  the vsembed page) → tallest tier wins → `GET
  vsembed.com/api/download/get?s=<code>&t=<tier>` with `follow=False` →
  302 `Location` is the bare-IP mp4 → Range probe (206 video/mp4).
  Expiry is read from the mint's `/e/<epoch>/` path segment (~5 h).
  The resolver records the other tiers in `notes` and notes "re-mint per
  play: cache the code, never the file URL".
- Registered in `SERVICE_RESOLVERS` (shape routing) and
  `RESOLVER_BY_SERVICE` (`"vsembed"`). `unwrap_vsembed` did not exist
  before this branch (confirmed by grep); the vsembed name previously
  appeared only as host classification in `api_v2.py`.

## Live evidence (re-probed from the VM 2026-12-09, ~06:0x PKT — fresh)

- `tiers?s=zl1it` → 200, 1080p **2,338,305,997 B** (matches the checkup
  exactly), 720p 1,334,370,420, 540p 904,320,188.
- `get?s=zl1it&t=1080p` → 302 → `https://217.147.172.109/e/1796795887/…`
  (new bare IP vs the checkup's 1796793832 mint — the IP is taken from
  the live response, never hardcoded).
- Range 0–1023 of the minted file → **206 video/mp4**.
- Episode code `skugn` tiers re-checked in tests from the checkup's
  measured values (1080p 676,609,880 B).

## Tests

12 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestVsembedRecognition`, `TestUnwrapVsembed`): bare + proxy parse,
rejections, expiry helper, movie 1080p active (final URL, quality,
size, ~5 h expiry, re-mint note, Referer on the tiers call), episode
code, proxy-hop shape, verify=False, tiers 404 → dead / 403 → blocked,
empty tiers → dead, get without redirect → unknown, non-vsembed URL →
unknown with zero fetches. Full suite: **364 tests OK**.
`test_docs_invariants.py`: OK.

## CI

Backend CI (workflow 398476976) run: TBD — dispatched after push; see
follow-up note below.
