# ToonWorld4All .me — re-add as a live site (2026-12-09)

Branch `fix/toonworld4all-readd-live`, from main `6496fba5`. Re-verify
report §5 item 7 (Lane B retry + re-verify §2.1).

## What the evidence actually said

The exhaustive-trace "dead" verdict was on `.top` only. The registry
already said `.me` was `active` (last verified 2026-11-23) and the
importer already targeted `.me` — nothing in code had ever marked the
site dead, so there was no delete list to remove and no wiring to
repair. The re-add is a refreshed stamp plus regression pins, not a
resurrection.

## What changed

`Fast_Fetch/domain_registry.json`: `toonworld4all` `last_verified` /
`last_checked` 2026-11-23 → 2026-12-09, top-level `updated_at`
refreshed, and the notes now carry the fresh proof: ".me 200
(229,363 B), WP REST serving current Dec 2026 posts (latest
2026-12-08T21:00:09), archive.toonworld4all.me 200; .top DNS-dead
(000). The exhaustive-trace 'dead' verdict was on .top only — .me
was never dead." Active base, mirrors, endpoint and status are
unchanged (`https://toonworld4all.me`, `/wp-json/wp/v2/posts`,
`active`).

`Fast_Fetch/test_domain_resolver.py`: `ToonWorld4AllReaddTests` (2
tests) — the shipped registry keeps `.me` live with a 2026-12-09
stamp, `.top` is nowhere in the mirrors, and `get_active_base_url`
returns `.me`, never the dead `.top`.

`Fast_Fetch/test_toonworld4all.py`: `ReaddLiveTests` (3 tests) — the
importer client resolves its base to `.me` from the shipped registry,
an explicit `--base-url` still wins, and episode links stay on the
live `archive.toonworld4all.me` host.

## Live confirmation (VM, read-only, 2026-12-09)

- `https://toonworld4all.me/` — 200, 229,363 B (the lane's figure
  exactly).
- `/wp-json/wp/v2/posts?per_page=3` — current posts, latest
  2026-12-08T21:00:09 (`the-laid-off-cheat-granting-mage…`,
  `classroom-of-the-elite-season-4…`, `psyren-season-1…`).
- `https://toonworld4all.top/` — 000 (DNS-dead).
- `https://archive.toonworld4all.me/` — 200.

## Scope note

The toonworld group's WP REST harvester + parsers live on their own
branch `fix/toonworld4all-harvest` — untouched here. This branch is
registry + site-level wiring only.

## Tests

`python3 -S Fast_Fetch/test_domain_resolver.py`: 105 OK.
`python3 -S Fast_Fetch/test_toonworld4all.py`: 17 OK.
`python3 -S Fast_Fetch/test_docs_invariants.py`: OK.
