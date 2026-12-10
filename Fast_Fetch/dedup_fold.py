#!/usr/bin/env python3
"""Conservative live dedup fold (guided-list item 16, approved 04:42 PKT 20 Nov 2026).

The rule (the owner-approved conservative fold)
----------------------------------------------
Merge works that share an EXACT title + year (case-insensitive,
trimmed) AND share a language token, the same industry token, a cast
name, a director, an imdb_id, or a tmdb_id. Same title+year can be
different movies (the Marco rule: site language/industry first, then
cast/director overlap; still tied = fold NOTHING).

Guards — a pair that trips one NEVER folds, even with positive
evidence:
- different ``work_type`` (a film and a series sharing a title+year
  are different works);
- conflicting non-empty imdb_id / tmdb_id (the safe-identity law:
  refuse conflicting IDs);
- ``is_18_plus`` disagreement (a fold must never hide a mainstream
  work behind a sibling's flag — the flag question belongs to the
  owner-run un-flag pass);
- either member ``identity_suspect=1`` (an unresolved identity review
  — the fold must not resolve it by fiat).

Positive evidence is unioned into components; a component folds only
if EVERY pair inside it passes the guards (a transitive chain that
hides an internal conflict folds nothing). The survivor is the
richest member (most releases, then most sites, then the lowest id).

What the apply does (``apply_fold`` / ``fold.sql``)
--------------------------------------------------
For each (survivor, member, rule) pair, in pair order:
- journal the merge in ``dedup_fold_journal`` (the rollback record:
  the gate backup is the rollback; the journal is the audit trail);
- re-point every child table from the member to the survivor,
  collision-safe (a member row whose unique key already exists under
  the survivor is dropped — the survivor's row wins; seasons and
  episodes merge by number, parts and segments the same way);
- re-key the ``work_key``-keyed durable tables (offsets, offset votes,
  entitlement rules, review resolutions) to the survivor's key;
- record the member -> survivor mapping in ``cat_id_map``
  (kind ``'work'`` — traceability only; no current reader consults
  it, the API resolves only kind ``'ledger_release'``);
- fill the survivor's blank metadata fields from the members
  (richest first, never overwriting a non-blank value);
- recompute the survivor's roll-ups with the projection's own
  formulas (release/episode/site counts, max resolution, best
  quality score, available stream/download, identity_suspect);
- delete the merged member rows from ``cat_works``;
- refresh the language bridge (``catalog_api.rebuild_language_bridge``,
  the projection's own rebuild) — or, when ``bridge="invalidate"``
  (the ``fold.sql`` path, which cannot call Python), delete the
  merged members' bridge rows and delete the ``language_bridge_at``
  stamp so browse falls back to the correct EXISTS path until the
  next projection rebuild.

Idempotency: a pair whose merged member is already journaled with the
same survivor is skipped; a pair whose member no longer exists but is
journaled is skipped; anything else inconsistent raises instead of
silently skipping (a stale plan must not apply). The journal check
compares work_keys, not just ids: work ids are reassigned on
rebuild, so a journal row counts as applying to a member only when
its merged_work_key is the member's CURRENT work_key. A row whose
key differs is stale (the id was reused for a different work) and
does not block the pair; the new fold supersedes it (INSERT OR
REPLACE in ``_journal``). The gate backup preserves the pre-fold
journal, so the old fold's audit record is not lost.

Never run this against the live database. The gate applies it to a
staging copy (``sqlite3 <live.db> ".backup <copy.db>"`` or VACUUM
INTO), runs ``verify_fold``, and only then swaps.

The year-misfile rule (T3, 2026-11-29)
---------------------------------------
The classic rule groups by title+year and refuses any suspect member,
so it can never fold the "My Penguin Friend" trio: one canonical
``imdb:tt8609660`` work (2024), a same-year ``movie:`` twin, and a twin
filed under 2026 because its post's year came from its scrape date —
the 2026 row's own origin URL says 2024. ``plan_misfile_folds``
derives those pairs (``MISFILE_RULE``); ``apply_fold`` validates them
with ``_validate_misfile_pairs`` instead of the classic validator. A
suspect flag is no block here ONLY when every identity-relevant
unresolved review on the work is a ``year_conflict`` against a
sibling in the same fold — the split's own symptom, not an open
identity question — and a year-differing member must have releases
naming the survivor's year and never its own (the discriminator
against a genuine remake). Season-structure reviews
(``season_unresolved``, ``season_pack_span_unresolved``) are not
identity evidence and never block; the title group for the sibling
check normalizes punctuation and parenthetical years, so a sibling
spelled "Air Force Elite Thunderbirds" still counts as in-group
with "Air Force Elite: Thunderbirds".
Applying a misfile fold also resolves those mooted year_conflict
reviews, so the survivor does not inherit the flag.

The title-variant rule (2-1, 2026-12-03)
-----------------------------------------
The classic and misfile rules both need exactly-matching titles, so
they can never fold the Doraemon 2026 quartet: four works for one
film whose posts word the title four ways ("Doraemon the Movie 2026:
New Nobita and the Castle of the Undersea Devil", "Doraemon the
Movie: New Nobita and the Castle of the Undersea Devil", "Doraemon
Nobita and the New Castle of the Undersea Devil", "Doraemon the
Movie"), split because ``work_key_for`` prefers an IMDb id when present
and otherwise keys on the normalized title. The search dedupe hides
the cheapest of them (work 52, 10 releases, the only one with live
file links) behind the representative rule, so the film is
unfindable-by-search on its working copy.

``plan_title_variant_folds`` derives those pairs
(``TITLE_VARIANT_RULE``); ``apply_fold`` validates them with
``_validate_title_variant_pairs``. The pair test IS the search
dedupe's own grouping (``title_clean.group_work_rows``): the two rows
must land in one group — same family, token cores where one is a
subset of the other — AND the years must be exactly equal (the
dedupe's <=1-year tolerance is for search display; a fold needs the
same year so a same-title remake a year apart never folds). No shared
language/industry/cast/imdb/tmdb token is required: the grouping
itself is the evidence (work 52 shares none with its siblings). The
survivor must be id-keyed (the anchor — the same discipline as the
misfile rule), so a bare ``movie:`` group never folds on title alone;
the survivor is the richest id-carrying work, never the default
most-releases pick (which would crown the 15-release moviesdrive
twin whose key is a bare ambiguous title). The other guards are the
usual ones: same work_type, same is_18_plus, no conflicting external
id, and a suspect flag explained by the fold itself.

Rollback CSV (``--rollback-csv``)
----------------------------------
On apply, a pre-fold snapshot of every member-scoped row is diffed
against the post-fold state and written as CSV: one row per affected
row (``delete_work`` with the full member pre-image, ``repoint``,
``drop`` with the full pre-image, ``journal``). The gate backup
remains the authoritative rollback; the CSV is the row-level audit
trail that names exactly what moved.

Stdlib only, plus ``works`` (same directory) for language tokens.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path

try:
    import works as _works
except ImportError:  # pragma: no cover - works.py ships beside this module
    _works = None

try:
    import title_clean as _title_clean
except ImportError:  # pragma: no cover - title_clean ships beside this module
    _title_clean = None

FOLD_RULE = "dedup-fold-20261120"

#: Rule tag for year-misfile folds (T3): an id-keyed survivor absorbs
#: same-title twins, including one filed under the wrong year.
MISFILE_RULE = "imdb-year-misfile-20261129"
#: A misfiled-year member may sit at most this far from its survivor.
MISFILE_YEAR_GAP = 2
#: Rule tag for title-variant folds (2-1): an id-keyed survivor
#: absorbs same-year twins whose titles are variants of one film.
TITLE_VARIANT_RULE = "title-variant-20261203"
#: 4-digit years named on a release label or origin URL.
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")

FOLD_JOURNAL_DDL = """
CREATE TABLE IF NOT EXISTS dedup_fold_journal (
    survivor_id INTEGER NOT NULL,
    merged_id INTEGER NOT NULL,
    survivor_work_key TEXT NOT NULL,
    merged_work_key TEXT NOT NULL,
    title TEXT NOT NULL,
    year INTEGER,
    rule TEXT NOT NULL,
    folded_at REAL NOT NULL,
    PRIMARY KEY (merged_id)
)
"""

#: Industry tokens that are filing noise, not an industry.
_INDUSTRY_NOISE = frozenset({"", "unknown", "dubbed", "n/a", "none", "null"})
#: Person-name tokens that are filing noise, not a name.
_PERSON_NOISE = frozenset({"", "unknown", "[]", "n/a", "none", "null"})
_WS_RE = re.compile(r"\s+")


def industry_tokens(*values):
    """Canonical industry tokens from stored values (usually one)."""
    out = set()
    for value in values:
        if value is None:
            continue
        token = str(value).strip().casefold()
        if token and token not in _INDUSTRY_NOISE:
            out.add(token)
    return out


def person_tokens(value):
    """Normalized person names from a cast/director value.

    Accepts a JSON array (``["A", "B"]``), a comma list, or a plain
    name. ``[]`` yields nothing. Matching is exact on the normalized
    full name — no fuzzy matching, so a shared token is real evidence.
    """
    if value is None:
        return set()
    text = str(value).strip()
    if not text or text == "[]":
        return set()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            items = [str(item) for item in parsed]
        else:
            items = [text]
    else:
        items = text.split(",")
    out = set()
    for item in items:
        token = _WS_RE.sub(" ", item.strip()).casefold()
        if token and token not in _PERSON_NOISE:
            out.add(token)
    return out


#: Noise tokens the fallback language parser drops (the same list
#: works.py uses). The fallback cannot expand abbreviations
#: (tel -> telugu) — that expansion lives in works.py only.
_FALLBACK_LANG_NOISE = frozenset({
    "unknown", "none", "null", "n/a", "other", "-", "[]", "",
    "original", "audio", "org", "fan", "dubbed", "voice", "over",
    "dual", "multi", "esub"})


def _language_tokens_fallback(*values):
    """Split on non-letters and drop noise (works.py unavailable)."""
    out = set()
    for value in values:
        if value is None:
            continue
        for piece in re.split(r"[^a-z]+", str(value).lower()):
            if piece and piece not in _FALLBACK_LANG_NOISE:
                out.add(piece)
    return out


def language_tokens_for(*values):
    """Canonical language tokens via the shared normalizer."""
    if _works is not None:
        out = set()
        for value in values:
            out.update(_works.language_tokens(value))
        return out
    return _language_tokens_fallback(*values)


class Evidence:
    """The per-work signals the fold rule reads."""

    __slots__ = ("work_type", "languages", "industry", "cast", "director",
                 "imdb_id", "tmdb_id", "is_18_plus", "identity_suspect")

    def __init__(self, *, work_type="", languages=frozenset(),
                 industry=frozenset(), cast=frozenset(), director=frozenset(),
                 imdb_id="", tmdb_id="", is_18_plus=0, identity_suspect=0):
        self.work_type = work_type or ""
        self.languages = frozenset(languages)
        self.industry = frozenset(industry)
        self.cast = frozenset(cast)
        self.director = frozenset(director)
        self.imdb_id = imdb_id or ""
        self.tmdb_id = tmdb_id or ""
        self.is_18_plus = 1 if is_18_plus else 0
        self.identity_suspect = 1 if identity_suspect else 0


class Member:
    """One candidate work: id, evidence, and richness for survivor choice."""

    __slots__ = ("id", "evidence", "release_count", "site_count")

    def __init__(self, id, evidence, release_count=0, site_count=0):
        self.id = id
        self.evidence = evidence
        self.release_count = release_count
        self.site_count = site_count


def pair_evidence(a: Evidence, b: Evidence):
    """(positive_rules, guard) for one pair of group members.

    ``positive_rules`` names the evidence kinds that say "same film"
    (empty = tied). ``guard`` names the blocking reason, or None when
    the pair may fold on positive evidence.
    """
    if (a.work_type or "") != (b.work_type or ""):
        return frozenset(), "type"
    if a.imdb_id and b.imdb_id and a.imdb_id != b.imdb_id:
        return frozenset(), "imdb"
    if a.tmdb_id and b.tmdb_id and a.tmdb_id != b.tmdb_id:
        return frozenset(), "tmdb"
    if bool(a.is_18_plus) != bool(b.is_18_plus):
        return frozenset(), "flag"
    if a.identity_suspect or b.identity_suspect:
        return frozenset(), "suspect"
    positive = set()
    if a.languages & b.languages:
        positive.add("lang")
    if a.industry & b.industry:
        positive.add("industry")
    if a.cast & b.cast:
        positive.add("cast")
    if a.director & b.director:
        positive.add("director")
    if a.imdb_id and a.imdb_id == b.imdb_id:
        positive.add("imdb")
    if a.tmdb_id and a.tmdb_id == b.tmdb_id:
        positive.add("tmdb")
    return frozenset(positive), None


def plan_components(members):
    """Fold plan for one title+year group.

    Returns (components, held, type_pairs): ``components`` is a list of
    (survivor, [merged members], rule) for foldable components;
    ``held`` maps a hold reason to the member count it held back;
    ``type_pairs`` counts the work_type pairs blocked by the type guard.
    """
    n = len(members)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    pair_rule = {}
    pair_guard = {}
    type_pairs = Counter()
    for i in range(n):
        for j in range(i + 1, n):
            positive, guard = pair_evidence(members[i].evidence,
                                            members[j].evidence)
            pair_guard[(i, j)] = guard
            if guard == "type":
                pair = tuple(sorted(
                    (members[i].evidence.work_type or "",
                     members[j].evidence.work_type or "")))
                type_pairs[pair] += 1
            if guard is None and positive:
                pair_rule[(i, j)] = "+".join(sorted(positive))
                union(i, j)
    groups = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    components = []
    held = Counter()
    held_component_ids = set()
    for idxs in groups.values():
        if len(idxs) < 2:
            continue
        conflict = None
        for a in range(len(idxs)):
            for b in range(a + 1, len(idxs)):
                guard = pair_guard.get((idxs[a], idxs[b]))
                if guard is not None:
                    conflict = guard
                    break
            if conflict:
                break
        if conflict:
            held["component-" + conflict] += len(idxs)
            held_component_ids.update(members[i].id for i in idxs)
            continue
        ordered = sorted(
            (members[i] for i in idxs),
            key=lambda m: (-m.release_count, -m.site_count, m.id),
        )
        survivor = ordered[0]
        merged = ordered[1:]
        # The component's rule is the union of ALL its positive edges,
        # not just the survivor's direct edges: a member that joined
        # transitively (via a third member) has no direct edge to the
        # survivor.
        rules = set()
        for a in range(len(idxs)):
            for b in range(a + 1, len(idxs)):
                key = (min(idxs[a], idxs[b]), max(idxs[a], idxs[b]))
                if key in pair_rule:
                    rules.add(pair_rule[key])
        components.append((survivor, merged, "+".join(sorted(rules))))
    folded_ids = {m.id for _s, merged, _r in components for m in merged}
    folded_ids.update(s.id for s, _m, _r in components)
    for i, m in enumerate(members):
        if m.id in folded_ids or m.id in held_component_ids:
            continue
        reasons = set()
        for j, _other in enumerate(members):
            if i == j:
                continue
            guard = pair_guard.get((min(i, j), max(i, j)))
            if guard is not None:
                reasons.add(guard)
        if not reasons:
            held["tied"] += 1
        else:
            for reason in ("type", "imdb", "tmdb", "flag", "suspect"):
                if reason in reasons:
                    held[reason] += 1
                    break
    return components, held, type_pairs


def _norm_ext_id(value):
    """Blank-normalized external id (tmdb_id is INTEGER in cat_works)."""
    if value in (None, "", 0):
        return ""
    return str(value)


def _evidence_from_work_row(row):
    """An Evidence from a cat_works row (cast/director live at post
    level, so they are empty here — the release-year signal below is
    the stronger evidence for a misfile)."""
    return Evidence(
        work_type=row["work_type"] or "",
        languages=language_tokens_for(row["languages"]),
        industry=industry_tokens(row["industry"]),
        imdb_id=_norm_ext_id(row["imdb_id"]),
        tmdb_id=_norm_ext_id(row["tmdb_id"]),
        is_18_plus=row["is_18_plus"] or 0,
        identity_suspect=row["identity_suspect"] or 0)


def _misfile_positive(survivor_ev, member_ev):
    """Positive evidence for a misfile pair, WITHOUT the suspect
    short-circuit: ``pair_evidence`` returns no positive at all once a
    member is suspect, and the misfile rule judges suspect separately
    (``_suspect_explained``)."""
    positive = set()
    if survivor_ev.languages & member_ev.languages:
        positive.add("lang")
    if survivor_ev.industry & member_ev.industry:
        positive.add("industry")
    if survivor_ev.imdb_id and survivor_ev.imdb_id == member_ev.imdb_id:
        positive.add("imdb")
    if survivor_ev.tmdb_id and survivor_ev.tmdb_id == member_ev.tmdb_id:
        positive.add("tmdb")
    return frozenset(positive)


def _release_years(conn, work_id):
    """4-digit years named on a work's release labels / origin URLs."""
    if "cat_releases" not in _tables(conn):
        return set()
    years = set()
    for label, origin_url in conn.execute(
            "SELECT label, origin_url FROM cat_releases WHERE work_id = ?",
            (work_id,)):
        for text in (label or "", origin_url or ""):
            for token in _YEAR_RE.findall(text):
                years.add(int(token))
    return years


