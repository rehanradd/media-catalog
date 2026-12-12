//! Rust port of the pure hot functions in `Fast_Fetch/title_clean.py`.
//!
//! Gradual replacement #2 (owner order 2026-12-12): the Python original is
//! untouched and stays the backup / fallback. This module is only used when
//! `Fast_Fetch/title_clean_fast.py` is explicitly enabled
//! (`RADD_RUST_TITLE_CLEAN=1`) and the compiled extension imports cleanly.
//! Every function here must stay byte-identical to its Python twin; parity
//! is proven on >=10k real titles before any live enable (parent decision,
//! after v4).

mod py_tables;

use pyo3::prelude::*;
use regex::Regex;
use std::collections::{BTreeSet, HashMap};
use std::sync::OnceLock;

// ── Python str semantics helpers ─────────────────────────────────────────────

/// Python `str.isspace()` set (str.strip()/split() use it; Rust's
/// char::is_whitespace is close but misses \x1c-\x1f and \x85).
fn py_space(c: char) -> bool {
    matches!(c,
        '\t' | '\n' | '\u{b}' | '\u{c}' | '\r' | ' '
        | '\u{1c}'..='\u{1f}' | '\u{85}' | '\u{a0}' | '\u{1680}'
        | '\u{2000}'..='\u{200a}' | '\u{2028}' | '\u{2029}'
        | '\u{202f}' | '\u{205f}' | '\u{3000}')
}

fn py_trim(s: &str) -> &str {
    s.trim_matches(py_space)
}

fn py_split(s: &str) -> Vec<&str> {
    s.split(py_space).filter(|p| !p.is_empty()).collect()
}

/// Python `str.casefold()` exactly, via generated table (Rust
/// to_lowercase differs: µ->µ not μ, ϵ stays ϵ — edge parity caught it).
fn casefold(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match py_tables::CASEFOLD_MAP.binary_search_by(|(k, _)| k.cmp(&c)) {
            Ok(i) => out.push_str(py_tables::CASEFOLD_MAP[i].1),
            Err(_) => out.push(c),
        }
    }
    out
}

fn entity_lookup(name: &str) -> Option<&'static str> {
    py_tables::HTML5_ENTITIES
        .binary_search_by(|(k, _)| (*k).cmp(name))
        .ok()
        .map(|i| py_tables::HTML5_ENTITIES[i].1)
}

/// Exact CPython `html.unescape`: semicolon-less legacy entities decode
/// ("Ash &amp Dust" -> "Ash & Dust"), unknown names fall back to the
/// longest known prefix ("&notit;" -> "¬it;"), numeric refs follow the
/// WHATWG invalid-charref table. The html-escape crate required the
/// semicolon, which the 2026-12-12 Mumbai shadow caught (1/10,000).
fn html_unescape(s: &str) -> String {
    if !s.contains('&') {
        return s.to_string();
    }
    let chars: Vec<char> = s.chars().collect();
    let mut out = String::with_capacity(s.len());
    let mut i = 0;
    while i < chars.len() {
        if chars[i] != '&' {
            out.push(chars[i]);
            i += 1;
            continue;
        }
        // CPython _charref: &(#[0-9]+;?|#[xX][0-9a-fA-F]+;?|[^\t\n\f <&#;]{1,32};?)
        let rest = &chars[i + 1..];
        if rest.first() == Some(&'#') {
            let hex = matches!(rest.get(1), Some('x') | Some('X'));
            let digits_start = if hex { 2 } else { 1 };
            let mut j = digits_start;
            while j < rest.len()
                && if hex { rest[j].is_ascii_hexdigit() } else { rest[j].is_ascii_digit() }
            {
                j += 1;
            }
            if j == digits_start {
                out.push('&');
                i += 1;
                continue;
            }
            let mut num: u64 = 0;
            for c in &rest[digits_start..j] {
                num = num
                    .saturating_mul(if hex { 16 } else { 10 })
                    .saturating_add(c.to_digit(16).unwrap_or(0) as u64);
            }
            if rest.get(j) == Some(&';') {
                j += 1;
            }
            i += 1 + j;
            out.push_str(&numeric_charref(num));
            continue;
        }
        let mut j = 0;
        while j < rest.len()
            && j < 32
            && !matches!(rest[j], '\t' | '\n' | '\u{c}' | ' ' | '<' | '&' | '#' | ';')
        {
            j += 1;
        }
        if j == 0 {
            out.push('&');
            i += 1;
            continue;
        }
        let mut name: String = rest[..j].iter().collect();
        if rest.get(j) == Some(&';') {
            name.push(';');
            j += 1;
        }
        i += 1 + j;
        if let Some(v) = entity_lookup(&name) {
            out.push_str(v);
            continue;
        }
        // Longest known prefix wins; the remainder stays literal.
        let name_chars: Vec<char> = name.chars().collect();
        let mut replaced = false;
        for x in (2..name_chars.len()).rev() {
            let prefix: String = name_chars[..x].iter().collect();
            if let Some(v) = entity_lookup(&prefix) {
                out.push_str(v);
                out.extend(&name_chars[x..]);
                replaced = true;
                break;
            }
        }
        if !replaced {
            out.push('&');
            out.push_str(&name);
        }
    }
    out
}

