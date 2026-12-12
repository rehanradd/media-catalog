#!/usr/bin/env python3
"""Optional Rust acceleration for release_descriptor.describe — gradual #6.

Measured premise (HATCH 2026-12-12): describe() ~472us/call, paid per
release in projection (1.86M releases) and per detail print. Pure
regex parsing, so a batch Rust twin wins big.

* release_descriptor.py UNTOUCHED, authoritative fallback.
* Rust only when RADD_RUST_RELEASE_DESC=1 and extension imports.
  Default OFF. Callers: catalog_v2 projection + tiers audio fallback.
* Exactness guard: any row with a non-str field, non-ASCII, or control
  chars (Python \\s/strip/lower unicode semantics) is answered by
  Python even when the flag is on.
"""

from __future__ import annotations

import os

import release_descriptor as _rd

_ENABLED = os.environ.get("RADD_RUST_RELEASE_DESC", "") == "1"
_rs = None
if _ENABLED:
    try:
        import radd_release_desc_rs as _m

        _rs = _m
    except Exception:
        _rs = None

_FIELDS = ("release_title", "quality", "codec", "size", "season",
           "episode", "languages", "source_site")


def rust_active() -> bool:
    return _rs is not None


def _safe(row) -> bool:
    for v in row:
        if not isinstance(v, str):
            return False
        for ch in v:
            o = ord(ch)
            if o > 126 or (o < 32 and ch not in "\t\n\r"):
                return False
    return True


def _to_dict(t) -> dict:
    t = t[0] + t[1]
    (resolution, quality_label, source_tag, codec, bit_depth, hdr,
     container, audio, subs, edition, version, group, is_pack, ep_range,
     season, episode, scope, size_bytes, per_ep, watermarked, official,
     score, stub) = t
    return {
        "resolution": resolution, "quality_label": quality_label,
        "source_tag": source_tag, "codec": codec, "bit_depth": bit_depth,
        "hdr": list(hdr), "container": container,
        "audio": {"languages": list(audio[0]), "channel_layout": audio[1],
                  "codecs": list(audio[2]), "dual_audio": audio[3]},
        "subtitles": {"available": subs[0], "hardcoded": subs[1],
                      "external": subs[2], "langs": list(subs[3])},
        "edition": edition, "version": version, "release_group": group,
        "is_pack": is_pack, "episode_range": ep_range, "season": season,
        "episode": episode, "scope": scope, "size_bytes": size_bytes,
        "size_per_episode_bytes": per_ep, "watermarked": watermarked,
        "official_print": official, "quality_score": score,
        "title_stub": stub,
    }


def describe_batch(rows) -> list:
    """rows: iterable of 8-tuples in _FIELDS order -> list of print dicts,
    exactly release_descriptor.describe(*row) per row."""
    rows = [tuple(r) for r in rows]
    out = [None] * len(rows)
    if _rs is not None:
        idx = [i for i, r in enumerate(rows) if _safe(r)]
        if idx:
            try:
                got = _rs.describe_batch([list(rows[i]) for i in idx])
                if len(got) == len(idx):
                    for i, t in zip(idx, got):
                        out[i] = _to_dict(t)
            except Exception:
                pass
    for i, r in enumerate(rows):
        if out[i] is None:
            out[i] = _rd.describe(*r)
    return out


def describe(*args, **kwargs) -> dict:
    row = list(args) + [""] * (8 - len(args))
    for k, v in kwargs.items():
        row[_FIELDS.index(k)] = v
    return describe_batch([tuple(row)])[0]