def _unresolved_reviews(conn, work_id):
    """(kind, detail-dict) of a work's unresolved review-queue rows."""
    if "cat_review_queue" not in _tables(conn):
        return []
    rows = []
    for kind, detail in conn.execute(
            "SELECT kind, detail FROM cat_review_queue"
            " WHERE work_id = ? AND resolved_at IS NULL", (work_id,)):
        try:
            parsed = json.loads(detail or "{}")
        except (ValueError, TypeError):
            parsed = {}
        rows.append((str(kind or ""),
                     parsed if isinstance(parsed, dict) else {}))
    return rows


#: Review kinds that are season-structure issues, not identity
#: evidence (identity review 2026-12-08 §0, §3): a series release
#: with season_number == 0, or a season pack whose episode span
#: cannot be determined, says nothing about whether two works are
#: the same title — yet the review row stamps the work
#: identity_suspect, which used to block every fold. These kinds
#: never block ``_suspect_explained``.
SEASON_REVIEW_KINDS = frozenset({"season_unresolved",
                                 "season_pack_span_unresolved"})

#: Parenthetical 4-digit years, e.g. "Blind Waters (2024)".
_PAREN_YEAR_RE = re.compile(r"\(\s*(?:19|20)\d{2}\s*\)")
#: Any run of non-word characters (punctuation, spacing).
_NONWORD_RE = re.compile(r"[^\w]+")


def _norm_title_group(title):
    """Title key for the suspect-explained group scope.

    ``_norm_title`` (strip+casefold) is the fold's exact-title key,
    but the year_conflict sibling is often a punctuation variant of
    the same film — "Air Force Elite: Thunderbirds" vs "Air Force
    Elite Thunderbirds", "Bhuj: The Pride of India" vs "Bhuj - The
    Pride of India", "Blind Waters" vs "Blind Waters (2024)", "Dog"
    vs ".dog" — and the exact key lands it outside the group, so the
    guard blocks a fold the identity review already proved (2026-12-08
    validation §2: 59 pairs). Punctuation and parenthetical years
    are filing noise, not identity: drop the parenthetical year,
    fold every non-word run to one space, collapse whitespace.
    Used ONLY for the group scope (``_title_group_ids`` and the
    misfile planner's suspect check); the fold's exact-title
    grouping (``_norm_title``) is unchanged.
    """
    text = (title or "").strip().casefold()
    text = _PAREN_YEAR_RE.sub(" ", text)
    text = _NONWORD_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()


def _title_group_ids(conn, title):
    """Ids of every work sharing a normalized title (the year_conflict
    review's own scope: the projector raises it within one base).

    The scope is the group-normalized title (``_norm_title_group``),
    not the exact title: a year_conflict sibling spelled with
    different punctuation or a parenthetical year is the same film,
    and must count as in-group.
    """
    norm = _norm_title_group(title)
    return {row[0] for row in conn.execute("SELECT id, title FROM cat_works")
            if _norm_title_group(row[1]) == norm}


def _sibling_folded_into_same_title(conn, sibling, detail, member_norm):
    """True when the journal proves a vanished sibling was folded
    into a same-title work (Class 1, dedup-fold-227 plan §3).

    The sibling no longer exists in ``cat_works`` and the journal
    carries a row with ``merged_id == sibling``. Two guards keep a
    stale journal row from explaining a live review:

    * ids are reassigned on rebuild, so when the review carries the
      sibling's work_key it must equal the journal row's
      ``merged_work_key`` — a bare id match can be a different work
      that reused the id;
    * the journal records the fold survivor's title at fold time; it
      must group-normalize to the member's own title, so a fold into
      a different-titled work does not explain the review.
    """
    if conn.execute(
            "SELECT 1 FROM cat_works WHERE id = ?",
            (sibling,)).fetchone() is not None:
        return False
    if "dedup_fold_journal" not in _tables(conn):
        return False
    row = conn.execute(
        "SELECT merged_work_key, title FROM dedup_fold_journal"
        " WHERE merged_id = ?",
        (sibling,)).fetchone()
    if row is None:
        return False
    review_key = detail.get("sibling_work_key")
    if review_key and str(review_key) != (row[0] or ""):
        return False
    return _norm_title_group(row[1]) == member_norm


