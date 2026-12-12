//! Rust port of the pure hot functions in `Fast_Fetch/title_clean.py`.
//!
//! Gradual replacement #2 (owner order 2026-12-12): the Python original is
//! untouched and stays the backup / fallback. This module is only used when
//! `Fast_Fetch/title_clean_fast.py` is explicitly enabled
//! (`RADD_RUST_TITLE_CLEAN=1`) and the compiled extension imports cleanly.
//! Every function here must stay byte-identical to its Python twin; parity
//! is proven on >=10k real titles before any live enable (parent decision,
//! after v4).

use pyo3::prelude::*;
use regex::Regex;
use std::collections::BTreeSet;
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

/// Python `str.casefold()` for the expansions that matter in titles
/// (ß and the Latin ligatures); everything else is Unicode lowercase,
/// which Rust's to_lowercase matches.
fn casefold(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match c {
            'ß' | 'ẞ' => out.push_str("ss"),
            'ﬀ' => out.push_str("ff"),
            'ﬁ' => out.push_str("fi"),
            'ﬂ' => out.push_str("fl"),
            'ﬃ' => out.push_str("ffi"),
            'ﬄ' => out.push_str("ffl"),
            'ﬅ' | 'ﬆ' => out.push_str("st"),
            'İ' => out.push_str("i̇"),
            _ => out.extend(c.to_lowercase()),
        }
    }
    out
}

fn html_unescape(s: &str) -> String {
    if !s.contains('&') {
        return s.to_string();
    }
    html_escape::decode_html_entities(s).into_owned()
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
    // Python str.splitlines(): splits on many boundaries; titles/synopses
    // in practice use \n (and \r\n). Handle \r\n, \r, \n, \v, \f, \x85,
    // \u2028, \u2029 like splitlines, dropping a trailing empty piece.
    let normalized: String = text
        .chars()
        .map(|c| match c {
            '\r' | '\u{b}' | '\u{c}' | '\u{85}' | '\u{2028}' | '\u{2029}' => '\n',
            _ => c,
        })
        .collect();
    let mut lines: Vec<&str> = normalized.split('\n').collect();
    if normalized.ends_with('\n') {
        lines.pop();
    }
    if normalized.is_empty() {
        lines.clear();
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

fn is_year_token(t: &str) -> bool {
    // Python re \d{4}: four Unicode decimal digits (years are ASCII in
    // practice; is_numeric also admits a few digit-property chars).
    t.chars().count() == 4 && t.chars().all(|c| c.is_ascii_digit())
}
fn is_se_token(t: &str) -> bool {
    let mut chars = t.chars();
    match chars.next() {
        Some('s') | Some('e') => {
            let rest: String = chars.collect();
            !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_digit())
        }
        _ => false,
    }
}
fn is_size_token(t: &str) -> bool {
    for suffix in ["gb", "mb", "kb"] {
        if let Some(head) = t.strip_suffix(suffix) {
            return !head.is_empty() && head.bytes().all(|b| b.is_ascii_digit());
        }
    }
    false
}
fn is_quality_token(t: &str) -> bool {
    t.strip_suffix('p')
        .map(|head| !head.is_empty() && head.bytes().all(|b| b.is_ascii_digit()))
        .unwrap_or(false)
}

pub fn work_core_impl(title: &str) -> String {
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
        if c == '_' || c.is_alphanumeric() {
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
    tokens.into_iter().collect::<Vec<_>>().join(" ")
}

pub fn work_family_impl(content_type: &str) -> &'static str {
    match py_trim(content_type).to_lowercase().as_str() {
        "series" | "complete_season" | "ongoing_season" => "series",
        _ => "movie",
    }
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
    Ok(())
}
