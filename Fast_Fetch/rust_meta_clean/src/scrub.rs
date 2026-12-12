use crate::{in_set, py_space, py_trim, py_tables};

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


// ── redact.scrub_text twin ───────────────────────────────────────────────────
// Cold cost measured 2026-12-12: ~52us/unique string (memoized in
// Python, so repeats are ~0.2us; batch callers with fresh titles pay
// full price). Needles are passed per batch by the wrapper from
// redact._NEEDLES_BY_LENGTH so set_needles() vocabulary changes stay
// exact. Regexes are hand-implemented to Python re semantics.

fn decode_entities(text: &str) -> String {
    if !text.contains('&') {
        return text.to_string();
    }
    html_unescape(&html_unescape(text)).replace('\u{a0}', " ")
}

fn lower(s: &str) -> String {
    // Python str.lower(): context-sensitive final sigma handled by
    // Rust str::to_lowercase; İ/Kelvin agree.
    if s.is_ascii() {
        s.to_ascii_lowercase()
    } else {
        s.to_lowercase()
    }
}

fn char_lower_eq(c: char, lower_ascii: char) -> bool {
    if c.is_ascii() {
        c.to_ascii_lowercase() == lower_ascii
    } else {
        lower(&c.to_string()) == lower_ascii.to_string()
    }
}

fn split_ws(s: &str) -> Vec<&str> {
    s.split(py_space).filter(|p| !p.is_empty()).collect()
}

/// _PURE_DESCRIPTOR_RE full-string match (IGNORECASE).
fn pure_descriptor(text: &str) -> bool {
    if text.len() > 24 && !lower(text).starts_with("server") {
        return false;
    }
    // ^(?:(?:google\s+)?(?:drive|gdrive|g[- ]?drive)|direct\s+links?
    //   |online\s+streams?|server\s*\d*|stream(?:\s+server)?|links?
    //   |single\s+server\s+links?|(?:watch|play)\s+online
    //   |all\s+direct\s+links?)$
    let t = lower(text);
    let words: Vec<&str> = t.split(py_space).filter(|p| !p.is_empty()).collect();
    // Note: regex is anchored; leading/trailing space fails except
    // server\s*\d* trailing digits. Reconstruct exactness: the match
    // must cover the whole string, so reject outer whitespace unless
    // the pattern itself can absorb it (only \s* in server branch,
    // internal). Simplest: require text == trimmed-join shape check
    // via word sequence + no leading/trailing ws.
    if text.starts_with(py_space) || text.ends_with(py_space) {
        // "server " -> server\s*\d* matches with trailing space.
        let tt = t.trim_end_matches(py_space);
        if !(tt == "server" && t[6..].chars().all(py_space)) {
            return false;
        }
        return true;
    }
    match words.as_slice() {
        ["drive"] | ["gdrive"] | ["g-drive"] | ["g", "drive"] => true,
        ["google", "drive"] | ["google", "gdrive"] | ["google", "g-drive"]
        | ["google", "g", "drive"] => true,
        ["direct", "link"] | ["direct", "links"] => true,
        ["online", "stream"] | ["online", "streams"] => true,
        ["stream"] | ["stream", "server"] => true,
        ["link"] | ["links"] => true,
        ["single", "server", "link"] | ["single", "server", "links"] => true,
        ["watch", "online"] | ["play", "online"] => true,
        ["all", "direct", "link"] | ["all", "direct", "links"] => true,
        ["server"] => true,
        [w] if w.starts_with("server")
            && w[6..].chars().all(|c| c.is_ascii_digit()) =>
        {
            true
        }
        ["server", n] if n.chars().all(|c| c.is_ascii_digit()) => true,
        _ => false,
    }
}