def _suspect_explained(conn, work_id, group_ids):
    """True when a work's identity_suspect flag is explained by the fold itself.

    The year_conflict review is the split's own symptom: the projector
    raises it exactly because two same-title works sit within 2 years
    of each other. A member whose ONLY unresolved reviews are
    year_conflict rows against a sibling in the same title group is
    not an open identity question — folding IS the resolution. Any
    other identity-relevant unresolved kind (external_id_conflict,
    or a year_conflict against a work outside the title group)
    keeps the guard up.

    Season-structure reviews (``season_unresolved``,
    ``season_pack_span_unresolved``) are NOT identity evidence —
    they describe episode spans, not whether twins are the same
    title — so they never block, even alone (a season-only flag is
    explained: there is no identity question to answer).

    Folded-away sibling (Class 1, dedup-fold-227 plan §3): a
    year_conflict sibling that no longer exists in ``cat_works``
    because an earlier fold already absorbed it into a same-title
    work — the journal proves the fold — is also explained: the
    review refers to a work that no longer exists separately. A
    sibling that merely vanished, or folded into a different-titled
    work, still blocks.
    """
    for kind, detail in _unresolved_reviews(conn, work_id):
        if kind in SEASON_REVIEW_KINDS:
            continue
        if kind != "year_conflict":
            return False
        try:
            sibling = int(detail.get("sibling_work_id"))
        except (TypeError, ValueError):
            return False
        if sibling not in group_ids:
            member_title = conn.execute(
                "SELECT title FROM cat_works WHERE id = ?",
                (work_id,)).fetchone()
            if member_title is None:
                return False
            if not _sibling_folded_into_same_title(
                    conn, sibling, detail,
                    _norm_title_group(member_title[0])):
                return False
    return True


def plan_misfile_folds(conn, *, year_gap=MISFILE_YEAR_GAP):
    """Misfile-fold pairs: an id-keyed survivor + same-title members.

    The classic rule groups by title+year and refuses any suspect
    member, so it can never fold the T3 shape: one canonical
    ``imdb:``/``tmdb:`` work, a same-year ``movie:`` twin, and a twin
    filed under the wrong year (a post whose year came from its scrape
    date, not the film — the 2026 row's own origin URL says 2024).

    A member folds only when ALL of these hold:
    - same normalized title as the survivor, same work_type, same
      is_18_plus;
    - no conflicting external id (blank, or the survivor's own);
    - year within ``year_gap`` of the survivor's;
    - positive evidence: a shared language/industry token, a shared
      external id, or — when the years differ — the member's releases
      naming the survivor's year and never the member's own year (the
      discriminator against a genuine remake filed under its own year);
    - a suspect flag explained by the fold itself (see
      ``_suspect_explained``).

    Returns (pairs, held): pairs is [(survivor, member, MISFILE_RULE),
    ...]; held counts the members each refusal reason held back.
    """
    rows = conn.execute(
        "SELECT id, work_key, title, year, work_type, languages,"
        " industry, imdb_id, tmdb_id, is_18_plus, identity_suspect,"
        " release_count, site_count FROM cat_works").fetchall()
    cols = ("id", "work_key", "title", "year", "work_type", "languages",
            "industry", "imdb_id", "tmdb_id", "is_18_plus",
            "identity_suspect", "release_count", "site_count")
    works = [dict(zip(cols, row)) for row in rows]
    by_title = defaultdict(list)
    for work in works:
        by_title[_norm_title(work["title"])].append(work)
    # The suspect check's scope is the group-normalized title, not
    # the exact bucket: a year_conflict sibling spelled with
    # different punctuation or a parenthetical year is the same film
    # and must not block the pair (same scope as
    # ``_title_group_ids`` in the validator). The buckets stay
    # exact-title — no new pairs are proposed, only the guard
    # relaxes.
    by_norm_group = defaultdict(set)
    for work in works:
        by_norm_group[_norm_title_group(work["title"])].add(work["id"])
    pairs = []
    held = Counter()
    for title, group in sorted(by_title.items()):
        if len(group) < 2:
            continue
        keyed = [w for w in group
                 if _norm_ext_id(w["imdb_id"]) or _norm_ext_id(w["tmdb_id"])]
        if not keyed:
            held["no-id-survivor"] += len(group)
            continue
        # The richest id-carrying work is the survivor; a keyed twin
        # whose own id conflicts is refused per member below ("imdb" /
        # "tmdb") — it must not veto the group's other twins.
        survivor = sorted(
            keyed,
            key=lambda w: (-(w["release_count"] or 0),
                           -(w["site_count"] or 0), w["id"]))[0]
        survivor_ev = _evidence_from_work_row(survivor)
        candidates = []
        for member in group:
            if member["id"] == survivor["id"]:
                continue
            reason = None
            member_ev = _evidence_from_work_row(member)
            if (member_ev.work_type or "") != (survivor_ev.work_type or ""):
                reason = "type"
            elif (member_ev.imdb_id and survivor_ev.imdb_id
                    and member_ev.imdb_id != survivor_ev.imdb_id):
                reason = "imdb"
            elif (member_ev.tmdb_id and survivor_ev.tmdb_id
                    and member_ev.tmdb_id != survivor_ev.tmdb_id):
                reason = "tmdb"
            elif bool(member_ev.is_18_plus) != bool(survivor_ev.is_18_plus):
                reason = "flag"
            elif (member["year"] is None or survivor["year"] is None
                    or abs(member["year"] - survivor["year"]) > year_gap):
                reason = "year"
            else:
                positive = _misfile_positive(survivor_ev, member_ev)
                years_differ = member["year"] != survivor["year"]
                year_evidence = False
                if years_differ:
                    rel_years = _release_years(conn, member["id"])
                    year_evidence = (survivor["year"] in rel_years
                                     and member["year"] not in rel_years)
                if not positive and not year_evidence:
                    reason = "tied"
                elif years_differ and not year_evidence:
                    reason = "year-evidence"
            if reason is not None:
                held[reason] += 1
            else:
                candidates.append(member)
        group_ids = by_norm_group[_norm_title_group(title)]
        for member in candidates:
            explained = True
            for work_id in (survivor["id"], member["id"]):
                work = next(w for w in group if w["id"] == work_id)
                if work["identity_suspect"] and not _suspect_explained(
                        conn, work_id, group_ids):
                    explained = False
                    break
            if not explained:
                held["suspect"] += 1
            else:
                pairs.append((survivor["id"], member["id"], MISFILE_RULE))
    pairs.sort()
    return pairs, held


def _title_variant_candidate(row):
    """A ``group_work_rows`` candidate dict for a cat_works row."""
    return {
        "id": row["id"],
        "title": row["title"] or "",
        "year": row["year"],
        # work_type doubles as the dedupe's content_type: "series"
        # (and its season spellings) is the series family, everything
        # else is the movie family.
        "content_type": row["work_type"] or "",
        "release_count": row["release_count"] or 0,
        # Search items carry only prints; source_count is hardcoded
        # to 0 there too, and it only orders groups, never forms them.
        "source_count": 0,
    }


def _title_variant_pair(survivor_row, member_row):
    """True when two cat_works rows are title-variants of one film.

    The pair test IS the search dedupe's own grouping
    (``title_clean.group_work_rows``): the two rows must land in one
    group — same family, token cores where one is a subset of the
    other — AND the years must be exactly equal. The dedupe's
    <=1-year tolerance is for search display; a fold needs the same
    year, so a same-title remake a year apart never folds in.
    """
    if _title_clean is None:
        raise ValueError("title_clean is unavailable")
    if (survivor_row["year"] is None or member_row["year"] is None
            or survivor_row["year"] != member_row["year"]):
        return False
    groups = _title_clean.group_work_rows([
        _title_variant_candidate(survivor_row),
        _title_variant_candidate(member_row),
    ])
    return len(groups) == 1


def _title_variant_group_ids(conn, survivor_row):
    """Ids of every work that is a title-variant of the given row.

    The suspect-explained check's own scope: the fold's group, not
    the exact-title group (the four titles differ, so the exact-title
    scope would hold only the survivor). The check is the pair test's
    own relation written directly — same family, same year, token
    cores where one is a subset of the other — which is exactly what
    ``group_work_rows`` decides for a two-row input; the direct form
    keeps a full-catalog scan cheap (no grouping call per row).
    """
    if _title_clean is None:
        raise ValueError("title_clean is unavailable")
    s_core = set(_title_clean.work_core(survivor_row["title"] or "")
                 .split())
    s_family = _title_clean.work_family(survivor_row["work_type"] or "")
    s_year = survivor_row["year"]
    if not s_core or s_year is None:
        return {survivor_row["id"]}
    ids = set()
    for wid, title, year, work_type in conn.execute(
            "SELECT id, title, year, work_type FROM cat_works"):
        if year != s_year:
            continue
        if _title_clean.work_family(work_type or "") != s_family:
            continue
        core = set(_title_clean.work_core(title or "").split())
        if core and (core <= s_core or s_core <= core):
            ids.add(wid)
    return ids


