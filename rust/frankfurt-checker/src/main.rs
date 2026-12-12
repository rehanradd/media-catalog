//! Frankfurt blitz checker — Rust port of frankfurt_checker.py v2.
//! Shadow-ready only: Python lane stays authoritative until parity gate
//! (>=99% on >=10k real checks) passes after v4. Python file = backup.
//! Semantics ported: assign cap/leases, prefetch buffer 150/low-water 50/
//! work-batch 50/stale 750s, journal+outbox fsync, checkpoint format,
//! 429/503 backoff (12 attempts), empty-queue clean exit, skip rules
//! (warp_required/datacenter_blocked 1fichier/missing_url), probe =
//! link_health.probe (HEAD then bounded Range GET, host gate 1s+jitter,
//! SSRF guard, classification, explicit browser UA), report keys §3.5.
use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet};
use std::io::{Read, Write};
use std::net::{IpAddr, TcpStream, ToSocketAddrs};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const EXIT_OK: i32 = 0;
const EXIT_TRANSIENT: i32 = 1;
const EXIT_CONFIG: i32 = 2;
const DEFAULT_API_BASE: &str = "https://raddstream.duckdns.org";
const WORKERS: usize = 80;
const LOAD_CEILING: f64 = 4.0;
const MAX_API_ATTEMPTS: u32 = 12;
/// Consecutive empty assigns tolerated before a clean exit. An empty
/// answer is usually transient at twelve lanes (the shared candidate
/// pool is momentarily all leased/unfolded; leases expire in 900 s,
/// the fold runs every 5 min) — lanes 1+7 exited on it 2026-12-12
/// and fetched 150 within seconds of a manual restart.
const MAX_EMPTY_REFILLS: u32 = 8;
const MAX_429_WAIT_S: u64 = 300;
const PREFETCH_LIMIT: usize = 150;
const LOW_WATER: usize = 50;
const WORK_BATCH: usize = 50;
const STALE_AFTER_S: f64 = 750.0;
const WARP_ONLY: [&str; 2] = ["vidbolt", "filepress"];
const DC_BLOCKED: [&str; 1] = ["1fichier"];
const REPORT_KEYS: [&str; 16] = ["link_id","lease_id","ok","http_status","protocol",
    "content_type","size_bytes","latency_ms","speed_mbps","accepts_ranges","resumable",
    "cors_open","streamable","downloadable","error","checked_at"];
const UA: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";

fn now_unix() -> f64 { SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs_f64() }
/// 0..max_s jitter from time nanos mixed with the pid (no rand dep).
/// Twelve lanes share one assign endpoint whose 503s carry a fixed
/// Retry-After; without jitter every lane retries in the same second,
/// re-collides on the ops flock, and dies in waves (measured
/// 2026-12-12: lanes 1/4/7/9/10/12 all exited on assign 503s).
fn jitter_s(max_s: u64) -> u64 {
    if max_s == 0 { return 0; }
    let n = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().subsec_nanos() as u64;
    (n ^ (std::process::id() as u64).wrapping_mul(0x9E37_79B9)) % (max_s + 1)
}
fn log(msg: &str) {
    // UTC timestamp without chrono: civil-from-days algorithm.
    let s = now_unix() as i64;
    let (days, rem) = (s.div_euclid(86400), s.rem_euclid(86400));
    let (y, m, d) = civil(days);
    eprintln!("[{:04}-{:02}-{:02} {:02}:{:02}:{:02} UTC] {}",
        y, m, d, rem/3600, (rem%3600)/60, rem%60, msg);
}
fn civil(z: i64) -> (i64, u32, u32) {
    let z = z + 719468;
    let era = z.div_euclid(146097);
    let doe = z.rem_euclid(146097) as u64;
    let yoe = (doe - doe/1460 + doe/36524 - doe/146096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365*yoe + yoe/4 - yoe/100);
    let mp = (5*doy + 2)/153;
    let d = (doy - (153*mp+2)/5 + 1) as u32;
    let m = if mp < 10 { mp+3 } else { mp-9 } as u32;
    (if m <= 2 { y+1 } else { y }, m, d)
}
fn iso_now() -> String {
    let s = now_unix();
    let whole = s as i64;
    let (days, rem) = (whole.div_euclid(86400), whole.rem_euclid(86400));
    let (y, m, d) = civil(days);
    format!("{:04}-{:02}-{:02}T{:02}:{:02}:{:02}.{:06}+00:00",
        y, m, d, rem/3600, (rem%3600)/60, rem%60, ((s - whole as f64)*1e6) as u64)
}
fn yyyymmdd() -> String {
    let (y, m, d) = civil((now_unix() as i64).div_euclid(86400));
    format!("{:04}{:02}{:02}", y, m, d)
}

// ---------- URL helpers (minimal, semantics-matched) ----------
#[derive(Clone, Debug)]
struct Url { scheme: String, host: String, port: Option<u16>, path: String, raw: String }
fn parse_url(raw: &str) -> Option<Url> {
    let (scheme, rest) = raw.split_once("://")?;
    let scheme = scheme.to_lowercase();
    if scheme != "http" && scheme != "https" { return None; }
    let (authority, path) = match rest.find('/') {
        Some(i) => (&rest[..i], &rest[i..]),
        None => (rest, "/"),
    };
    if authority.contains('@') { return None; } // embedded credentials
    let (host, port) = if authority.starts_with('[') {
        let end = authority.find(']')?;
        let h = &authority[1..end];
        let p = authority[end+1..].strip_prefix(':').and_then(|s| s.parse().ok());
        (h.to_lowercase(), p)
    } else if let Some((h, p)) = authority.rsplit_once(':') {
        match p.parse::<u16>() { Ok(p) => (h.to_lowercase(), Some(p)), Err(_) => return None }
    } else { (authority.to_lowercase(), None) };
    if host.is_empty() { return None; }
    Some(Url { scheme, host, port, path: path.to_string(), raw: raw.to_string() })
}
fn host_of(raw: &str) -> String { parse_url(raw).map(|u| u.host).unwrap_or_default() }
fn host_key(raw: &str) -> String {
    match parse_url(raw) {
        None => String::new(),
        Some(u) => {
            let mut h = if u.host.matches(':').count() > 1 { format!("[{}]", u.host) } else { u.host };
            if let Some(p) = u.port { if p != 80 && p != 443 { h = format!("{}:{}", h, p); } }
            h
        }
    }
}
fn urljoin(base: &str, loc: &str) -> String {
    if loc.contains("://") { return loc.to_string(); }
    if let Some(u) = parse_url(base) {
        let auth = match u.port { Some(p) => format!("{}:{}", u.host, p), None => u.host.clone() };
        if let Some(rest) = loc.strip_prefix("//") {
            return format!("{}://{}", u.scheme, rest);
        }
        if loc.starts_with('/') { return format!("{}://{}{}", u.scheme, auth, loc); }
        let dir = u.path.rsplit_once('/').map(|(d, _)| d).unwrap_or("");
        return format!("{}://{}{}/{}", u.scheme, auth, dir, loc);
    }
    loc.to_string()
}
fn extension(path: &str) -> String {
    let tail = path.trim_end_matches('/').rsplit('/').next().unwrap_or("").to_lowercase();
    match tail.rfind('.') {
        Some(i) if tail.len() - i <= 7 => {
            let ext = &tail[i..];
            if ext[1..].chars().all(|c| c.is_ascii_alphanumeric()) && ext.len() > 1 {
                ext.to_string()
            } else { String::new() }
        }
        _ => String::new(),
    }
}

