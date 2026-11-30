# Metadata-capture evidence — 2026-11-30

One live page per top crawl site, fetched from the Oracle VM (never the hatch
VM), 20:52–21:05 PKT 30 Nov. Each file saved under `/tmp/mc-<site>.html` on the
VM for re-checking. The question: where do cast / director / release date /
duration sit on the page — visible-text info block, JSON-LD, or both?

## Results

| site | page fetched | HTTP | cast | director | release date | duration |
|---|---|---|---|---|---|---|
| vegamovies | WWE Survivor Series WarGames (Hindi dubbed) | 200 (65 KB) | — (none on page) | — (none on page) | **Release Year: "November 28th – 2026"** | — (none on page) |
| rogmovies | Melbourne Mates S1 (Hindi, Netflix) | 200 (163 KB) | — | — | **Released Year: "2026"** | — |
| ssrmovies | Sanjog (2026) | 200 (104 KB) | **Stars: "Karamjit Anmol, Balwinder Begowal, Sukhi Chahal"** | **Director: "Harish Gargi"** | genre line: "…released in year 2026" (year only) | — |
| 7starhd | Guddu Gangster (2023, Odia) | 200 (61 KB) | **Stars: "Choudhury Jayaprakash Das, Rakhi Das, Sambhunath Hota"** | **Director: "Ashok Pati"** | **Release Date: "13 June 2023 (India)"** | — |
| katmoviehd | Me Before You (2016) | 200 (18 KB) | **Stars: "Emilia Clarke, Sam Claflin, Janet McTeer"** | **Director: "Thea Sharrock"** | **Release Date: "3 June 2016 (UK)"** | **Runtime: "01:50:09"** |
| multimovies | Hope (2013) | 200 (56 KB) | cast grid (`cinejoy-cast-name`), spec-box "Cast:" shows first name only | — (page carries none) | spec box "Release Date: Oct 2, 2013"; JSON-LD Movie `datePublished: 2013-10-02` | spec box "Runtime: 2h 2m"; JSON-LD `duration: PT2H02M` |
| 10xflix | The Terminal List S02 (two slugs, two domains) | **404 / 404** | — | — | — | — |
| hdhub4u | Cinderella and the Prince Charles (2014, Hindi dubbed) | 200 (314 KB) | **Stars: "N/A"** (no real cast on page) | **Director: "Orlando Corradi"** | — | — |
| filmyzilla | Nigah Marda Ayi Ve (2023, Punjabi) | 200 (13 KB) | **Cast: "Adi Chugh, Sargun Mehta, Alexander Garcia,"** (also under "Starcast:") | — (no director label) | **Release Date: "17 Mar 2023"** | — |

## Format notes (what the parser must handle)

- **Info block (vegamovies / rogmovies / ssrmovies / 7starhd / hdhub4u /
  filmyzilla):** `<strong>Label:</strong> value` in the HTML. After tags are
  turned into newlines the label and its value land on separate lines, so the
  label regex must let `\s*` span the newline (the genre regex already does
  this). Labels seen: `Release Year:`, `Released Year:`, `Release Date:`,
  `Director:`, `Stars:`, `Starcast:`, `Cast:`.
- **katmoviehd is a JSON-escaped blob:** the 18 KB page carries the whole info
  block as literal `\n` / `\"` sequences (`Movie Title: …\nDirector: Thea
  Sharrock\nStars: …\nRelease Date: 3 June 2016 (UK)\n…\nRuntime:
  01:50:09\n…`). The parser must un-escape `\\n`/`\\r`/`\\t`/`\\"`/`\\uXXXX`
  into real characters before the label pass, or every value runs into the
  next label.
- **`<style>` must be stripped too, not just `<script>`:** the hdhub4u page
  carries its rating-widget CSS in the visible text; the first probe matched
  `Stars:` inside the CSS (`svg .wpd-star{fill:#DDDDDD}…`) and `Duration:`
  as `.2s;`. The shared parser's existing visible-text pass strips only
  `<script>` — the new-fields pass strips both, and rejects values
  containing `{`, `}`, `svg` or `.wpd-`.
- **JSON-LD is a second source, and only Movie/TVSeries/TVEpisode counts:**
  vegamovies / rogmovies / hdhub4u LD blocks are `WebPage`/`BlogPosting`
  whose `datePublished` is the **page** publish date (rogmovies:
  `2026-11-30T15:26:14+05:30` — the day the post went up, not the film's
  release). Only a `Movie`/`TVSeries`/`TVEpisode` node's `datePublished`,
  `duration`, `director` and `actor` may be used. Multimovies is the one
  site whose LD is a real `Movie` node (and its own extractor already reads
  it — the shared parser reuses the same rule).
- **Release-date shapes seen:** `November 28th – 2026` (ordinal + en-dash),
  `13 June 2023 (India)` / `3 June 2016 (UK)` (parenthetical country),
  `Oct 2, 2013`, `17 Mar 2023`, `2026` (year only — keep the raw text, never
  fabricate month/day), ISO `2013-10-02`.
- **Duration shapes seen:** `01:50:09` (HH:MM:SS), `2h 2m`, ISO `PT2H02M`.
  All normalize to minutes, stored as `"N min"` (the multimovies convention).
- **10xflix is unreachable:** `10xflix.hair` post pages 404, `10xflix.beer`
  post pages 404, `10xflix.beer/wp-json/wp/v2/posts` 404. The registry has no
  10xflix entry; `DEFAULT_DOMAINS` still points at `10xflix.beer` (23 Nov).
  The crawl cannot fetch it either — a domain update is owed separately.
  The shared-parser change still covers 10xflix if a page is ever fetched,
  but no 10xflix page could be proven in this round.

## Live-DB context (why this matters)

Posts coverage, 462,075 rows: cast_names 105,659 (23%), director 48,638
(11%), duration 8,953 (2%), release_date 12,893 (3%, only 3,707 parseable
YYYY-MM-DD). The rows that DO have these fields came from the per-site
`import_*.py` bulk importers (15 reference `cast_names`) — the daily crawl
(`extract_post_data` → `parse_post_metadata`) never captured them, because
the shared parser returns only 17 fields. `save_scraped_data` already
upserts all four columns (incoming-non-empty-wins), so no save change is
needed — only the extraction.
