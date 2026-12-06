#!/usr/bin/env python3
"""confirmed_public guardrails (Phase 0 gate G1.4).

A work is ``confirmed_public`` only when at least one corroborating
non-adult source agrees on its identity and no source flags it
(plan §1.5). One leg of that evidence is the *non-adult site label*:
a known mainstream-only site in ``domain_registry`` where
``is_adult_only = 0`` and the site never hosts adult content.

This module is the enforcement point for that leg. It is deliberately
small, stdlib-only, and importable without a database:

* exact-domain match only — a confirmation for ``example.com`` never
  covers ``sub.example.com`` or ``example.com.evil.com``;
* expiry — a confirmation counts only while ``now < expires_at``;
  a missing or unparseable expiry never counts;
* adult-overrides-public — ``has_adult_evidence=True`` always
  returns ``False``, whatever the confirmation says;
* an adult-only domain can never be confirmed — a domain listed in
  ``adult_only_domains`` voids any confirmation for it, and
  :func:`confirm_domain` refuses to create one for it;
* unknown domains are never confirmed (default deny).

The confirmation list lives in ``domain_confirmations.json`` next to
this module and is resolved relative to this file, never by a
hardcoded absolute path. The list is EMPTY as written (see
``docs/confirmed-public-rule.md``): the 2026-12-06 measurement found
no ingested site that unambiguously qualifies as mainstream-only, so
an empty list is the honest artifact — never confirm a pirate
aggregator on a thin snapshot.

This module is NOT wired into any serving predicate. The
``classification_state`` backfill is a Phase 1 task (§1.5); the
backfill will call this module. The predicate is not applied before
the backfill.

    python3 -c "import confirmed_public; print(confirmed_public.is_confirmed_public('example.com', has_adult_evidence=False))"
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

__all__ = [
    "DEFAULT_CONFIRMATIONS_PATH",
    "REVALIDATION_DAYS",
    "load_confirmations",
    "list_confirmations",
    "get_confirmation",
    "confirmation_expiry",
    "adult_only_domains",
    "is_adult_only",
    "validate_confirmation",
    "confirm_domain",
    "mark_adult_only",
    "is_confirmed_public",
]

#: Revalidation schedule (rule doc §4): a confirmation lives at most
#: this long and must be revalidated before it expires.
REVALIDATION_DAYS = 90

DEFAULT_CONFIRMATIONS_PATH = Path(__file__).resolve().parent / "domain_confirmations.json"


def _normalise_domain(domain):
    """Lower-case, strip whitespace and one trailing dot; '' if unusable."""
    if domain is None:
        return ""
    text = str(domain).strip().lower()
    if text.endswith("."):
        text = text[:-1]
    return text


def _coerce_now(now):
    """Return an aware UTC datetime for *now* (None -> utcnow).

    Accepts a datetime, a date, or an ISO-8601 string; anything else
    raises TypeError.
    """
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, str):
        parsed = parse_expiry(now)
        if parsed is None:
            raise TypeError(f"now is not a parseable ISO-8601 value: {now!r}")
        return parsed
    if isinstance(now, datetime):
        return now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    if isinstance(now, date):
        return datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    raise TypeError("now must be a datetime, a date, or None")


def parse_expiry(value):
    """Parse an ISO-8601 date/datetime into an aware UTC datetime.

    Returns ``None`` for a missing, empty, or unparseable value — an
    unparseable expiry never counts as a confirmation (fail closed).
    A bare ``YYYY-MM-DD`` date expires at the start of that day (UTC).
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def load_confirmations(path=None):
    """Load the confirmation list from *path* (default: next to this module).

    A missing file is an empty list (nothing is confirmed yet). A file
    that is not valid JSON, or not an object with a ``confirmations``
    list, raises :class:`ValueError` — callers that must fail closed
    should treat that as "nothing confirmed" (see
    :func:`is_confirmed_public`).
    """
    path = Path(path) if path is not None else DEFAULT_CONFIRMATIONS_PATH
    if not path.exists():
        return {"version": 1, "confirmations": [], "adult_only_domains": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"confirmation list {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("confirmations"), list):
        raise ValueError(
            f"confirmation list {path} must be an object with a "
            f"'confirmations' list"
        )
    data.setdefault("adult_only_domains", [])
    if not isinstance(data["adult_only_domains"], list):
        raise ValueError(
            f"confirmation list {path}: 'adult_only_domains' must be a list"
        )
    return data


def _confirmation_map(data):
    """Normalised domain -> entry, last entry wins on duplicates."""
    mapping = {}
    for entry in data.get("confirmations", []):
        if not isinstance(entry, dict):
            continue
        domain = _normalise_domain(entry.get("domain"))
        if domain:
            mapping[domain] = entry
    return mapping


def adult_only_domains(data):
    """Sorted list of normalised adult-only domains in *data*."""
    return sorted(
        {_normalise_domain(d) for d in data.get("adult_only_domains", [])}
        - {""}
    )


def is_adult_only(domain, data=None):
    """True when *domain* is marked adult-only in *data* (default list)."""
    if data is None:
        data = load_confirmations()
    return _normalise_domain(domain) in set(adult_only_domains(data))


def list_confirmations(path=None, *, data=None):
    """All confirmation entries, sorted by domain (copies, not live refs)."""
    if data is None:
        data = load_confirmations(path)
    return [dict(entry) for _, entry in sorted(_confirmation_map(data).items())]


def get_confirmation(domain, path=None, *, data=None):
    """The confirmation entry for the exact *domain*, or ``None``."""
    if data is None:
        data = load_confirmations(path)
    return _confirmation_map(data).get(_normalise_domain(domain))


def confirmation_expiry(domain, path=None, *, data=None):
    """The parsed ``expires_at`` for *domain*, or ``None`` if absent/unparseable."""
    entry = get_confirmation(domain, path, data=data)
    if entry is None:
        return None
    return parse_expiry(entry.get("expires_at"))


def validate_confirmation(entry, *, adult_only=None):
    """Validate one confirmation entry; raise :class:`ValueError` if void.

    A confirmation is void when the domain is adult-only, the domain is
    missing, or ``expires_at`` is missing/unparseable. (An expiry in
    the past is not a validation error at write time — it simply never
    counts at read time — but :func:`confirm_domain` refuses it.)
    """
    if not isinstance(entry, dict):
        raise ValueError("confirmation entry must be an object")
    domain = _normalise_domain(entry.get("domain"))
    if not domain:
        raise ValueError("confirmation entry has no domain")
    blocked = {_normalise_domain(d) for d in (adult_only or [])} - {""}
    if domain in blocked:
        raise ValueError(
            f"domain {domain!r} is adult-only and can never be confirmed"
        )
    if parse_expiry(entry.get("expires_at")) is None:
        raise ValueError(
            f"confirmation for {domain!r} has no parseable expires_at; "
            f"a confirmation with no expiry never counts"
        )
    return entry


def confirm_domain(domain, *, expires_at, confirmed_by="operator", evidence="",
                   data=None):
    """Build a confirmation entry for *domain*, refusing adult-only domains.

    Raises :class:`ValueError` when the domain is adult-only (per
    *data*'s ``adult_only_domains``), when *expires_at* is missing,
    unparseable, or not in the future. The caller persists the returned
    entry into ``domain_confirmations.json``; this function writes
    nothing, so a refusal can never half-land.
    """
    if data is None:
        data = load_confirmations()
    domain = _normalise_domain(domain)
    if not domain:
        raise ValueError("cannot confirm an empty domain")
    if domain in set(adult_only_domains(data)):
        raise ValueError(
            f"domain {domain!r} is adult-only and can never be confirmed"
        )
    expiry = parse_expiry(expires_at)
    if expiry is None:
        raise ValueError(
            f"confirmation for {domain!r} needs a parseable expires_at"
        )
    if expiry <= datetime.now(timezone.utc):
        raise ValueError(
            f"confirmation for {domain!r} expires in the past ({expires_at!r})"
        )
    return {
        "domain": domain,
        "confirmed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "expires_at": expiry.isoformat().replace("+00:00", "Z"),
        "confirmed_by": confirmed_by,
        "evidence": evidence,
    }


def mark_adult_only(domain, data=None):
    """Return a copy of *data* with *domain* added to ``adult_only_domains``.

    Marking a domain adult-only voids any confirmation for it: an
    existing confirmation entry is NOT deleted (the audit trail keeps
    it), but :func:`is_confirmed_public` will never count it again.
    Per the plan (§1.5 domain-flip rule), flipping a domain to
    adult-only must trigger a journaled re-evaluation of every work
    whose only corroboration was that domain — that re-evaluation is
    the backfill's job, not this module's; this function only records
    the flip. Writes nothing; the caller persists the returned dict.
    """
    if data is None:
        data = load_confirmations()
    domain = _normalise_domain(domain)
    if not domain:
        raise ValueError("cannot mark an empty domain adult-only")
    out = dict(data)
    out["confirmations"] = [dict(e) for e in data.get("confirmations", [])]
    out["adult_only_domains"] = sorted(
        set(adult_only_domains(data)) | {domain}
    )
    return out


def is_confirmed_public(domain, *, has_adult_evidence, now=None, path=None,
                        data=None):
    """The guardrail: is *domain* a confirmed mainstream-only site right now?

    ``True`` only when ALL of these hold:

    * ``has_adult_evidence`` is false — positive adult evidence always
      overrides ``confirmed_public``;
    * the domain has a confirmation entry for the EXACT domain (no
      subdomain inheritance);
    * the confirmation has not expired (``now < expires_at``);
    * the domain is not marked adult-only.

    Any load failure, unknown domain, missing/unparseable expiry, or
    expired confirmation returns ``False`` (default deny).
    """
    # (c) adult-overrides-public — checked first, unconditionally.
    if has_adult_evidence:
        return False
    domain = _normalise_domain(domain)
    if not domain:
        return False
    try:
        if data is None:
            data = load_confirmations(path)
    except (ValueError, OSError):
        return False
    # (d) an adult-only domain can never be confirmed, even with an entry.
    if domain in set(adult_only_domains(data)):
        return False
    entry = _confirmation_map(data).get(domain)
    if entry is None:
        return False
    expiry = parse_expiry(entry.get("expires_at"))
    if expiry is None:
        return False
    return _coerce_now(now) < expiry
