# confirmed_public evidence rule (Phase 0 gate G1.4)

Source: plan `architecture-fix-plan-v2.2.md` §1.5 and §3.1; checklist
`phase-0-gate-checklist.md` G1.4. Enforcement point:
`Fast_Fetch/confirmed_public.py`; confirmation list:
`Fast_Fetch/domain_confirmations.json`.

## 1. Definition

A work is **confirmed public** when at least one corroborating
non-adult source agrees on its identity and **no source flags it**
(site label, TMDB/OMDb `adult=false`, or operator review).

**"Non-adult site label"** means: the work was ingested from a known
mainstream-only site in `domain_registry` where `is_adult_only = 0`
and the site never hosts adult content. That leg counts in the
evidence rule, so single-source mainstream titles are not
mass-hidden by the `classification_state` backfill (a Phase 1 task,
§1.5 — the backfill will call `confirmed_public.py`; the
`classification_state` predicate is **not** applied before the
backfill, and this module is not wired into any serving path).

`is_18_plus` is most-restrictive-wins, never evidence-rank: a TMDB
record with `adult=false` must not override a site label that says
adult. The same most-restrictive-wins rule applies to the domain
registry's `adult_only` flag: a domain-registry retry must never
route traffic to an `adult_only` domain.

## 2. The confirmation procedure

A domain is confirmed only when **all** of these hold:

1. **Measured adult rate 0** — one `GROUP BY source_site` over the
   full ingested history of the live catalog
   (`merged_catalog_20261025.db`, `posts`, `mode=ro`):
   `SELECT source_site, COUNT(*), SUM(is_18_plus) FROM posts GROUP BY
   source_site`. The site must have **0 flagged rows across its full
   ingested history**, on a sample large enough to mean something.
   A thin snapshot never confirms a site.
2. **Known by its nature as mainstream-only** — the site is a known
   mainstream-only site (e.g. a legitimate mainstream catalogue or
   broadcaster), not merely a pirate aggregator with no flagged rows
   yet. A pirate aggregator's 0% on a small sample is absence of
   evidence, not evidence of absence.
3. **Operator review** — a named operator records the confirmation
   (`confirmed_by: "operator"`) with the evidence string naming the
   measurement and the review.
4. **Expiry set at confirmation time** — every confirmation carries
   `confirmed_at` and `expires_at` (ISO-8601). A confirmation with no
   expiry, or an unparseable expiry, **never counts**
   (`confirmed_public.py: parse_expiry` returns `None` → deny).

When in doubt, leave the domain unconfirmed and say why here.

## 3. No subdomain inheritance

A confirmation is an **exact-domain match only**. A confirmation for
`example.com` never covers `sub.example.com`,
`www.example.com`, or `example.com.evil.com`. Each subdomain needs
its own explicit confirmation, measured and reviewed the same way.
Enforced by `confirmed_public.is_confirmed_public` (normalised
exact-key lookup, no suffix matching).

## 4. Revalidation schedule

* A confirmation lives **at most 90 days** (`REVALIDATION_DAYS = 90`).
* It must be **revalidated before it expires**: re-run the §2
  measurement for that domain, re-check that the site is still
  mainstream-only, and write a fresh `confirmed_at` / `expires_at`.
* An expired confirmation simply stops counting (`now < expires_at`
  is required); expiry is fail-closed, not a grace period. There is
  no auto-renewal: a lapsed confirmation reverts the domain to
  unconfirmed until an operator revalidates it.

## 5. Adult evidence always overrides confirmed_public

Positive adult evidence always overrides `confirmed_public`:
`is_confirmed_public(..., has_adult_evidence=True)` returns `False`
whatever the confirmation says. An adult-only domain can never
become safe merely because another source labels the title
mainstream — a TMDB `adult=false` or a mainstream label from another
source does not override a site label that says adult, and does not
override an `adult_only` domain.

## 6. Adult-only domains can never be confirmed

* `confirm_domain()` refuses to create a confirmation for a domain in
  `adult_only_domains` (raises `ValueError`).
* `mark_adult_only()` adds a domain to `adult_only_domains`; any
  existing confirmation entry for it is kept as an audit trail but
  is void — `is_confirmed_public` never counts it again.
* The `is_adult_only` flag itself is a Phase 2 (§2.1) registry
  construct and does not exist in `domain_registry` yet; until it
  does, `adult_only_domains` in `domain_confirmations.json` is the
  guardrail's record of the flip.

## 7. Domain-flip re-evaluation rule

An `is_adult_only` flip on a domain in `domain_registry` triggers a
**journaled re-evaluation of every work whose only corroboration was
that domain**. The flip itself is recorded by `mark_adult_only()`
(the entry is kept, the domain is voided); the re-evaluation is the
Phase 1 backfill's job and must be journaled — a flip with no
re-evaluation run is an open item, not a completed flip.

## 8. Measured finding — 2026-12-06 (why the list starts empty)