/// _SERVER_TAIL_RE.sub("", out): leftmost match cut to end (.*$ no DOTALL:
/// match cannot cross \n; $ also matches before a trailing \n).
fn server_tail_cut(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    // Try each position as the \s+ start; preceding char must be \S.
    for start in 1..n {
        if py_space(chars[start - 1]) || !py_space(chars[start]) {
            continue;
        }
        let mut i = start;
        while i < n && py_space(chars[i]) {
            i += 1;
        }
        if server_tail_at(&chars, i) {
            // \b.*$ : rest of line must reach end (or trailing \n).
            // .* cannot cross \n, so a \n inside the tail kills this
            // match position unless it is the final char.
            let tail: String = chars[start..].iter().collect();
            if tail.contains('\n') && !tail.ends_with('\n')
                || tail.matches('\n').count() > 1
            {
                continue;
            }
            return chars[..start].iter().collect();
        }
    }
    text.to_string()
}

fn word_at(chars: &[char], i: usize, word: &str) -> Option<usize> {
    let w: Vec<char> = word.chars().collect();
    if i + w.len() > chars.len() {
        return None;
    }
    for (k, wc) in w.iter().enumerate() {
        if !char_lower_eq(chars[i + k], *wc) {
            return None;
        }
    }
    Some(i + w.len())
}

fn ws_plus_at(chars: &[char], mut i: usize) -> Option<usize> {
    let start = i;
    while i < chars.len() && py_space(chars[i]) {
        i += 1;
    }
    if i > start {
        Some(i)
    } else {
        None
    }
}

fn boundary_after(chars: &[char], i: usize) -> bool {
    // \b after a word char: next is non-word or end. Python \w Unicode.
    match chars.get(i) {
        None => true,
        Some(c) => !(*c == '_' || c.is_alphanumeric()),
    }
}

fn server_tail_at(chars: &[char], i: usize) -> bool {
    // stream\s+(server|movie|link)
    if let Some(j) = word_at(chars, i, "stream") {
        if let Some(k) = ws_plus_at(chars, j) {
            for w in ["server", "movie", "link"] {
                if let Some(e) = word_at(chars, k, w) {
                    if boundary_after(chars, e) {
                        return true;
                    }
                }
            }
        }
    }
    // server\s+\d+
    if let Some(j) = word_at(chars, i, "server") {
        if let Some(mut k) = ws_plus_at(chars, j) {
            let start = k;
            while k < chars.len() && chars[k].is_ascii_digit() {
                k += 1;
            }
            if k > start && boundary_after(chars, k) {
                return true;
            }
        }
        // server\b(?=\s*$)
        if boundary_after(chars, j)
            && chars[j..].iter().all(|c| py_space(*c))
        {
            return true;
        }
    }
    // direct\s+links? | all\s+direct\s+links
    if let Some(j) = word_at(chars, i, "direct") {
        if let Some(k) = ws_plus_at(chars, j) {
            if let Some(e) = word_at(chars, k, "link") {
                let e2 = if chars.get(e) == Some(&'s') || chars.get(e) == Some(&'S') {
                    e + 1
                } else {
                    e
                };
                if boundary_after(chars, e2) {
                    return true;
                }
            }
        }
    }
    if let Some(j) = word_at(chars, i, "all") {
        if let Some(k) = ws_plus_at(chars, j) {
            if let Some(l) = word_at(chars, k, "direct") {
                if let Some(m) = ws_plus_at(chars, l) {
                    if let Some(e) = word_at(chars, m, "links") {
                        if boundary_after(chars, e) {
                            return true;
                        }
                    }
                }
            }
        }
    }
    false
}

/// _DOMAIN_TOKEN_RE.sub(" ", out)
fn domain_token_sub(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < n {
        if let Some(end) = domain_match_at(&chars, i) {
            out.push(' ');
            i = end;
        } else {
            out.push(chars[i]);
            i += 1;
        }
    }
    out
}

