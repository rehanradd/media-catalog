//! Rust port of metadata/synopsis/title-cleaning leftovers (gradual
//! replacement #4): the serve-time list curation in `redact.py`
//! (`public_list`, `curate_genres`, `clean_text_list`, `clean_text_value`,
//! `is_placeholder_value`, `_clean_tokens`) and the pure text helpers in
//! `metadata_backfill.py` (`clean_text`, `split_names`, `parse_genres`,
//! `normalize_title`, `normalize_release_date`, `parse_year`).
//!
//! Measured premise (HATCH, 2026-12-12): `public_list` ~30.7us/row paid
//! per projected post row (LIST_KEYS in `redact.project`/`scrub`),
//! `curate_genres` ~6.5us + `clean_text_list` ~4.6us per detail/browse
//! row, `metadata_backfill.clean_text` ~58us on a synopsis-sized string,
//! `normalize_release_date` ~15us (strptime) in backfill passes.
//! `title_clean.py` proper is already Rust (#2); `group_work_rows` stays
//! Python (dict-shaped, search-page scale, not a batch text function).
//!
//! Python originals are untouched and remain the fallback; this is only
//! used via `meta_clean_fast.py` with `RADD_RUST_META_CLEAN=1`.

mod py_tables;
mod scrub;

use pyo3::prelude::*;
use std::collections::HashSet;

// ── Python str semantics ─────────────────────────────────────────────────────

pub(crate) fn py_space(c: char) -> bool {
    matches!(c,
        '\t' | '\n' | '\u{b}' | '\u{c}' | '\r' | ' '
        | '\u{1c}'..='\u{1f}' | '\u{85}' | '\u{a0}' | '\u{1680}'
        | '\u{2000}'..='\u{200a}' | '\u{2028}' | '\u{2029}'
        | '\u{202f}' | '\u{205f}' | '\u{3000}')
}

pub(crate) fn py_trim(s: &str) -> &str {
    s.trim_matches(py_space)
}

/// `" ".join(s.split())`
fn collapse_ws(s: &str) -> String {
    s.split(py_space)
        .filter(|p| !p.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

/// `re.sub(r"\s+", " ", s)` — Python re \s == py_space set (verified).
fn collapse_ws_keep_edges(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut in_ws = false;
    for c in s.chars() {
        if py_space(c) {
            if !in_ws {
                out.push(' ');
            }
            in_ws = true;
        } else {
            out.push(c);
            in_ws = false;
        }
    }
    out
}

fn casefold(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        if c.is_ascii() {
            out.push(c.to_ascii_lowercase());
            continue;
        }
        match py_tables::CASEFOLD_MAP.binary_search_by(|(k, _)| k.cmp(&c)) {
            Ok(i) => out.push_str(py_tables::CASEFOLD_MAP[i].1),
            Err(_) => out.push(c),
        }
    }
    out
}

/// ASCII-only lower is exact where used: the compared sets are ASCII and
/// any non-ASCII char simply never matches them (Python lower() of a
/// non-ASCII char cannot produce one of these ASCII tokens except
/// U+212A KELVIN -> k and U+0130 -> i+combining; neither can complete an
/// ASCII placeholder/denylist token on its own — checked in fuzz).
fn ascii_lower(s: &str) -> String {
    s.to_ascii_lowercase()
}

pub(crate) fn in_set(set: &[&str], v: &str) -> bool {
    set.binary_search(&v).is_ok()
}

// ── minimal exact-enough JSON (Python json.loads shapes we consume) ─────────
// Only the top-level shape and list items matter. Numbers keep their raw
// text: ints render exactly (Python str(int)); floats are guarded to the
// Python fallback by the wrapper where str(float) would be observable,
// except NaN/Infinity whose Python str is "nan"/"inf"/"-inf".

#[derive(Debug, Clone)]
enum Json {
    Str(String),
    Num(String), // Python str() rendering
    Bool(bool),
    Null,
    Arr(Vec<Json>),
    Obj,
}

struct Parser<'a> {
    b: &'a [u8],
    i: usize,
    guard: bool,
    depth: usize,
}

