//! Rust port of the pure ranking hot functions in `Fast_Fetch/tiers.py`
//! (`score`, `playable`, `band_of`, `priority_band_key`) and
//! `Fast_Fetch/link_health.py` (`score_link`), batch-boundary style:
//! one PyO3 crossing scores a whole candidate list.
//!
//! Gradual replacement #3 (owner order 2026-12-12): the Python originals
//! are untouched and stay the backup / fallback. This module is only used
//! when `Fast_Fetch/link_rank_fast.py` is explicitly enabled
//! (`RADD_RUST_LINK_RANK=1`) and the extension imports cleanly. Default
//! OFF. Every function must stay exact vs its Python twin; parity is
//! proven on >=10k fuzz cases before any live enable (parent decision).
//!
//! Why here: measured 2026-12-12 on HATCH, `tiers.score` costs ~16.4us
//! per link, 54% of it `datetime.strptime` in `_seconds_since`, and a
//! 50-link `for_release` ~0.98ms — detail/play ranking over many prints
//! pays that per request. `link_health.score_link` alone is ~2.3us and
//! runs in the fold, not per request; it rides along because it is the
//! same ranking family and the batch boundary is already paid for.

use pyo3::prelude::*;

// ── tiers.score ─────────────────────────────────────────────────────────────

fn kind_weight(kind: &str) -> i64 {
    match kind {
        "direct" => 100,
        "hls_manifest" | "dash_manifest" => 110,
        "url" | "resolve" => 70,
        "download" => 30,
        "iframe" | "embed" | "external" => 0,
        _ => 40,
    }
}

/// tiers._measured_kind: "direct" | "url" | "page" | "" (neutral).
fn measured_kind(mime_raw: &str) -> &'static str {
    let lower = mime_raw.to_lowercase();
    let mime = lower.split(';').next().unwrap_or("").trim();
    if mime.is_empty() {
        return "";
    }
    if mime.starts_with("video/") {
        return "direct";
    }
    if matches!(
        mime,
        "application/vnd.apple.mpegurl"
            | "application/x-mpegurl"
            | "audio/mpegurl"
            | "application/dash+xml"
    ) || mime.contains("mpegurl")
        || mime.contains("dash+xml")
    {
        return "url";
    }
    if mime.starts_with("text/") {
        return "page";
    }
    ""
}

/// tiers.BAND_SERVICE_PRIORITY, verbatim.
fn band_service_bonus(service: &str, band: &str) -> i64 {
    let (serve, backups): (&[&str], &[&str]) = match band {
        "1080p" => (&["fsl_r2", "vidbolt"], &["hubcloud"]),
        "720p" => (&["5centscdn", "mp4moviez", "fsl_r2"], &["hubcloud", "vidbolt"]),
        "480p" => (&["archive_org", "mp4moviez", "fsl_r2"], &["themoviebox", "hubcloud"]),
        "360p" => (&["mp4moviez"], &["themoviebox"]),
        "240p" => (&["mp4moviez"], &[]),
        "sd" => (&["mp4moviez"], &["themoviebox"]),
        "auto" => (&["aryzap-vod"], &[]),
        "unspecified" => (
            &["dramadog", "cloudstorage.naver.com", "hlscdn.vip"],
            &["megacartoons", "vod-normal-global-cdn-z02.sooplive.com", "sooplive"],
        ),
        "hd" => (&["pkembed", "mxdrop"], &[]),
        "hevc" => (&["hubcdn"], &["fsl_r2"]),
        "2160p" => (&[], &["hubcloud"]),
        _ => return 0,
    };
    let name = service.trim().to_lowercase();
    if let Some(i) = serve.iter().position(|s| *s == name) {
        return 25 - 5 * i as i64;
    }
    if let Some(i) = backups.iter().position(|s| *s == name) {
        return (10 - 5 * i as i64).max(0);
    }
    0
}

fn size_window(band: &str) -> Option<(i64, i64)> {
    match band {
        "2160p" => Some((2_500_000_000, 30_000_000_000)),
        "1080p" => Some((700_000_000, 9_000_000_000)),
        "720p" => Some((250_000_000, 4_000_000_000)),
        "480p" => Some((80_000_000, 1_500_000_000)),
        "sd" => Some((40_000_000, 1_200_000_000)),
        _ => None,
    }
}

// ── timestamp parsing (tiers._seconds_since) ────────────────────────────────

fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