Query (read-only, detached, live VM
`ubuntu@raddstream.duckdns.org`,
`/home/ubuntu/radd-stream-data/merged_catalog_20261025.db`,
`mode=ro`):

```sql
SELECT source_site, COUNT(*) AS total, SUM(is_18_plus) AS flagged,
       ROUND(100.0*SUM(is_18_plus)/COUNT(*),2) AS pct
FROM posts GROUP BY source_site ORDER BY total DESC;
```

462,482 posts across 45 `source_site` values. **No site qualifies
as mainstream-only, so `domain_confirmations.json` starts EMPTY.**
An empty list with this rule is the correct honest artifact — never
confirm a pirate aggregator on a thin snapshot.

| source_site | total | flagged | % flagged |
|---|---:|---:|---:|
| javmost | 234,049 | 234,049 | 100.00 |
| themoviebox | 63,372 | 417 | 0.66 |
| hindilinks4u | 23,681 | 4,093 | 17.28 |
| filmyzilla | 15,415 | 873 | 5.66 |
| katmoviehd | 13,031 | 705 | 5.41 |
| moviesmela | 12,489 | 91 | 0.73 |
| 9xmovies | 12,228 | 7,248 | 59.27 |
| vegamovies | 8,598 | 405 | 4.71 |
| 10xflix | 7,082 | 3,034 | 42.84 |
| ssrmovies | 6,721 | 623 | 9.27 |
| 7starhd | 6,611 | 2,506 | 37.91 |
| hdhub4u | 6,559 | 716 | 10.92 |
| rogmovies | 5,567 | 1,139 | 20.46 |
| desicinemas | 5,304 | 293 | 5.52 |
| movienestbd | 4,264 | 117 | 2.74 |
| bolly4u | 4,253 | 119 | 2.80 |
| mp4moviez | 4,125 | 670 | 16.24 |
| multimovies | 3,738 | 37 | 0.99 |
| hdtvb | 3,732 | 1,246 | 33.39 |
| pagalmovies | 3,657 | 385 | 10.53 |
| moviezguru | 3,457 | 139 | 4.02 |
| world4ufree | 3,382 | 35 | 1.03 |
| moviesdrive | 1,865 | 84 | 4.50 |
| moviesflix | 1,432 | 2 | 0.14 |
| rareanimes | 1,328 | 9 | 0.68 |
| filmyhit | 935 | 16 | 1.71 |
| filmiyin | 895 | 147 | 16.42 |
| toonworld4all | 893 | 17 | 1.90 |
| moviecok | 696 | 78 | 11.21 |
| kisskh | 544 | 14 | 2.57 |
| dramacool | 507 | 7 | 1.38 |
| harpalgeo | 506 | 1 | 0.20 |
| aryplus | 481 | 6 | 1.25 |
| dramadog | 328 | 1 | 0.30 |
| 5movierulz | 284 | 3 | 1.06 |
| animahd | 161 | 0 | 0.00 |
| levidia | 73 | 0 | 0.00 |
| filmywap | 62 | 8 | 12.90 |
| castle | 40 | 0 | 0.00 |
| kuttymovies | 38 | 0 | 0.00 |
| humtv | 33 | 0 | 0.00 |
| desiserials | 30 | 0 | 0.00 |
| archive.org | 19 | 2 | 10.53 |
| megacartoons | 12 | 0 | 0.00 |
| xprimehub | 5 | 5 | 100.00 |

Why none qualifies, per site class:

* **38 of 45 sites have flagged rows** (0.14%–100%), so they fail
  §2 step 1 outright. The lowest non-zero rates — moviesflix 2/1,432
  (0.14%), harpalgeo 1/506, dramadog 1/328 — are still > 0.
* **The 7 zero-flag sites fail §2 step 2**: animahd (161 rows),
  levidia (73), castle (40), kuttymovies (38), humtv (33),
  desiserials (30), megacartoons (12) are all small-sample pirate /
  niche aggregators by nature, not known mainstream-only sites.
  0/161 is not proof a site "never hosts adult content".
* **The registry itself is all general pirate catalogs**: the live
  `domain_registry.json` (v2.0, 2026-11-23) lists 33 sites
  (10xflix, 7starhd, 9xmovies, bolly4u, desicinemas, …) and carries
  no `is_adult_only` flag anywhere; the domain leg of the G1.1 adult
  assertion was vacuous for exactly this reason.
* **Candidates for the Phase 2 registry marking, NOT confirmed
  here**: `javmost` (234,049/234,049 flagged, 100%) and `xprimehub`
  (5/5, 100%) are adult by measurement at the `source_site` level,
  but that is a source-label measurement, not a domain-level
  `is_adult_only` determination — the domain-level flag is the
  Phase 2 §2.1 construct, so no domain is asserted adult-only in
  `domain_confirmations.json` on this evidence alone.

A domain joins this list only through the §2 procedure, with the
measurement re-run and the evidence string naming it.