impl<'a> Parser<'a> {
    fn ws(&mut self) {
        // Python json whitespace: space, tab, \n, \r only.
        while self.i < self.b.len() && matches!(self.b[self.i], b' ' | b'\t' | b'\n' | b'\r') {
            self.i += 1;
        }
    }
    fn peek(&self) -> Option<u8> {
        self.b.get(self.i).copied()
    }
    fn value(&mut self) -> Option<Json> {
        self.ws();
        match self.peek()? {
            b'{' => self.object(),
            b'[' => self.array(),
            b'"' => self.string().map(Json::Str),
            b't' => self.lit("true", Json::Bool(true)),
            b'f' => self.lit("false", Json::Bool(false)),
            b'n' => self.lit("null", Json::Null),
            b'N' => {
                self.guard = true;
                self.lit("NaN", Json::Num("nan".into()))
            }
            b'I' => {
                self.guard = true;
                self.lit("Infinity", Json::Num("inf".into()))
            }
            b'-' if self.b[self.i..].starts_with(b"-Infinity") => {
                self.guard = true;
                self.i += 9;
                Some(Json::Num("-inf".into()))
            }
            b'-' | b'0'..=b'9' => self.number(),
            _ => None,
        }
    }
    fn lit(&mut self, s: &str, v: Json) -> Option<Json> {
        if self.b[self.i..].starts_with(s.as_bytes()) {
            self.i += s.len();
            Some(v)
        } else {
            None
        }
    }
    fn object(&mut self) -> Option<Json> {
        if self.depth > 0 {
            self.guard = true;
        }
        self.depth += 1;
        let r = self.object_inner();
        self.depth -= 1;
        r
    }
    fn object_inner(&mut self) -> Option<Json> {
        self.i += 1;
        self.ws();
        if self.peek() == Some(b'}') {
            self.i += 1;
            return Some(Json::Obj);
        }
        loop {
            self.ws();
            self.string()?;
            self.ws();
            if self.peek() != Some(b':') {
                return None;
            }
            self.i += 1;
            self.value()?;
            self.ws();
            match self.peek()? {
                b',' => self.i += 1,
                b'}' => {
                    self.i += 1;
                    return Some(Json::Obj);
                }
                _ => return None,
            }
        }
    }
    fn array(&mut self) -> Option<Json> {
        if self.depth > 0 {
            self.guard = true;
        }
        self.depth += 1;
        let r = self.array_inner();
        self.depth -= 1;
        r
    }
    fn array_inner(&mut self) -> Option<Json> {
        self.i += 1;
        let mut items = Vec::new();
        self.ws();
        if self.peek() == Some(b']') {
            self.i += 1;
            return Some(Json::Arr(items));
        }
        loop {
            items.push(self.value()?);
            self.ws();
            match self.peek()? {
                b',' => self.i += 1,
                b']' => {
                    self.i += 1;
                    return Some(Json::Arr(items));
                }
                _ => return None,
            }
        }
    }
    fn hex4(&mut self) -> Option<u32> {
        let s = self.b.get(self.i..self.i + 4)?;
        let mut v = 0u32;
        for &c in s {
            v = v * 16 + (c as char).to_digit(16)?;
        }
        self.i += 4;
        Some(v)
    }
    fn string(&mut self) -> Option<String> {
        if self.peek() != Some(b'"') {
            return None;
        }
        self.i += 1;
        let mut out = String::new();
        loop {
            let c = *self.b.get(self.i)?;
            match c {
                b'"' => {
                    self.i += 1;
                    return Some(out);
                }
                b'\\' => {
                    self.i += 1;
                    let e = *self.b.get(self.i)?;
                    self.i += 1;
                    match e {
                        b'"' => out.push('"'),
                        b'\\' => out.push('\\'),
                        b'/' => out.push('/'),
                        b'b' => out.push('\u{8}'),
                        b'f' => out.push('\u{c}'),
                        b'n' => out.push('\n'),
                        b'r' => out.push('\r'),
                        b't' => out.push('\t'),
                        b'u' => {
                            let hi = self.hex4()?;
                            if (0xD800..0xDC00).contains(&hi) {
                                // Surrogate pair; lone surrogates are
                                // guarded to Python by the wrapper.
                                if self.b.get(self.i) == Some(&b'\\')
                                    && self.b.get(self.i + 1) == Some(&b'u')
                                {
                                    self.i += 2;
                                    let lo = self.hex4()?;
                                    if (0xDC00..0xE000).contains(&lo) {
                                        let cp =
                                            0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00);
                                        out.push(char::from_u32(cp)?);
                                    } else {
                                        return None;
                                    }
                                } else {
                                    return None;
                                }
                            } else if (0xDC00..0xE000).contains(&hi) {
                                return None;
                            } else {
                                out.push(char::from_u32(hi)?);
                            }
                        }
                        _ => return None,
                    }
                }
                0x00..=0x1f => return None, // strict: control char in string
                _ => {
                    // Copy one UTF-8 char.
                    let rest = std::str::from_utf8(&self.b[self.i..]).ok()?;
                    let ch = rest.chars().next()?;
                    out.push(ch);
                    self.i += ch.len_utf8();
                }
            }
        }
    }
    fn number(&mut self) -> Option<Json> {
        let start = self.i;
        if self.peek() == Some(b'-') {
            self.i += 1;
        }
        match self.peek()? {
            b'0' => self.i += 1,
            b'1'..=b'9' => {
                while matches!(self.peek(), Some(b'0'..=b'9')) {
                    self.i += 1;
                }
            }
            _ => return None,
        }
        let mut is_float = false;
        if self.peek() == Some(b'.') {
            is_float = true;
            self.i += 1;
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return None;
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.i += 1;
            }
        }
        if matches!(self.peek(), Some(b'e' | b'E')) {
            is_float = true;
            self.i += 1;
            if matches!(self.peek(), Some(b'+' | b'-')) {
                self.i += 1;
            }
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return None;
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.i += 1;
            }
        }
        let raw = std::str::from_utf8(&self.b[start..self.i]).ok()?;
        if is_float {
            self.guard = true;
            // str(float) exactness is wrapper-guarded where observable;
            // category-token path only needs first-char behaviour.
            let v: f64 = raw.parse().ok()?;
            Some(Json::Num(py_float_str(v)))
        } else if raw == "-0" {
            Some(Json::Num("0".into()))
        } else {
            Some(Json::Num(raw.to_string()))
        }
    }
}

