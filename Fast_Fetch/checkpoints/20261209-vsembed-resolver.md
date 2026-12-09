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

## Double-verify corrections applied (06:00–06:20 PKT, correcting commit)

- Timing is ~1.6 s to the file URL / ~2.2 s to first bytes (fresh
  Sinners probe: tiers 0.69 s + get 0.87 s) — NOT under 1 s. No "<1 s"
  wording existed in this branch's code, comments, or log; the
  corrected timing is now recorded in the `unwrap_vsembed` docstring.
- vsembed is NOT always present: Pirates (2011) has no vsembed and the
  modiplay sub-server set is per-title (3–4 observed). `unwrap_cineverse`
  now fetches the embed page and parses its proxy.php list fresh on
  every resolve, tries a listed vsembed entry first (true 1080p direct
  mp4), and falls back to the bingr/vidrift chain when vsembed is absent
  or its chain fails. 3 new tests in `TestCineversePerTitleServers`:
  listed-vsembed-first, absent-falls-back, listed-but-dead-falls-back.
  Vidara chaining waits on `fix/vidara-resolver` landing
  (`unwrap_vidara` does not exist on this branch) — noted in code.

## Tests

12 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestVsembedRecognition`, `TestUnwrapVsembed`): bare + proxy parse,
rejections, expiry helper, movie 1080p active (final URL, quality,
size, ~5 h expiry, re-mint note, Referer on the tiers call), episode
code, proxy-hop shape, verify=False, tiers 404 → dead / 403 → blocked,
empty tiers → dead, get without redirect → unknown, non-vsembed URL →
unknown with zero fetches. Full suite after the correcting commit:
**367 tests OK**. `test_docs_invariants.py`: OK.

## CI

Backend CI (workflow 398476976): run **48202073348 → success** on the
first tip `e43d2a0d` (workflow_dispatch; the push run 48202062632 was
cancelled when the dispatch started, the usual pattern). The correcting
commit re-runs CI on the new tip; that run id is in the parent report
(same pattern as the MediaFire lane's session log — the run id goes in
the report, not a follow-up commit, so the exact-tip CI success stays
valid).