fn domain_match_at(chars: &[char], start: usize) -> Option<usize> {
    // (?<![A-Za-z0-9._-]) (?:[A-Za-z0-9_-]{1,62}\.)*
    // [A-Za-z][A-Za-z0-9_-]{2,62}\.(?:TLD) (?![A-Za-z0-9_.-])
    if start > 0 {
        let p = chars[start - 1];
        if p.is_ascii_alphanumeric() || matches!(p, '.' | '_' | '-') {
            return None;
        }
    }
    // Labels split by '.'; find longest valid consumption (regex greedy
    // with backtracking: try most labels first).
    let mut labels: Vec<(usize, usize)> = Vec::new(); // (start,end) excl dot
    let mut i = start;
    loop {
        let ls = i;
        while i < chars.len()
            && (chars[i].is_ascii_alphanumeric() || matches!(chars[i], '_' | '-'))
        {
            i += 1;
        }
        if i == ls {
            break;
        }
        labels.push((ls, i));
        if i < chars.len() && chars[i] == '.' {
            i += 1;
            // trailing dot with no label: stop, dot not consumed
            if i >= chars.len()
                || !(chars[i].is_ascii_alphanumeric()
                    || matches!(chars[i], '_' | '-'))
            {
                break;
            }
        } else {
            break;
        }
    }
    if labels.len() < 2 {
        return None;
    }
    // TLD is last label; brand label before it; earlier labels are the
    // (?:label\.)* prefix. Regex backtracks: try TLD at each label
    // position from last to second, requiring lookahead after TLD.
    for tld_idx in (1..labels.len()).rev() {
        let (ts, te) = labels[tld_idx];
        let tld: String = chars[ts..te].iter().collect::<String>().to_lowercase();
        if !in_set(py_tables::REAL_TLDS, &tld) {
            continue;
        }
        // lookahead (?![A-Za-z0-9_.-]) — note: if more labels follow,
        // next char is '.', which fails lookahead.
        if te < chars.len() {
            let c = chars[te];
            if c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-') {
                continue;
            }
        }
        let (bs, be) = labels[tld_idx - 1];
        let blen = be - bs;
        if !(3..=63).contains(&blen) || !chars[bs].is_ascii_alphabetic() {
            continue;
        }
        // prefix labels each 1..=62
        if labels[..tld_idx - 1]
            .iter()
            .any(|(s, e)| !(1..=62).contains(&(e - s)))
        {
            continue;
        }
        return Some(te);
    }
    None
}

/// Prepared needle vocabulary: grouped by first char so the present
/// scan is one pass, built once per batch.
pub struct Needles {
    list: Vec<String>,
    by_first: std::collections::HashMap<char, Vec<usize>>,
    glued: Vec<String>,
}

impl Needles {
    pub fn new(list: Vec<String>) -> Self {
        let mut by_first: std::collections::HashMap<char, Vec<usize>> =
            std::collections::HashMap::new();
        for (idx, n) in list.iter().enumerate() {
            if let Some(c) = n.chars().next() {
                by_first.entry(c).or_default().push(idx);
            }
        }
        let glued = list
            .iter()
            .filter(|n| n.chars().count() >= 5)
            .cloned()
            .collect();
        Needles { list, by_first, glued }
    }
}

/// _drop_needles with the wrapper-supplied vocabulary (longest first).
fn drop_needles(text: &str, needles: &Needles) -> String {
    let mut out = text.to_string();
    let lowered = lower(&out);
    // Present-needle scan: group by first char, one pass over lowered.
    let mut present: Vec<bool> = vec![false; needles.list.len()];
    for (byte_i, ch) in lowered.char_indices() {
        if let Some(idxs) = needles.by_first.get(&ch) {
            for &idx in idxs {
                if !present[idx]
                    && lowered[byte_i..].starts_with(needles.list[idx].as_str())
                {
                    present[idx] = true;
                }
            }
        }
    }
    for (idx, needle) in needles.list.iter().enumerate() {
        if present[idx] {
            out = needle_word_sub(&out, needle);
        }
    }
    let glued = &needles.glued;
    if !glued.is_empty() {
        let kept: Vec<&str> = split_ws(&out)
            .into_iter()
            .filter(|word| {
                let core = lower(
                    word.trim_matches(|c| {
                        matches!(c, '(' | ')' | '[' | ']' | '{' | '}' | '<' | '>'
                            | '"' | '\'' | ',' | '.' | ';' | ':' | '!' | '?' | '|'
                            | '·' | '-' | '–' | '—' | '&')
                    }),
                );
                !(core.chars().count() <= 40
                    && glued.iter().any(|g| core.contains(g.as_str())))
            })
            .collect();
        out = kept.join(" ");
    }
    collapse_multi_space(&out)
}