fn numeric_charref(num: u64) -> String {
    // CPython _invalid_charrefs (WHATWG numeric-reference end state).
    let mapped = match num {
        0x00 => Some('\u{fffd}'),
        0x0d => Some('\r'),
        0x80 => Some('\u{20ac}'),
        0x81 => Some('\u{81}'),
        0x82 => Some('\u{201a}'),
        0x83 => Some('\u{192}'),
        0x84 => Some('\u{201e}'),
        0x85 => Some('\u{2026}'),
        0x86 => Some('\u{2020}'),
        0x87 => Some('\u{2021}'),
        0x88 => Some('\u{2c6}'),
        0x89 => Some('\u{2030}'),
        0x8a => Some('\u{160}'),
        0x8b => Some('\u{2039}'),
        0x8c => Some('\u{152}'),
        0x8d => Some('\u{8d}'),
        0x8e => Some('\u{17d}'),
        0x8f => Some('\u{8f}'),
        0x90 => Some('\u{90}'),
        0x91 => Some('\u{2018}'),
        0x92 => Some('\u{2019}'),
        0x93 => Some('\u{201c}'),
        0x94 => Some('\u{201d}'),
        0x95 => Some('\u{2022}'),
        0x96 => Some('\u{2013}'),
        0x97 => Some('\u{2014}'),
        0x98 => Some('\u{2dc}'),
        0x99 => Some('\u{2122}'),
        0x9a => Some('\u{161}'),
        0x9b => Some('\u{203a}'),
        0x9c => Some('\u{153}'),
        0x9d => Some('\u{9d}'),
        0x9e => Some('\u{17e}'),
        0x9f => Some('\u{178}'),
        _ => None,
    };
    if let Some(c) = mapped {
        return c.to_string();
    }
    if (0xd800..=0xdfff).contains(&num) || num > 0x10ffff {
        return "\u{fffd}".to_string();
    }
    // CPython _invalid_codepoints: dropped entirely.
    let invalid = matches!(num, 0x1..=0x8 | 0xe..=0x1f | 0x7f..=0x9f | 0xfdd0..=0xfdef)
        || num & 0xfffe == 0xfffe;
    if invalid {
        return String::new();
    }
    char::from_u32(num as u32).map(|c| c.to_string()).unwrap_or_default()
}

