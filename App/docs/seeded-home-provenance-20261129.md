# Bundled Home seed — provenance (generated 2026-11-29 18:29 PKT)

Seed built from the LIVE catalog via GET /api/v2/works/{id} on the Oracle VM. Every row below is a real work; every field in `bundled_home.json` comes from that work object, mapped exactly like the app's own `WireBrowseItem.toPost()` (negative id sentinel, `workId` = work id). No metadata was fabricated.

Art: each poster/backdrop was downloaded from the `src` URL the server itself serves for that work, resized with Pillow (poster 400px / backdrop 960px, webp) and saved under `App/app/src/main/assets/bundled_posters/`. The seed's `poster_url` / `backdrop_urls` point at `file:///android_asset/bundled_posters/…`, so the art loads with no network.

Guards applied at build time: detail route must answer ok; junk-title filter; the T5 shared poster (`7ULXMNvmZSi13z…`) refused; byte-identical posters across two works refuse the build; an `identity_suspect` work is seeded only when it is its title's canonical row (earliest year, verified against the live table — the search endpoint dedupes by title and cannot answer it). A work whose served poster is un-downloadable from server egress (goojara 403, dead Amazon URL) falls back to a sibling row's TMDb poster for the SAME exact title — same show, same poster, server-served art — and is listed under Poster fallbacks below; the build refuses when no sibling has a downloadable TMDb poster.

Refresh: re-run `~/workspace/generate-bundled-seed.py` (same picks unless the rails need new titles), then rebuild. The picks are the curation — change them deliberately, never by re-rolling blindly.

## Works