fn valid_date(y: i64, m: i64, d: i64) -> bool {
    if !(1..=12).contains(&m) || d < 1 {
        return false;
    }
    let leap = (y % 4 == 0 && y % 100 != 0) || y % 400 == 0;
    let dim = [31, if leap { 29 } else { 28 }, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    d <= dim[(m - 1) as usize]
}

fn parse_uint(s: &str) -> Option<i64> {
    if s.is_empty() || s.len() > 10 || !s.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    s.parse().ok()
}

/// Epoch seconds for the three strptime shapes Python tries, on text[:19]:
/// "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d". strptime allows
/// single-digit fields; anything else (offsets, fractions, junk) is None,
/// exactly as a ValueError fall-through in Python.
fn parse_stamp(text: &str) -> Option<i64> {
    let t: String = text.chars().take(19).collect();
    let (date, time) = match t.split_once([' ', 'T']) {
        Some((d, rest)) => (d, Some(rest)),
        None => (t.as_str(), None),
    };
    let mut dp = date.split('-');
    let (y, m, d) = (parse_uint(dp.next()?)?, parse_uint(dp.next()?)?, parse_uint(dp.next()?)?);
    if dp.next().is_some() || !valid_date(y, m, d) {
        return None;
    }
    let mut secs = days_from_civil(y, m, d) * 86400;
    if let Some(time) = time {
        let mut tp = time.split(':');
        let (hh, mm, ss) = (parse_uint(tp.next()?)?, parse_uint(tp.next()?)?, parse_uint(tp.next()?)?);
        if tp.next().is_some() || hh > 23 || mm > 59 || ss > 61 {
            return None;
        }
        secs += hh * 3600 + mm * 60 + ss;
    } else if t.len() != date.len() {
        return None;
    }
    Some(secs)
}

/// Age bonus tiers.score applies: +10 under 14d, +5 under 90d, else 0;
/// unparseable/missing timestamp earns nothing.
fn age_bonus(last_checked: &str, now_epoch: f64) -> i64 {
    let text = last_checked.trim();
    if text.is_empty() {
        return 0;
    }
    match parse_stamp(text) {
        Some(stamp) => {
            let age = now_epoch - stamp as f64;
            if age < 14.0 * 86400.0 {
                10
            } else if age < 90.0 * 86400.0 {
                5
            } else {
                0
            }
        }
        None => 0,
    }
}

// Row tuple built by link_rank_fast.py (field extraction/conversions stay
// in Python so type semantics match exactly):
// (kind, mime, state, http_status, resumable, rank_score, speed_mbps,
//  latency_ms, temporary, service, last_checked, size_bytes)
type ScoreRow = (String, String, String, i64, bool, i64, f64, i64, bool, String, String, i64);

fn score_one(row: &ScoreRow, band: &str, pkey: &str, now_epoch: f64) -> i64 {
    let (kind, mime, state, http, resumable, rank, speed, latency, temporary, service, last, size) =
        row;
    let mut value = kind_weight(kind);
    let measured = measured_kind(mime);
    if measured == "direct" && (kind == "url" || kind == "resolve") {
        value = kind_weight("direct");
    } else if measured == "page" && kind == "direct" {
        value = kind_weight("url");
    }
    if kind == "hls_manifest" || kind == "dash_manifest" || measured == "url" {
        value = value.max(kind_weight("hls_manifest"));
    }
    match state.as_str() {
        "active" | "live" | "ok" => value += 40,
        "quarantined" => return 0,
        "dead" | "broken" | "gone" => return 0,
        "expired" | "unreachable" => return (value - 60).max(0),
        _ => {}
    }
    if *http != 0 && (200..400).contains(http) {
        value += 15;
    }
    if *resumable {
        value += 15;
    }
    if *rank != 0 {
        value += (*rank).min(200).div_euclid(4);
    }
    if *speed != 0.0 {
        value += (*speed as i64).min(100).div_euclid(5);
    }
    if *latency != 0 {
        value -= (*latency).min(5000).div_euclid(100);
    }
    if *temporary {
        value -= 10;
    }
    value += band_service_bonus(service, if pkey.is_empty() { band } else { pkey });
    value += age_bonus(last, now_epoch);
    if *size != 0 {
        if let Some((lo, hi)) = size_window(band) {
            value += if lo <= *size && *size <= hi { 10 } else { -10 };
        }
    }
    value.max(0)
}

/// tiers.score for a whole candidate list in one crossing.
/// `pkey` empty means "use band" (Python priority_key=None).
#[pyfunction]
fn score_batch(rows: Vec<ScoreRow>, band: &str, pkey: &str, now_epoch: f64) -> Vec<i64> {
    rows.iter().map(|r| score_one(r, band, pkey, now_epoch)).collect()
}

// ── tiers.playable ──────────────────────────────────────────────────────────

// (state, kind, decrypt, playable_flag[-1 none|0|1], streamable)
type PlayableRow = (String, String, String, i64, bool);

#[pyfunction]
fn playable_batch(rows: Vec<PlayableRow>, mega_decrypt: bool) -> Vec<bool> {
    rows.iter()
        .map(|(state, kind, decrypt, flag, streamable)| {
            if matches!(state.as_str(), "dead" | "broken" | "gone" | "expired" | "unreachable" | "quarantined") {
                return false;
            }
            if matches!(kind.as_str(), "iframe" | "embed" | "external") {
                return false;
            }
            if mega_decrypt && decrypt.trim().to_lowercase() == "aes-ctr" {
                return true;
            }
            if *flag >= 0 {
                return *flag == 1 && kind != "download";
            }
            matches!(kind.as_str(), "direct" | "url" | "resolve" | "hls_manifest" | "dash_manifest")
                || *streamable
        })
        .collect()
}

// ── tiers.band_of / priority_band_key ───────────────────────────────────────
// Input is the already-joined, already-lowercased blob Python builds
// (" ".join(str(t).lower() for t in texts if t)); the join stays in Python
// so str() semantics match exactly.

fn band_of_blob(blob: &str) -> &'static str {
    const PATTERNS: &[(&str, &[&str])] = &[
        ("2160p", &["2160", "4k", "uhd"]),
        ("1080p", &["1080", "full hd", "fhd"]),
        ("720p", &["720", "hd rip"]),
        ("480p", &["480", "sdrip", "sd rip"]),
        ("sd", &["360", "240", "400p", "cam", "hdts", "hd-ts"]),
    ];
    for (band, needles) in PATTERNS {
        if needles.iter().any(|n| blob.contains(n)) {
            return band;
        }
    }
    if (blob.contains("hd") && !blob.contains("hdr")) || blob.contains("hdtv") {
        return "720p";
    }
    "unspecified"
}