// ---------- SSRF guard (link_health._block_reason) ----------
fn ip_blocked(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v) => v.is_private() || v.is_loopback() || v.is_link_local()
            || v.is_multicast() || v.is_unspecified() || v.octets()[0] == 0
            || (v.octets()[0] == 100 && (64..128).contains(&v.octets()[1])),
        IpAddr::V6(v) => v.is_loopback() || v.is_multicast() || v.is_unspecified()
            || (v.segments()[0] & 0xfe00) == 0xfc00 || (v.segments()[0] & 0xffc0) == 0xfe80,
    }
}
fn block_reason(raw: &str, allow_private: bool) -> String {
    let u = match parse_url(raw) { Some(u) => u, None => return "invalid_url".into() };
    if allow_private { return String::new(); }
    let h = u.host.trim_end_matches('.');
    if h == "localhost" || h.ends_with(".localhost") { return "blocked_target".into(); }
    if let Ok(ip) = h.parse::<IpAddr>() {
        return if ip_blocked(ip) { "blocked_target".into() } else { String::new() };
    }
    // Resolve: public name may point inside. Unresolvable -> let connect report dns.
    if let Ok(addrs) = (h, 80u16).to_socket_addrs() {
        for a in addrs { if ip_blocked(a.ip()) { return "blocked_target".into(); } }
    }
    String::new()
}

// ---------- host gate: per-host serialise + 1s spacing + 0.2 jitter ----------
struct HostGate { locks: Mutex<HashMap<String, Arc<Mutex<()>>>>,
                  last_release: Mutex<HashMap<String, Instant>> }
impl HostGate {
    fn new() -> Self { Self { locks: Mutex::new(HashMap::new()),
                              last_release: Mutex::new(HashMap::new()) } }
    fn run<T, F: FnOnce() -> T>(&self, url: &str, spacing_s: f64, f: F) -> T {
        let key = host_key(url);
        let lock = {
            let mut m = self.locks.lock().unwrap();
            m.entry(key.clone()).or_insert_with(|| Arc::new(Mutex::new(()))).clone()
        };
        let _guard = lock.lock().unwrap();
        let mut budget = spacing_s.max(0.0);
        if budget > 0.0 {
            // jitter 0..0.2 from time nanos (no rand dep)
            let n = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().subsec_nanos();
            budget += (n % 200) as f64 / 1000.0;
            let idle = self.last_release.lock().unwrap()
                .get(&key).map(|t| t.elapsed().as_secs_f64()).unwrap_or(1e9);
            if budget > idle { std::thread::sleep(Duration::from_secs_f64(budget - idle)); }
        }
        let out = f();
        self.last_release.lock().unwrap().insert(key, Instant::now());
        out
    }
}

// ---------- probe (link_health.probe) ----------
#[derive(Clone, Debug, Default)]
struct ProbeResult {
    ok: bool, http_status: u16, protocol: String, content_type: String,
    size_bytes: u64, accepts_ranges: bool, resumable: bool, cors_open: bool,
    latency_ms: u64, speed_mbps: f64, streamable: bool, downloadable: bool,
    redirects_to: String, error: String, checked_at: f64,
}
#[derive(Clone, Default)]
struct Exchange { status: u16, headers: HashMap<String, String>, body: Vec<u8>,
                  error: String, header_ms: u64, body_ms: u64, location: String }
fn hget<'a>(h: &'a HashMap<String, String>, k: &str) -> &'a str {
    h.get(k).map(|s| s.as_str()).unwrap_or("")
}

