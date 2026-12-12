#!/usr/bin/env python3
"""Optional Rust acceleration for metadata cleaning — gradual replacement #4.

Owner order 2026-12-12: keep moving to Rust until the Python+Rust combo
is perfect, one proven piece at a time. Measured premise (HATCH,
2026-12-12): `redact.public_list` ~30.7us/row per projected post,
`curate_genres` ~6.5us + `clean_text_list` ~4.6us per detail/browse
row, `metadata_backfill.clean_text` ~58us on a synopsis,
`normalize_release_date` ~15us (strptime) in backfill passes.
`title_clean.py` is already Rust (#2); `group_work_rows` stays Python.

* ``redact.py`` and ``metadata_backfill.py`` are UNTOUCHED and remain
  the authoritative fallback.
* Batch twins only. Rust (`radd_meta_clean_rs`, source in
  ``rust_meta_clean/``) is used ONLY when ``RADD_RUST_META_CLEAN=1``
  and the extension imports cleanly. Default OFF.
* Exactness guards: an item whose Python semantics Rust cannot hold
  (lone surrogates; JSON floats/nested containers where ``str()`` of
  the parsed value is observable) is answered by Python even when the
  flag is on — the batch still crosses once for the rest.
* Callers switched 2026-12-12 (redact.project/project_many/scrub,
  catalog_api list fields) after exact parity >=10k fuzz + >=2x win;
  live enable = flag on + .so installed + API restart.
"""

from __future__ import annotations

import os
import re

import metadata_backfill as _mb
import redact as _redact

_ENABLED = os.environ.get("RADD_RUST_META_CLEAN", "") == "1"
_rs = None
if _ENABLED:
    try:
        import radd_meta_clean_rs as _rs_module

        _rs = _rs_module
    except Exception:
        _rs = None


def rust_active() -> bool:
    """True only when the flag is on AND the Rust extension loaded."""
    return _rs is not None


_SURROGATE_RE = re.compile("[\ud800-\udfff]")


def _has_surrogate(text) -> bool:
    return isinstance(text, str) and _SURROGATE_RE.search(text) is not None


# JSON shapes whose Python str() Rust does not reproduce exactly:
# floats (repr), NaN/Infinity in list-item position, nested containers.
_JSON_GUARD_RE = re.compile(
    r"[\ud800-\udfff]|\[\s*[\[{]|[,\[]\s*[\[{]"
    r"|-?\d+\.\d|\d[eE][+-]?\d|NaN|Infinity")


def _encode(value):
    """(kind, list_items, text): 0 None, 1 list/tuple, 2 other."""
    if value is None:
        return (0, [], None)
    if isinstance(value, (list, tuple)):
        return (1, [str(item) for item in value], None)
    return (2, [], str(value))


def _guarded(value) -> bool:
    """True when this item must stay Python for exactness.

    JSON float/nested shapes are guarded inside Rust (it returns None
    for the item); here only lone surrogates remain, which PyO3 cannot
    carry. ASCII fast path keeps the check near-free.
    """
    if isinstance(value, str):
        return not value.isascii() and _has_surrogate(value)
    if isinstance(value, (list, tuple)):
        return any(not str(item).isascii() and _has_surrogate(str(item))
                   for item in value)
    if value is None:
        return False
    text = str(value)
    return not text.isascii() and _has_surrogate(text)


def _batch_opt(values, rust_call, py_call):
    """Like _batch, but Rust may answer None per item -> Python."""
    values = list(values)
    if _rs is None:
        return [py_call(v) for v in values]
    out = [None] * len(values)
    todo = [i for i, v in enumerate(values) if not _guarded(v)]
    if todo:
        results = rust_call([values[i] for i in todo])
        for i, result in zip(todo, results):
            out[i] = result if result is not None else py_call(values[i])
    todo_set = set(todo)
    for i, v in enumerate(values):
        if i not in todo_set:
            out[i] = py_call(v)
    return out


def _batch(values, rust_call, py_call, guard=_guarded):
    values = list(values)
    if _rs is None:
        return [py_call(v) for v in values]
    out = [None] * len(values)
    todo = [i for i, v in enumerate(values) if not guard(v)]
    if todo:
        results = rust_call([values[i] for i in todo])
        for i, result in zip(todo, results):
            out[i] = result
    todo_set = set(todo)
    for i, v in enumerate(values):
        if i not in todo_set:
            out[i] = py_call(v)
    return out


def _text_or_none(value):
    return None if value is None else str(value)