| work id | title | year | type | prints | poster src |
|---|---|---|---|---|---|
| 121 | Minions & Monsters | 2026 | movie | 62 | http://127.0.0.1:8080/api/v1/art?id=AtPyZ_tMJD_pI7dGLFZK43xcWzY7&k=poster&n=0&t= |
| 148 | Avatar Aang: The Last Airbender | 2026 | movie | 54 | https://image.tmdb.org/t/p/w500/3sgnSfNT27Bx5O5ukr7B26mhEQq.jpg |
| 262 | Hoppers | 2026 | movie | 41 | https://image.tmdb.org/t/p/w500/xjtWQ2CL1mpmMNwuU5HeS4Iuwuu.jpg |
| 275 | The Super Mario Galaxy | 2026 | movie | 22 | https://image.tmdb.org/t/p/w500/eJGWx219ZcEMVQJhAgMiqo8tYY.jpg |
| 2623 | Wolf Man | 2025 | movie | 79 | https://image.tmdb.org/t/p/original/nNF4ZB0UDL4qAUjQfbYZDq3Ck7J.jpg |
| 2811 | Red One | 2024 | movie | 70 | https://image.tmdb.org/t/p/original/rOmUuQEZfPXglwFs5ELLLUDKodL.jpg |
| 2972 | Kraven the Hunter | 2024 | movie | 91 | https://image.tmdb.org/t/p/original/v9Du2HC3hlknAvGlWhquRbeifwW.jpg |
| 3022 | The Rip | 2026 | movie | 40 | https://image.tmdb.org/t/p/original/kwNIQW7egAmI66sb0zIugMbpCfU.jpg |
| 3165 | The Bluff | 2026 | movie | 83 | https://image.tmdb.org/t/p/original/hYgUkH7TusddHRtelj53I6gFOWR.jpg |
| 3171 | War Machine | 2026 | movie | 74 | https://image.tmdb.org/t/p/original/6yeVcxFR0j08vlv2OlL6zbewm4D.jpg |
| 3285 | Peaky Blinders: The Immortal Man | 2026 | movie | 668 | https://image.tmdb.org/t/p/original/1fkuBPid72KGS6WmtkEXMftZtkE.jpg |
| 3507 | Shelter | 2026 | movie | 92 | https://image.tmdb.org/t/p/original/6YjnTRBz704LF1uJ3ZC4wsS9T8r.jpg |
| 3680 | The Last House | 2026 | movie | 80 | https://image.tmdb.org/t/p/original/2mPmccLg8QCD4ZF6v8kSsUijPPW.jpg |
| 3831 | The Runner | 2026 | movie | 110 | https://image.tmdb.org/t/p/original/ziXF8wIBguHNCeplNthUlDTCZP8.jpg |
| 3907 | The Love Hypothesis | 2026 | movie | 79 | https://image.tmdb.org/t/p/original/c8hvRzN5nijvp1VcSs8nqHly1bK.jpg |
| 4246 | Alice in Borderland | 2020 | series | 217 | https://image.tmdb.org/t/p/original/bKxiLRPVWe2nZXCzt6JPr5HNWYm.jpg |
| 4271 | The Witcher | 2019 | series | 619 | https://image.tmdb.org/t/p/original/foGkPxpw9h8zln81j63mix5B7m8.jpg |
| 4316 | Stranger Things | 2016 | series | 259 | https://image.tmdb.org/t/p/original/8zbAoryWbtH0DKdev8abFAjdufy.jpg |
| 4543 | House of the Dragon | 2022 | series | 683 | https://image.tmdb.org/t/p/original/577eXC8wFQT0eUrJcgznSiFPRmk.jpg |
| 6133 | Stolen Girl | 2025 | movie | 73 | https://image.tmdb.org/t/p/w500/7QFMqhwTsyFIz0ipNB3t4hzf0Zw.jpg |
| 6248 | Black Adam | 2022 | movie | 94 | https://m.media-amazon.com/images/M/MV5BYzZkOGUwMzMtMTgyNS00YjFlLTg5NzYtZTE3Y2E5 |
| 6340 | The Odyssey | 2026 | movie | 95 | https://image.tmdb.org/t/p/original/r57L2UBLPKcHdZQYg8tagv9XqK2.jpg |
| 7032 | Shang-Chi and the Legend of the Ten Rings | 2021 | movie | 81 | https://image.tmdb.org/t/p/w500/d08HqqeBQSwN8i8MEvpsZ8Cb438.jpg |
| 7325 | Parasite | 2019 | movie | 73 | https://image.tmdb.org/t/p/w342/7IiTTgloJzvGI1TAYymCfbfl3vT.jpg |
| 8007 | Joker | 2019 | movie | 76 | https://image.tmdb.org/t/p/w342/udDclJoHjfjb8Ekgsd4FDteOkCU.jpg |
| 8374 | 12 Strong | 2018 | movie | 80 | https://image.tmdb.org/t/p/original/j18021qCeRi3yUBtqd2UFj1c0RQ.jpg |
| 8667 | Squid Game | 2021 | series | 33 | https://m.media-amazon.com/images/M/MV5BYTU3ZDVhNmMtMDVlNC00MDc0LTgwNDMtYWE5MTI2 |
| 46841 | Peacemaker | 2022 | series | 39 | https://catimages.org/images/2023/03/03/Peacemaker-Season-1-Hindi-Dubbed-TV-Seri |
| 48722 | Money Heist | 2017 | series | 302 | https://catimages.org/images/2021/02/19/Money-Heist-Season-1-Hindi-Dubbed.jpg |
| 66724 | All of Us Are Dead | 2022 | series | 161 | https://image.tmdb.org/t/p/w342/pTEFqAjLd5YTsMD6NSUxV6Dq7A6.jpg |
| 107752 | Breaking Bad | 2008 | series | 3 | http://127.0.0.1:8080/api/v1/art?id=AtPyZ_tMJZt4I7dGLFZK4liC8s2H&k=poster&n=0&t= |
| 107795 | The Last of Us | 2023 | series | 3 | http://127.0.0.1:8080/api/v1/art?id=AtPyZ_tMJZqDI7dGLFZK4lytmABD&k=poster&n=0&t= |

## Poster fallbacks

- work 107752 Breaking Bad: its served poster is un-downloadable from server egress, so the seed uses the TMDb poster the server serves for sibling row 16902 (same exact title).
- work 107795 The Last of Us: its served poster is un-downloadable from server egress, so the seed uses the TMDb poster the server serves for sibling row 7257 (same exact title).

## Sizes

- seed json: 33727 B
- art total: 796862 B
- grand total: 0.83 MB