fn tls_agent(timeout: Duration) -> ureq::Agent {
    // Python default: TLS verify OFF (public CDNs, broken chains; ranking only).
    // RADD_LINK_HEALTH_VERIFY_TLS=1 turns verification on, same as Python.
    let mut b = ureq::AgentBuilder::new()
        .timeout_connect(timeout).timeout_read(timeout).timeout_write(timeout)
        .redirects(0);
    if std::env::var("RADD_LINK_HEALTH_VERIFY_TLS").as_deref() != Ok("1") {
        #[derive(Debug)]
        struct NoVerify;
        impl rustls::client::danger::ServerCertVerifier for NoVerify {
            fn verify_server_cert(&self, _e: &rustls::pki_types::CertificateDer<'_>,
                _i: &[rustls::pki_types::CertificateDer<'_>],
                _n: &rustls::pki_types::ServerName<'_>,
                _o: &[u8], _t: rustls::pki_types::UnixTime)
                -> Result<rustls::client::danger::ServerCertVerified, rustls::Error> {
                Ok(rustls::client::danger::ServerCertVerified::assertion())
            }
            fn verify_tls12_signature(&self, _m: &[u8],
                _c: &rustls::pki_types::CertificateDer<'_>,
                _d: &rustls::DigitallySignedStruct)
                -> Result<rustls::client::danger::HandshakeSignatureValid, rustls::Error> {
                Ok(rustls::client::danger::HandshakeSignatureValid::assertion())
            }
            fn verify_tls13_signature(&self, _m: &[u8],
                _c: &rustls::pki_types::CertificateDer<'_>,
                _d: &rustls::DigitallySignedStruct)
                -> Result<rustls::client::danger::HandshakeSignatureValid, rustls::Error> {
                Ok(rustls::client::danger::HandshakeSignatureValid::assertion())
            }
            fn supported_verify_schemes(&self) -> Vec<rustls::SignatureScheme> {
                rustls::crypto::ring::default_provider()
                    .signature_verification_algorithms.supported_schemes()
            }
        }
        let cfg = rustls::ClientConfig::builder()
            .dangerous().with_custom_certificate_verifier(Arc::new(NoVerify))
            .with_no_client_auth();
        b = b.tls_config(Arc::new(cfg));
    }
    b.build()
}

fn raw_request(agent: &ureq::Agent, url: &str, method: &str,
               headers: &[(String, String)], sample: usize) -> Exchange {
    let t0 = Instant::now();
    let mut req = if method == "HEAD" { agent.head(url) } else { agent.get(url) };
    for (k, v) in headers { req = req.set(k, v); }
    let resp = match req.call() {
        Ok(r) => r,
        Err(ureq::Error::Status(_, r)) => r,
        Err(ureq::Error::Transport(t)) => {
            let msg = format!("{}", t).to_lowercase();
            let code = if msg.contains("timed out") || msg.contains("timeout") { "timeout" }
                else if msg.contains("dns") || msg.contains("resolve") || msg.contains("failed to lookup") { "dns" }
                else if msg.contains("tls") || msg.contains("ssl") || msg.contains("certificate") { "tls" }
                else if msg.contains("reset") || msg.contains("broken pipe") || msg.contains("closed") { "conn_reset" }
                else { "conn_error" };
            return Exchange { error: code.into(),
                header_ms: t0.elapsed().as_millis() as u64, ..Default::default() };
        }
    };
    let header_ms = t0.elapsed().as_millis() as u64;
    let status = resp.status();
    let mut hdrs = HashMap::new();
    for name in resp.headers_names() {
        if let Some(v) = resp.header(&name) { hdrs.insert(name.to_lowercase(), v.to_string()); }
    }
    let location = hget(&hdrs, "location").to_string();
    let mut ex = Exchange { status, headers: hdrs, header_ms, location, ..Default::default() };
    if method != "HEAD" && sample > 0 {
        let tb = Instant::now();
        let mut buf = Vec::new();
        match resp.into_reader().take(sample as u64).read_to_end(&mut buf) {
            Ok(_) => ex.body = buf,
            Err(e) => {
                ex.body = buf;
                if e.kind() == std::io::ErrorKind::TimedOut { ex.error = "timeout".into(); }
            }
        }
        ex.body_ms = tb.elapsed().as_millis() as u64;
    }
    ex
}

fn chain(agent: &ureq::Agent, gate: &HostGate, url: &str, method: &str,
         headers: &[(String, String)], sample: usize, spacing: f64)
         -> (Exchange, String, String) {
    let mut current = url.to_string();
    let mut seen: HashSet<String> = [current.clone()].into_iter().collect();
    for hop in 0..=5u32 {
        let ex = gate.run(&current, spacing, || raw_request(agent, &current, method, headers, sample));
        if !ex.error.is_empty() { let e = ex.error.clone(); return (ex, current, e); }
        if (300..400).contains(&ex.status) {
            if ex.location.is_empty() { return (ex, current, String::new()); }
            let nxt = urljoin(&current, &ex.location);
            if seen.contains(&nxt) { return (ex, nxt, "redirect_loop".into()); }
            if hop == 5 { return (ex, nxt, "redirect_limit".into()); }
            seen.insert(nxt.clone());
            current = nxt;
            continue;
        }
        return (ex, current, String::new());
    }
    (Exchange::default(), current, "redirect_limit".into())
}

const HLS_CT: [&str; 4] = ["application/vnd.apple.mpegurl","application/x-mpegurl","audio/mpegurl","application/mpegurl"];
const PROG_CT: [&str; 11] = ["video/mp4","video/x-matroska","video/webm","video/quicktime","video/x-m4v","video/mpeg","video/mp2t","video/3gpp","video/ogg","audio/mpeg","audio/mp4"];
const HTML_CT: [&str; 2] = ["text/html","application/xhtml+xml"];
const TEXT_CT: [&str; 5] = ["text/plain","text/xml","application/xml","application/json","audio/aac"];
fn looks_binary(b: &[u8]) -> bool {
    if b.len() < 12 { return false; }
    if [&b"ftyp"[..], &b"moov"[..], &b"mdat"[..]].contains(&&b[4..8]) { return true; }
    if b[..4] == [0x1a,0x45,0xdf,0xa3] { return true; }
    if &b[..3] == b"ID3" || b[..2] == [0xff,0xfb] || b[..2] == [0xff,0xf3] { return true; }
    b[0] == 0x47 && (b.len() < 189 || b[188] == 0x47)
}
fn sniff(body: &[u8]) -> String {
    if body.is_empty() { return String::new(); }
    let head: &[u8] = { let mut h = &body[..body.len().min(64)];
        while !h.is_empty() && h[0].is_ascii_whitespace() { h = &h[1..]; } h };
    if head.starts_with(b"#EXTM3U") { return "hls".into(); }
    if head.len() >= 5 && head[..5].eq_ignore_ascii_case(b"<?xml")
        && body[..body.len().min(2048)].windows(9).any(|w| w == b"MPEG-DASH") { return "dash".into(); }
    if looks_binary(body) { return "progressive".into(); }
    if body[0] == b'{' || body[0] == b'[' { return "unusable".into(); }
    let text = String::from_utf8_lossy(&body[..body.len().min(65536)]).to_lowercase();
    if ["<iframe","jwplayer","hls.loadsource","video.src","clipland","player?src=","data-iframe"]
        .iter().any(|h| text.contains(h)) { return "embed".into(); }
    if text.contains("<html") || text.contains("<!doctype html")
        || text.trim_start().starts_with('<') { return "html_page".into(); }
    String::new()
}
fn classify(ext: &str, ctype: &str, body: &[u8]) -> String {
    if [".m3u8",".m3u"].contains(&ext) { return "hls".into(); }
    if ext == ".mpd" { return "dash".into(); }
    if [".mp4",".m4v",".mkv",".webm",".ts",".m2ts",".mov",".avi",".flv",".3gp",".ogv",".mp3",".m4a",".aac"].contains(&ext) {
        return "progressive".into(); }
    if HLS_CT.contains(&ctype) { return "hls".into(); }
    if ctype == "application/dash+xml" { return "dash".into(); }
    if PROG_CT.contains(&ctype) || ctype.starts_with("video/") || ctype.starts_with("audio/") {
        return "progressive".into(); }
    let s = sniff(body);
    if !s.is_empty() { return s; }
    if HTML_CT.contains(&ctype) { return "html_page".into(); }
    let _ = TEXT_CT;
    "unusable".into()
}
fn total_size(ex: &Exchange) -> u64 {
    let cr = hget(&ex.headers, "content-range");
    if let Some((_, total)) = cr.rsplit_once('/') {
        if let Ok(n) = total.trim().parse::<u64>() { if n > 0 { return n; } }
    }
    if ex.status == 206 { return 0; }
    hget(&ex.headers, "content-length").trim().parse().unwrap_or(0)
}
fn hls_has_media(body: &[u8]) -> bool {
    let text = String::from_utf8_lossy(&body[..body.len().min(65536)]);
    if text.contains("#EXT-X-STREAM-INF") || text.contains("#EXTINF") {
        for line in text.lines() {
            let l = line.trim();
            if l.is_empty() || l.starts_with('#') { continue; }
            let low = l.to_lowercase();
            if [".m3u8",".ts",".mp4",".aax",".m4s"].iter().any(|e| low.ends_with(e))
                || l.contains("://") || l.starts_with('/') { return true; }
        }
    }
    false
}
fn status_error(s: u16) -> String { if (400..600).contains(&s) { format!("http_{}", s) } else { String::new() } }

fn finalize(url: &str, ex: &Exchange, chain_final: &str, mut error: String,
            latency_ms: u64, now: f64, origin: &str, head: Option<&Exchange>,
            hint_ext: &str) -> ProbeResult {
    let status = ex.status;
    let mut meta = ex.headers.clone();
    if let Some(h) = head { for (k, v) in &h.headers { meta.entry(k.clone()).or_insert(v.clone()); } }
    let ctype = hget(&meta, "content-type").split(';').next().unwrap_or("").trim().to_lowercase();
    let ext = {
        let e = extension(&parse_url(chain_final).map(|u| u.path).unwrap_or_default());
        if e.is_empty() { hint_ext.to_string() } else { e }
    };
    let sniffed = if ex.body.is_empty() { String::new() } else { sniff(&ex.body) };
    let mut protocol = if status >= 400 || !error.is_empty() { "unusable".to_string() }
        else {
            let p = classify(&ext, &ctype, &ex.body);
            if p == "unusable" && !sniffed.is_empty() { sniffed } else { p }
        };
    let size = total_size(ex);
    let aranges = hget(&meta, "accept-ranges").to_lowercase().contains("bytes");
    let accepts_ranges = status == 206 || (status == 200 && aranges);
    let acao = hget(&meta, "access-control-allow-origin").trim().to_lowercase();
    let cors_open = acao == "*" || (!acao.is_empty() && acao == origin);
    if error.is_empty() {
        if status == 200 && ex.body.is_empty() && size == 0 {
            error = "empty_body".into(); protocol = "unusable".into();
        } else if protocol == "unusable" { error = "not_media".into(); }
    }
    let streamable = ["hls","dash","progressive"].contains(&protocol.as_str())
        && error.is_empty() && (size > 0 || protocol == "hls");
    let downloadable = (protocol == "progressive" && error.is_empty())
        || (protocol == "hls" && hls_has_media(&ex.body));
    let speed = if error.is_empty() && ex.body.len() >= 4096 && ex.body_ms > 0 {
        ((ex.body.len() as f64 * 8.0 / (ex.body_ms as f64 / 1000.0) / 1e6) * 100.0).round() / 100.0
    } else { 0.0 };
    ProbeResult {
        ok: status < 400 && protocol != "unusable" && error.is_empty(),
        http_status: status, protocol, content_type: ctype, size_bytes: size,
        accepts_ranges, resumable: accepts_ranges && downloadable, cors_open,
        latency_ms, speed_mbps: speed, streamable, downloadable,
        redirects_to: if chain_final != url { chain_final.to_string() } else { String::new() },
        error, checked_at: now,
    }
}

fn probe(agent: &ureq::Agent, gate: &HostGate, url: &str, allow_private: bool) -> ProbeResult {
    let now = now_unix();
    let blocked = block_reason(url, allow_private);
    if !blocked.is_empty() {
        return ProbeResult { protocol: "unusable".into(), error: blocked, checked_at: now, ..Default::default() };
    }
    let u = parse_url(url).unwrap();
    let origin = format!("{}://{}", u.scheme, match u.port {
        Some(p) => format!("{}:{}", u.host, p), None => u.host.clone() });
    let spacing = if allow_private { 0.0 } else {
        std::env::var("RADD_HOST_SPACING_S").ok()
            .and_then(|v| v.parse::<f64>().ok()).unwrap_or(1.0).max(0.0) };
    let ua = std::env::var("RADD_USER_AGENT").unwrap_or_else(|_| UA.to_string());
    // Accept-Encoding: identity — Python http.client sends no AE and reads
    // the identity Content-Length (e.g. Pixeldrain dead-file 404 = 94).
    // ureq otherwise adds gzip, decompresses, and strips Content-Length,
    // so size_bytes came back 0 (10k shadow parity diff, 39x same file).
    let headers: Vec<(String, String)> = vec![
        ("User-Agent".into(), ua), ("Accept".into(), "*/*".into()),
        ("Accept-Language".into(), "en-US,en;q=0.9".into()),
        ("Accept-Encoding".into(), "identity".into()),
        ("Connection".into(), "close".into()), ("Origin".into(), origin.clone())];
    let (head, head_final, head_err) = chain(agent, gate, url, "HEAD", &headers, 0, spacing);
    let mut latency = head.header_ms;
    let mut need_get = true;
    if head_err.is_empty() && ![400, 405, 501].contains(&head.status) {
        if head.status < 400 { need_get = false; }
        else if [403, 429].contains(&head.status) || head.status >= 500 { need_get = true; }
        else {
            return finalize(url, &head, &head_final, status_error(head.status),
                            latency, now, &origin, None, "");
        }
    } else if !head_err.is_empty() {
        return ProbeResult { http_status: head.status, protocol: "unusable".into(),
            redirects_to: if head_final != url { head_final } else { String::new() },
            latency_ms: latency, error: head_err, checked_at: now, ..Default::default() };
    }
    let sample = 524288usize;
    let mut get_headers = headers.clone();
    get_headers.push(("Range".into(), format!("bytes=0-{}", sample - 1)));
    let (ex, chain_final, chain_err) = chain(agent, gate, url, "GET", &get_headers, sample, spacing);
    latency = latency.max(ex.header_ms);
    let landed = if chain_final != url { chain_final.clone() } else { String::new() };
    if chain_err == "redirect_loop" || chain_err == "redirect_limit" || !ex.error.is_empty() {
        return ProbeResult { http_status: ex.status, protocol: "unusable".into(),
            latency_ms: latency, redirects_to: landed,
            error: if !ex.error.is_empty() { ex.error.clone() } else { chain_err },
            checked_at: now, ..Default::default() };
    }
    finalize(url, &ex, &chain_final,
             if ex.status >= 400 { status_error(ex.status) } else { String::new() },
             latency, now, &origin, if need_get { None } else { Some(&head) }, "")
}

fn probe_many(agent: &ureq::Agent, gate: &Arc<HostGate>, urls: Vec<String>,
              workers: usize, allow_private: bool) -> Vec<ProbeResult> {
    let n = urls.len();
    if n == 0 { return Vec::new(); }
    let pool = workers.max(1).min(n);
    let results: Arc<Mutex<Vec<Option<ProbeResult>>>> =
        Arc::new(Mutex::new((0..n).map(|_| None).collect()));
    let queue = Arc::new(Mutex::new(urls.into_iter().enumerate().collect::<Vec<_>>()));
    let mut handles = Vec::new();
    for _ in 0..pool {
        let (agent, gate, results, queue) =
            (agent.clone(), gate.clone(), results.clone(), queue.clone());
        handles.push(std::thread::spawn(move || loop {
            let item = { let mut q = queue.lock().unwrap();
                         if q.is_empty() { None } else { Some(q.remove(0)) } };
            let (idx, url) = match item { Some(x) => x, None => break };
            let r = probe(&agent, &gate, &url, allow_private);
            results.lock().unwrap()[idx] = Some(r);
        }));
    }
    for h in handles { let _ = h.join(); }
    let out: Vec<ProbeResult> = results.lock().unwrap().iter_mut()
        .map(|r| r.take().unwrap()).collect();
    out
}

// ---------- checker (frankfurt_checker.py v2) ----------
enum ApiErr { Auth(String), Transient(String) }
fn retry_after(headers: &HashMap<String, String>, default: u64) -> u64 {
    headers.get("retry-after").and_then(|v| v.trim().parse::<u64>().ok())
        .map(|w| w.clamp(1, MAX_429_WAIT_S)).unwrap_or(default)
}
fn api_call(agent: &ureq::Agent, base: &str, path: &str, token: &str)
            -> Result<(u16, HashMap<String, String>, Vec<u8>), ApiErr> {
    let url = format!("{}{}", base.trim_end_matches('/'), path);
    let req = agent.get(&url).set("X-Frankfurt-Token", token)
        .set("Accept", "application/json");
    let resp = match req.call() {
        Ok(r) => r,
        Err(ureq::Error::Status(_, r)) => r,
        Err(ureq::Error::Transport(t)) =>
            return Err(ApiErr::Transient(format!("GET {}: {}", path, t))),
    };
    let status = resp.status();
    let mut hdrs = HashMap::new();
    for name in resp.headers_names() {
        if let Some(v) = resp.header(&name) { hdrs.insert(name.to_lowercase(), v.to_string()); }
    }
    let mut body = Vec::new();
    let _ = resp.into_reader().read_to_end(&mut body);
    Ok((status, hdrs, body))
}
fn assign_batch(agent: &ureq::Agent, base: &str, token: &str, limit: usize)
                -> Result<Vec<Value>, ApiErr> {
    let path = format!("/api/v2/frankfurt/assign?limit={}", limit);
    let mut attempt = 0u32;
    loop {
        attempt += 1;
        let (status, headers, body) = api_call(agent, base, &path, token)?;
        match status {
            200 => {
                let data: Value = serde_json::from_slice(&body)
                    .map_err(|e| ApiErr::Transient(format!("assign: bad JSON: {}", e)))?;
                return data.get("assignments").and_then(|a| a.as_array()).cloned()
                    .ok_or_else(|| ApiErr::Transient(
                        "assign: response has no assignments list".into()));
            }
            401 | 403 => return Err(ApiErr::Auth(format!(
                "assign: HTTP {} — token rejected or route blocked; not retrying", status))),
            404 => return Err(ApiErr::Auth(
                "assign: HTTP 404 — frankfurt endpoints not deployed yet; not retrying".into())),
            429 => {
                // Retry-After is identical for every lane; add jitter
                // so the twelve lanes do not retry in lockstep.
                let wait = retry_after(&headers, 60) + jitter_s(30);
                log(&format!("assign: 429, backing off {}s (attempt {})", wait, attempt));
                if attempt >= MAX_API_ATTEMPTS {
                    return Err(ApiErr::Transient("assign: 429 persisted, giving up".into())); }
                std::thread::sleep(Duration::from_secs(wait));
            }
            500..=599 => {
                let base = (1u64 << attempt.min(6)).min(60);
                let wait = base + jitter_s(base);
                log(&format!("assign: HTTP {}, retrying in {}s (attempt {})", status, wait, attempt));
                if attempt >= MAX_API_ATTEMPTS {
                    return Err(ApiErr::Transient(format!("assign: HTTP {} persisted", status))); }
                std::thread::sleep(Duration::from_secs(wait));
            }
            _ => return Err(ApiErr::Transient(format!("assign: unexpected HTTP {}", status))),
        }
    }
}

fn append_jsonl(path: &Path, entries: &[Value]) {
    let mut fh = std::fs::OpenOptions::new().create(true).append(true).open(path)
        .expect("open jsonl");
    for e in entries {
        writeln!(fh, "{}", serde_json::to_string(e).unwrap()).unwrap();
    }
    fh.flush().unwrap();
    fh.sync_all().unwrap();
}
fn read_jsonl(path: &Path) -> Vec<Value> {
    std::fs::read_to_string(path).map(|t| t.lines()
        .filter_map(|l| serde_json::from_str(l.trim()).ok()).collect())
        .unwrap_or_default()
}
fn journal_files(dir: &Path) -> Vec<PathBuf> {
    let mut v: Vec<PathBuf> = std::fs::read_dir(dir).map(|rd| rd.flatten()
        .map(|e| e.path()).filter(|p| {
            let n = p.file_name().unwrap_or_default().to_string_lossy();
            n.starts_with("results-") && n.ends_with(".jsonl") }).collect())
        .unwrap_or_default();
    v.sort();
    v
}
fn load_checkpoint(dir: &Path) -> Map<String, Value> {
    std::fs::read_to_string(dir.join("checkpoint.json")).ok()
        .and_then(|t| serde_json::from_str::<Value>(&t).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_else(|| {
            let mut m = Map::new();
            for k in ["last_reported_batch_id","last_outboxed_batch_id","last_batch_id",
                      "checked_total","reported_total","outboxed_total","skipped_total",
                      "stale_dropped_total","batches_total"] { m.insert(k.into(), json!(0)); }
            m.insert("updated_at".into(), Value::Null);
            m.insert("warp_available".into(), Value::Null);
            m
        })
}
fn save_checkpoint(dir: &Path, cp: &Map<String, Value>) {
    let mut cp = cp.clone();
    cp.insert("updated_at".into(), json!(iso_now()));
    // sorted keys + indent 2, same as Python json.dump(sort_keys=True, indent=2)
    let sorted: serde_json::Map<String, Value> = {
        let mut keys: Vec<&String> = cp.keys().collect();
        keys.sort();
        keys.into_iter().map(|k| (k.clone(), cp[k].clone())).collect()
    };
    let tmp = dir.join("checkpoint.json.tmp");
    let mut fh = std::fs::File::create(&tmp).unwrap();
    writeln!(fh, "{}", serde_json::to_string_pretty(&Value::Object(sorted)).unwrap()).unwrap();
    fh.flush().unwrap(); fh.sync_all().unwrap();
    std::fs::rename(&tmp, dir.join("checkpoint.json")).unwrap();
}
fn cp_i64(cp: &Map<String, Value>, k: &str) -> i64 {
    cp.get(k).and_then(|v| v.as_i64()).unwrap_or(0)
}
fn scan_unreported(dir: &Path, last_outboxed: i64) -> Vec<Value> {
    let mut out = Vec::new();
    for f in journal_files(dir) {
        for e in read_jsonl(&f) {
            if e.get("skipped").and_then(|v| v.as_bool()).unwrap_or(false) { continue; }
            let bid = e.get("batch_id").and_then(|v| v.as_i64()).unwrap_or(0);
            if bid <= last_outboxed { continue; }
            let mut row = Map::new();
            for k in REPORT_KEYS { if let Some(v) = e.get(k) { row.insert(k.into(), v.clone()); } }
            row.insert("batch_id".into(), json!(bid));
            out.push(Value::Object(row));
        }
    }
    out
}
fn journal_max_batch(dir: &Path) -> i64 {
    journal_files(dir).iter().flat_map(|f| read_jsonl(f))
        .filter_map(|e| e.get("batch_id").and_then(|v| v.as_i64())).max().unwrap_or(0)
}
fn outbox_batch_ids(dir: &Path) -> HashSet<i64> {
    read_jsonl(&dir.join("outbox.jsonl")).iter()
        .filter_map(|e| e.get("batch_id").and_then(|v| v.as_i64())).collect()
}

fn skip_reason(a: &Value, warp_ok: bool) -> &'static str {
    let target = a.get("final_url").and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .or_else(|| a.get("url").and_then(|v| v.as_str())).unwrap_or("");
    let site = a.get("source_site").and_then(|v| v.as_str()).unwrap_or("").to_lowercase();
    let hay = format!("{} {}", host_of(target), site);
    if !warp_ok && WARP_ONLY.iter().any(|s| hay.contains(s)) { return "warp_required"; }
    if DC_BLOCKED.iter().any(|s| hay.contains(s)) { return "datacenter_blocked"; }
    if target.is_empty() { return "missing_url"; }
    ""
}
fn warp_available() -> bool {
    // Env-driven like warp_proxy.is_enabled + live socket probe.
    let raw = match std::env::var("RADD_WARP_PROXY") { Ok(v) => v, Err(_) => return false };
    let hp = raw.trim().trim_start_matches("http://").trim_start_matches("https://")
        .trim_start_matches("socks5://").trim_end_matches('/');
    let hp = if hp.is_empty() || ["0","false","off","no"].contains(&hp.to_lowercase().as_str()) {
        "127.0.0.1:40000".to_string() } else { hp.to_string() };
    hp.to_socket_addrs().map(|mut it| it.next()
        .map(|a| TcpStream::connect_timeout(&a, Duration::from_secs(2)).is_ok())
        .unwrap_or(false)).unwrap_or(false)
}

#[derive(Default, Clone)]
struct Stats { checked: i64, reported: i64, outboxed: i64, skipped: i64, stale: i64 }

fn check_batch(agent: &ureq::Agent, gate: &Arc<HostGate>, assignments: &[Value],
               warp_ok: bool, dir: &Path, batch_id: i64, stats: &mut Stats,
               allow_private: bool) -> Vec<Value> {
    let now = now_unix();
    let mut journal: Vec<Option<Value>> = Vec::new();
    let mut probe_urls: Vec<String> = Vec::new();
    let mut owners: Vec<(Value, usize)> = Vec::new();
    for a in assignments {
        let (link_id, lease_id) = match (a.get("link_id").and_then(|v| v.as_i64()),
                                         a.get("lease_id").and_then(|v| v.as_str())) {
            (Some(l), Some(s)) => (l, s.to_string()),
            _ => { log("check: assignment missing link_id/lease_id, skipping entry"); continue; }
        };
        let reason = skip_reason(a, warp_ok);
        let target = a.get("final_url").and_then(|v| v.as_str()).filter(|s| !s.is_empty())
            .or_else(|| a.get("url").and_then(|v| v.as_str())).unwrap_or("").to_string();
        let base = json!({"batch_id": batch_id, "link_id": link_id, "lease_id": lease_id,
            "work_id": a.get("work_id").cloned().unwrap_or(Value::Null),
            "url": a.get("url").and_then(|v| v.as_str()).unwrap_or(""),
            "checked_url": target, "reported": false, "journaled_at": now});
        if !reason.is_empty() {
            let mut e = base.as_object().unwrap().clone();
            e.insert("skipped".into(), json!(true));
            e.insert("skip_reason".into(), json!(reason));
            journal.push(Some(Value::Object(e)));
            stats.skipped += 1;
            log(&format!("check: link {} skipped ({}), not reported", link_id, reason));
            continue;
        }
        journal.push(None);
        probe_urls.push(target);
        owners.push((a.clone(), journal.len() - 1));
    }
    let mut results = Vec::new();
    if !probe_urls.is_empty() {
        let probed = probe_many(agent, gate, probe_urls, WORKERS, allow_private);
        for ((a, slot), r) in owners.iter().zip(probed.iter()) {
            let report = json!({
                "link_id": a["link_id"].as_i64().unwrap(),
                "lease_id": a["lease_id"].as_str().unwrap(),
                "ok": r.ok, "http_status": r.http_status, "protocol": r.protocol,
                "content_type": r.content_type, "size_bytes": r.size_bytes,
                "latency_ms": r.latency_ms, "speed_mbps": r.speed_mbps,
                "accepts_ranges": r.accepts_ranges, "resumable": r.resumable,
                "cors_open": r.cors_open, "streamable": r.streamable,
                "downloadable": r.downloadable, "error": r.error,
                "checked_at": r.checked_at});
            let mut entry = json!({"batch_id": batch_id,
                "link_id": report["link_id"], "lease_id": report["lease_id"],
                "work_id": a.get("work_id").cloned().unwrap_or(Value::Null),
                "url": a.get("url").and_then(|v| v.as_str()).unwrap_or(""),
                "checked_url": a.get("final_url").and_then(|v| v.as_str())
                    .filter(|s| !s.is_empty())
                    .or_else(|| a.get("url").and_then(|v| v.as_str())).unwrap_or(""),
                "skipped": false, "skip_reason": "", "reported": false,
                "journaled_at": now}).as_object().unwrap().clone();
            for (k, v) in report.as_object().unwrap() { entry.insert(k.clone(), v.clone()); }
            journal[*slot] = Some(Value::Object(entry));
            results.push(report);
            stats.checked += 1;
        }
    }
    let entries: Vec<Value> = journal.into_iter().flatten().collect();
    if !entries.is_empty() {
        append_jsonl(&dir.join(format!("results-{}.jsonl", yyyymmdd())), &entries);
    }
    results
}

fn wait_load() {
    loop {
        let load = std::fs::read_to_string("/proc/loadavg").ok()
            .and_then(|t| t.split_whitespace().next()
                .and_then(|s| s.parse::<f64>().ok())).unwrap_or(0.0);
        if load <= LOAD_CEILING { return; }
        log(&format!("load {:.2} > ceiling {}, sleeping 30s", load, LOAD_CEILING));
        std::thread::sleep(Duration::from_secs(30));
    }
}

struct Args { once: bool, self_test: bool, shadow: bool, dir: PathBuf, api_base: String,
              prefetch: usize, low_water: usize, work_batch: usize, stale_after: f64,
              probe_urls: Option<PathBuf> }
fn parse_args() -> Args {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let mut a = Args { once: false, self_test: false, shadow: false,
        dir: std::env::current_dir().unwrap(),
        api_base: std::env::var("RADD_API_BASE").unwrap_or_else(|_| DEFAULT_API_BASE.into()),
        prefetch: PREFETCH_LIMIT, low_water: LOW_WATER, work_batch: WORK_BATCH,
        stale_after: STALE_AFTER_S, probe_urls: None };
    let mut i = 0;
    while i < argv.len() {
        let next = argv.get(i + 1).cloned().unwrap_or_default();
        match argv[i].as_str() {
            "--once" => a.once = true,
            "--self-test" => a.self_test = true,
            "--shadow" => a.shadow = true, // probe+journal only, never outbox
            "--blitz-dir" => { a.dir = PathBuf::from(next); i += 1; }
            "--api-base" => { a.api_base = next; i += 1; }
            "--prefetch-limit" => { a.prefetch = next.parse().unwrap_or(PREFETCH_LIMIT); i += 1; }
            "--low-water" => { a.low_water = next.parse().unwrap_or(LOW_WATER); i += 1; }
            "--work-batch" => { a.work_batch = next.parse().unwrap_or(WORK_BATCH); i += 1; }
            "--stale-after" => { a.stale_after = next.parse().unwrap_or(STALE_AFTER_S); i += 1; }
            "--probe-urls" => { a.probe_urls = Some(PathBuf::from(next)); i += 1; }
            _ => {}
        }
        i += 1;
    }
    a
}

fn main() { std::process::exit(run()); }
fn run() -> i32 {
    let args = parse_args();
    let agent = tls_agent(Duration::from_secs(30));
    let probe_agent = tls_agent(Duration::from_secs(8));
    let gate = Arc::new(HostGate::new());

    // Offline parity/benchmark mode: probe URL file, print JSON verdicts.
    if let Some(path) = &args.probe_urls {
        let urls: Vec<String> = std::fs::read_to_string(path).unwrap_or_default()
            .lines().map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect();
        let allow_private = std::env::var("RADD_PROBE_ALLOW_PRIVATE").as_deref() == Ok("1");
        let t0 = Instant::now();
        let results = probe_many(&probe_agent, &gate, urls.clone(), WORKERS, allow_private);
        let rows: Vec<Value> = urls.iter().zip(results.iter()).map(|(u, r)| json!({
            "url": u, "ok": r.ok, "http_status": r.http_status, "protocol": r.protocol,
            "content_type": r.content_type, "size_bytes": r.size_bytes,
            "accepts_ranges": r.accepts_ranges, "resumable": r.resumable,
            "cors_open": r.cors_open, "streamable": r.streamable,
            "downloadable": r.downloadable, "error": r.error})).collect();
        println!("{}", json!({"count": rows.len(),
            "wall_ms": t0.elapsed().as_millis() as u64, "results": rows}));
        return EXIT_OK;
    }

    let token = std::env::var("RADD_FRANKFURT_TOKEN").unwrap_or_default();
    if token.is_empty() {
        log("FATAL: RADD_FRANKFURT_TOKEN is not set — refusing to run.");
        return EXIT_CONFIG;
    }
    let dir = args.dir.clone();
    std::fs::create_dir_all(&dir).ok();
    let warp_ok = warp_available();
    log(&format!("frankfurt-checker-rs starting: api={} blitz_dir={} warp_available={} \
        workers={} prefetch_limit={} low_water={} work_batch={} stale_after={}s shadow={}",
        args.api_base, dir.display(), warp_ok, WORKERS, args.prefetch,
        args.low_water, args.work_batch, args.stale_after, args.shadow));

    let mut cp = load_checkpoint(&dir);
    cp.insert("warp_available".into(), json!(warp_ok));
    if cp_i64(&cp, "last_outboxed_batch_id") == 0 && cp_i64(&cp, "last_reported_batch_id") != 0 {
        let v = cp_i64(&cp, "last_reported_batch_id");
        cp.insert("last_outboxed_batch_id".into(), json!(v));
        cp.insert("outboxed_total".into(), json!(cp_i64(&cp, "reported_total")));
        save_checkpoint(&dir, &cp);
        log(&format!("migrated v1 checkpoint: last_outboxed_batch_id={}", v));
    }
    if !args.shadow {
        let pending = scan_unreported(&dir, cp_i64(&cp, "last_outboxed_batch_id"));
        if !pending.is_empty() {
            let already = outbox_batch_ids(&dir);
            let to_outbox: Vec<Value> = pending.iter().filter(|r|
                !already.contains(&r["batch_id"].as_i64().unwrap_or(0))).cloned().collect();
            if !to_outbox.is_empty() {
                append_jsonl(&dir.join("outbox.jsonl"), &to_outbox);
            }
            let new_total = cp_i64(&cp, "outboxed_total") + to_outbox.len() as i64;
            cp.insert("last_outboxed_batch_id".into(),
                json!(cp_i64(&cp, "last_outboxed_batch_id").max(journal_max_batch(&dir))));
            cp.insert("outboxed_total".into(), json!(new_total));
            cp.insert("reported_total".into(), json!(new_total));
            save_checkpoint(&dir, &cp);
            log(&format!("startup: re-outboxed {} result(s) ({} already present)",
                to_outbox.len(), pending.len() - to_outbox.len()));
        }
    }
    if args.self_test {
        return match assign_batch(&agent, &args.api_base, &token, 1) {
            Ok(got) => { log(&format!("self-test: assign OK, {} assignment(s) returned", got.len())); EXIT_OK }
            Err(ApiErr::Auth(e)) => { log(&format!("self-test: {}", e)); EXIT_CONFIG }
            Err(ApiErr::Transient(e)) => { log(&format!("self-test: transient failure: {}", e)); EXIT_TRANSIENT }
        };
    }

    let mut stats = Stats { checked: cp_i64(&cp, "checked_total"),
        reported: cp_i64(&cp, "reported_total"), outboxed: cp_i64(&cp, "outboxed_total"),
        skipped: cp_i64(&cp, "skipped_total"), stale: cp_i64(&cp, "stale_dropped_total") };
    let mut next_batch = cp_i64(&cp, "last_batch_id").max(journal_max_batch(&dir)) + 1;
    let mut buffer: Vec<Value> = Vec::new();
    let mut empty_refills = 0u32;

    loop {
        wait_load();
        if buffer.len() < args.low_water {
            // refill up to prefetch (API clamps limit; loop like Python)
            let mut calls = 0;
            let mut refill_err: Option<ApiErr> = None;
            while buffer.len() < args.prefetch && calls < 4 {
                let need = args.prefetch - buffer.len();
                match assign_batch(&agent, &args.api_base, &token, need) {
                    Ok(fetched) => {
                        calls += 1;
                        if fetched.is_empty() { break; }
                        empty_refills = 0;
                        let now = now_unix();
                        for mut a in fetched {
                            if let Some(o) = a.as_object_mut() {
                                o.insert("_fetched_at".into(), json!(now));
                            }
                            buffer.push(a);
                        }
                        log(&format!("prefetch: buffer now {}", buffer.len()));
                    }
                    Err(e) => { refill_err = Some(e); break; }
                }
            }
            if let Some(e) = refill_err {
                if buffer.is_empty() {
                    match e {
                        ApiErr::Auth(m) => { log(&format!("FATAL: {}", m)); return EXIT_CONFIG; }
                        ApiErr::Transient(m) => {
                            // A transient assign outage (ops-flock 503s
                            // under twelve-lane contention) must not
                            // kill the lane: exiting just moves the
                            // collision to the restart burst. Wait a
                            // jittered spell and refill again; only an
                            // auth failure or a truly empty queue ends
                            // the process.
                            let wait = 30 + jitter_s(60);
                            log(&format!("assign failed ({}); waiting {}s and retrying", m, wait));
                            std::thread::sleep(Duration::from_secs(wait));
                            continue;
                        }
                    }
                }
                log(&format!("prefetch: assign failed after retries, proceeding with {} buffered",
                    buffer.len()));
            }
            if buffer.is_empty() {
                empty_refills += 1;
                if empty_refills < MAX_EMPTY_REFILLS {
                    let wait = 45 + jitter_s(45);
                    log(&format!("assign queue empty ({}/{}); waiting {}s and retrying",
                        empty_refills, MAX_EMPTY_REFILLS, wait));
                    std::thread::sleep(Duration::from_secs(wait));
                    continue;
                }
                log(&format!("assign queue empty — blitz done for now. checked={} \
                    outboxed={} skipped={} stale_dropped={}",
                    stats.checked, stats.outboxed, stats.skipped, stats.stale));
                return EXIT_OK;
            }
        }
        let work: Vec<Value> = buffer.drain(..args.work_batch.min(buffer.len())).collect();
        let now = now_unix();
        let mut fresh = Vec::new();
        let mut stale = 0i64;
        for a in work {
            let fetched = a.get("_fetched_at").and_then(|v| v.as_f64()).unwrap_or(0.0);
            if now - fetched > args.stale_after { stale += 1; } else { fresh.push(a); }
        }
        if stale > 0 {
            stats.stale += stale;
            cp.insert("stale_dropped_total".into(), json!(stats.stale));
            save_checkpoint(&dir, &cp);
            log(&format!("prefetch: dropped {} stale assignment(s)", stale));
        }
        if fresh.is_empty() { continue; }
        let batch_id = next_batch; next_batch += 1;
        cp.insert("last_batch_id".into(), json!(batch_id));
        cp.insert("batches_total".into(), json!(cp_i64(&cp, "batches_total") + 1));
        log(&format!("batch {}: {} assignment(s) (buffer {} left)",
            batch_id, fresh.len(), buffer.len()));
        let results = check_batch(&probe_agent, &gate, &fresh, warp_ok, &dir,
                                  batch_id, &mut stats, false);
        cp.insert("checked_total".into(), json!(stats.checked));
        cp.insert("skipped_total".into(), json!(stats.skipped));
        cp.insert("stale_dropped_total".into(), json!(stats.stale));
        save_checkpoint(&dir, &cp);
        if !results.is_empty() && !args.shadow {
            let entries: Vec<Value> = results.iter().map(|r| {
                let mut o = r.as_object().unwrap().clone();
                o.insert("batch_id".into(), json!(batch_id));
                Value::Object(o) }).collect();
            append_jsonl(&dir.join("outbox.jsonl"), &entries);
            stats.outboxed += results.len() as i64;
            stats.reported = stats.outboxed;
            cp.insert("last_outboxed_batch_id".into(), json!(batch_id));
            cp.insert("outboxed_total".into(), json!(stats.outboxed));
            cp.insert("reported_total".into(), json!(stats.reported));
            save_checkpoint(&dir, &cp);
            log(&format!("batch {}: outboxed {} result(s)", batch_id, results.len()));
        } else {
            if !args.shadow {
                cp.insert("last_outboxed_batch_id".into(), json!(batch_id));
                save_checkpoint(&dir, &cp);
            }
            log(&format!("batch {}: {} result(s){}", batch_id, results.len(),
                if args.shadow { " (shadow, not outboxed)" } else { ", nothing outboxed" }));
        }
        if args.once {
            log(&format!("--once: checked={} outboxed={} skipped={}",
                stats.checked, stats.outboxed, stats.skipped));
            return EXIT_OK;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn skip_rules() {
        assert_eq!(skip_reason(&json!({"url":"https://1fichier.com/x"}), true), "datacenter_blocked");
        assert_eq!(skip_reason(&json!({"url":"https://vidbolt.example/x"}), false), "warp_required");
        assert_eq!(skip_reason(&json!({"url":"https://vidbolt.example/x"}), true), "");
        assert_eq!(skip_reason(&json!({}), true), "missing_url");
        assert_eq!(skip_reason(&json!({"url":"https://cdn.example/a.mp4","source_site":"filepress"}), false), "warp_required");
    }
    #[test]
    fn classify_rules() {
        assert_eq!(classify(".m3u8", "", b""), "hls");
        assert_eq!(classify(".mp4", "text/html", b"<html>"), "progressive");
        assert_eq!(classify("", "video/mp4", b""), "progressive");
        assert_eq!(classify("", "text/html", b"<html>hi"), "html_page");
        assert_eq!(sniff(b"#EXTM3U\n#EXTINF:1,\nx.ts"), "hls");
        assert_eq!(status_error(404), "http_404");
        assert_eq!(status_error(200), "");
    }
    #[test]
    fn ssrf_and_hostkey() {
        assert_eq!(block_reason("http://127.0.0.1/x", false), "blocked_target");
        assert_eq!(block_reason("http://10.0.0.5/x", false), "blocked_target");
        assert_eq!(block_reason("ftp://example.com/x", false), "invalid_url");
        assert_eq!(host_key("HTTPS://Example.COM:443/a"), "example.com");
        assert_eq!(host_key("http://example.com:8080/a"), "example.com:8080");
    }
    #[test]
    fn total_size_error_body_parity() {
        // Pixeldrain dead-file HEAD 404 carries Content-Length: 94 and
        // Python reports size_bytes=94; Rust must too (identity AE keeps
        // ureq from stripping the header after gzip decompression).
        let mut ex = Exchange { status: 404, ..Default::default() };
        ex.headers.insert("content-length".into(), "94".into());
        assert_eq!(total_size(&ex), 94);
        let mut ex206 = Exchange { status: 206, ..Default::default() };
        ex206.headers.insert("content-length".into(), "524288".into());
        assert_eq!(total_size(&ex206), 0);
        ex206.headers.insert("content-range".into(), "bytes 0-524287/1234567".into());
        assert_eq!(total_size(&ex206), 1234567);
    }
    #[test]
    fn jitter_bounds() {
        assert_eq!(jitter_s(0), 0);
        for _ in 0..1000 { assert!(jitter_s(60) <= 60); }
    }
    #[test]
    fn checkpoint_roundtrip() {
        let dir = std::env::temp_dir().join("rs-checker-test-cp");
        std::fs::create_dir_all(&dir).unwrap();
        let mut cp = load_checkpoint(&dir);
        cp.insert("checked_total".into(), json!(42));
        save_checkpoint(&dir, &cp);
        assert_eq!(cp_i64(&load_checkpoint(&dir), "checked_total"), 42);
    }
}
