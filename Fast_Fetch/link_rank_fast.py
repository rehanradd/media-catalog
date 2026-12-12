#!/usr/bin/env python3
"""Optional Rust acceleration for link ranking — gradual replacement #3.

Owner order 2026-12-12: keep moving to Rust until the Python+Rust combo
is perfect, one proven piece at a time. Measured premise (HATCH,
2026-12-12): `tiers.score` costs ~16.4us/link (54% of it
`datetime.strptime` freshness parsing) and a 50-link `for_release`
~0.98ms, paid per detail/play ranking; `link_health.score_link` alone
is ~2.3us in the fold and rides along on the same batch boundary.

* ``tiers.py`` and ``link_health.py`` are UNTOUCHED and remain the
  authoritative fallback.
* This wrapper exposes batch twins. It uses the Rust PyO3 extension
  (``radd_link_rank_rs``, source in ``rust_link_rank/``) ONLY when
  ``RADD_RUST_LINK_RANK=1`` is set AND the extension imports cleanly.
  Default is OFF: importing this module changes nothing.
* Any import failure, missing .so, or unset flag silently falls back to
  the Python implementations — rollback is unsetting one env var.
* Callers ARE switched (2026-12-12 enable lane): ``tiers.score_batch`` /
  ``tiers.playable_batch`` route here only when the flag is on, with
  Python fallback on any failure; ``tiers.for_release`` / ``tiers.merge``
  and the catalog/viewer auto-picks use the batch boundary.
"""

from __future__ import annotations

import os
import time

import link_health as _lh
import tiers as _tiers

_ENABLED = os.environ.get("RADD_RUST_LINK_RANK", "") == "1"
_rs = None
if _ENABLED:
    try:
        import radd_link_rank_rs as _rs_module

        _rs = _rs_module
    except Exception:
        _rs = None


def rust_active() -> bool:
    """True only when the flag is on AND the Rust extension loaded."""
    return _rs is not None


def _row(link) -> dict:
    return link if isinstance(link, dict) else dict(link)


def _score_tuple(link) -> tuple:
    """Field extraction with tiers.score's own conversions, so the Rust
    side only ever sees clean primitives and type semantics match."""
    get = link.get
    http = get("http_status")
    rank = get("rank_score")
    speed = get("speed_mbps")
    latency = get("latency_ms")
    size = get("file_size_bytes") or get("size_bytes")
    return (
        str(get("kind") or get("playback_type") or "").lower(),
        str(get("mime_type") or get("content_type") or ""),
        str(get("status") or get("state") or "").lower(),
        int(http) if http else 0,
        bool(get("is_resumable") or get("resumable")),
        int(rank) if rank else 0,
        float(speed) if speed else 0.0,
        int(latency) if latency else 0,
        bool(get("is_temporary") or get("ephemeral")),
        str(get("service") or ""),
        str(get("last_checked_at") or get("last_evidence_at") or ""),
        int(size) if size else 0,
    )


def score_batch(links, band=_tiers.UNSPECIFIED, priority_key=None) -> list:
    """[tiers.score(link, band, priority_key) for link in links], exact."""
    links = list(links)
    if _rs is not None:
        return _rs.score_batch(
            [_score_tuple(link) if isinstance(link, dict)
             else _score_tuple(dict(link)) for link in links],
            band, priority_key or "", time.time())
    return [_tiers.score(link, band, priority_key) for link in links]


def playable_batch(links, mega_decrypt=False) -> list:
    """[tiers.playable(link, mega_decrypt=...) for link in links], exact."""
    links = list(links)
    if _rs is not None:
        rows = []
        for link in links:
            row = _row(link)
            flag = row.get("playable")
            rows.append((
                str(row.get("status") or row.get("state") or "").lower(),
                str(row.get("kind") or row.get("playback_type") or "").lower(),
                str(row.get("decrypt") or ""),
                (1 if flag else 0) if isinstance(flag, bool) else -1,
                bool(row.get("streamable")),
            ))
        return _rs.playable_batch(rows, bool(mega_decrypt))
    return [_tiers.playable(link, mega_decrypt=mega_decrypt) for link in links]


def _blob(texts) -> str:
    return " ".join(str(t).lower() for t in texts if t)


def band_of_batch(text_groups) -> list:
    """[tiers.band_of(*texts) for texts in text_groups], exact."""
    groups = [tuple(texts) for texts in text_groups]
    if _rs is not None:
        return _rs.band_of_batch([_blob(texts) for texts in groups])
    return [_tiers.band_of(*texts) for texts in groups]


def priority_band_key_batch(text_groups) -> list:
    """[tiers.priority_band_key(*texts) for texts in text_groups], exact."""
    groups = [tuple(texts) for texts in text_groups]
    if _rs is not None:
        return _rs.priority_band_key_batch([_blob(texts) for texts in groups])
    return [_tiers.priority_band_key(*texts) for texts in groups]


def score_link_batch(results, is_temporary=0, service_tier=1) -> list:
    """[link_health.score_link(r, ...) for r in results], exact.

    ``is_temporary``/``service_tier`` may be scalars (same for all) or
    per-result sequences.
    """
    results = list(results)
    temps = (list(is_temporary) if isinstance(is_temporary, (list, tuple))
             else [is_temporary] * len(results))
    tiers_ = (list(service_tier) if isinstance(service_tier, (list, tuple))
              else [service_tier] * len(results))
    if _rs is not None:
        rows = [(
            bool(r.ok), bool(r.streamable), bool(r.downloadable),
            bool(r.accepts_ranges), bool(r.cors_open),
            float(r.download_speed_mbps or 0.0),
            int(r.latency_ms or 0), r.protocol or "",
            int(temp or 0), int(tier),
        ) for r, temp, tier in zip(results, temps, tiers_)]
        return _rs.score_link_batch(rows)
    return [_lh.score_link(r, is_temporary=temp, service_tier=tier)
            for r, temp, tier in zip(results, temps, tiers_)]
