//! Rust twin of `release_descriptor.describe` (gradual replacement #6).
//! ASCII-only inputs (the Python wrapper routes anything else to the
//! untouched Python original). Patterns live in `tables.rs`, generated
//! from the Python constants so the two cannot drift by transcription.
mod tables;
use pyo3::prelude::*;
use regex::Regex;
use std::collections::HashSet;
use std::sync::OnceLock;
use tables::*;

struct Rx {
    resolution: Vec<(&'static str, Regex)>,
    source: Vec<(&'static str, Regex)>,
    codec: Vec<(&'static str, Regex)>,
    container: Vec<(&'static str, Regex)>,
    edition: Vec<(&'static str, Regex)>,
    audio_codec: Vec<(&'static str, Regex)>,
    sub_ext: Vec<(Regex, &'static [&'static str])>,
    sub_hard: Vec<Regex>,
    pack: Vec<Regex>,
    multi_season: Vec<Regex>,
    range: Vec<Regex>,
    season: Vec<Regex>,
    episode: Vec<Regex>,
    noise: Vec<Regex>,
    hdr10_plus: Regex,
    miniseries: Regex,
    series_word: Regex,
    episodic: Regex,
    bit_depth: Regex,
    version: Regex,
    ws: Regex,
    lang_token: Regex,
    size: Regex,
    group_candidate: Regex,
    group_dash: Regex,
    group_bracket: Regex,
    group_res_head: Regex,
    group_suffix: Regex,
    group_prefix: Regex,
    group_shape: Regex,
    digit3: Regex,
    empty_group: Regex,
    numeric_group: Regex,
    brackets: Regex,
    sep_run: Regex,
    space_before_punct: Regex,
    punct_space: Regex,
    multi_space: Regex,
    dv: Regex,
    hdr10: Regex,
    hlg: Regex,
    layout51: Regex,
    layout20: Regex,
    dual: Regex,
    hd_label: Regex,
    non_alnum: Regex,
    has_letter: Regex,
    digit_run: Regex,
    deny: HashSet<&'static str>,
}
fn comp(p: &str) -> Regex { Regex::new(p).unwrap() }
fn table(t: &[(&'static str, &'static str)]) -> Vec<(&'static str, Regex)> {
    t.iter().map(|(n, p)| (*n, comp(p))).collect()
}
fn plist(t: &[&'static str]) -> Vec<Regex> { t.iter().map(|p| comp(p)).collect() }
fn rx() -> &'static Rx {
    static RX: OnceLock<Rx> = OnceLock::new();
    RX.get_or_init(|| Rx {
        resolution: table(RESOLUTION_PATTERNS),
        source: table(SOURCE_PATTERNS),
        codec: table(CODEC_PATTERNS),
        container: table(CONTAINER_PATTERNS),
        edition: table(EDITION_PATTERNS),
        audio_codec: table(AUDIO_CODEC_PATTERNS),
        sub_ext: SUBTITLE_EXTERNAL.iter().map(|(p, n)| (comp(p), *n)).collect(),
        sub_hard: plist(SUBTITLE_HARDCODED),
        pack: plist(PACK_PATTERNS),
        multi_season: plist(MULTI_SEASON_PATTERNS),
        range: plist(RANGE_PATTERNS),
        season: SEASON_PATTERNS.iter().map(|p| comp(&p.replace("(?=e(?:p|\\d))", "e(?:p|\\d)"))).collect(), // lookahead rewritten: same group-1, same first match
        episode: plist(EPISODE_PATTERNS),
        noise: NOISE_PATTERNS.iter().map(|p| comp(&format!("(?i){p}"))).collect(),
        hdr10_plus: comp(HDR10_PLUS_RE),
        miniseries: comp(MINISERIES_RE),
        series_word: comp(SERIES_WORD_RE),
        episodic: comp(EPISODIC_HINTS_RE),
        bit_depth: comp(BIT_DEPTH_RE),
        version: comp(VERSION_RE),
        ws: comp(r"\s+"),
        lang_token: comp(r"\b[a-z]{2,12}\b"),
        size: comp(r"(?i)(\d+(?:\.\d+)?)\s?(kb|mb|gb|tb)\b(\s*/\s*(?:e|ep|eps|episode|episodes?)\b|\s+per\s+(?:ep|episode|eps)\b)?"),
        group_candidate: comp(r"[A-Z][A-Z0-9]{2,14}"),
        group_dash: comp(r"[-_]([A-Za-z][A-Za-z0-9]{2,14})\s*$"),
        group_bracket: comp(r"[\[\(\{]\s*([A-Za-z][A-Za-z0-9]{2,14})\s*[\]\)\}]"),
        group_res_head: comp(r"(?i)^(?:2160p?|1080p?|720p|480p|360p|240p|uhd|4k|fhd|full\s?hd)\b"),
        group_suffix: comp(r"(?:subs?|dub(?:bed)?|audio|edition|season|episode|pack)$"),
        group_prefix: comp(r"^(?:multi|dual|hard|burn|non|with)"),
        group_shape: comp(r"^(?:v\d{1,3}|s\d{1,3}|e\d{1,3}|s\d{1,3}(?:ep|e|x)\d{1,3}|ep(?:isode)?\d{1,3}|part\d*|vol(?:ume)?\d*|season\d*|chapter\d*)$"),
        digit3: comp(r"\d{3,}"),
        empty_group: comp(r"[\(\[\{][\s.,+|/&\-]*[\)\]\}]"),
        numeric_group: comp(r"[\(\[\{][\s.,+|&\-]*(?:\d{1,4}|\d{1,3}\s*(?:-|to)\s*\d{1,3})[\s.,+|&\-]*[\)\]\}]"),
        brackets: comp(r"[\(\)\[\]\{\}]"),
        sep_run: comp(r"(?:\s*[\|/\-+]\s*){2,}"),
        space_before_punct: comp(r"\s+([,|])"),
        punct_space: comp(r"([,|])\s+"),
        multi_space: comp(r"\s{2,}"),
        dv: comp(r"\bdolby\s?vision\b|\bdv\b|\bdovi\b"),
        hdr10: comp(r"\bhdr\s?10\b|\bhdr\b"),
        hlg: comp(r"\bhlg\b"),
        layout51: comp(r"\b[57]\s?\.\s?1\b"),
        layout20: comp(r"\b2\s?\.\s?0\b|\bstereo\b"),
        dual: comp(r"\bdual[\s\-]?audi[oa]?\b|\bmulti[\s\-]?audi[oa]\b"),
        hd_label: comp(r"\bhd\b|fhd|full\s?hd"),
        non_alnum: comp(r"[^a-z0-9]+"),
        has_letter: comp(r"[a-z]"),
        digit_run: comp(r"^\d+"),
        deny: GROUP_DENY.iter().copied().collect(),
    })
}

fn tidy(v: &str) -> String {
    let capped = &v[..v.len().min(4000)];
    rx().ws.replace_all(capped, " ").trim().to_string()
}
fn squash(v: &str) -> String { tidy(v).to_lowercase() }
fn compact(v: &str) -> String { rx().non_alnum.replace_all(&squash(v), "").into_owned() }
fn mask(text: &str, spans: &[(usize, usize)]) -> String {
    let mut b = text.as_bytes().to_vec();
    for &(s, e) in spans { for x in &mut b[s..e] { *x = b' '; } }
    String::from_utf8(b).unwrap()
}
fn resolution_rank(r: &str) -> i64 {
    match squash(r).as_str() {
        "480p_or_lower" => 100, "480p" => 120, "720p" => 200,
        "1080p" => 300, "2160p" => 400, _ => 50,
    }
}
fn source_rank(t: &str) -> i64 {
    match squash(t).as_str() {
        "uhd_bluray" => 300, "bluray" => 280, "web_dl" => 240, "webrip" => 220,
        "hdtv" => 180, "dvdrip" => 150, "telesync" => 80, "hdtc" => 75,
        "telecine" => 70, "ppv" | "cam" => 20, _ => 60,
    }
}
fn number(re: &Regex, text: &str) -> i64 {
    re.captures(text).and_then(|c| c[1].parse().ok()).unwrap_or(0)
}
fn first(table: &[(&'static str, Regex)], text: &str) -> &'static str {
    for (n, p) in table { if p.is_match(text) { return n; } }
    "unknown"
}
fn detect_resolution(quality: &str, title: &str) -> &'static str {
    for field in [quality, title] {
        let found: Vec<&str> = rx().resolution.iter()
            .filter(|(_, p)| p.is_match(field)).map(|(n, _)| *n).collect();
        if let Some(best) = found.into_iter().max_by_key(|r| resolution_rank(r)) {
            return best;
        }
    }
    "unknown"
}
fn detect_codec(codec: &str, quality: &str, title: &str) -> &'static str {
    for f in [codec, quality, title] {
        let x = first(&rx().codec, f);
        if x != "unknown" { return x; }
    }
    "unknown"
}
fn detect_hdr(text: &str) -> Vec<&'static str> {
    let mut out = vec![];
    if rx().dv.is_match(text) { out.push("dolby_vision"); }
    let plus: Vec<(usize, usize)> = rx().hdr10_plus.find_iter(text).map(|m| (m.start(), m.end())).collect();
    if !plus.is_empty() { out.push("hdr10_plus"); }
    let rest = mask(text, &plus);
    if rx().hdr10.is_match(&rest) { out.push("hdr10"); }
    if rx().hlg.is_match(&rest) { out.push("hlg"); }
    out
}
fn detect_languages(fields: &[&str]) -> Vec<&'static str> {
    let mut found: Vec<&str> = vec![];
    for f in fields {
        for m in rx().lang_token.find_iter(f) {
            if let Some((_, name)) = LANGUAGE_ALIASES.iter().find(|(k, _)| *k == m.as_str()) {
                if !found.contains(name) { found.push(name); }
            }
        }
    }
    found
}
struct Audio { languages: Vec<&'static str>, layout: &'static str, codecs: Vec<&'static str>, dual: bool }
fn detect_audio(text: &str, extra: &str) -> Audio {
    let languages = detect_languages(&[extra, text]);
    let (mut codecs, mut rest) = (vec![], text.to_string());
    for (name, pat) in &rx().audio_codec {
        if let Some(m) = pat.find(&rest) {
            codecs.push(*name);
            rest = mask(&rest, &[(m.start(), m.end())]);
        }
    }
    let layout = if rx().layout51.is_match(text) { "5.1" }
        else if rx().layout20.is_match(text) { "2.0" } else { "unknown" };
    let dual = rx().dual.is_match(text) || languages.len() >= 2;
    Audio { languages, layout, codecs, dual }
}
struct Subs { available: bool, hardcoded: bool, external: bool, langs: Vec<&'static str> }
fn detect_subtitles(text: &str) -> Subs {
    let (mut langs, mut external) = (vec![], false);
    for (pat, names) in &rx().sub_ext {
        if pat.is_match(text) {
            external = true;
            for n in *names { if !langs.contains(n) { langs.push(n); } }
        }
    }
    let hardcoded = rx().sub_hard.iter().any(|p| p.is_match(text));
    Subs { available: external || hardcoded || !langs.is_empty(), hardcoded, external, langs }
}
fn detect_episode_range(text: &str) -> String {
    for pat in &rx().range {
        for c in pat.captures_iter(text) {
            let (lo, hi): (i64, i64) = (c[1].parse().unwrap(), c[2].parse().unwrap());
            if !(1..=999).contains(&lo) || !(1..=999).contains(&hi) { continue; }
            let start2 = c.get(2).unwrap().start();
            let run = rx().digit_run.find(&text[start2..]).unwrap();
            let after = text[start2 + run.end()..].chars().next();
            if matches!(after, Some('p') | Some('P')) { continue; }
            return format!("{}-{}", lo.min(hi), lo.max(hi));
        }
    }
    String::new()
}
fn detect_index(column: &str, text: &str, patterns: &[Regex], limit: i64) -> i64 {
    for (field, pat) in [column, text, text, text].iter().zip(patterns) {
        let v = number(pat, field);
        if (1..=limit).contains(&v) { return v; }
    }
    0
}
fn detect_scope(text: &str, season: i64, episode: i64, is_pack: bool, has_range: bool) -> &'static str {
    let series_named = rx().series_word.is_match(text);
    if rx().multi_season.iter().any(|p| p.is_match(text)) { return "multi_season"; }
    if rx().miniseries.is_match(text) { return "miniseries"; }
    if has_range || episode != 0 || season != 0 || (is_pack && series_named) {
        return if has_range { "episode_range" } else if episode != 0 { "episode" } else { "season_pack" };
    }
    if series_named || rx().episodic.is_match(text) { "unknown" } else { "movie" }
}
fn detect_size(size: &str, title: &str) -> (i64, i64) {
    for field in [size, title] {
        for c in rx().size.captures_iter(field) {
            let unit: i128 = match c[2].to_lowercase().as_str() {
                "kb" => 1024, "mb" => 1024i128.pow(2),
                "gb" => 1024i128.pow(3), _ => 1024i128.pow(4),
            };
            // Exact Decimal(num)*unit, round-half-even (to_integral_value).
            let num = &c[1];
            let (int_part, frac) = match num.split_once('.') {
                Some((a, b)) => (a, b), None => (num, ""),
            };
            let digits: i128 = format!("{int_part}{frac}").parse().unwrap_or(0);
            let den: i128 = 10i128.pow(frac.len() as u32);
            let (q, r) = (digits * unit / den, digits * unit % den);
            let value = if 2 * r > den || (2 * r == den && q % 2 != 0) { q + 1 } else { q };
            if value > 0 {
                return if c.get(3).is_some() { (0, value as i64) } else { (value as i64, 0) };
            }
        }
    }
    (0, 0)
}
const CAM: [&str; 4] = ["cam", "telesync", "hdtc", "telecine"];
fn official(source: &str, watermarked: bool, edition: &str, resolution: &str) -> bool {
    if watermarked || edition == "fan_edit" || CAM.contains(&source) { return false; }
    ["bluray", "uhd_bluray", "web_dl", "webrip", "hdtv", "dvdrip"].contains(&source)
        || (source == "unknown" && resolution != "unknown")
}
fn plausible_group(candidate: &str) -> String {
    let cand = candidate.trim_matches(|c| " \t.,:;!?|/\\'\"`-_".contains(c));
    if !(3..=15).contains(&cand.len()) || cand != cand.to_uppercase() { return String::new(); }
    if !rx().group_candidate.is_match(cand)
        || rx().group_candidate.find(cand).map(|m| (m.start(), m.end())) != Some((0, cand.len())) {
        return String::new();
    }
    let compact = cand.to_lowercase();
    if rx().deny.contains(compact.as_str())
        || rx().group_suffix.is_match(&compact)
        || rx().group_prefix.is_match(&compact)
        || rx().group_shape.is_match(&compact)
        || rx().digit3.is_match(&compact) {
        return String::new();
    }
    let padded = format!(" {compact} ");
    if detect_resolution(&compact, "") != "unknown"
        || first(&rx().source, &padded) != "unknown"
        || first(&rx().codec, &padded) != "unknown" {
        return String::new();
    }
    cand.to_string()
}
fn group_prefix_tech(prefix: &str) -> bool {
    for part in rx().non_alnum.split(&prefix.to_lowercase()) {
        if part.is_empty() || !rx().has_letter.is_match(part) { continue; }
        let padded = format!(" {part} ");
        if detect_resolution(part, "") != "unknown"
            || first(&rx().source, &padded) != "unknown"
            || first(&rx().codec, &padded) != "unknown" {
            return true;
        }
    }
    false
}
fn detect_release_group(title: &str, format_named: bool) -> String {
    let text = tidy(title);
    if text.is_empty() { return String::new(); }
    if let Some(c) = rx().group_dash.captures(&text) {
        let g = plausible_group(&c[1]);
        if !g.is_empty() && group_prefix_tech(&text[..c.get(0).unwrap().start()]) { return g; }
    }
    for c in rx().group_bracket.captures_iter(&text) {
        let g = plausible_group(&c[1]);
        if !g.is_empty() { return g; }
    }
    if !format_named { return String::new(); }
    let words: Vec<&str> = text.split(' ').collect();
    if let Some(w) = words.last() {
        let g = plausible_group(w);
        if !g.is_empty() { return g; }
    }
    for i in 1..words.len() {
        let w = words[i].trim_matches(|c| " \t.,:;!?|/\\'\"`-_".contains(c));
        if rx().group_res_head.is_match(w) {
            let g = plausible_group(words[i - 1]);
            if !g.is_empty() { return g; }
        }
    }
    String::new()
}
fn quality_label(resolution: &str, source: &str, quality: &str, title: &str) -> &'static str {
    if CAM.contains(&source) || source == "ppv" { return "CAM"; }
    match resolution {
        "2160p" => return "4K UHD", "1080p" => return "Full HD",
        "720p" => return "HD", "480p" | "480p_or_lower" => return "SD", _ => {}
    }
    if rx().hd_label.is_match(&format!("{quality} {title}")) { "HD" } else { "" }
}
fn clean_fragment(text_in: &str) -> String {
    let mut text = text_in.to_string();
    for p in &rx().noise { text = p.replace_all(&text, " ").into_owned(); }
    for _ in 0..3 {
        text = rx().empty_group.replace_all(&text, " ").into_owned();
        text = rx().numeric_group.replace_all(&text, " ").into_owned();
    }
    if [("(", ")"), ("[", "]"), ("{", "}")].iter()
        .any(|(o, c)| text.matches(o).count() != text.matches(c).count()) {
        text = rx().brackets.replace_all(&text, " ").into_owned();
    }
    text = rx().sep_run.replace_all(&text, " | ").into_owned();
    text = rx().space_before_punct.replace_all(&text, "$1").into_owned();
    text = rx().punct_space.replace_all(&text, "$1 ").into_owned();
    rx().multi_space.replace_all(&text, " ")
        .trim_matches(|c| " \t\r\n-+|/.,:".contains(c)).to_string()
}
fn quality_score(resolution: &str, source: &str, hdr: &[&str], bit_depth: i64,
                 codec: &str, official_print: bool, subs: &Subs, audio: &Audio,
                 edition: &str, watermarked: bool) -> i64 {
    let mut s = resolution_rank(resolution) + source_rank(source);
    if hdr.iter().any(|h| ["dolby_vision", "hdr10", "hdr10_plus"].contains(h))
        && ["1080p", "2160p"].contains(&resolution) { s += 60; }
    s += if bit_depth == 12 { 30 } else if bit_depth == 10 { 20 } else { 0 };
    if ["h265", "av1"].contains(&codec) { s += 30; }
    if official_print { s += 40; }
    s += if subs.external { 20 } else if subs.hardcoded { 5 } else { 0 };
    if audio.dual { s += 25; }
    if audio.layout == "5.1" { s += 15; }
    if ["director_cut", "extended", "remastered", "restored"].contains(&edition) { s += 15; }
    if watermarked { s -= 60; }
    if CAM.contains(&source) { s = s.min(250); }
    s.clamp(0, 1000)
}

type Row = ((String, String, String, String, i64, Vec<String>, String,
            (Vec<String>, String, Vec<String>, bool),
            (bool, bool, bool, Vec<String>), String, i64, String),
            (bool, String, i64, i64, String, i64, i64, bool, bool, i64, String));
fn describe(f: &[String; 8]) -> Row {
    let (title, quality, codec, size, season, episode, languages, site) =
        (&f[0], &f[1], &f[2], &f[3], &f[4], &f[5], &f[6], &f[7]);
    let (q, c, t, lang) = (squash(quality), squash(codec), squash(title), squash(languages));
    let (s_text, e_text) = (squash(season), squash(episode));
    let all = [q.as_str(), c.as_str(), t.as_str(), lang.as_str()]
        .into_iter().filter(|p| !p.is_empty()).collect::<Vec<_>>().join(" ");
    let resolution = detect_resolution(&q, &t);
    let mut source = first(&rx().source, &all);
    if source == "bluray" && resolution == "2160p" { source = "uhd_bluray"; }
    let detected_codec = detect_codec(&c, &q, &t);
    let bit_depth = number(&rx().bit_depth, &all);
    let container = first(&rx().container, &all);
    let edition = first(&rx().edition, &compact(&all));
    let version = number(&rx().version, &all);
    let hdr = detect_hdr(&all);
    let audio = detect_audio(&all, &lang);
    let subs = detect_subtitles(&all);
    let range = detect_episode_range(&all);
    let has_range = !range.is_empty();
    let season_no = detect_index(&s_text, &all, &rx().season, 99);
    let episode_no = if has_range { 0 } else { detect_index(&e_text, &all, &rx().episode, 999) };
    let is_pack = has_range || rx().pack.iter().any(|p| p.is_match(&all));
    let scope = detect_scope(&all, season_no, episode_no, is_pack, has_range);
    let (size_bytes, per_ep) = detect_size(&squash(size), &t);
    let blob = [title, quality, codec, size, site].iter()
        .map(|x| squash(x)).collect::<Vec<_>>().join(" ");
    let watermarked = WATERMARK_MARKERS.iter().any(|m| blob.contains(m));
    let official_print = official(source, watermarked, edition, resolution);
    let group = detect_release_group(title,
        resolution != "unknown" || source != "unknown" || detected_codec != "unknown");
    let score = quality_score(resolution, source, &hdr, bit_depth, detected_codec,
                              official_print, &subs, &audio, edition, watermarked);
    ((resolution.into(), quality_label(resolution, source, &q, &t).into(), source.into(),
     detected_codec.into(), bit_depth,
     hdr.iter().map(|s| s.to_string()).collect(), container.into(),
     (audio.languages.iter().map(|s| s.to_string()).collect(), audio.layout.into(),
      audio.codecs.iter().map(|s| s.to_string()).collect(), audio.dual),
     (subs.available, subs.hardcoded, subs.external,
      subs.langs.iter().map(|s| s.to_string()).collect()),
     edition.into(), version, group),
     (is_pack, range, season_no, episode_no, scope.into(), size_bytes, per_ep,
      watermarked, official_print, score, clean_fragment(&tidy(title))))
}

#[pyfunction]
fn describe_batch(rows: Vec<Vec<String>>) -> Vec<Row> {
    rows.iter().map(|r| {
        let mut f: [String; 8] = Default::default();
        for (i, v) in r.iter().take(8).enumerate() { f[i] = v.clone(); }
        describe(&f)
    }).collect()
}
#[pymodule]
fn radd_release_desc_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(describe_batch, m)?)?;
    Ok(())
}