/// Python str(float) approximation: exact for inf/nan and the common
/// decimal shapes; wrapper guards float-bearing JSON where the exact
/// repr is observable in output (list-item paths).
fn py_float_str(v: f64) -> String {
    if v.is_nan() {
        return "nan".into();
    }
    if v.is_infinite() {
        return if v > 0.0 { "inf".into() } else { "-inf".into() };
    }
    if v == v.trunc() && v.abs() < 1e16 {
        return format!("{:.1}", v);
    }
    let s = format!("{}", v);
    s
}

fn json_loads(text: &str) -> Option<Json> {
    json_loads_guarded(text).map(|(v, _)| v)
}

/// (value, guard) — guard=true when Python str() of a parsed item
/// would not be reproduced exactly (float/nested/NaN/Infinity);
/// list-item callers then fall back to Python for that item.
fn json_loads_guarded(text: &str) -> Option<(Json, bool)> {
    let mut p = Parser { b: text.as_bytes(), i: 0, guard: false, depth: 0 };
    let v = p.value()?;
    p.ws();
    if p.i == p.b.len() {
        Some((v, p.guard))
    } else {
        None
    }
}

/// Python str() of a JSON scalar as _list_items/parse_genres apply it.
/// Nested arr/obj str() is wrapper-guarded to Python.
fn json_scalar_str(v: &Json) -> String {
    match v {
        Json::Str(s) => s.clone(),
        Json::Num(n) => n.clone(),
        Json::Bool(true) => "True".into(),
        Json::Bool(false) => "False".into(),
        Json::Null => "None".into(),
        Json::Arr(_) | Json::Obj => String::new(),
    }
}

/// json.dumps(list_of_str, ensure_ascii=False) — separators (', ', ': ').
fn json_dumps_str_list(items: &[String]) -> String {
    let mut out = String::from("[");
    for (idx, item) in items.iter().enumerate() {
        if idx > 0 {
            out.push_str(", ");
        }
        out.push('"');
        for c in item.chars() {
            match c {
                '"' => out.push_str("\\\""),
                '\\' => out.push_str("\\\\"),
                '\n' => out.push_str("\\n"),
                '\r' => out.push_str("\\r"),
                '\t' => out.push_str("\\t"),
                '\u{8}' => out.push_str("\\b"),
                '\u{c}' => out.push_str("\\f"),
                c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
                c => out.push(c),
            }
        }
        out.push('"');
    }
    out.push(']');
    out
}

// ── redact.py twins ──────────────────────────────────────────────────────────

fn is_placeholder(text: &str) -> bool {
    let token = casefold(&collapse_ws(text));
    token.is_empty() || in_set(py_tables::PLACEHOLDER_VALUES, &token)
}

/// Encoded value: (kind, list_items_str, text)
/// kind 0 = None, 1 = list/tuple (items pre-str()'d by wrapper),
/// kind 2 = other (text = str(value)).
type Encoded = (i64, Vec<String>, Option<String>);