#[pyfunction]
fn band_of_batch(blobs: Vec<String>) -> Vec<&'static str> {
    blobs.iter().map(|b| band_of_blob(b)).collect()
}

#[pyfunction]
fn priority_band_key_batch(blobs: Vec<String>) -> Vec<&'static str> {
    blobs
        .iter()
        .map(|raw| {
            let blob = raw.trim();
            if blob.contains("hevc") || blob.contains("h265") || blob.contains("x265") {
                "hevc"
            } else if blob == "auto" {
                "auto"
            } else if blob == "hd" || blob == "hdtv" {
                "hd"
            } else if blob.contains("360") {
                "360p"
            } else if blob.contains("240") {
                "240p"
            } else {
                band_of_blob(raw)
            }
        })
        .collect()
}

// ── link_health.score_link ──────────────────────────────────────────────────

// (ok, streamable, downloadable, accepts_ranges, cors_open, speed_mbps,
//  latency_ms, protocol, is_temporary, service_tier)
type HealthRow = (bool, bool, bool, bool, bool, f64, i64, String, i64, i64);

fn score_link_one(row: &HealthRow) -> i64 {
    let (ok, streamable, downloadable, ranges, cors, speed, latency, protocol, temporary, tier) =
        row;
    if !ok {
        return 0;
    }
    let mut points = 0.0f64;
    if *streamable {
        points += 300.0;
    }
    if *downloadable {
        points += 150.0;
    }
    if *ranges {
        points += 100.0;
    }
    if *cors {
        points += 80.0;
    }
    points += speed.max(0.0).min(20.0) / 20.0 * 100.0;
    let lat = (*latency).max(0) as f64;
    points += ((3000.0 - lat) / (3000.0 - 150.0)).clamp(0.0, 1.0) * 100.0;
    let tier_weight = match tier {
        1 => 1.0,
        2 => 0.7,
        3 => 0.4,
        t if *t > 3 => 0.4,
        _ => 1.0,
    };
    points += tier_weight * 100.0;
    if *temporary != 0 {
        points -= 150.0;
    }
    if protocol == "embed" {
        points -= 100.0;
    }
    // Python int(round(x)) is round-half-even; match it exactly.
    (points.round_ties_even() as i64).clamp(0, 1000)
}

#[pyfunction]
fn score_link_batch(rows: Vec<HealthRow>) -> Vec<i64> {
    rows.iter().map(score_link_one).collect()
}

#[pymodule]
fn radd_link_rank_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(score_batch, m)?)?;
    m.add_function(wrap_pyfunction!(playable_batch, m)?)?;
    m.add_function(wrap_pyfunction!(band_of_batch, m)?)?;
    m.add_function(wrap_pyfunction!(priority_band_key_batch, m)?)?;
    m.add_function(wrap_pyfunction!(score_link_batch, m)?)?;
    Ok(())
}
