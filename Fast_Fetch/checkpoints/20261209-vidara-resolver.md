# Vidara resolver — Multimovies §2.3.1a (2026-12-09)

Branch: `fix/vidara-resolver`. Base: main `6496fba5`.

## What was already there vs the gap

- `Fast_Fetch/current_hosts.py` `_modiplay_vidara` already POSTs
  `vidara.to/api/stream` — but only from inside the modiplay proxy
  path, with a `{"filecode": code}` body and no subtitle/audio
  handling. There was no standalone `unwrap_vidara` in
  `importers/host_resolvers.py`: a `vidara.to/e/<code>` URL fell to
  the mxdrop catch-all and came back "unknown". This branch adds the
  standalone resolver (the modiplay path is untouched).

## What was built

- `vidara_parse_url` / `is_vidara_embed` — `vidara.to`, `vidara.so`,
  `vabiou.com` (mirror domains from the checkup), `/e/<code>` shape.
- `unwrap_vidara` — POST `https://vidara.to/api/stream`, JSON body
  `{"filecode": code, "device": "desktop"}`, `Content-Type:
  application/json`, Referer the embed page → `streaming_url` HLS
  master. Subtitle tracks from the API land in `subtitles`;
  `default_sub_lang` is noted; the opaque token means re-mint per
  call, never cache the master URL.
- Shared `_verify_hls` helper (master whole-fetch → tallest variant
  → first segment probe; sets `quality` + `audio_languages` from the
  master) + `_hls_audio_languages`. Factored out of the shape
  `unwrap_vidout` uses inline, so the Vidara/insertunit resolvers do
  not drift. The master is fetched whole, not Range-cut: a Range cut
  once truncated Vidara's 1080p line off the end of its 1,283 B master.
- Registered in `SERVICE_RESOLVERS` and `RESOLVER_BY_SERVICE`.

## Double-verify corrections applied (06:00–06:20 PKT)

- Variant rungs are per-title: the 2026-12-09 master carried 5, a
  fresh probe carried 3 with no 240p/360p. The resolver reads rungs
  from the master; nothing in code, comments, or tests assumes 5
  rungs or any fixed rung set. A synthetic 3-variant master test pins
  this.
- Master audio is AAC, not EAC3: the docstring no longer claims
  EAC3 5.1. (The verbatim 9 Dec master fixture keeps its literal
  `LANGUAGE="english-(eac3-5.1)"` attribute values — that is what the
  host served that day, not a codec claim by this code.)

## Live evidence (re-probed from the VM 2026-12-09)

- POST `{"filecode":"dd1e14a6bcc6","device":"desktop"}` → 200,
  `streaming_url` on `s11-s1001604.97bf1.com` (same master path as the
  checkup).
- Master fetched whole: 5 variants 240p–1080p, audio English +
  Hindi (Hindi default), 30 fps.

## Tests

12 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestVidaraRecognition`, `TestUnwrapVidara`): parse incl. mirrors,
active 1080p with audio languages, POST body exact JSON (filecode +
device desktop, JSON content-type, Referer), subtitle tracks,
verify=False, 3-variant master reads its own rungs, API 404 → dead /
403 → blocked, no `streaming_url` → unknown, non-playlist master →
unknown, non-Vidara URL → unknown with zero fetches. Full suite:
**364 tests OK**. `test_docs_invariants.py`: OK.

## CI

Backend CI (workflow 398476976) run: in the parent report (same
pattern as the MediaFire lane's session log).