fn list_items(value: &Encoded) -> Option<Vec<String>> {
    match value.0 {
        0 => Some(Vec::new()),
        1 => Some(
            value
                .1
                .iter()
                .map(|v| py_trim(v).to_string())
                .filter(|v| !v.is_empty())
                .collect(),
        ),
        _ => {
            let raw = value.2.as_deref().unwrap_or("");
            if raw.is_empty() {
                return Some(Vec::new()); // value == "" check in Python
            }
            let text = py_trim(raw);
            if text.is_empty() {
                return Some(Vec::new());
            }
            if text.starts_with('[') || text.starts_with('{') {
                match json_loads_guarded(text) {
                    Some((Json::Arr(items), guard)) => {
                        if guard {
                            return None;
                        }
                        return Some(
                            items
                                .iter()
                                .map(|v| py_trim(&json_scalar_str(v)).to_string())
                                .filter(|v| !v.is_empty())
                                .collect(),
                        );
                    }
                    Some((Json::Str(s), _)) => {
                        let t = py_trim(&s);
                        return Some(if t.is_empty() {
                            Vec::new()
                        } else {
                            vec![t.to_string()]
                        });
                    }
                    _ => {}
                }
            }
            Some(
                text.split([',', ';', '|', '/'])
                    .filter(|p| !py_trim(p).is_empty())
                    .map(|p| py_trim(py_trim(p).trim_matches('"')).to_string())
                    .collect(),
            )
        }
    }
}

fn curate_genres(value: &Encoded) -> Option<Vec<String>> {
    let mut out = Vec::new();
    for item in list_items(value)? {
        let token = casefold(&collapse_ws(&item));
        if token.is_empty()
            || in_set(py_tables::PLACEHOLDER_VALUES, &token)
            || in_set(py_tables::GENRE_DENYLIST, &token)
            || token.starts_with("adapted from")
        {
            continue;
        }
        if token == "animes" {
            out.push("Anime".to_string());
        } else {
            out.push(py_trim(&item).to_string());
        }
    }
    Some(out)
}

fn has_markup(text: &str) -> bool {
    // _MARKUP_RE = [{}\"\\]|://|@type|<[^>]*>
    let b = text.as_bytes();
    let mut i = 0;
    while i < b.len() {
        match b[i] {
            b'{' | b'}' | b'"' | b'\\' => return true,
            b':' if text[i..].starts_with("://") => return true,
            b'@' if text[i..].starts_with("@type") => return true,
            b'<' => {
                if text[i + 1..].contains('>') {
                    return true;
                }
            }
            _ => {}
        }
        i += 1;
    }
    false
}

fn nfkd_fold(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        if c.is_ascii() {
            out.push(c);
            continue;
        }
        match py_tables::NFKD_FOLD_MAP.binary_search_by(|(k, _)| k.cmp(&c)) {
            Ok(i) => out.push_str(py_tables::NFKD_FOLD_MAP[i].1),
            Err(_) => out.push(c),
        }
    }
    out
}

/// _category_token over an already-str()'d raw; kind 0 = bool/non-scalar.
fn category_token(kind: i64, raw: &str, needles: &scrub::Needles) -> Option<String> {
    if kind == 0 {
        return None;
    }
    if has_markup(raw) {
        return None;
    }
    let token = scrub::scrub_text(raw, needles)
        .trim_matches(|c| matches!(c, ' ' | '.' | ',' | ':' | ';' | '·' | '-' | '–' | '—' | '|' | '&' | '"' | '\'' | '(' | ')'))
        .to_string();
    let folded = nfkd_fold(&token);
    let flen = folded.chars().count();
    if !(2..=40).contains(&flen) {
        return None;
    }
    // _CATEGORY_RE ^[A-Za-z][A-Za-z0-9 '&/()\-]*$
    let mut chars = folded.chars();
    match chars.next() {
        Some(c) if c.is_ascii_alphabetic() => {}
        _ => return None,
    }
    if !chars.all(|c| {
        c.is_ascii_alphanumeric() || matches!(c, ' ' | '\'' | '&' | '/' | '(' | ')' | '-')
    }) {
        return None;
    }
    if folded.matches('-').count() > 1 {
        return None;
    }
    let lowered = ascii_lower(&folded);
    if in_set(py_tables::BLANK_TOKENS, &lowered)
        || in_set(py_tables::PLACEHOLDER_VALUES, &lowered)
        || in_set(py_tables::JUNK_TOKENS, &lowered)
        || in_set(py_tables::GENRE_DENYLIST, &lowered)
        || lowered.starts_with("adapted from")
    {
        return None;
    }
    if lowered == "animes" {
        Some("Anime".to_string())
    } else {
        Some(token)
    }
}