def plan_title_variant_folds(conn):
    """Title-variant fold pairs: an id-keyed survivor + same-year
    twins whose titles are variants of one film.

    The classic and misfile planners both bucket by the exact
    normalized title, so they can never see the Doraemon 2026
    quartet. This planner buckets by the search dedupe's token core
    instead — (family, sorted significant tokens, year) — then merges
    buckets whose cores are subsets of a larger core in the same
    family and year, via a token inverted index (the same subset
    merge ``group_work_rows`` does, but over the whole catalog
    instead of one search page). A member folds only when ALL of
    these hold:
    - the survivor is id-keyed (an imdb_id or tmdb_id — the anchor;
      a bare ``movie:`` group never folds on title alone) and is the
      richest id-carrying work in the group;
    - same work_type, same is_18_plus, same year (exact);
    - no conflicting external id (blank, or the survivor's own);
    - the pair test itself (``_title_variant_pair`` — the planner's
      merge proposes, the dedupe's grouping disposes);
    - a suspect flag explained by the fold itself (see
      ``_suspect_explained``).

    One guard is group-level, not per-member: if the id-carrying
    works disagree on an external id, no survivor can be trusted, so
    the whole group is held ("id-conflict") instead of letting the
    richest twin win the anchor. An explicit ``--pairs`` fold can
    still proceed on human review; auto-discovery must not pick a
    side. (The misfile planner refuses a conflicting member
    per-member; that is safe there because the exact title is the
    anchor. Here the id IS the anchor, so a conflict voids it.)

    No shared language/industry/cast/imdb/tmdb token is required:
    the grouping itself is the evidence. Returns (pairs, held):
    pairs is [(survivor, member, TITLE_VARIANT_RULE), ...]; held
    counts the members each refusal reason held back.
    """
    if _title_clean is None:
        raise ValueError("title_clean is unavailable")
    rows = conn.execute(
        "SELECT id, work_key, title, year, work_type, languages,"
        " industry, imdb_id, tmdb_id, is_18_plus, identity_suspect,"
        " release_count, site_count FROM cat_works").fetchall()
    cols = ("id", "work_key", "title", "year", "work_type", "languages",
            "industry", "imdb_id", "tmdb_id", "is_18_plus",
            "identity_suspect", "release_count", "site_count")
    works = [dict(zip(cols, row)) for row in rows]
    buckets = defaultdict(list)
    for work in works:
        year = work["year"]
        if year is None:
            continue  # no year, no same-year claim: not a candidate
        core = tuple(_title_clean.work_core(work["title"] or "").split())
        if not core:
            continue  # no significant tokens: grouping it is a guess
        family = _title_clean.work_family(work["work_type"] or "")
        buckets[(family, core, year)].append(work)
    # Token inverted index, split by (family, year) so each list
    # stays small: token -> the cores in that family+year holding it.
    posting = defaultdict(set)
    for family, core, year in buckets:
        for token in core:
            posting[(family, year, token)].add(core)
    parent = {key: key for key in buckets}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    # Largest cores first, so a core merges into the smallest larger
    # core containing it (the dedupe's rule); a proper superset is
    # strictly larger, so it was already processed.
    for key in sorted(buckets, key=lambda k: (-len(k[1]), k)):
        family, core, year = key
        lists = [posting.get((family, year, token), set())
                 for token in core]
        lists.sort(key=len)
        cands = set(lists[0]) if lists else set()
        for other in lists[1:]:
            cands &= other
            if not cands:
                break
        supers = [c for c in cands if len(c) > len(core)]
        if not supers:
            continue
        best = min(supers, key=lambda c: (len(c) - len(core), c))
        union(key, (family, best, year))
    groups = defaultdict(list)
    for key, members in buckets.items():
        groups[find(key)].extend(members)
    pairs = []
    held = Counter()
    for group in groups.values():
        if len(group) < 2:
            continue
        keyed = [w for w in group
                 if _norm_ext_id(w["imdb_id"])
                 or _norm_ext_id(w["tmdb_id"])]
        if not keyed:
            held["no-id-survivor"] += len(group)
            continue
        # Conflicting anchors: if the id-carrying works disagree on
        # an external id, no survivor can be trusted — hold the whole
        # group (see the docstring). A keyed twin whose own id
        # conflicts is refused per member below ("imdb" / "tmdb") only
        # when the anchors agree, so it must not veto the group's
        # other twins.
        imdb_ids = {_norm_ext_id(w["imdb_id"]) for w in keyed} - {""}
        tmdb_ids = {_norm_ext_id(w["tmdb_id"]) for w in keyed} - {""}
        if len(imdb_ids) > 1 or len(tmdb_ids) > 1:
            held["id-conflict"] += len(group)
            continue
        # The richest id-carrying work is the survivor; a keyed twin
        # whose own id conflicts is refused per member below ("imdb" /
        # "tmdb") — it must not veto the group's other twins.
        survivor = sorted(
            keyed,
            key=lambda w: (-(w["release_count"] or 0),
                           -(w["site_count"] or 0), w["id"]))[0]
        survivor_ev = _evidence_from_work_row(survivor)
        candidates = []
        for member in group:
            if member["id"] == survivor["id"]:
                continue
            reason = None
            member_ev = _evidence_from_work_row(member)
            if (member_ev.work_type or "") != (survivor_ev.work_type or ""):
                reason = "type"
            elif (member_ev.imdb_id and survivor_ev.imdb_id
                    and member_ev.imdb_id != survivor_ev.imdb_id):
                reason = "imdb"
            elif (member_ev.tmdb_id and survivor_ev.tmdb_id
                    and member_ev.tmdb_id != survivor_ev.tmdb_id):
                reason = "tmdb"
            elif bool(member_ev.is_18_plus) != bool(survivor_ev.is_18_plus):
                reason = "flag"
            elif not _title_variant_pair(survivor, member):
                reason = "not-variant"
            if reason is not None:
                held[reason] += 1
            else:
                candidates.append(member)
        group_ids = {w["id"] for w in group}
        for member in candidates:
            explained = True
            for work_id in (survivor["id"], member["id"]):
                work = next(w for w in group if w["id"] == work_id)
                if work["identity_suspect"] and not _suspect_explained(
                        conn, work_id, group_ids):
                    explained = False
                    break
            if not explained:
                held["suspect"] += 1
            else:
                pairs.append((survivor["id"], member["id"],
                              TITLE_VARIANT_RULE))
    pairs.sort()
    return pairs, held


# ── apply ───────────────────────────────────────────────────────────────────

#: Metadata fields filled on the survivor from its merged members,
#: richest first, blank-only (never overwriting a non-blank value).
_FILL_FIELDS = ("original_title", "synopsis", "genres", "languages",
                "country", "industry", "imdb_rating", "imdb_id", "tmdb_id",
                "tvdb_id", "runtime_minutes", "poster_url", "backdrop_urls")

#: Child tables re-pointed with a plain UPDATE (no UNIQUE key on
#: work_id can collide: releases keep their ids).
_PLAIN_REPOINT = ("cat_releases", "cat_links", "cat_entitlements",
                  "cat_review_queue")

#: Child tables re-pointed collision-safe (a member row whose unique
#: key already exists under the survivor is dropped): table ->
#: unique-key columns besides work_id.
_COLLISION_REPOINT = {
    "cat_work_aliases": ("alias", "source_site"),
    "cat_work_sites": ("page_url",),
    "cat_media_segments": ("season_number", "episode_number", "segment_type"),
}

#: work_key-keyed durable tables re-keyed to the survivor's key:
#: table -> the PRIMARY KEY columns besides work_key (from
#: catalog_v2.DDL — cat_offsets has no signature column; the key is
#: season/episode/release_label).
_KEYED_TABLES = {
    "cat_offsets": ("season_number", "episode_number", "release_label"),
    "cat_offset_votes": ("season_number", "episode_number",
                         "release_label", "offset_seconds"),
    "cat_entitlement_rules": ("release_label", "model", "region"),
    "cat_review_resolutions": ("kind", "signature"),
}

#: Tables the fold may touch; a missing one (older catalogs predate
#: cat_media_segments) is skipped, never created.
_KNOWN_TABLES = (
    ("cat_works",) + _PLAIN_REPOINT + tuple(_COLLISION_REPOINT)
    + ("cat_seasons", "cat_episodes", "cat_parts", "cat_release_episodes",
       "shared_warm_demand", "cat_work_languages", "cat_id_map")
    + tuple(_KEYED_TABLES)
)


def _tables(conn):
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}


def _columns(conn, table):
    return {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}


def _norm_title(title):
    return (title or "").strip().casefold()


def _validate_pairs(conn, pairs):
    """Raise on the first pair the current data contradicts.

    A stale plan must not apply: the title+year must still match
    exactly, the types must still agree, the flags must still agree,
    and neither member may have become identity-suspect.
    """
    for survivor_id, member_id, rule in pairs:
        rows = conn.execute(
            "SELECT id, title, year, work_type, is_18_plus,"
            " identity_suspect FROM cat_works WHERE id IN (?, ?)",
            (survivor_id, member_id)).fetchall()
        by_id = {r[0]: r for r in rows}
        if survivor_id not in by_id or member_id not in by_id:
            raise ValueError(
                "fold pair (%d -> %d): work row missing"
                % (member_id, survivor_id))
        s, m = by_id[survivor_id], by_id[member_id]
        if _norm_title(s[1]) != _norm_title(m[1]) or s[2] != m[2]:
            raise ValueError(
                "fold pair (%d -> %d): title+year no longer match"
                % (member_id, survivor_id))
        if (s[3] or "") != (m[3] or ""):
            raise ValueError(
                "fold pair (%d -> %d): work_type no longer matches"
                % (member_id, survivor_id))
        if bool(s[4]) != bool(m[4]):
            raise ValueError(
                "fold pair (%d -> %d): is_18_plus no longer agrees"
                % (member_id, survivor_id))
        if s[5] or m[5]:
            raise ValueError(
                "fold pair (%d -> %d): member is now identity_suspect"
                % (member_id, survivor_id))


def _validate_misfile_pairs(conn, pairs, *, year_gap=MISFILE_YEAR_GAP):
    """Gate-time re-validation of misfile pairs against current data.

    Same checks as the planner, re-run on the staging copy at apply
    time: a stale plan must not apply. The classic validator's exact
    title+year match is replaced by the misfile rule — same normalized
    title, year within ``year_gap``, release-year evidence when the
    years differ, and a suspect flag explained by the fold itself.
    """
    for survivor_id, member_id, rule in pairs:
        rows = conn.execute(
            "SELECT id, title, year, work_type, is_18_plus,"
            " identity_suspect, imdb_id, tmdb_id FROM cat_works"
            " WHERE id IN (?, ?)",
            (survivor_id, member_id)).fetchall()
        by_id = {r[0]: r for r in rows}
        if survivor_id not in by_id or member_id not in by_id:
            raise ValueError(
                "misfile pair (%d -> %d): work row missing"
                % (member_id, survivor_id))
        s, m = by_id[survivor_id], by_id[member_id]
        if _norm_title(s[1]) != _norm_title(m[1]):
            raise ValueError(
                "misfile pair (%d -> %d): titles no longer match"
                % (member_id, survivor_id))
        if (s[3] or "") != (m[3] or ""):
            raise ValueError(
                "misfile pair (%d -> %d): work_type no longer matches"
                % (member_id, survivor_id))
        if bool(s[4]) != bool(m[4]):
            raise ValueError(
                "misfile pair (%d -> %d): is_18_plus no longer agrees"
                % (member_id, survivor_id))
        s_imdb, m_imdb = _norm_ext_id(s[6]), _norm_ext_id(m[6])
        s_tmdb, m_tmdb = _norm_ext_id(s[7]), _norm_ext_id(m[7])
        if s_imdb and m_imdb and s_imdb != m_imdb:
            raise ValueError(
                "misfile pair (%d -> %d): conflicting imdb_id"
                % (member_id, survivor_id))
        if s_tmdb and m_tmdb and s_tmdb != m_tmdb:
            raise ValueError(
                "misfile pair (%d -> %d): conflicting tmdb_id"
                % (member_id, survivor_id))
        if not s_imdb and not s_tmdb:
            raise ValueError(
                "misfile pair (%d -> %d): survivor has no external id"
                % (member_id, survivor_id))
        if (s[2] is None or m[2] is None
                or abs(s[2] - m[2]) > year_gap):
            raise ValueError(
                "misfile pair (%d -> %d): year gap exceeds %d"
                % (member_id, survivor_id, year_gap))
        if s[2] != m[2]:
            rel_years = _release_years(conn, member_id)
            if s[2] not in rel_years or m[2] in rel_years:
                raise ValueError(
                    "misfile pair (%d -> %d): member releases do not name"
                    " the survivor year %d" % (member_id, survivor_id, s[2]))
        if s[5] or m[5]:
            group_ids = _title_group_ids(conn, s[1])
            for wid in (survivor_id, member_id):
                if not _suspect_explained(conn, wid, group_ids):
                    raise ValueError(
                        "misfile pair (%d -> %d): identity_suspect on %d"
                        " is not explained by this fold"
                        % (member_id, survivor_id, wid))


