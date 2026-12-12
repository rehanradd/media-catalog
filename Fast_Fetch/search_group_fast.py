#!/usr/bin/env python3
"""Optional Rust acceleration for search dedupe grouping — replacement #5.

Profile first (HATCH, 2026-12-12, synthetic 196k-work catalog): a broad
v1 search groups up to 1000 candidates with
``title_clean.group_work_rows`` — 153 ms median for 1100 candidates
(~0.8 s measured on the live box, 2026-11-23) against ~9 ms of FTS
SQL, ~1.5 ms of browse-page Python and 0.4 ms of fuzzy matching.
Python CPU binds; DB/cache/network do not. So the grouping — left
Python by replacements #2/#4 — is the next Rust piece.

* ``title_clean.py`` is UNTOUCHED and remains the authoritative
  fallback. This wrapper exposes the same ``group_work_rows`` /
  ``representative``.
* Rust (``group_work_row_indices`` in the existing
  ``radd_title_clean_rs`` extension, source in ``rust_title_clean/``)
  is used ONLY when ``RADD_RUST_SEARCH_GROUP=1`` and the extension
  imports cleanly WITH the grouping function (an older .so falls
  back). Default OFF. Serve-time callers (viewer, catalog_api,
  panel_feed) import this wrapper as ``title_clean``; with the flag
  off every call is untouched Python. dedup_fold (DB-write path)
  stays on Python title_clean directly.
* Encoding is done with Python's own conversions (``int()``,
  ``title_clean._year_of``) so odd shapes (float years, string counts)
  keep Python semantics; anything Rust cannot carry exactly (non-str
  title/content_type, lone surrogates, unconvertible counts) sends
  the WHOLE batch to Python — grouping is all-or-nothing, never a
  partial answer.
"""

from __future__ import annotations

import os
import re

import title_clean as _py

_ENABLED = os.environ.get("RADD_RUST_SEARCH_GROUP", "") == "1"
_rs = None
if _ENABLED:
    try:
        import radd_title_clean_rs as _rs_module

        if hasattr(_rs_module, "group_work_row_indices"):
            _rs = _rs_module
    except Exception:
        _rs = None


def rust_active() -> bool:
    """True only when the flag is on AND the Rust grouping loaded."""
    return _rs is not None


_SURROGATE_RE = re.compile("[\ud800-\udfff]")


def _encodable_text(value) -> bool:
    return isinstance(value, str) and (
        value.isascii() or _SURROGATE_RE.search(value) is None)


def _encode(candidates):
    """Rows for Rust, or None when Python must answer the whole batch."""
    rows = []
    for cand in candidates:
        try:
            title = cand.get("clean_title") or cand.get("title") or ""
            content_type = cand.get("content_type") or ""
            if not _encodable_text(title) or not _encodable_text(content_type):
                return None
            rows.append((
                title,
                content_type,
                _py._year_of(cand.get("year")),
                int(cand.get("release_count") or 0),
                int(cand.get("source_count") or 0),
                int(cand.get("id") or 0),
            ))
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None
    return rows


def group_work_rows(candidates):
    """Same contract and exact output order as title_clean's."""
    candidates = list(candidates)
    if _rs is None or len(candidates) < 2:
        return _py.group_work_rows(candidates)
    rows = _encode(candidates)
    if rows is None:
        return _py.group_work_rows(candidates)
    try:
        groups = _rs.group_work_row_indices(rows)
    except Exception:
        return _py.group_work_rows(candidates)
    # Sanity: a permutation of the candidates, or Python answers.
    seen = [i for group in groups for i in group]
    if len(seen) != len(candidates) or set(seen) != set(range(len(candidates))):
        return _py.group_work_rows(candidates)
    return [[candidates[i] for i in group] for group in groups]


def representative(group):
    return _py.representative(group)