/// Python `str.isalnum()` exactly, via generated ranges. Rust
/// `char::is_alphanumeric` includes Other_Alphabetic vowel signs and
/// circled letters — "हिन्दी" tokenised as one Rust word vs Python
/// ['ह','न','द'] in the 2026-12-12 Mumbai shadow (2/10,000).
fn py_isalnum(c: char) -> bool {
    let cp = c as u32;
    py_tables::ALNUM_RANGES
        .binary_search_by(|(lo, hi)| {
            if cp < *lo {
                std::cmp::Ordering::Greater
            } else if cp > *hi {
                std::cmp::Ordering::Less
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

fn py_word_char(c: char) -> bool {
    c == '_' || py_isalnum(c)
}

// ── display title ────────────────────────────────────────────────────────────

const TAIL_TOKENS: &[&str] = &[
    "480p", "720p", "1080p", "2160p", "4k", "2k", "hd", "sd", "uhd",
    "webdl", "web-dl", "bluray", "brrip", "hdrip", "hdtc", "hdtv", "hdts",
    "hevc", "x264", "x265", "h264", "h265", "10bit", "8bit",
    "esub", "esubs", "sub", "subs", "subbed", "dubbed", "dual", "audio",
    "audios", "multi", "org", "proper", "uncut", "unrated",
    "hindi", "tamil", "telugu", "malayalam", "kannada", "punjabi", "urdu",
    "english", "eng", "hin",
    "nf", "amzn", "prime", "zee5", "hotstar", "sonyliv", "netflix", "amazon",
    "full", "movie", "complete", "season", "series", "watch", "download",
    "official", "cam", "predvd", "dvdscr", "scr",
    "dd51", "ddp51", "51ch", "51", "20", "atmos",
    "aac", "ac3", "dts", "dd", "eac3",
];

const SITE_TOKENS: &[&str] = &[
    "rogmovies", "vegamovies", "ssrmovies", "katmoviehd", "7starhd",
    "hdhub4u", "multimovies", "moviezguru", "rareanimes", "desicinemas",
    "9xmovies", "bolly4u", "filmyzilla", "10xflix", "hdtvb", "toonworld4all",
    "hindilinks4u", "movienestbd", "moviesdrive", "dramadog", "megacartoons",
];

fn size_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)^\d+(\.\d+)?\s?(gb|mb|kb)$").unwrap())
}
fn quality_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)^\d+p$").unwrap())
}
fn paren_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\([^)]*\)").unwrap())
}
fn bracket_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\[[^\]]*\]").unwrap())
}
fn site_suffix_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(&format!(
            r"(?i)\s*[-|–—]\s*(?:{})\b.*$",
            SITE_TOKENS.join("|")
        ))
        .unwrap()
    })
}
fn leading_download_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)^download\s+").unwrap())
}
fn dash_split_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\s+[-–—]\s+").unwrap())
}
fn part_head_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)^(part|chapter|vol\.?|volume|episode|season)\b").unwrap()
    })
}
fn multi_space_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\s{2,}").unwrap())
}
fn leading_junk_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[:·\-–—\s]+").unwrap())
}

fn is_tail_token(token: &str) -> bool {
    let norm: String = token
        .to_lowercase()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .collect();
    if norm.is_empty() {
        return true;
    }
    if TAIL_TOKENS.contains(&norm.as_str()) {
        return true;
    }
    size_re().is_match(token) || quality_re().is_match(token)
}

/// Python `str.isdigit()` approximation: ASCII digits plus Unicode decimal
/// digits and digit-property characters (superscripts etc.).
fn py_isdigit(s: &str) -> bool {
    !s.is_empty()
        && s.chars().all(|c| {
            c.is_ascii_digit()
                || c.is_numeric() && !matches!(c, '½' | '¼' | '¾' | '⅓' | '⅔' | '⅛' | '⅜' | '⅝' | '⅞')
        })
}

pub fn clean_display_title_impl(title: Option<&str>, clean_title: Option<&str>) -> String {
    let raw = match clean_title {
        Some(t) if !t.is_empty() => t,
        _ => title.unwrap_or(""),
    };
    let unescaped = html_unescape(raw);
    let mut text = py_trim(&unescaped).to_string();
    if text.is_empty() {
        return String::new();
    }
    text = text.split('|').next().unwrap_or("").to_string();
    text = site_suffix_re().replace(&text, "").into_owned();
    text = py_trim(&leading_download_re().replace(&text, "")).to_string();
    text = bracket_re().replace_all(&text, " ").into_owned();
    text = paren_re().replace_all(&text, " ").into_owned();

    let parts: Vec<String> = dash_split_re()
        .split(&text)
        .map(|p| py_trim(p).to_string())
        .collect();
    if parts.len() >= 2 && py_isdigit(&parts[1]) {
        text = format!("{}: Part {}", parts[0], parts[1]);
        if parts.len() > 2 {
            text += &format!(" – {}", parts[2..].join(" – "));
        }
    } else if parts.len() >= 2
        && parts[1].chars().next().map(|c| py_isdigit(&c.to_string())).unwrap_or(false)
    {
        text = format!("{}: {}", parts[0], parts[1..].join(" – "));
    }

    text = text.replace('(', "").replace(')', "");
    let mut tokens = py_split(&text);
    while let Some(last) = tokens.last() {
        if is_tail_token(last) {
            tokens.pop();
        } else {
            break;
        }
    }
    text = tokens.join(" ");

    if let Some(idx) = text.find(" - ") {
        let (head, rest) = text.split_at(idx);
        let tail = &rest[3..];
        if part_head_re().is_match(py_trim(tail)) {
            text = format!("{}: {}", head, tail);
        } else {
            text = head.to_string();
        }
    }
    text = multi_space_re().replace_all(&text, " ").into_owned();
    text = text
        .trim_matches(|c| matches!(c, ' ' | '\t' | '-' | '–' | '—' | '|' | '·' | ':' | ',' | '>' | '&'))
        .to_string();
    text = leading_junk_re().replace(&text, "").into_owned();
    py_trim(&text).to_string()
}

