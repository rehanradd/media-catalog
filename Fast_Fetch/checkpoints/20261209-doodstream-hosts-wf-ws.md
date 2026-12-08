# Doodstream: wf/ws mirrors recognised; suffix fix BLOCKED on the embed 403 (2026-12-09)

Branch `fix/doodstream-hosts-wf-ws`, from main `a9cc5fe9`. Two halves:
one small fix shipped, one (the deep-review §6 item 2 suffix) NOT
shipped because its live proof does not exist.

## The suffix probe (blocked — do NOT ship unprobed)

Deep-review §6 item 2: cloudstream builds the Dood final URL as
`<pass_md5 answer> + <10 random alphanumerics> + "?token=" + <token>`
(`DoodExtractor.kt:111-112`, `createHashTable()` = 10 chars from
A-Za-z0-9); ours uses the answer verbatim. The probe is the proof:
if a Range probe 206s with the suffix and fails without, ours
returns unplayable Dood URLs.

Live probe from the Mumbai VM on 3 catalog samples (old/middle/new
by id, 11,862 distinct Dood final_urls in the live catalog):
- OLD `doodstream.com/d/rvrryg73rgax` and MIDDLE
  `doodstream.com/d/v1kyjzxklb7c`: the embed page answers HTTP 403
  (redirects to playmogo.com, the current brand host) — direct AND
  via WARP (`RADD_WARP_PROXY=1`, same 403). No pass_md5 token can be
  extracted, so the suffix cannot be tested.
- NEW `dood.work/d/qwi7pva8f9hz`: not even recognised — `dood.work`
  is not in `DOODSTREAM_HOST_RE` (and live: dood.work does not
  resolve at DNS).

Verdict: the suffix fix is NOT applied. One line + test, ready the
moment a live pass_md5 answer exists — but it stays unshipped until
a Range probe proves it. The embed 403 is consistent with PlayMogo
being CF-gated (§11 Turnstile loop, §15.15 CF challenge).

## The shipped fix: dood.wf + dood.ws recognised

Host census on the live catalog + one live probe per unrecognised
host (redirects off, from the VM):
- dood.wf → 301 → playmogo.com. dood.ws → 301 → playmogo.com.
  Both are Dood brand hosts (103 + 47 rows).
- doodrive.com → 403, doods.pro + dood.re → connection reset,
  dood.work → DNS does not resolve. None proved a redirect to the
  brand host — NOT added.

`DOODSTREAM_HOST_RE` now includes `wf|ws`; the comment records the
negative evidence. The /d/ and /e/ shapes parse the same on both.
Effect: those 150 rows classify as `blocked` (embed 403) instead of
`unknown`, and become resolvable if the embed ever passes.

## Tests

1 new test `test_wf_and_ws_mirrors_are_doodstream` in
`Fast_Fetch/importers/test_host_resolvers.py` (both mirrors parse;
the four unproven lookalikes stay unrecognised). Full suite:
334 tests OK. Backend CI on the branch (run id in the parent report).