def is_placeholder_batch(values) -> list:
    return _batch(
        values,
        lambda vs: _rs.is_placeholder_batch([_text_or_none(v) for v in vs]),
        _redact.is_placeholder_value)


def clean_text_value_batch(values) -> list:
    return _batch(
        values,
        lambda vs: _rs.clean_text_value_batch(
            [_text_or_none(v) for v in vs]),
        _redact.clean_text_value)


def clean_text_list_batch(values) -> list:
    return _batch_opt(
        values,
        lambda vs: _rs.clean_text_list_batch([_encode(v) for v in vs]),
        _redact.clean_text_list)


def curate_genres_batch(values) -> list:
    return _batch_opt(
        values,
        lambda vs: _rs.curate_genres_batch([_encode(v) for v in vs]),
        _redact.curate_genres)


def public_list_batch(values) -> list:
    # Floats/nesting are safe here (category token rejects them the same
    # way; NaN/Infinity render as Python str) — only surrogates guard.
    return _batch(
        values,
        lambda vs: _rs.public_list_batch([_text_or_none(v) for v in vs],
                                      list(_redact._NEEDLES_BY_LENGTH)),
        _redact.public_list,
        guard=lambda v: _has_surrogate(v) if isinstance(v, str)
        else _has_surrogate(str(v)) if v is not None else False)


def clean_tokens_batch(values) -> list:
    """[redact._clean_tokens(items) for items in values], exact."""
    def encode_items(items):
        rows = []
        for item in items:
            if isinstance(item, bool) or not isinstance(
                    item, (str, int, float)):
                rows.append((0, ""))
            elif isinstance(item, str):
                rows.append((1, item))
            else:
                rows.append((2, str(item)))
        return rows

    return _batch(
        values,
        lambda vs: _rs.clean_tokens_batch(
            [encode_items(items) for items in vs],
            list(_redact._NEEDLES_BY_LENGTH)),
        lambda items: _redact._clean_tokens(list(items)),
        guard=lambda items: any(
            _has_surrogate(item) for item in items
            if isinstance(item, str)))


def mb_clean_text_batch(values, max_len: int = 2000) -> list:
    return _batch(
        values,
        lambda vs: _rs.mb_clean_text_batch(
            [_text_or_none(v) for v in vs], int(max_len)),
        lambda v: _mb.clean_text(v, max_len=max_len),
        guard=lambda v: _has_surrogate(v) if isinstance(v, str)
        else _has_surrogate(str(v)) if v is not None else False)


def mb_split_names_batch(values) -> list:
    return _batch_opt(
        values,
        lambda vs: _rs.mb_split_names_batch([_encode(v) for v in vs]),
        _mb.split_names)


def mb_parse_genres_batch(values) -> list:
    return _batch_opt(
        values,
        lambda vs: _rs.mb_parse_genres_batch([_encode(v) for v in vs]),
        _mb.parse_genres)


def mb_normalize_title_batch(values) -> list:
    return _batch(
        values,
        lambda vs: _rs.mb_normalize_title_batch(
            [str(v or "") for v in vs]),
        lambda v: _mb.normalize_title(v),
        guard=lambda v: _has_surrogate(v) if isinstance(v, str) else False)


def mb_normalize_release_date_batch(values) -> list:
    def encode(v):
        if v is None or isinstance(v, bool):
            return None
        return str(v)

    return _batch(
        values,
        lambda vs: _rs.mb_normalize_release_date_batch(
            [encode(v) for v in vs]),
        _mb.normalize_release_date,
        guard=lambda v: _has_surrogate(v) if isinstance(v, str) else False)


def mb_parse_year_batch(values) -> list:
    def encode(v):
        if v is None or isinstance(v, bool):
            return (0, "")
        if isinstance(v, int):
            return (1, str(v))
        return (2, str(v))

    return _batch(
        values,
        lambda vs: _rs.mb_parse_year_batch([encode(v) for v in vs]),
        _mb.parse_year,
        guard=lambda v: _has_surrogate(v) if isinstance(v, str) else False)


def scrub_text_batch(values) -> list:
    """[redact.scrub_text(v) for v in values], exact (needles live)."""
    return _batch(
        values,
        lambda vs: _rs.scrub_text_batch(
            [str(v if v is not None else "") for v in vs],
            list(_redact._NEEDLES_BY_LENGTH)),
        _redact.scrub_text,
        guard=lambda v: _has_surrogate(v) if isinstance(v, str) else False)