fn clean_tokens(items: &[(i64, String)], needles: &scrub::Needles) -> Vec<String> {
    let mut seen: Vec<(String, String)> = Vec::new();
    let mut keys: HashSet<String> = HashSet::new();
    for (kind, raw) in items {
        if let Some(token) = category_token(*kind, raw, needles) {
            let key = ascii_lower(&token);
            if keys.insert(key.clone()) {
                seen.push((key, token));
            }
        }
    }
    seen.into_iter().take(12).map(|(_, v)| v).collect()
}

fn public_list(value: Option<&str>, needles: &scrub::Needles) -> String {
    let raw = match value {
        None => return String::new(),
        Some(v) => v,
    };
    let text = py_trim(raw);
    if text.is_empty() {
        return String::new();
    }
    match json_loads(text) {
        Some(Json::Arr(items)) => {
            let typed: Vec<(i64, String)> = items
                .iter()
                .map(|v| match v {
                    Json::Str(s) => (1, s.clone()),
                    Json::Num(n) => (2, n.clone()),
                    _ => (0, String::new()),
                })
                .collect();
            json_dumps_str_list(&clean_tokens(&typed, needles))
        }
        _ => {
            let parts: Vec<(i64, String)> = text
                .split([',', ';'])
                .map(|t| py_trim(t))
                .filter(|t| !t.is_empty())
                .map(|t| (1, t.to_string()))
                .collect();
            clean_tokens(&parts, needles).join(", ")
        }
    }
}

// ── metadata_backfill.py twins ───────────────────────────────────────────────

fn mb_clean_text(value: Option<&str>, max_len: i64) -> Option<String> {
    let raw = value?;
    let text = py_trim(&collapse_ws_keep_edges(raw)).to_string();
    if text.is_empty() || in_set(py_tables::MB_PLACEHOLDERS, &ascii_lower(&text)) {
        return None;
    }
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len() as i64;
    let end = if max_len < 0 {
        (n + max_len).max(0)
    } else {
        max_len.min(n)
    };
    Some(chars[..end as usize].iter().collect())
}

fn mb_split_names(value: &Encoded) -> Option<Vec<String>> {
    let raw_items: Vec<String> = match value.0 {
        0 => return Some(Vec::new()),
        1 => value.1.clone(),
        _ => {
            let text = py_trim(value.2.as_deref().unwrap_or(""));
            if text.is_empty() || in_set(py_tables::MB_PLACEHOLDERS, &ascii_lower(text)) {
                return Some(Vec::new());
            }
            if text.starts_with('[') {
                match json_loads_guarded(text) {
                    Some((Json::Arr(items), guard)) => {
                        if guard {
                            return None;
                        }
                        items.iter().map(json_scalar_str).collect()
                    }
                    _ => text
                        .split([',', '/', '|', ';'])
                        .map(|s| s.to_string())
                        .collect(),
                }
            } else {
                text.split([',', '/', '|', ';'])
                    .map(|s| s.to_string())
                    .collect()
            }
        }
    };
    let mut names: Vec<String> = Vec::new();
    for item in raw_items {
        let collapsed = collapse_ws_keep_edges(&item);
        let name = collapsed
            .trim_matches(|c| matches!(c, ' ' | '\t' | '\r' | '\n' | '"' | '\''))
            .to_string();
        if !name.is_empty()
            && !in_set(py_tables::MB_PLACEHOLDERS, &ascii_lower(&name))
            && !names.contains(&name)
        {
            names.push(name);
        }
    }
    Some(names)
}

fn mb_parse_genres(value: &Encoded) -> Option<Vec<String>> {
    match value.0 {
        0 => Some(Vec::new()),
        1 => Some(value.1.clone()),
        _ => {
            let text = py_trim(value.2.as_deref().unwrap_or(""));
            if text.is_empty() || in_set(py_tables::MB_PLACEHOLDERS, &ascii_lower(text)) {
                return Some(Vec::new());
            }
            match json_loads_guarded(text) {
                Some((Json::Arr(items), guard)) => {
                    if guard {
                        None
                    } else {
                        Some(items.iter().map(json_scalar_str).collect())
                    }
                }
                Some(_) => Some(Vec::new()),
                None => Some(vec![text.to_string()]),
            }
        }
    }
}

const NOISE_PHRASES: &[&str] = &[
    "hindi dubbed", "hindi-dubbed", "dual audio", "dual-audio",
    "english dubbed", "web-dl", "web dl",
];
const NOISE_WORDS: &[&str] = &[
    "uncut", "unrated", "hdrip", "webrip", "bluray", "hdts", "hdcam",
    "hevc", "x264", "x265", "480p", "720p", "1080p", "2160p", "4k",
];

