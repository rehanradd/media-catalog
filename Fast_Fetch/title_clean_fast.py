#!/usr/bin/env python3
"""Optional Rust acceleration for title_clean — gradual replacement #2.

Owner order 2026-12-12: Python keeps running, Rust is built beside one
working piece, tested, and replaces it only if proven; the Python file
stays as backup. So:

* ``title_clean.py`` is UNTOUCHED and remains the authoritative fallback.
* This wrapper exposes the same pure functions. It uses the Rust PyO3
  extension (``radd_title_clean_rs``, source in ``rust_title_clean/``)
  ONLY when ``RADD_RUST_TITLE_CLEAN=1`` is set AND the extension imports
  cleanly. Default is OFF: importing this module changes nothing.
* Any import failure, missing .so, or unset flag silently falls back to
  the Python implementation — rollback is unsetting one env var.
* Callers are NOT switched yet. Enabling live is a parent decision after
  v4, gated on byte-identical parity over >=10k real titles (proven
  2026-12-12 on Frankfurt; see rust_title_clean/README.md).
"""

from __future__ import annotations

import os

import title_clean as _py

_ENABLED = os.environ.get("RADD_RUST_TITLE_CLEAN", "") == "1"
_rs = None
if _ENABLED:
    try:
        import radd_title_clean_rs as _rs_module

        _rs = _rs_module
    except Exception:
        _rs = None


def rust_active() -> bool:
    """True only when the flag is on AND the Rust extension loaded."""
    return _rs is not None


def clean_display_title(title=None, clean_title=None) -> str:
    if _rs is not None:
        return _rs.clean_display_title(
            None if title is None else str(title),
            None if clean_title is None else str(clean_title))
    return _py.clean_display_title(title, clean_title)


def clean_synopsis(text) -> str:
    if _rs is not None:
        return _rs.clean_synopsis(None if text is None else str(text))
    return _py.clean_synopsis(text)


def _rating_text(value):
    if value is None or isinstance(value, bool):
        return None
    return str(value)


def normalize_rating(value):
    if _rs is not None:
        return _rs.normalize_rating(_rating_text(value))
    return _py.normalize_rating(value)


def valid_rating(value):
    if _rs is not None:
        return _rs.valid_rating(_rating_text(value))
    return _py.valid_rating(value)


def work_core(title: str) -> str:
    if _rs is not None:
        return _rs.work_core(title or "")
    return _py.work_core(title)


def work_family(content_type: str = "") -> str:
    if _rs is not None:
        return _rs.work_family(content_type or "")
    return _py.work_family(content_type)


def clean_display_titles(items):
    """Batch clean_display_title over (title, clean_title) pairs."""
    if _rs is not None:
        return _rs.clean_display_titles([
            (None if t is None else str(t),
             None if c is None else str(c)) for t, c in items])
    return [_py.clean_display_title(t, c) for t, c in items]


def work_cores(titles):
    """Batch work_core over titles."""
    if _rs is not None:
        return _rs.work_cores([t or "" for t in titles])
    return [_py.work_core(t) for t in titles]
