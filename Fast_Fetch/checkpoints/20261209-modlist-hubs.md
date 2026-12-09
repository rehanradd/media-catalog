# modlist.in / mmodlist.org — hub-page parser + ?type= redirect resolver (get-everything §2B item 14 / §6B item 23, 2026-12-09)

Branch `fix/modlist-hubs`, from main `dbc8a899`. The lowest-priority
item: these are MoviesMod / TopMovies / UHDMovies link-list hubs
(index pages, not per-title hosts). Own code written from the
technique descriptions — no copied code, no hardcoded host/token.

## Live evidence (2026-12-09, Oracle VM, read-only)

- modlist.in and mmodlist.org are twin landing pages ("MoviesMod
  2024 Site" / "Join MoviesMod") with 7 `?type=` buttons: telegram,
  gamesleech, softleech, uhdmovies, bollywood, animeflix, hollywood.
  Each button carries a badge naming its destination site.
- Each `?type=<type>` page is a tiny HTML page with a 1-second
  meta-refresh redirect. Measured targets, same on both domains
  (bollywood verified on mmodlist.org):
  - telegram → `https://telegram.dog/moviesmod_2025`
  - gamesleech → `https://gamesleech.com`
  - softleech → `https://softwareleech.com`
  - uhdmovies → `https://uhdmovies.ceo`
  - bollywood → `https://moviesleech.help`
  - animeflix → `https://animeflix.dad`
  - hollywood → `https://moviesmod.free`
  Badge and redirect target agree on all six badged types. The
  telegram button is an image link with no badge, so the landing
  page alone cannot name its target — the `?type=` page can.

## Code

`Fast_Fetch/importers/host_resolvers.py`: `SERVICE_MODLIST`;
`modlist_hub_links(html)` — pure parser returning `[{type, label,
site}]` for every `?type=` button on a landing page (badges pair
with the button that follows them in the document, by position, so
the badge-less telegram entry does not shift the rest);
`modlist_redirect_target(html)` — the meta-refresh target of a
`?type=` page (attribute order inside the tag is not assumed);
`is_modlist_url` (hub landing page or `?type=` page on either
domain, `www.` tolerated; other paths and empty/invalid `?type=`
values refused); `unwrap_modlist` — a `?type=` page resolves to its
destination site as `final_url`; a landing page returns its
destinations in `sources` (badge site where the page names one, else
the `?type=` URL). These are site-navigation redirects, not media:
nothing is Range-probed, so the verdict stays `unverified` and
`is_temporary` is False — the mapping is stable, not signed.
Registered in `SERVICE_RESOLVERS` and `RESOLVER_BY_SERVICE`.

## Tests

13 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestModlistRecognition` ×2, `TestModlistHubParser` ×2,
`TestModlistRedirectTarget` ×3, `TestUnwrapModlist` ×6 — all seven
measured targets, hub sources, page failure shapes, no-refresh
unknown, non-modlist refused before any request, dispatch routes by
shape + service). Fixtures are compact models of the live pages, not
copied HTML. Two failures during writing caught real bugs: a bare
`?type=` (empty value) was accepted as a hub page, and a type test's
scripted hub key shadowed the `?type=` key by substring match — both
fixed, suite green. Full suite: 365 tests OK.
`test_docs_invariants.py`: 22 tests OK.

## Live re-verification of the shipped code

Not re-run against the live pages after writing: the resolver only
parses the two live shapes, and both shapes are already measured
live above (landing page with 7 buttons + 6 badges; all seven
`?type=` pages with their refresh targets). The importer-side
consumer (which site a hub entry points at) is the scraper-fix
coordinator's half, not this branch. Backend CI on the branch (run
id in the parent report).