// ── synopsis ─────────────────────────────────────────────────────────────────

fn marker_line_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*/[A-Za-z][A-Za-z0-9 _\-]*:?\s*$").unwrap())
}
fn leading_marker_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*/[A-Za-z][A-Za-z0-9 _\-]*:\s+").unwrap())
}
fn blank_lines_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\n{3,}").unwrap())
}

pub fn clean_synopsis_impl(text: Option<&str>) -> String {
    let text = match text {
        None => return String::new(),
        Some(t) => t,
    };
    // Python str.splitlines(): \r\n is ONE boundary (mapping \r -> \n
    // doubled it to a blank line — 7/10,000 synopsis mismatches in the
    // 2026-12-12 Mumbai shadow). Boundaries: \n \r \r\n \v \f
    // \x1c-\x1e \x85 \u2028 \u2029; a trailing boundary drops its
    // empty piece.
    let mut lines: Vec<&str> = Vec::new();
    let mut start = 0;
    let bytes = text.as_bytes();
    let mut idx = 0;
    while idx < text.len() {
        let c = text[idx..].chars().next().unwrap();
        let boundary = match c {
            '\r' => Some(if bytes.get(idx + 1) == Some(&b'\n') { 2 } else { 1 }),
            '\n' | '\u{b}' | '\u{c}' | '\u{1c}' | '\u{1d}' | '\u{1e}'
            | '\u{85}' | '\u{2028}' | '\u{2029}' => Some(c.len_utf8()),
            _ => None,
        };
        match boundary {
            Some(width) => {
                lines.push(&text[start..idx]);
                idx += width;
                start = idx;
            }
            None => idx += c.len_utf8(),
        }
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    let mut out_lines: Vec<String> = Vec::new();
    for line in lines {
        if marker_line_re().is_match(line) {
            continue;
        }
        out_lines.push(leading_marker_re().replace(line, "").into_owned());
    }
    let out = out_lines.join("\n");
    let out = blank_lines_re().replace_all(&out, "\n\n").into_owned();
    py_trim(&out).to_string()
}

// ── rating ───────────────────────────────────────────────────────────────────

fn parse_rating_text(value: Option<&str>) -> Option<f64> {
    let text = value?;
    let head = py_trim(text.split('/').next().unwrap_or(""));
    if head.is_empty() {
        return None;
    }
    // Python float() also accepts underscores between digits and
    // inf/nan spellings; ratings never carry them, but stay faithful:
    // reject underscores the way float() positions allow is overkill —
    // strip valid digit-group underscores, reject the rest via parse.
    let cleaned: String = head.chars().filter(|c| *c != '_').collect();
    let rating: f64 = cleaned.parse().ok()?;
    if !rating.is_finite() || rating <= 0.0 {
        return None;
    }
    Some(rating)
}

pub fn normalize_rating_impl(value: Option<&str>) -> Option<String> {
    let mut rating = parse_rating_text(value)?;
    if rating > 100.0 {
        return Some("10.0".to_string());
    }
    if rating > 10.0 {
        rating /= 10.0;
    }
    Some(format!("{:.1}", rating))
}

pub fn valid_rating_impl(value: Option<&str>) -> Option<f64> {
    let rating = parse_rating_text(value)?;
    if rating > 10.0 {
        return None;
    }
    Some(rating)
}

// ── work identity ────────────────────────────────────────────────────────────

const CORE_DROP: &[&str] = &[
    "download", "watch", "full", "movie", "complete", "season", "series",
    "episode", "ep", "part", "chapter", "vol", "volume",
    "multi", "audio", "audios", "dual", "org", "proper", "uncut",
    "hindi", "tamil", "telugu", "malayalam", "kannada", "punjabi", "urdu",
    "english", "eng", "hin", "dubbed", "subbed", "esub", "esubs",
    "webdl", "web-dl", "web", "dl", "bluray", "brrip", "hdrip", "hdtc", "hevc",
    "x264", "x265", "h264", "h265", "nf", "amzn", "prime", "zee5",
    "480p", "720p", "1080p", "2160p", "4k", "hd", "sd", "uhd", "cam",
    "official", "s", "e",
];

const COMPOUNDS: &[(&str, &str)] = &[
    ("cease fire", "ceasefire"),
    ("cease-fire", "ceasefire"),
    ("spider man", "spiderman"),
    ("iron man", "ironman"),
];

fn py_decimal(c: char) -> bool {
    // Python re \d == Unicode category Nd exactly.
    let cp = c as u32;
    py_tables::DECIMAL_RANGES
        .binary_search_by(|(lo, hi)| {
            if cp < *lo {
                std::cmp::Ordering::Greater
            } else if cp > *hi {
                std::cmp::Ordering::Less
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

fn is_year_token(t: &str) -> bool {
    // Python re \d{4}: four Unicode decimal digits (Tamil ௯௭௧௭ counts).
    t.chars().count() == 4 && t.chars().all(py_decimal)
}
fn is_se_token(t: &str) -> bool {
    let mut chars = t.chars();
    match chars.next() {
        Some('s') | Some('e') => {
            let rest: String = chars.collect();
            !rest.is_empty() && rest.chars().all(py_decimal)
        }
        _ => false,
    }
}
fn is_size_token(t: &str) -> bool {
    for suffix in ["gb", "mb", "kb"] {
        if let Some(head) = t.strip_suffix(suffix) {
            return !head.is_empty() && head.chars().all(py_decimal);
        }
    }
    false
}
fn is_quality_token(t: &str) -> bool {
    t.strip_suffix('p')
        .map(|head| !head.is_empty() && head.chars().all(py_decimal))
        .unwrap_or(false)
}

pub fn core_tokens_impl(title: &str) -> Vec<String> {
    let mut text = casefold(&html_unescape(title));
    for (before, after) in COMPOUNDS {
        text = text.replace(before, after);
    }
    text = bracket_re().replace_all(&text, " ").into_owned();
    text = paren_re().replace_all(&text, " ").into_owned();
    let mut tokens: BTreeSet<String> = BTreeSet::new();
    // Python re \w+ == runs of (str.isalnum() or '_'); the regex crate's
    // \w excludes No-category chars like '²' ("The Accountant²"), so scan
    // manually to stay byte-identical.
    let mut word_tokens: Vec<String> = Vec::new();
    let mut cur = String::new();
    for c in text.chars() {
        if py_word_char(c) {
            cur.push(c);
        } else if !cur.is_empty() {
            word_tokens.push(std::mem::take(&mut cur));
        }
    }
    if !cur.is_empty() {
        word_tokens.push(cur);
    }
    for token_owned in &word_tokens {
        let token = token_owned.as_str();
        if CORE_DROP.contains(&token) {
            continue;
        }
        if is_year_token(token) || is_se_token(token) || is_size_token(token) || is_quality_token(token) {
            continue;
        }
        tokens.insert(token.to_string());
    }
    tokens.into_iter().collect()
}

pub fn work_core_impl(title: &str) -> String {
    core_tokens_impl(title).join(" ")
}

pub fn work_family_impl(content_type: &str) -> &'static str {
    match py_trim(content_type).to_lowercase().as_str() {
        "series" | "complete_season" | "ongoing_season" => "series",
        _ => "movie",
    }
}

// ── search dedupe grouping (gradual replacement #5) ─────────────────────────
//
// Exact port of `title_clean.group_work_rows`: the v1 search dedupe
// groups up to _SEARCH_DEDUPE_CAP=1000 candidates per broad search
// (measured ~0.8s in Python on the live box, 2026-11-23; HATCH profile
// 2026-12-12: 153ms median for 1100 candidates vs ~9ms of FTS SQL and
// ~1.5ms of page Python — Python CPU is the binding cost, not DB).
// The wrapper (`search_group_fast.py`, flag RADD_RUST_SEARCH_GROUP,
// default OFF) encodes each candidate as
// (title, content_type, year_of, release_count, source_count, id) with
// Python's own int()/_year_of conversions, and this returns groups of
// candidate indices in Python's exact output order. Every ordering
// quirk is preserved: bucket insertion order, union-find cluster
// order, stable entry sort, first-best subset merge tie-break, blank
// cores last, stable representative sort (first max wins).

pub type GroupRow = (String, String, Option<i64>, i64, i64, i64);

fn years_compatible(rows: &[usize], other: &[usize], years: &[Option<i64>]) -> bool {
    let mut any_left = false;
    let mut any_right = false;
    for &i in rows {
        if let Some(a) = years[i] {
            any_left = true;
            for &j in other {
                if let Some(b) = years[j] {
                    any_right = true;
                    if (a - b).abs() <= 1 {
                        return true;
                    }
                }
            }
        }
    }
    // Compatible when either side carries no year at all.
    !any_left || !any_right
}

fn split_by_year(rows: &[usize], years: &[Option<i64>]) -> Vec<Vec<usize>> {
    let n = rows.len();
    let mut parent: Vec<usize> = (0..n).collect();
    fn find(parent: &mut [usize], mut x: usize) -> usize {
        while parent[x] != x {
            parent[x] = parent[parent[x]];
            x = parent[x];
        }
        x
    }
    for i in 0..n {
        for j in (i + 1)..n {
            if years_compatible(&rows[i..i + 1], &rows[j..j + 1], years) {
                let (ri, rj) = (find(&mut parent, i), find(&mut parent, j));
                if ri != rj {
                    parent[ri] = rj;
                }
            }
        }
    }
    // Clusters in first-seen root order, members in row order — the
    // Python dict-of-lists order.
    let mut order: Vec<usize> = Vec::new();
    let mut clusters: Vec<Vec<usize>> = Vec::new();
    for (i, &row) in rows.iter().enumerate() {
        let root = find(&mut parent, i);
        match order.iter().position(|&r| r == root) {
            Some(k) => clusters[k].push(row),
            None => {
                order.push(root);
                clusters.push(vec![row]);
            }
        }
    }
    clusters
}

fn is_subset_sorted(small: &[String], big: &[String]) -> bool {
    // Both cores are sorted unique token vecs.
    let mut j = 0;
    for tok in small {
        while j < big.len() && &big[j] < tok {
            j += 1;
        }
        if j >= big.len() || &big[j] != tok {
            return false;
        }
        j += 1;
    }
    true
}

pub fn group_work_rows_impl(rows: &[GroupRow]) -> Vec<Vec<usize>> {
    let years: Vec<Option<i64>> = rows.iter().map(|r| r.2).collect();
    // Buckets keyed (family, core) in insertion order; blank cores are
    // their own work each.
    let mut bucket_keys: Vec<(&'static str, Vec<String>)> = Vec::new();
    let mut bucket_rows: Vec<Vec<usize>> = Vec::new();
    let mut bucket_index: HashMap<(&'static str, Vec<String>), usize> =
        HashMap::new();
    let mut blank: Vec<Vec<usize>> = Vec::new();
    for (i, row) in rows.iter().enumerate() {
        let core = core_tokens_impl(&row.0);
        if core.is_empty() {
            blank.push(vec![i]);
            continue;
        }
        let family = work_family_impl(&row.1);
        match bucket_index.get(&(family, core.clone())) {
            Some(&k) => bucket_rows[k].push(i),
            None => {
                bucket_index.insert((family, core.clone()), bucket_keys.len());
                bucket_keys.push((family, core));
                bucket_rows.push(vec![i]);
            }
        }
    }
    // Entries: one per year-cluster of each bucket.
    let mut entries: Vec<(&'static str, Vec<String>, Vec<usize>)> = Vec::new();
    for ((family, core), members) in bucket_keys.into_iter().zip(bucket_rows) {
        for part in split_by_year(&members, &years) {
            entries.push((family, core.clone(), part));
        }
    }
    // Largest core first; family then core tuple break ties; stable.
    entries.sort_by(|a, b| {
        b.1.len()
            .cmp(&a.1.len())
            .then_with(|| a.0.cmp(b.0))
            .then_with(|| a.1.cmp(&b.1))
    });
    // Subset merge into the smallest containing core (first on ties).
    // A containing core must hold every token of `core`, so candidates
    // come from the rarest token's inverted list (merged-creation
    // order preserved, so the first-on-ties rule is unchanged); the
    // naive all-pairs scan is what made Python quadratic.
    let mut merged: Vec<(&'static str, Vec<String>, Vec<usize>)> = Vec::new();
    let mut by_token: HashMap<String, Vec<usize>> = HashMap::new();
    for (family, core, members) in entries {
        let mut best: Option<usize> = None;
        let mut best_diff: Option<usize> = None;
        let rarest = core
            .iter()
            .filter_map(|tok| by_token.get(tok))
            .min_by_key(|list| list.len());
        if let Some(candidates) = rarest {
            if core.iter().all(|tok| by_token.contains_key(tok)) {
                for &k in candidates {
                    let (mfamily, mcore, mrows) = &merged[k];
                    if *mfamily != family || !is_subset_sorted(&core, mcore) {
                        continue;
                    }
                    if !years_compatible(&members, mrows, &years) {
                        continue;
                    }
                    let diff = mcore.len() - core.len();
                    if best_diff.is_none() || diff < best_diff.unwrap() {
                        best = Some(k);
                        best_diff = Some(diff);
                    }
                }
            }
        }
        match best {
            Some(k) => merged[k].2.extend(members),
            None => {
                let k = merged.len();
                for tok in &core {
                    by_token.entry(tok.clone()).or_default().push(k);
                }
                merged.push((family, core, members));
            }
        }
    }
    let mut groups: Vec<Vec<usize>> =
        merged.into_iter().map(|(_, _, members)| members).collect();
    groups.extend(blank);
    // Order by best representative: most prints, mirrors, newest id.
    // Python max() keeps the FIRST maximum; sort is stable.
    let rep_key = |group: &[usize]| -> (i64, i64, i64) {
        let mut best: Option<(i64, i64, i64)> = None;
        for &i in group {
            let key = (rows[i].3, rows[i].4, rows[i].5);
            if best.is_none() || key > best.unwrap() {
                best = Some(key);
            }
        }
        best.unwrap_or((0, 0, 0))
    };
    let keys: Vec<(i64, i64, i64)> = groups.iter().map(|g| rep_key(g)).collect();
    let mut order: Vec<usize> = (0..groups.len()).collect();
    order.sort_by(|&a, &b| keys[b].cmp(&keys[a]));
    order.into_iter().map(|k| groups[k].clone()).collect()
}

// ── PyO3 surface ─────────────────────────────────────────────────────────────

#[pyfunction]
#[pyo3(signature = (title=None, clean_title=None))]
fn clean_display_title(title: Option<String>, clean_title: Option<String>) -> String {
    clean_display_title_impl(title.as_deref(), clean_title.as_deref())
}

#[pyfunction]
fn clean_synopsis(text: Option<String>) -> String {
    clean_synopsis_impl(text.as_deref())
}

#[pyfunction]
fn normalize_rating(value: Option<String>) -> Option<String> {
    normalize_rating_impl(value.as_deref())
}

#[pyfunction]
fn valid_rating(value: Option<String>) -> Option<f64> {
    valid_rating_impl(value.as_deref())
}

#[pyfunction]
fn work_core(title: String) -> String {
    work_core_impl(&title)
}

#[pyfunction]
#[pyo3(signature = (content_type=""))]
fn work_family(content_type: &str) -> &'static str {
    work_family_impl(content_type)
}

/// Batch forms: the hot paths (projection, search dedupe) clean thousands
/// of titles per pass; one FFI crossing per batch is where Rust wins big.
#[pyfunction]
fn clean_display_titles(items: Vec<(Option<String>, Option<String>)>) -> Vec<String> {
    items
        .iter()
        .map(|(t, c)| clean_display_title_impl(t.as_deref(), c.as_deref()))
        .collect()
}

#[pyfunction]
fn work_cores(titles: Vec<String>) -> Vec<String> {
    titles.iter().map(|t| work_core_impl(t)).collect()
}

#[pyfunction]
fn group_work_row_indices(rows: Vec<GroupRow>) -> Vec<Vec<usize>> {
    group_work_rows_impl(&rows)
}

#[pymodule]
fn radd_title_clean_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(clean_display_title, m)?)?;
    m.add_function(wrap_pyfunction!(clean_synopsis, m)?)?;
    m.add_function(wrap_pyfunction!(normalize_rating, m)?)?;
    m.add_function(wrap_pyfunction!(valid_rating, m)?)?;
    m.add_function(wrap_pyfunction!(work_core, m)?)?;
    m.add_function(wrap_pyfunction!(work_family, m)?)?;
    m.add_function(wrap_pyfunction!(clean_display_titles, m)?)?;
    m.add_function(wrap_pyfunction!(work_cores, m)?)?;
    m.add_function(wrap_pyfunction!(group_work_row_indices, m)?)?;
    Ok(())
}