fn mb_normalize_title(title: &str) -> String {
    // str.lower() then only [a-z0-9 ] survives: map İ->i, Kelvin->k
    // (their lower() starts with an ASCII letter), ASCII lower, rest as-is
    // (non-ASCII becomes space in the regex step below).
    let mut lowered = String::with_capacity(title.len());
    for c in title.chars() {
        match c {
            '\u{130}' => lowered.push_str("i\u{307}"),
            '\u{212a}' => lowered.push('k'),
            c => lowered.extend(c.to_lowercase()),
        }
    }
    // re.sub(r"\(\s*(19\d{2}|20\d{2})\s*\)", " ", text)
    let chars: Vec<char> = lowered.chars().collect();
    let mut text = String::with_capacity(lowered.len());
    let mut i = 0;
    while i < chars.len() {
        if chars[i] == '(' {
            let mut j = i + 1;
            while j < chars.len() && py_space(chars[j]) {
                j += 1;
            }
            let digits: String = chars[j..].iter().take(4).collect();
            let year_ok = digits.len() == 4
                && digits.chars().all(|c| c.is_ascii_digit())
                && (digits.starts_with("19") || digits.starts_with("20"));
            if year_ok {
                let mut k = j + 4;
                while k < chars.len() && py_space(chars[k]) {
                    k += 1;
                }
                if k < chars.len() && chars[k] == ')' {
                    text.push(' ');
                    i = k + 1;
                    continue;
                }
            }
        }
        text.push(chars[i]);
        i += 1;
    }
    for phrase in NOISE_PHRASES {
        text = text.replace(phrase, " ");
    }
    // re.sub(r"[^a-z0-9 ]+", " ", text)
    let mut spaced = String::with_capacity(text.len());
    let mut in_bad = false;
    for c in text.chars() {
        if c.is_ascii_lowercase() || c.is_ascii_digit() || c == ' ' {
            spaced.push(c);
            in_bad = false;
        } else if !in_bad {
            spaced.push(' ');
            in_bad = true;
        }
    }
    spaced
        .split(' ')
        .filter(|w| !w.is_empty() && !NOISE_WORDS.contains(w))
        .collect::<Vec<_>>()
        .join(" ")
}

fn days_in_month(y: i64, m: i64) -> i64 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if (y % 4 == 0 && y % 100 != 0) || y % 400 == 0 {
                29
            } else {
                28
            }
        }
        _ => 0,
    }
}

fn valid_date(y: i64, m: i64, d: i64) -> bool {
    (1..=12).contains(&m) && d >= 1 && d <= days_in_month(y, m)
}

const MONTHS_FULL: &[&str] = &[
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
];
const MONTHS_ABBR: &[&str] = &[
    "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
    "nov", "dec",
];

/// strptime field scan helpers. Python strptime: %d = 1-2 digits,
/// %Y = 1-4 digits (zero-padded on output via date), %b/%B month names
/// case-insensitive, literal whitespace in format matches any run of
/// whitespace (including none? no: \s+ in the generated regex... in
/// CPython _strptime, whitespace in format becomes \s+).
struct Scan<'a> {
    chars: Vec<char>,
    i: usize,
    _m: std::marker::PhantomData<&'a ()>,
}

impl Scan<'_> {
    fn ws_plus(&mut self) -> bool {
        let start = self.i;
        while self.i < self.chars.len() && py_space(self.chars[self.i]) {
            self.i += 1;
        }
        self.i > start
    }
    fn digits(&mut self, max: usize) -> Option<i64> {
        let start = self.i;
        let mut v: i64 = 0;
        while self.i < self.chars.len()
            && self.i - start < max
            && self.chars[self.i].is_ascii_digit()
        {
            v = v * 10 + (self.chars[self.i] as i64 - '0' as i64);
            self.i += 1;
        }
        if self.i == start {
            None
        } else {
            Some(v)
        }
    }
    fn month(&mut self, full: bool) -> Option<i64> {
        // Longest match wins (September before Sep in %B; %b also accepts
        // full names in CPython? No: %b regex is abbrev alternation only,
        // but 'Sept' fails. %B accepts full only.)
        let rest: String = self.chars[self.i..].iter().collect::<String>().to_lowercase();
        let names = if full { MONTHS_FULL } else { MONTHS_ABBR };
        let mut best: Option<(usize, i64)> = None;
        for (idx, name) in names.iter().enumerate() {
            if rest.starts_with(name) {
                let l = name.len();
                if best.map_or(true, |(bl, _)| l > bl) {
                    best = Some((l, idx as i64 + 1));
                }
            }
        }
        let (l, m) = best?;
        self.i += l;
        Some(m)
    }
    fn lit(&mut self, c: char) -> bool {
        if self.chars.get(self.i) == Some(&c) {
            self.i += 1;
            true
        } else {
            false
        }
    }
    fn done(&self) -> bool {
        self.i == self.chars.len()
    }
}

