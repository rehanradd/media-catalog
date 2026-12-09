# Dooplay doo_player_ajax resolver (re-verify §5 item 6)

Date: 2026-12-09 (07:15 PKT) · Branch: `fix/dooplay-player-ajax` · Base: main `dbc8a899`

## What the re-verify proved (live, VM probe 07:08–07:12 PKT, read-only)

- Fresh moviehax post page (Gunmaaster G9, 2026) lists 3 player options as
  `<li class="dooplay_player_option" data-type="movie" data-post="99337"
  data-nume="1|2|3">` with title spans (Doodstream / Streamwish / Filemoon
  labels in the live page); `dtAjax` confirms `play_method: "admin_ajax"`.
- Replay of the exact call — POST `/wp-admin/admin-ajax.php` with
  `action=doo_player_ajax`, `post`, `nume`, `type`, no nonce — answers 200
  JSON per option, identical to Lane B's 05:xx probe:
  - nume=1 → `{"embed_url":"https://playmogo.com/e/8hlyal86fum0","type":"iframe"}`
  - nume=2 → `{"embed_url":"https://bysedikamoum.com/e/02oo88ssdr3n","type":"iframe"}`
  - nume=3 → `{"embed_url":"https://playmogo.com/e/c0sttf9b6k02","type":"iframe"}`
- The post id is read from the page's own `data-post` attribute (the
  earlier probe regex for `post_id` found nothing — the id is not exposed
  as a `post_id` field; the `data-post` attribute is the source).

## What was built

- `Fast_Fetch/dooplay.py` (new): `parse_player_options()` (post/nume/type/
  label from the option `<li>` elements; non-digit post/nume dropped),
  `ajax_url_for()` (dtAjax.url joined onto the post origin, default path
  fallback), `DooplayClient` (cookie jar, `get_text`, form POST returning
  parsed JSON or None; HTTP 400 "0" for a wrong action name is a
  non-JSON answer, not a payload), `resolve_embeds()` (fetch post page →
  parse options → one ajax POST per option → embed URLs; a failed option
  is skipped, not fatal).
- `Fast_Fetch/test_dooplay.py` (new): 13 offline tests, mocked client —
  option parsing (3 options, missing title, non-numeric dropped, none),
  ajax URL (dtAjax / fallback), resolve (3 embeds in order, exact POST
  fields, failed option skipped, non-http embed skipped, non-200 page,
  no-options page).
- The resolver STOPS at the embed URLs: playmogo / Byse embeds are
  Cloudflare / PoW-gated and browser-only — the module never fetches
  them and never resolves past them. No embed host is hardcoded; the
  host comes from the ajax answer.
- CI step added to `.github/workflows/backend-ci.yml` after
  `test_link_health.py`.

## Tests

- `python3 -S Fast_Fetch/test_dooplay.py` — 13 OK.
- `python3 -S Fast_Fetch/test_docs_invariants.py` — OK (run before push).

## Notes for the parent / merge coordinator

- Branch is based on main `dbc8a899` (post-harpalgeo), so it carries no
  stale-base CONTINUITY conflict; the rotation below was done against
  the current main. Re-check `git ls-remote mediacatalog main` before
  pushing — main keeps advancing.
- Sibling branches verified this session (all Backend CI SUCCESS on
  their exact tips, none merged yet — the rebase coordinator owns them):
  `fix/mzgserver-dl-drive` @ cbd54022, run 48204963784;
  `fix/vidxone-server-list` @ e735d877, run 48205938364;
  `fix/linkszilla-domain-move` @ fb22da0f, run 48208144647.