def _validate_title_variant_pairs(conn, pairs):
    """Gate-time re-validation of title-variant pairs against current
    data.

    Same checks as the planner, re-run on the staging copy at apply
    time: a stale plan must not apply. The exact title+year match of
    the classic validator is replaced by the title-variant rule —
    same family, token cores where one is a subset of the other
    (``_title_variant_pair``, the search dedupe's own grouping),
    exactly the same year, same work_type and is_18_plus, no
    conflicting external id, an id-keyed survivor, and a suspect flag
    explained by the fold itself.
    """
    for survivor_id, member_id, rule in pairs:
        rows = conn.execute(
            "SELECT id, title, year, work_type, is_18_plus,"
            " identity_suspect, imdb_id, tmdb_id, release_count,"
            " site_count FROM cat_works WHERE id IN (?, ?)",
            (survivor_id, member_id)).fetchall()
        by_id = {r[0]: r for r in rows}
        if survivor_id not in by_id or member_id not in by_id:
            raise ValueError(
                "title-variant pair (%d -> %d): work row missing"
                % (member_id, survivor_id))
        s, m = by_id[survivor_id], by_id[member_id]
        cols = ("id", "title", "year", "work_type", "is_18_plus",
                "identity_suspect", "imdb_id", "tmdb_id", "release_count",
                "site_count")
        s_row, m_row = dict(zip(cols, s)), dict(zip(cols, m))
        if (s_row["work_type"] or "") != (m_row["work_type"] or ""):
            raise ValueError(
                "title-variant pair (%d -> %d): work_type no longer"
                " matches" % (member_id, survivor_id))
        if bool(s_row["is_18_plus"]) != bool(m_row["is_18_plus"]):
            raise ValueError(
                "title-variant pair (%d -> %d): is_18_plus no longer"
                " agrees" % (member_id, survivor_id))
        s_imdb, m_imdb = (_norm_ext_id(s_row["imdb_id"]),
                          _norm_ext_id(m_row["imdb_id"]))
        s_tmdb, m_tmdb = (_norm_ext_id(s_row["tmdb_id"]),
                          _norm_ext_id(m_row["tmdb_id"]))
        if s_imdb and m_imdb and s_imdb != m_imdb:
            raise ValueError(
                "title-variant pair (%d -> %d): conflicting imdb_id"
                % (member_id, survivor_id))
        if s_tmdb and m_tmdb and s_tmdb != m_tmdb:
            raise ValueError(
                "title-variant pair (%d -> %d): conflicting tmdb_id"
                % (member_id, survivor_id))
        if not s_imdb and not s_tmdb:
            raise ValueError(
                "title-variant pair (%d -> %d): survivor has no"
                " external id" % (member_id, survivor_id))
        if (s_row["year"] is None or m_row["year"] is None
                or s_row["year"] != m_row["year"]):
            raise ValueError(
                "title-variant pair (%d -> %d): years no longer match"
                % (member_id, survivor_id))
        if not _title_variant_pair(s_row, m_row):
            raise ValueError(
                "title-variant pair (%d -> %d): titles are no longer"
                " variants" % (member_id, survivor_id))
        if s_row["identity_suspect"] or m_row["identity_suspect"]:
            group_ids = _title_variant_group_ids(conn, s_row)
            for wid in (survivor_id, member_id):
                if not _suspect_explained(conn, wid, group_ids):
                    raise ValueError(
                        "title-variant pair (%d -> %d): identity_suspect"
                        " on %d is not explained by this fold"
                        % (member_id, survivor_id, wid))


def validate_pairs(conn, pairs):
    """Validate a mixed pair list: classic pairs by ``_validate_pairs``,
    misfile-rule pairs by ``_validate_misfile_pairs``, title-variant
    pairs by ``_validate_title_variant_pairs``."""
    classic = [(s, m, r) for s, m, r in pairs
               if r not in (MISFILE_RULE, TITLE_VARIANT_RULE)]
    misfile = [(s, m, r) for s, m, r in pairs if r == MISFILE_RULE]
    variant = [(s, m, r) for s, m, r in pairs if r == TITLE_VARIANT_RULE]
    _validate_pairs(conn, classic)
    _validate_misfile_pairs(conn, misfile)
    _validate_title_variant_pairs(conn, variant)


def _dict_rows(conn, sql, params=()):
    """SELECT results as a list of {column: value} dicts."""
    cur = conn.execute(sql, params)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]


def _snapshot_member_rows(conn, member_ids):
    """Pre-images of every member-scoped row the fold may move or drop.

    ``{table: {rowid: row-dict}}`` for the member rows of ``cat_works``
    and every child table the fold touches. Taken before any mutation;
    ``_write_rollback_csv`` diffs it against the post-fold state.
    (rowid is selected ``AS _rowid``: SQLite reports a bare rowid as
    the INTEGER PRIMARY KEY column name, which would collapse the
    dict key.)
    """
    present = _tables(conn)
    snapshot = {}
    if not member_ids:
        return snapshot
    ids = tuple(sorted(member_ids))
    ph = ",".join("?" * len(ids))
    for table in _KNOWN_TABLES:
        if table not in present:
            continue
        cols = _columns(conn, table)
        try:
            if table == "cat_works":
                rows = _dict_rows(
                    conn,
                    "SELECT rowid AS _rowid, * FROM cat_works WHERE id IN (%s)" % ph,
                    ids)
            elif "work_id" in cols:
                rows = _dict_rows(
                    conn,
                    "SELECT rowid AS _rowid, * FROM %s WHERE work_id IN (%s)"
                    % (table, ph), ids)
            elif table in _KEYED_TABLES:
                keys = [r["work_key"] for r in _dict_rows(
                    conn,
                    "SELECT work_key FROM cat_works WHERE id IN (%s)" % ph,
                    ids)]
                if not keys:
                    continue
                kph = ",".join("?" * len(keys))
                rows = _dict_rows(
                    conn,
                    "SELECT rowid AS _rowid, * FROM %s WHERE work_key IN (%s)"
                    % (table, kph), tuple(keys))
            elif table == "cat_id_map":
                rows = _dict_rows(
                    conn,
                    "SELECT rowid AS _rowid, * FROM cat_id_map WHERE kind = 'work'"
                    " AND old_id IN (%s)" % ph, ids)
            elif table == "cat_release_episodes":
                # No work_id of its own: scoped by the member works'
                # episodes, which the season merge re-points/drops.
                rows = _dict_rows(
                    conn,
                    "SELECT rowid AS _rowid, * FROM cat_release_episodes"
                    " WHERE episode_id IN (SELECT id FROM cat_episodes"
                    " WHERE work_id IN (%s))" % ph, ids)
            else:
                continue
        except sqlite3.Error:
            continue
        if rows:
            snapshot[table] = {row["_rowid"]: row for row in rows}
    return snapshot


def _write_rollback_csv(path, conn, snapshot, member_ids, folded_at):
    """Diff a pre-fold snapshot against the post-fold state into a CSV.

    One row per affected row: ``delete_work`` (the member cat_works
    row, payload = the full pre-image so it can be re-inserted),
    ``repoint`` (child row moved to the survivor), ``drop`` (child row
    the fold deleted as a collision/merge duplicate — including warm
    demand rows, whose presses were summed into the survivor's row —
    payload = full pre-image), ``journal`` (the new
    dedup_fold_journal row), ``resolve_review`` (a year_conflict review
    the fold mooted and stamped resolved). The gate backup remains the
    authoritative rollback; this CSV is the row-level audit trail that
    names exactly what moved.
    """
    import csv

    def _ref(row):
        for key in ("work_id", "work_key", "episode_id"):
            if key in row:
                return row[key]
        return ""

    out_rows = []
    present = _tables(conn)
    for table, before in sorted(snapshot.items()):
        after = {}
        if table in present and before:
            try:
                after = {row["_rowid"]: row for row in _dict_rows(
                    conn,
                    "SELECT rowid AS _rowid, * FROM %s WHERE rowid IN (%s)"
                    % (table, ",".join("?" * len(before))),
                    tuple(sorted(before)))}
            except sqlite3.Error:
                after = {}
        for rowid, pre in sorted(before.items()):
            post = after.get(rowid)
            if table == "cat_works":
                out_rows.append((table, rowid, "delete_work", pre.get("id"),
                                 "", json.dumps(pre, default=str)))
            elif post is None:
                out_rows.append((table, rowid, "drop", _ref(pre), "",
                                 json.dumps(pre, default=str)))
            elif post != pre:
                out_rows.append((table, rowid, "repoint", _ref(pre),
                                 _ref(post), ""))
    journal_rows = []
    if "dedup_fold_journal" in present and member_ids:
        ph = ",".join("?" * len(member_ids))
        journal_rows = _dict_rows(
            conn,
            "SELECT * FROM dedup_fold_journal WHERE merged_id IN (%s)"
            % ph, tuple(sorted(member_ids)))
        for row in journal_rows:
            out_rows.append(("dedup_fold_journal", row["merged_id"],
                             "journal", row["merged_id"],
                             row["survivor_id"],
                             json.dumps(row, default=str)))
    if "cat_id_map" in present and member_ids:
        ph = ",".join("?" * len(member_ids))
        seen = set(snapshot.get("cat_id_map", {}))
        for row in _dict_rows(
                conn,
                "SELECT rowid AS _rowid, * FROM cat_id_map WHERE kind = 'work'"
                " AND old_id IN (%s)" % ph, tuple(sorted(member_ids))):
            if row["_rowid"] in seen:
                continue
            out_rows.append(("cat_id_map", row["_rowid"], "repoint",
                             row["old_id"], row["new_id"],
                             json.dumps(row, default=str)))
    if "cat_review_queue" in present and journal_rows:
        survivors = sorted({r["survivor_id"] for r in journal_rows})
        ph = ",".join("?" * len(survivors))
        for row in _dict_rows(
                conn,
                "SELECT rowid AS _rowid, * FROM cat_review_queue"
                " WHERE kind = 'year_conflict' AND resolved_at = ?"
                " AND work_id IN (%s)" % ph,
                (folded_at,) + tuple(survivors)):
            out_rows.append(("cat_review_queue", row["_rowid"],
                             "resolve_review", row["work_id"],
                             row["work_id"],
                             json.dumps(row, default=str)))
    out_rows.sort(key=lambda r: (r[0], r[1]))
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(("table", "row_id", "action", "old_work_id",
                         "new_work_id", "payload_json"))
        writer.writerows(out_rows)
    return len(out_rows)