fn try_date_formats(text: &str) -> Option<(i64, i64, i64)> {
    // ("%d %b %Y", "%d %B %Y", "%B %d, %Y", "%b %d, %Y", "%d-%b-%Y")
    for fmt in 0..5 {
        let mut s = Scan { chars: text.chars().collect(), i: 0, _m: std::marker::PhantomData };
        let parsed = (|| -> Option<(i64, i64, i64)> {
            let (d, m, y);
            match fmt {
                0 | 1 => {
                    d = s.digits(2)?;
                    if !s.ws_plus() { return None; }
                    m = s.month(fmt == 1)?;
                    if !s.ws_plus() { return None; }
                    y = s.digits(4)?;
                }
                2 | 3 => {
                    m = s.month(fmt == 2)?;
                    if !s.ws_plus() { return None; }
                    d = s.digits(2)?;
                    if !s.lit(',') { return None; }
                    if !s.ws_plus() { return None; }
                    y = s.digits(4)?;
                }
                _ => {
                    d = s.digits(2)?;
                    if !s.lit('-') { return None; }
                    m = s.month(false)?;
                    if !s.lit('-') { return None; }
                    y = s.digits(4)?;
                }
            }
            if s.done() {
                Some((y, m, d))
            } else {
                None
            }
        })();
        if let Some((y, m, d)) = parsed {
            if valid_date(y, m, d) {
                return Some((y, m, d));
            }
            // Python: strptime itself raises on impossible dates, so the
            // loop continues to the next format; final answer None.
        }
    }
    None
}

fn mb_normalize_release_date(value: Option<&str>) -> Option<String> {
    let raw = value?;
    let text = py_trim(raw);
    // parse_release_date: fullmatch (19|20)\d\d-\d\d-\d\d, real date.
    let b = text.as_bytes();
    if b.len() == 10
        && (text.starts_with("19") || text.starts_with("20"))
        && b[4] == b'-'
        && b[7] == b'-'
        && text[..4].chars().all(|c| c.is_ascii_digit())
        && text[5..7].chars().all(|c| c.is_ascii_digit())
        && text[8..10].chars().all(|c| c.is_ascii_digit())
    {
        let y: i64 = text[..4].parse().ok()?;
        let m: i64 = text[5..7].parse().ok()?;
        let d: i64 = text[8..10].parse().ok()?;
        if valid_date(y, m, d) {
            return if y <= 2027 { Some(text.to_string()) } else { None };
        }
        // parse_release_date None -> falls through to strptime formats,
        // which cannot match ISO shape; result None either way.
        return None;
    }
    let (y, m, d) = try_date_formats(text)?;
    if (1900..=2027).contains(&y) {
        Some(format!("{:04}-{:02}-{:02}", y, m, d))
    } else {
        None
    }
}

fn mb_parse_year(kind: i64, text: &str) -> Option<i64> {
    // kind 0 None/bool, 1 int (text = decimal), 2 other str(value)
    let year = match kind {
        0 => return None,
        1 => text.parse::<i64>().ok()?,
        _ => {
            // re.search(r"\b(19\d{2}|20\d{2})\b", text) — \b is Unicode
            // word boundary; word chars = alnum + underscore (approx via
            // char::is_alphanumeric, exact for the ASCII-adjacent cases
            // that decide digit boundaries in practice; fuzz covers).
            let chars: Vec<char> = text.chars().collect();
            let word = |c: char| c == '_' || c.is_alphanumeric();
            let mut found = None;
            for i in 0..chars.len().saturating_sub(3) {
                let w: String = chars[i..i + 4].iter().collect();
                if w.chars().all(|c| c.is_ascii_digit())
                    && (w.starts_with("19") || w.starts_with("20"))
                    && (i == 0 || !word(chars[i - 1]))
                    && (i + 4 == chars.len() || !word(chars[i + 4]))
                {
                    found = w.parse::<i64>().ok();
                    break;
                }
            }
            found?
        }
    };
    if (1900..=2100).contains(&year) {
        Some(year)
    } else {
        None
    }
}