/// re.sub(r"(?<![a-z0-9])needle(?![a-z0-9])", "", IGNORECASE)
fn needle_word_sub(text: &str, needle: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let nchars: Vec<char> = needle.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        let matches = i + nchars.len() <= chars.len()
            && nchars
                .iter()
                .enumerate()
                .all(|(k, nc)| char_lower_eq(chars[i + k], *nc));
        if matches {
            let before_ok = i == 0 || {
                let p = chars[i - 1];
                !(p.is_ascii_alphanumeric()
                    || matches!(p, '\u{130}' | '\u{131}' | '\u{17f}' | '\u{212a}'))
            };
            let after = i + nchars.len();
            let after_ok = after >= chars.len() || {
                let p = chars[after];
                !(p.is_ascii_alphanumeric()
                    || matches!(p, '\u{130}' | '\u{131}' | '\u{17f}' | '\u{212a}'))
            };
            if before_ok && after_ok {
                i = after;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// re.sub(r"\s{2,}", " ", s)
fn collapse_multi_space(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut run = 0usize;
    for c in s.chars() {
        if py_space(c) {
            run += 1;
            if run == 1 {
                out.push(c);
            }
        } else {
            if run >= 2 {
                // first space already pushed; Python replaces the run
                // with one ordinary space — fix the pushed char.
                out.pop();
                out.push(' ');
            }
            run = 0;
            out.push(c);
        }
    }
    if run >= 2 {
        out.pop();
        out.push(' ');
    }
    out
}

const TRAILING_TLDS: &[&str] = &[
    "fit", "top", "xyz", "com", "net", "org", "icu", "link", "buzz",
    "click", "world", "hair", "rich", "dentist", "press", "movie",
    "movies", "shop", "pro", "live", "today", "run", "cloud", "drive",
    "site", "online", "space", "store", "cam", "band", "pub", "watch",
    "stream", "page", "wiki", "feedback", "play", "rest", "society",
    "show", "email", "fm", "rocks", "network", "services", "works",
    "fun", "cyou", "sbs", "limo",
];

/// _TRAILING_SOURCE_RE.sub("", out)
fn trailing_source_cut(text: &str) -> String {
    // \s*(?:[-–—|·:;,]|\band\b)\s*[A-Za-z0-9_.\-]*\.(?:TLD)\s*$
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    // Find trailing \s* then TLD at end.
    let mut end = n;
    while end > 0 && py_space(chars[end - 1]) {
        end -= 1;
    }
    // TLD: letters before end, preceded by '.'
    let mut tld_start = end;
    while tld_start > 0 && chars[tld_start - 1].is_ascii_alphabetic() {
        tld_start -= 1;
    }
    if tld_start == end || tld_start == 0 || chars[tld_start - 1] != '.' {
        return text.to_string();
    }
    let tld: String = chars[tld_start..end]
        .iter()
        .collect::<String>()
        .to_lowercase();
    if !TRAILING_TLDS.contains(&tld.as_str()) {
        return text.to_string();
    }
    // [A-Za-z0-9_.\-]* before the dot (greedy backtrack to separator)
    let dot = tld_start - 1;
    let mut host_start = dot;
    while host_start > 0 {
        let c = chars[host_start - 1];
        if c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-') {
            host_start -= 1;
        } else {
            break;
        }
    }
    // Try separator positions from host_start..=dot (regex backtracking:
    // leftmost overall match wins, so earliest separator that works).
    for sep_end in host_start..=dot {
        // separator ends at sep_end; \s* before it is part of match.
        // Check char(s) before sep_end form a separator, with \s*
        // between separator and host part.
        let mut j = sep_end;
        while j > 0 && py_space(chars[j - 1]) {
            j -= 1;
        }
        // host part between j..dot must be [A-Za-z0-9_.\-]*
        if chars[j..dot]
            .iter()
            .any(|c| !(c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-')))
        {
            continue;
        }
        if j > 0 && matches!(chars[j - 1], '-' | '–' | '—' | '|' | '·' | ':' | ';' | ',') {
            let mut cut = j - 1;
            while cut > 0 && py_space(chars[cut - 1]) {
                cut -= 1;
            }
            return chars[..cut].iter().collect();
        }
        // \band\b ending at j
        if j >= 3 {
            let w: String = chars[j - 3..j].iter().collect::<String>().to_lowercase();
            if w == "and"
                && (j == 3 || !(chars[j - 4] == '_' || chars[j - 4].is_alphanumeric()))
                && (j >= n || !(chars[j] == '_' || chars[j].is_alphanumeric()))
            {
                let mut cut = j - 3;
                while cut > 0 && py_space(chars[cut - 1]) {
                    cut -= 1;
                }
                return chars[..cut].iter().collect();
            }
        }
    }
    text.to_string()
}

/// _ORPHAN_TLD_RE.sub("", out): (?:^|(?<=\s))\.[A-Za-z][A-Za-z0-9]{1,11}(?=[\s&|$]|$)
fn orphan_tld_sub(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < n {
        if chars[i] == '.'
            && (i == 0 || py_space(chars[i - 1]))
            && i + 1 < n
            && chars[i + 1].is_ascii_alphabetic()
        {
            let mut j = i + 2;
            let mut extra = 0;
            while j < n && chars[j].is_ascii_alphanumeric() && extra < 11 {
                j += 1;
                extra += 1;
            }
            // need {1,11} after first letter, then lookahead; backtrack
            let mut matched = None;
            let mut k = j;
            while k >= i + 3 {
                if k >= n
                    || py_space(chars[k])
                    || matches!(chars[k], '&' | '|' | '$')
                {
                    matched = Some(k);
                    break;
                }
                k -= 1;
            }
            if let Some(end) = matched {
                i = end;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// _EMPTY_GROUP_RE.sub("", out): [\[\({]\s*[\]}\)]
fn empty_group_sub(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if matches!(chars[i], '[' | '(' | '{') {
            let mut j = i + 1;
            while j < chars.len() && py_space(chars[j]) {
                j += 1;
            }
            if j < chars.len() && matches!(chars[j], ']' | '}' | ')') {
                i = j + 1;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// _ORPHAN_SEP_RE.sub(" · ", out):
/// \s*(?:[-–—|·:,]\s*)+(?:[-–—|·:,]\s*)+  (two+ separators)
fn orphan_sep_sub(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    let sep = |c: char| matches!(c, '-' | '–' | '—' | '|' | '·' | ':' | ',');
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < n {
        // Try match starting at i: \s* (sep \s*)+ with >=2 seps.
        let mut j = i;
        while j < n && py_space(chars[j]) {
            j += 1;
        }
        let mut seps = 0;
        let mut k = j;
        while k < n && sep(chars[k]) {
            seps += 1;
            k += 1;
            while k < n && py_space(chars[k]) {
                k += 1;
            }
        }
        if seps >= 2 {
            out.push_str(" · ");
            i = k;
        } else {
            out.push(chars[i]);
            i += 1;
        }
    }
    out
}

fn peel_dangling(text: &str) -> String {
    let mut out = text.to_string();
    loop {
        let core = out.trim_end_matches(py_space).to_string();
        // _DETACHED_TAIL_PUNCT_RE \s+[.,;:·\-–—|&]+\s*$ on core (rstripped,
        // so trailing \s* is empty)
        let chars: Vec<char> = core.chars().collect();
        let mut j = chars.len();
        while j > 0
            && matches!(chars[j - 1], '.' | ',' | ';' | ':' | '·' | '-' | '–'
                | '—' | '|' | '&')
        {
            j -= 1;
        }
        if j < chars.len() && j > 0 && py_space(chars[j - 1]) {
            let mut cut = j;
            while cut > 0 && py_space(chars[cut - 1]) {
                cut -= 1;
            }
            // \s+ requires at least one space: cut < j guaranteed here
            out = chars[..cut].iter().collect();
            continue;
        }
        let tokens = split_ws(&core);
        if tokens.is_empty() {
            return String::new();
        }
        if tokens.len() == 1 {
            return core;
        }
        if in_set(py_tables::DANGLING_CONNECTIVES, &lower(tokens[tokens.len() - 1])) {
            let last = tokens[tokens.len() - 1];
            out = core[..core.len() - last.len()].to_string();
            continue;
        }
        let peeled = collapse_multi_space(&dangling_before_sep_sub(&core));
        if peeled == core {
            return core;
        }
        out = peeled;
    }
}

/// _DANGLING_BEFORE_SEP_RE.sub("", core): \b(?:connectives)\s*(?=[|·])
fn dangling_before_sep_sub(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    let word = |c: char| c == '_' || c.is_alphanumeric();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < n {
        // word boundary at i
        let boundary = (i == 0 || !word(chars[i - 1])) && word(chars[i]);
        if boundary {
            // longest connective matching at i (alternation longest-first)
            let rest: String = chars[i..].iter().collect();
            let rest_lower = lower(&rest);
            let mut best: Option<usize> = None; // chars consumed
            for conn in py_tables::DANGLING_CONNECTIVES {
                if rest_lower.starts_with(conn) {
                    let clen = conn.chars().count();
                    // \s*(?=[|·]) after the connective; also the regex
                    // has no trailing \b, but \s* then [|·] constrains.
                    let mut k = i + clen;
                    while k < n && py_space(chars[k]) {
                        k += 1;
                    }
                    if k < n && matches!(chars[k], '|' | '·') {
                        if best.map_or(true, |b| clen > b) {
                            best = Some(clen);
                        }
                    }
                }
            }
            if let Some(clen) = best {
                let mut k = i + clen;
                while k < n && py_space(chars[k]) {
                    k += 1;
                }
                i = k;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

pub fn scrub_text(text: &str, needles: &Needles) -> String {
    if text.is_empty() {
        return String::new();
    }
    let mut out = decode_entities(text);
    if split_ws(&out).len() > 1 && pure_descriptor(&out) {
        return String::new();
    }
    {
        let l = lower(&out);
        if l.contains("server") || l.contains("direct") || l.contains("stream") {
            out = server_tail_cut(&out);
        }
    }
    if out.contains('.') {
        out = domain_token_sub(&out);
    }
    out = drop_needles(&out, needles);
    if out.contains('.') {
        out = trailing_source_cut(&out);
        out = orphan_tld_sub(&out);
    }
    out = drop_needles(&out, needles);
    if out.contains(['[', '(', '{']) {
        out = empty_group_sub(&out);
    }
    out = orphan_sep_sub(&out);
    out = collapse_multi_space(&out);
    out = out
        .trim_matches(|c| matches!(c, ' ' | '\t' | '-' | '–' | '—' | '|' | '·' | ':' | ',' | '>' | '&'))
        .to_string();
    // re.sub(r"^[:·\-–—\s]+", "", out)
    out = out
        .trim_start_matches(|c| {
            matches!(c, ':' | '·' | '-' | '–' | '—') || py_space(c)
        })
        .to_string();
    out = peel_dangling(&out);
    if split_ws(text).len() > 1 && pure_descriptor(&out) {
        return String::new();
    }
    py_trim(&out).to_string()
}