def _resolve_folded_year_conflicts(conn, to_apply, folded_at):
    """Stamp resolved the year_conflict reviews the fold moots.

    The re-pointed queue rows name the survivor now; the condition
    they record (two same-title works within 2 years) no longer exists
    once the member is gone — leaving them open would re-flag the
    survivor identity_suspect in the roll-up below. Only reviews whose
    sibling is a folded member are resolved; a review against a third
    work stays open.
    """
    if "cat_review_queue" not in _tables(conn):
        return
    member_ids = set(to_apply)
    for row in _dict_rows(
            conn,
            "SELECT id, detail FROM cat_review_queue"
            " WHERE kind = 'year_conflict' AND resolved_at IS NULL"
            " AND work_id IN (SELECT survivor_id FROM _fold_pairs)"):
        try:
            parsed = json.loads(row["detail"] or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(parsed, dict):
            continue
        try:
            sibling = int(parsed.get("sibling_work_id"))
        except (TypeError, ValueError):
            continue
        if sibling in member_ids:
            conn.execute(
                "UPDATE cat_review_queue SET resolved_at = ? WHERE id = ?",
                (folded_at, row["id"]))


def _journal(conn, pairs, folded_at):
    """Insert journal rows for pairs not yet applied; return the map.

    The caller has already partitioned out pairs whose merged member
    is journaled (a re-run skips those); every pair here is new, and
    both works must still exist (checked by ``_validate_pairs``).

    INSERT OR REPLACE: the journal is PRIMARY KEY (merged_id) and
    work ids are reassigned on rebuild, so a stale row can still
    carry this merged_id for a DIFFERENT work (its merged_work_key
    differs — the partition already proved that). The stale row is
    superseded by this fold's row; the gate backup preserves the
    pre-fold journal, so the old fold's audit record is not lost.
    """
    conn.execute(FOLD_JOURNAL_DDL)
    to_apply = {}
    for survivor_id, member_id, rule in pairs:
        s = conn.execute(
            "SELECT work_key, title, year FROM cat_works WHERE id = ?",
            (survivor_id,)).fetchone()
        m = conn.execute(
            "SELECT work_key, title, year FROM cat_works WHERE id = ?",
            (member_id,)).fetchone()
        if s is None or m is None:
            raise ValueError(
                "fold pair (%d -> %d): work row missing"
                % (member_id, survivor_id))
        conn.execute(
            "INSERT OR REPLACE INTO dedup_fold_journal (survivor_id,"
            " merged_id, survivor_work_key, merged_work_key, title,"
            " year, rule, folded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (survivor_id, member_id, s[0], m[0], s[1], s[2], rule,
             folded_at))
        to_apply[member_id] = survivor_id
    return to_apply


def _repoint_plain(conn, present, to_apply):
    for table in _PLAIN_REPOINT:
        if table not in present:
            continue
        conn.execute(
            "UPDATE %s SET work_id = (" % table
            + "SELECT survivor_id FROM _fold_pairs"
            " WHERE member_id = %s.work_id) " % table
            + "WHERE work_id IN (SELECT member_id FROM _fold_pairs)")


def _repoint_collision_safe(conn, present, to_apply):
    for table, key_cols in _COLLISION_REPOINT.items():
        if table not in present:
            continue
        key_sql = " AND ".join(
            "s.%s IS t.%s" % (c, c) for c in key_cols)
        # Drop member rows whose key the survivor already has.
        conn.execute(
            "DELETE FROM %(table)s AS t WHERE EXISTS ("
            "SELECT 1 FROM _fold_pairs p WHERE p.member_id = t.work_id"
            " AND EXISTS (SELECT 1 FROM %(table)s s"
            " WHERE s.work_id = p.survivor_id AND %(key_sql)s))"
            % {"table": table, "key_sql": key_sql})
        # Drop member rows whose key another member folding into the
        # same survivor already has (keep the lowest rowid); without
        # this the UPDATE below would violate the UNIQUE key.
        conn.execute(
            "DELETE FROM %(table)s AS t WHERE EXISTS ("
            "SELECT 1 FROM _fold_pairs p WHERE p.member_id = t.work_id"
            " AND EXISTS (SELECT 1 FROM %(table)s s"
            " JOIN _fold_pairs p2 ON p2.member_id = s.work_id"
            " AND p2.survivor_id = p.survivor_id"
            " WHERE %(key_sql)s AND s.rowid < t.rowid))"
            % {"table": table, "key_sql": key_sql})
        conn.execute(
            "UPDATE %(table)s SET work_id = ("
            "SELECT survivor_id FROM _fold_pairs"
            " WHERE member_id = %(table)s.work_id) "
            "WHERE work_id IN (SELECT member_id FROM _fold_pairs)"
            % {"table": table})


def _merge_seasons_episodes(conn, present, to_apply):
    """Merge seasons/episodes by number into the survivor.

    Canonical target per (survivor, number, season_type): the
    survivor's own season if it has one, else the lowest-id member
    season with that key. Episodes merge by number inside the target
    season; a release that already points at the kept episode keeps
    its row, the duplicate episode's row is dropped.
    """
    if "cat_seasons" not in present:
        return
    conn.execute(
        "CREATE TEMP TABLE _fold_season_map AS "
        "SELECT s.id AS old_season_id, "
        "COALESCE(surv.id, first_member.id) AS new_season_id "
        "FROM cat_seasons s "
        "JOIN _fold_pairs p ON p.member_id = s.work_id "
        "LEFT JOIN cat_seasons surv ON surv.work_id = p.survivor_id "
        " AND surv.number = s.number AND surv.season_type = s.season_type "
        "LEFT JOIN (SELECT p2.survivor_id, s2.number, s2.season_type,"
        " MIN(s2.id) AS id FROM cat_seasons s2 "
        " JOIN _fold_pairs p2 ON p2.member_id = s2.work_id "
        " GROUP BY p2.survivor_id, s2.number, s2.season_type) first_member "
        " ON first_member.survivor_id = p.survivor_id "
        " AND first_member.number = s.number "
        " AND first_member.season_type = s.season_type "
        "WHERE surv.id IS NOT NULL OR first_member.id <> s.id")
    if "cat_episodes" in present:
        conn.execute(
            "CREATE TEMP TABLE _fold_episode_map AS "
            "SELECT e.id AS old_episode_id, e2.id AS new_episode_id "
            "FROM cat_episodes e "
            "JOIN _fold_season_map m ON m.old_season_id = e.season_id "
            "JOIN cat_episodes e2 ON e2.season_id = m.new_season_id "
            " AND e2.number = e.number")
        if "cat_release_episodes" in present:
            conn.execute(
                "DELETE FROM cat_release_episodes WHERE episode_id IN ("
                "SELECT old_episode_id FROM _fold_episode_map) "
                "AND EXISTS (SELECT 1 FROM cat_release_episodes r2 "
                "WHERE r2.release_id = cat_release_episodes.release_id "
                "AND r2.episode_id = (SELECT new_episode_id "
                "FROM _fold_episode_map "
                "WHERE old_episode_id = cat_release_episodes.episode_id))")
            conn.execute(
                "UPDATE cat_release_episodes SET episode_id = ("
                "SELECT new_episode_id FROM _fold_episode_map "
                "WHERE old_episode_id = cat_release_episodes.episode_id) "
                "WHERE episode_id IN ("
                "SELECT old_episode_id FROM _fold_episode_map)")
        conn.execute(
            "DELETE FROM cat_episodes WHERE id IN ("
            "SELECT old_episode_id FROM _fold_episode_map)")
        conn.execute(
            "UPDATE cat_episodes SET season_id = ("
            "SELECT new_season_id FROM _fold_season_map "
            "WHERE old_season_id = cat_episodes.season_id) "
            "WHERE season_id IN (SELECT old_season_id FROM _fold_season_map)")
        # Episodes also carry work_id (the rollup counts them by it),
        # and the season re-point above does not touch it.
        conn.execute(
            "UPDATE cat_episodes SET work_id = ("
            "SELECT survivor_id FROM _fold_pairs "
            "WHERE member_id = cat_episodes.work_id) "
            "WHERE work_id IN (SELECT member_id FROM _fold_pairs)")
        conn.execute("DROP TABLE _fold_episode_map")
    conn.execute(
        "DELETE FROM cat_seasons WHERE id IN ("
        "SELECT old_season_id FROM _fold_season_map)")
    conn.execute(
        "UPDATE cat_seasons SET work_id = ("
        "SELECT survivor_id FROM _fold_pairs "
        "WHERE member_id = cat_seasons.work_id) "
        "WHERE work_id IN (SELECT member_id FROM _fold_pairs)")
    conn.execute("DROP TABLE _fold_season_map")