// ── PyO3 batch surface ───────────────────────────────────────────────────────

#[pyfunction]
fn is_placeholder_batch(values: Vec<Option<String>>) -> Vec<bool> {
    values
        .iter()
        .map(|v| match v {
            None => true,
            Some(t) => is_placeholder(t),
        })
        .collect()
}

#[pyfunction]
fn clean_text_value_batch(values: Vec<Option<String>>) -> Vec<Option<String>> {
    values
        .iter()
        .map(|v| match v {
            None => None,
            Some(t) => {
                let text = py_trim(t);
                if is_placeholder(text) {
                    None
                } else {
                    Some(text.to_string())
                }
            }
        })
        .collect()
}

#[pyfunction]
fn clean_text_list_batch(values: Vec<Encoded>) -> Vec<Option<Vec<String>>> {
    values
        .iter()
        .map(|v| {
            list_items(v).map(|items| {
                items
                    .into_iter()
                    .filter(|item| !is_placeholder(item))
                    .collect()
            })
        })
        .collect()
}

#[pyfunction]
fn curate_genres_batch(values: Vec<Encoded>) -> Vec<Option<Vec<String>>> {
    values.iter().map(curate_genres).collect()
}

#[pyfunction]
fn public_list_batch(values: Vec<Option<String>>, needles: Vec<String>) -> Vec<String> {
    let needles = scrub::Needles::new(needles);
    values
        .iter()
        .map(|v| public_list(v.as_deref(), &needles))
        .collect()
}

#[pyfunction]
fn scrub_text_batch(values: Vec<String>, needles: Vec<String>) -> Vec<String> {
    let needles = scrub::Needles::new(needles);
    values.iter().map(|v| scrub::scrub_text(v, &needles)).collect()
}

#[pyfunction]
fn clean_tokens_batch(
    values: Vec<Vec<(i64, String)>>,
    needles: Vec<String>,
) -> Vec<Vec<String>> {
    let needles = scrub::Needles::new(needles);
    values.iter().map(|v| clean_tokens(v, &needles)).collect()
}

#[pyfunction]
fn mb_clean_text_batch(values: Vec<Option<String>>, max_len: i64) -> Vec<Option<String>> {
    values
        .iter()
        .map(|v| mb_clean_text(v.as_deref(), max_len))
        .collect()
}

#[pyfunction]
fn mb_split_names_batch(values: Vec<Encoded>) -> Vec<Option<Vec<String>>> {
    values.iter().map(mb_split_names).collect()
}

#[pyfunction]
fn mb_parse_genres_batch(values: Vec<Encoded>) -> Vec<Option<Vec<String>>> {
    values.iter().map(mb_parse_genres).collect()
}

#[pyfunction]
fn mb_normalize_title_batch(values: Vec<String>) -> Vec<String> {
    values.iter().map(|v| mb_normalize_title(v)).collect()
}

#[pyfunction]
fn mb_normalize_release_date_batch(values: Vec<Option<String>>) -> Vec<Option<String>> {
    values
        .iter()
        .map(|v| mb_normalize_release_date(v.as_deref()))
        .collect()
}

#[pyfunction]
fn mb_parse_year_batch(values: Vec<(i64, String)>) -> Vec<Option<i64>> {
    values.iter().map(|(k, t)| mb_parse_year(*k, t)).collect()
}

#[pymodule]
fn radd_meta_clean_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(is_placeholder_batch, m)?)?;
    m.add_function(wrap_pyfunction!(clean_text_value_batch, m)?)?;
    m.add_function(wrap_pyfunction!(clean_text_list_batch, m)?)?;
    m.add_function(wrap_pyfunction!(curate_genres_batch, m)?)?;
    m.add_function(wrap_pyfunction!(public_list_batch, m)?)?;
    m.add_function(wrap_pyfunction!(scrub_text_batch, m)?)?;
    m.add_function(wrap_pyfunction!(clean_tokens_batch, m)?)?;
    m.add_function(wrap_pyfunction!(mb_clean_text_batch, m)?)?;
    m.add_function(wrap_pyfunction!(mb_split_names_batch, m)?)?;
    m.add_function(wrap_pyfunction!(mb_parse_genres_batch, m)?)?;
    m.add_function(wrap_pyfunction!(mb_normalize_title_batch, m)?)?;
    m.add_function(wrap_pyfunction!(mb_normalize_release_date_batch, m)?)?;
    m.add_function(wrap_pyfunction!(mb_parse_year_batch, m)?)?;
    Ok(())
}