def _merge_parts(conn, present, to_apply):
    if "cat_parts" not in present:
        return
    conn.execute(
        "DELETE FROM cat_parts AS t WHERE EXISTS ("
        "SELECT 1 FROM _fold_pairs p WHERE p.member_id = t.work_id "
        "AND EXISTS (SELECT 1 FROM cat_parts s "
        "WHERE s.work_id = p.survivor_id AND s.number = t.number))")
    conn.execute(
        "DELETE FROM cat_parts AS t WHERE EXISTS ("
        "SELECT 1 FROM _fold_pairs p WHERE p.member_id = t.work_id "
        "AND EXISTS (SELECT 1 FROM cat_parts s "
        "JOIN _fold_pairs p2 ON p2.member_id = s.work_id "
        "AND p2.survivor_id = p.survivor_id "
        "WHERE s.number = t.number AND s.id < t.id))")
    conn.execute(
        "UPDATE cat_parts SET work_id = ("
        "SELECT survivor_id FROM _fold_pairs "
        "WHERE member_id = cat_parts.work_id) "
        "WHERE work_id IN (SELECT member_id FROM _fold_pairs)")


def _merge_warm_demand(conn, present, to_apply):
    if "shared_warm_demand" not in present:
        return
    # UPDATE first: add the members' presses to the survivor rows
    # that already exist. Only then INSERT the (day, hour, band)
    # combos the survivor lacks — the other order double-counts,
    # because the UPDATE would add the member presses to the row the
    # INSERT had just created from those same presses.
    conn.execute(
        "UPDATE shared_warm_demand AS d SET cold_presses = d.cold_presses"
        " + (SELECT COALESCE(SUM(m.cold_presses), 0)"
        " FROM shared_warm_demand m JOIN _fold_pairs p"
        " ON p.member_id = m.work_id"
        " WHERE m.day = d.day AND m.hour = d.hour AND m.band = d.band"
        " AND p.survivor_id = d.work_id)"
        " WHERE EXISTS (SELECT 1 FROM shared_warm_demand m"
        " JOIN _fold_pairs p ON p.member_id = m.work_id"
        " WHERE m.day = d.day AND m.hour = d.hour AND m.band = d.band"
        " AND p.survivor_id = d.work_id)")
    conn.execute(
        "INSERT OR IGNORE INTO shared_warm_demand"
        " (day, hour, work_id, band, cold_presses) "
        "SELECT d.day, d.hour, p.survivor_id, d.band, d.cold_presses "
        "FROM shared_warm_demand d "
        "JOIN _fold_pairs p ON p.member_id = d.work_id")
    conn.execute(
        "DELETE FROM shared_warm_demand "
        "WHERE work_id IN (SELECT member_id FROM _fold_pairs)")


def _rekey_work_key_tables(conn, present, to_apply):
    """Re-key the work_key-keyed durable tables to the survivor's key.

    A member row whose key already exists under the survivor's key is
    dropped (the survivor's row wins); the rest are re-keyed. All four
    tables are empty in the live catalog today — this is defensive,
    and covered by tests so it stays correct if they ever fill.
    """
    for table, key_cols in _KEYED_TABLES.items():
        if table not in present:
            continue
        key_sql = " AND ".join(
            "s.%s IS t.%s" % (c, c) for c in key_cols)
        conn.execute(
            "DELETE FROM %(table)s AS t WHERE EXISTS ("
            "SELECT 1 FROM _fold_pairs p "
            "JOIN cat_works mw ON mw.id = p.member_id "
            "JOIN cat_works sw ON sw.id = p.survivor_id "
            "WHERE t.work_key = mw.work_key "
            "AND EXISTS (SELECT 1 FROM %(table)s s "
            "WHERE s.work_key = sw.work_key AND %(key_sql)s))"
            % {"table": table, "key_sql": key_sql})
        conn.execute(
            "UPDATE %(table)s SET work_key = ("
            "SELECT sw.work_key FROM _fold_pairs p "
            "JOIN cat_works mw ON mw.id = p.member_id "
            "JOIN cat_works sw ON sw.id = p.survivor_id "
            "WHERE mw.work_key = %(table)s.work_key) "
            "WHERE work_key IN (SELECT mw.work_key FROM _fold_pairs p "
            "JOIN cat_works mw ON mw.id = p.member_id)"
            % {"table": table})


def _fill_and_rollup(conn, present, survivors, members_by_survivor,
                     folded_at):
    """Fill survivor blanks from members, then recompute roll-ups."""
    for survivor_id in survivors:
        members = members_by_survivor[survivor_id]
        ranked = sorted(
            members,
            key=lambda r: (-r["release_count"], -r["site_count"], r["id"]))
        survivor = conn.execute(
            "SELECT * FROM cat_works WHERE id = ?", (survivor_id,)).fetchone()
        cols = [d[0] for d in conn.execute(
            "SELECT * FROM cat_works WHERE 1 = 0").description]
        row = dict(zip(cols, survivor))
        updates = {}
        for field in _FILL_FIELDS:
            if field not in cols:
                continue
            if row.get(field) not in (None, "", "Unknown"):
                continue
            for m in ranked:
                value = m.get(field)
                if value not in (None, "", "Unknown"):
                    updates[field] = value
                    break
        if row.get("is_animated") in (None, 0):
            for m in ranked:
                if m.get("is_animated"):
                    updates["is_animated"] = 1
                    break
        if updates:
            sets = ", ".join("%s = ?" % f for f in updates)
            conn.execute(
                "UPDATE cat_works SET %s WHERE id = ?" % sets,
                tuple(updates.values()) + (survivor_id,))
        conn.execute(
            """
            UPDATE cat_works SET
                release_count = (SELECT COUNT(*) FROM cat_releases r
                                  WHERE r.work_id = cat_works.id),
                episode_count = (SELECT COUNT(*) FROM cat_episodes e
                                  WHERE e.work_id = cat_works.id),
                site_count = (SELECT COUNT(DISTINCT s.source_site)
                               FROM cat_work_sites s
                               WHERE s.work_id = cat_works.id),
                max_resolution = (
                    SELECT r.resolution FROM cat_releases r
                     WHERE r.work_id = cat_works.id
                       AND r.resolution <> 'unknown'
                     ORDER BY r.quality_score DESC, r.print_version DESC,
                              r.id DESC LIMIT 1),
                best_quality_score = COALESCE(
                    (SELECT MAX(r.quality_score) FROM cat_releases r
                      WHERE r.work_id = cat_works.id), 0),
                available_stream = COALESCE((
                    SELECT 1 FROM cat_releases r WHERE r.work_id = cat_works.id
                     AND r.streamable_count > 0), 0),
                available_download = COALESCE((
                    SELECT 1 FROM cat_releases r WHERE r.work_id = cat_works.id
                     AND r.downloadable_count > 0), 0),
                identity_suspect = COALESCE((
                    SELECT 1 FROM cat_review_queue q
                     WHERE q.work_id = cat_works.id
                       AND q.resolved_at IS NULL), 0),
                updated_at = ?
             WHERE id = ?
            """,
            (folded_at, survivor_id))


def apply_fold(conn, pairs, *, folded_at=None, bridge="rebuild",
               rollback_csv=None):
    """Apply (survivor_id, member_id, rule) pairs to ``conn``.

    ``bridge``: ``"rebuild"`` (default) refreshes the language bridge
    with ``catalog_api.rebuild_language_bridge``; ``"invalidate"``
    deletes the merged members' bridge rows and drops the
    ``language_bridge_at`` stamp so browse falls back to the correct
    EXISTS path (the ``fold.sql`` path). ``rollback_csv``: when given,
    a row-level rollback CSV is written after the fold (see
    ``_write_rollback_csv``). Runs in one transaction; raises on the
    first inconsistency. Returns a stats dict.
    """
    if folded_at is None:
        folded_at = time.time()
    pairs = [(int(s), int(m), str(r)) for s, m, r in pairs]
    if not pairs:
        return {"applied": 0, "skipped": 0, "survivors": 0}
    if len({m for _s, m, _r in pairs}) != len(pairs):
        raise ValueError("fold pairs list a member twice")
    present = _tables(conn)
    if "cat_works" not in present:
        raise ValueError("cat_works table missing")
    stats = {"applied": 0, "skipped": 0, "survivors": 0,
             "bridge": bridge}
    # Row-level rollback pre-images, taken before any mutation (the
    # journal partition inside the transaction decides which pairs are
    # new; the snapshot covers every listed member, which is a superset
    # and therefore safe).
    snapshot = _snapshot_member_rows(
        conn, {m for _s, m, _r in pairs}) if rollback_csv is not None else {}
    with conn:
        # Partition first: a pair whose member is already journaled
        # was applied by an earlier run (its member row is gone, so
        # validation would wrongly reject it). A journaled member
        # under a DIFFERENT survivor is a plan contradiction: raise.
        #
        # The journal is keyed by merged_id, but work ids are
        # reassigned on rebuild (2026-12-08: pair 87386 -> 37793
        # failed with "already journaled under 19281" — the journal
        # row was old work "Are You There God Its Me Margaret"
        # 2023, while current work 87386 is "99 Songs" 2021). A
        # journal row counts as applying to a member ONLY when its
        # merged_work_key is the member's CURRENT work_key. A row
        # whose key differs is stale (the id was reused for a
        # different work) and does not block the pair; _journal
        # supersedes it (INSERT OR REPLACE). A member row that is
        # gone has no current key, so the old id-only rule applies
        # to it (skip under the same survivor, raise otherwise) —
        # that is the idempotent re-run case.
        conn.execute(FOLD_JOURNAL_DDL)
        journaled = {r[0]: (r[1], r[2]) for r in conn.execute(
            "SELECT merged_id, survivor_id, merged_work_key"
            " FROM dedup_fold_journal")}
        member_ids = {m for _s, m, _r in pairs}
        member_keys = {r[0]: r[1] for r in conn.execute(
            "SELECT id, work_key FROM cat_works WHERE id IN (%s)"
            % ",".join("?" * len(member_ids)),
            tuple(sorted(member_ids)))}
        new_pairs = []
        for survivor_id, member_id, rule in pairs:
            if member_id in journaled:
                journal_survivor, journal_key = journaled[member_id]
                current_key = member_keys.get(member_id)
                if (current_key is not None
                        and journal_key != current_key):
                    # Stale journal row (id reused for another work):
                    # the pair is new; _journal supersedes the row.
                    new_pairs.append((survivor_id, member_id, rule))
                elif journal_survivor != survivor_id:
                    raise ValueError(
                        "fold pair (%d -> %d): already journaled under %d"
                        % (member_id, survivor_id, journal_survivor))
                else:
                    stats["skipped"] += 1
            else:
                new_pairs.append((survivor_id, member_id, rule))
        validate_pairs(conn, new_pairs)
        to_apply = _journal(conn, new_pairs, folded_at)
        if not to_apply:
            if rollback_csv is not None:
                stats["rollback_rows"] = _write_rollback_csv(
                    rollback_csv, conn, snapshot, set(), folded_at)
            return stats
        conn.execute(
            "CREATE TEMP TABLE _fold_pairs ("
            " survivor_id INTEGER NOT NULL, member_id INTEGER NOT NULL,"
            " rule TEXT NOT NULL, PRIMARY KEY (member_id))")
        conn.executemany(
            "INSERT INTO _fold_pairs (survivor_id, member_id, rule)"
            " VALUES (?, ?, ?)",
            [(s, m, r) for (s, m, r) in pairs if m in to_apply])
        survivors = sorted({s for s, _m, _r in pairs if _m in to_apply})
        members_by_survivor = defaultdict(list)
        cols = [d[0] for d in conn.execute(
            "SELECT * FROM cat_works WHERE 1 = 0").description]
        for survivor_id, member_id, _rule in pairs:
            if member_id not in to_apply:
                continue
            row = conn.execute(
                "SELECT * FROM cat_works WHERE id = ?",
                (member_id,)).fetchone()
            members_by_survivor[survivor_id].append(dict(zip(cols, row)))
        _repoint_plain(conn, present, to_apply)
        _resolve_folded_year_conflicts(conn, to_apply, folded_at)
        _repoint_collision_safe(conn, present, to_apply)
        _merge_seasons_episodes(conn, present, to_apply)
        _merge_parts(conn, present, to_apply)
        _merge_warm_demand(conn, present, to_apply)
        _rekey_work_key_tables(conn, present, to_apply)
        if "cat_id_map" in present:
            catalog_rev = conn.execute(
                "SELECT COALESCE(MAX(source_rev), 0) FROM cat_works"
            ).fetchone()[0]
            for member_id, survivor_id in sorted(to_apply.items()):
                conn.execute(
                    "INSERT OR REPLACE INTO cat_id_map"
                    " (kind, old_id, new_id, rev) VALUES"
                    " ('work', ?, ?, ?)",
                    (member_id, survivor_id, catalog_rev))
        # Delete the merged member rows BEFORE the bridge rebuild:
        # rebuild_language_bridge reads cat_works, so rebuilding
        # while the members still exist would re-create bridge rows
        # for works that no longer exist. (The fill data was already
        # captured in members_by_survivor above.)
        conn.execute(
            "DELETE FROM cat_works "
            "WHERE id IN (SELECT member_id FROM _fold_pairs)")
        if "cat_work_languages" in present:
            conn.execute(
                "DELETE FROM cat_work_languages "
                "WHERE work_id IN (SELECT member_id FROM _fold_pairs)")
        if bridge == "rebuild":
            from catalog_api import rebuild_language_bridge
            stats["bridge_rows"] = rebuild_language_bridge(conn)
            # Stamp the bridge with the projection's own projected_at —
            # the same discipline _finalize uses: _bridge_usable is
            # true only when language_bridge_at == projected_at.
            if "cat_projection_meta" in present:
                projected_at = conn.execute(
                    "SELECT value FROM cat_projection_meta"
                    " WHERE key = 'projected_at'").fetchone()
                if projected_at is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO cat_projection_meta"
                        " (key, value) VALUES ('language_bridge_at', ?)",
                        (projected_at[0],))
        elif bridge == "invalidate":
            conn.execute(
                "DELETE FROM cat_projection_meta"
                " WHERE key = 'language_bridge_at'")
            stats["bridge_rows"] = None
        else:
            raise ValueError("unknown bridge mode: %r" % (bridge,))
        _fill_and_rollup(conn, present, survivors, members_by_survivor,
                         folded_at)
        conn.execute("DROP TABLE _fold_pairs")
        stats["applied"] = len(to_apply)
        stats["survivors"] = len(survivors)
    if rollback_csv is not None:
        stats["rollback_rows"] = _write_rollback_csv(
            rollback_csv, conn, snapshot, set(to_apply), folded_at)
    return stats


def verify_fold(conn, pairs, *, works_before=None):
    """Problems with a folded database (empty list = clean)."""
    problems = []
    pairs = [(int(s), int(m), str(r)) for s, m, r in pairs]
    merged = {m for _s, m, _r in pairs}
    survivors = {s for s, _m, _r in pairs}
    present = _tables(conn)
    if "dedup_fold_journal" not in present:
        problems.append("dedup_fold_journal table missing")
        return problems
    journaled = {r[0] for r in conn.execute(
        "SELECT merged_id FROM dedup_fold_journal")}
    # The journal is cumulative across folds, so it always holds more
    # than this fold's members. Only this fold's own members have to
    # be journaled; extra entries from earlier folds are expected.
    # (An equality check here false-positives on every DB with a
    # prior fold, e.g. "journal covers 5 of 5 merged members".)
    missing = merged - journaled
    if missing:
        problems.append(
            "journal covers %d of %d merged members"
            % (len(merged) - len(missing), len(merged)))
    if works_before is not None:
        now = conn.execute("SELECT COUNT(*) FROM cat_works").fetchone()[0]
        if now != works_before - len(merged):
            problems.append(
                "cat_works has %d rows, expected %d"
                % (now, works_before - len(merged)))
    for table in ("cat_work_aliases", "cat_work_sites", "cat_seasons",
                  "cat_episodes", "cat_parts", "cat_releases", "cat_links",
                  "cat_entitlements", "cat_review_queue",
                  "cat_media_segments", "shared_warm_demand",
                  "cat_work_languages"):
        if table not in present or not merged:
            continue
        orphans = conn.execute(
            "SELECT COUNT(*) FROM %s WHERE work_id IN (%s)"
            % (table, ",".join("?" * len(merged))),
            tuple(sorted(merged))).fetchone()[0]
        if orphans:
            problems.append("%s still references %d merged works"
                            % (table, orphans))
    for table in _KEYED_TABLES:
        if table not in present:
            continue
        # The member work rows are gone after a fold, so check the
        # journal keys: no keyed row may still name a merged work_key.
        merged_keys = {r[0] for r in conn.execute(
            "SELECT merged_work_key FROM dedup_fold_journal")}
        if not merged_keys:
            continue
        orphans = conn.execute(
            "SELECT COUNT(*) FROM %s WHERE work_key IN (%s)"
            % (table, ",".join("?" * len(merged_keys))),
            tuple(sorted(merged_keys))).fetchone()[0]
        if orphans:
            problems.append("%s still references %d merged work_keys"
                            % (table, orphans))
    dupes = conn.execute(
        "SELECT COUNT(*) FROM (SELECT LOWER(TRIM(title)) AS t, year"
        " FROM cat_works WHERE id IN (%s)"
        " GROUP BY t, year HAVING COUNT(*) > 1)"
        % ",".join("?" * len(survivors)),
        tuple(sorted(survivors))).fetchone()[0] if survivors else 0
    if dupes:
        problems.append("%d folded title+year groups still have >1 work"
                        % dupes)
    for survivor_id in sorted(survivors):
        counts = conn.execute(
            "SELECT release_count, episode_count, site_count"
            " FROM cat_works WHERE id = ?", (survivor_id,)).fetchone()
        if counts is None:
            problems.append("survivor %d is gone" % survivor_id)
            continue
        real = conn.execute(
            "SELECT (SELECT COUNT(*) FROM cat_releases"
            "  WHERE work_id = ?),"
            " (SELECT COUNT(*) FROM cat_episodes WHERE work_id = ?),"
            " (SELECT COUNT(DISTINCT source_site) FROM cat_work_sites"
            "  WHERE work_id = ?)",
            (survivor_id, survivor_id, survivor_id)).fetchone()
        if tuple(counts) != tuple(real):
            problems.append(
                "survivor %d counts %s, recomputed %s"
                % (survivor_id, tuple(counts), tuple(real)))
    return problems


def load_pairs(path):
    """Pairs from a plan JSON (``{"pairs": [...]}``) or a bare list."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data["pairs"]
    return [(int(s), int(m), str(r)) for s, m, r in data]


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True,
                        help="catalog copy to fold (never the live DB)")
    parser.add_argument("--pairs",
                        help="plan JSON ({\"pairs\": [[survivor, member,"
                        " rule], ...]}) or a bare pair list")
    parser.add_argument("--plan-misfile", action="store_true",
                        help="derive misfile-fold pairs from --db and print"
                        " them as plan JSON (dry-run, nothing written)")
    parser.add_argument("--plan-title-variant", action="store_true",
                        help="derive title-variant fold pairs from --db and"
                        " print them as plan JSON (dry-run, nothing"
                        " written)")
    parser.add_argument("--apply", action="store_true",
                        help="apply the fold (default is report-only)")
    parser.add_argument("--bridge", default="rebuild",
                        choices=("rebuild", "invalidate"),
                        help="language-bridge handling after the fold")
    parser.add_argument("--rollback-csv",
                        help="on --apply, write the row-level rollback CSV"
                        " to this path")
    args = parser.parse_args(argv)
    plan_flags = [args.plan_misfile, args.plan_title_variant]
    if sum(bool(f) for f in plan_flags) > 1:
        parser.error("only one of --plan-misfile and --plan-title-variant")
    if any(plan_flags) and args.pairs:
        parser.error("a --plan-* flag derives its own pairs; drop --pairs")
    if not any(plan_flags) and not args.pairs:
        parser.error("one of --pairs, --plan-misfile or"
                     " --plan-title-variant is required")
    conn = sqlite3.connect(args.db)
    try:
        if args.plan_misfile:
            pairs, held = plan_misfile_folds(conn)
            print(json.dumps({"pairs": [list(p) for p in pairs],
                              "held": dict(held)}, indent=2))
            return 0
        if args.plan_title_variant:
            pairs, held = plan_title_variant_folds(conn)
            print(json.dumps({"pairs": [list(p) for p in pairs],
                              "held": dict(held)}, indent=2))
            return 0
        pairs = load_pairs(args.pairs)
        if not args.apply:
            validate_pairs(conn, pairs)
            print("pairs: %d, validation OK (report-only, nothing written)"
                  % len(pairs))
            return 0
        before = conn.execute("SELECT COUNT(*) FROM cat_works").fetchone()[0]
        stats = apply_fold(conn, pairs, bridge=args.bridge,
                           rollback_csv=args.rollback_csv)
        problems = verify_fold(conn, pairs, works_before=before)
        print("applied: %(applied)d skipped: %(skipped)d"
              " survivors: %(survivors)d bridge: %(bridge)s"
              % stats)
        if args.rollback_csv:
            print("rollback CSV: %s (%d rows)"
                  % (args.rollback_csv, stats.get("rollback_rows", 0)))
        if problems:
            print("VERIFY FAILED:")
            for problem in problems:
                print(" - " + problem)
            return 1
        print("verify: clean")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
