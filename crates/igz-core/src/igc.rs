//! IGC reading and writing.
//!
//! Only the records needed by the compact format are interpreted: `H` (date, pilot, glider, ...),
//! `I` (`B` extensions, for the `LAD`/`LOD` extra decimals) and `B` (fixes).

use std::borrow::Cow;
use std::fmt::Write as _;

use sha2::{Digest, Sha256};

use crate::date::Date;
use crate::num::rnd;

/// Values of `H` records that mean "not set".
const PLACEHOLDERS: [&str; 10] = ["", "none", "not set", "notset", "n/a", "na", "unknown", "?", "-", "--"];

/// Metadata kept by the format (FORMAT § 6.2).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Meta {
    pub pilot: Option<String>,
    pub glider: Option<String>,
    pub logger: Option<String>,
    pub site: Option<String>,
    pub class: Option<String>,
}

impl Meta {
    /// `(tag, name, value)` of the fields that are set, by increasing tag.
    pub fn fields(&self) -> impl Iterator<Item = (u8, &'static str, &str)> {
        [
            (1, "pilot", &self.pilot),
            (2, "glider", &self.glider),
            (3, "logger", &self.logger),
            (4, "site", &self.site),
            (5, "class", &self.class),
        ]
        .into_iter()
        .filter_map(|(tag, name, v)| v.as_deref().map(|v| (tag, name, v)))
    }

    pub fn slot(&mut self, tag: u8) -> Option<&mut Option<String>> {
        match tag {
            1 => Some(&mut self.pilot),
            2 => Some(&mut self.glider),
            3 => Some(&mut self.logger),
            4 => Some(&mut self.site),
            5 => Some(&mut self.class),
            _ => None,
        }
    }
}

/// A track as read from an IGC file.
///
/// `t` is in seconds since 00:00 UTC on `date` and keeps increasing across midnight. `lat` and
/// `lon` are in degrees (north and east positive), altitudes in metres.
#[derive(Clone, Debug)]
pub struct Track {
    pub date: Date,
    pub t: Vec<i64>,
    pub lat: Vec<f64>,
    pub lon: Vec<f64>,
    pub alt_baro: Vec<i64>,
    pub alt_gnss: Vec<i64>,
    pub valid: Vec<bool>,
    pub meta: Meta,
    pub src_hash: [u8; 8],
}

impl Track {
    pub fn len(&self) -> usize {
        self.t.len()
    }

    pub fn is_empty(&self) -> bool {
        self.t.is_empty()
    }

    /// Nominal sampling period, s (median of the positive time steps).
    pub fn period(&self) -> i64 {
        let mut d: Vec<i64> = self.t.windows(2).map(|w| w[1] - w[0]).filter(|&d| d > 0).collect();
        if d.is_empty() {
            return 1;
        }
        d.sort_unstable();
        let n = d.len();
        let median = if n % 2 == 1 { d[n / 2] as f64 } else { (d[n / 2 - 1] + d[n / 2]) as f64 / 2.0 };
        (median as i64).max(1)
    }
}

/// Columns `(start, end)` of a `B` record extension, as a Python slice.
type Range = (i64, i64);

/// Python slice `b[start:end]`: negative indices count from the end, out-of-range ones are clamped.
fn slice(b: &[u8], start: i64, end: i64) -> &[u8] {
    let n = b.len() as i64;
    let fix = |i: i64| (if i < 0 { i + n } else { i }).clamp(0, n) as usize;
    let (s, e) = (fix(start), fix(end));
    if s < e {
        &b[s..e]
    } else {
        &[]
    }
}

/// Python `int(s)` on ASCII text: surrounding whitespace, a sign, digits with single underscores.
fn py_int(s: &[u8]) -> Option<i64> {
    let is_ws = |c: &u8| matches!(c, b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c);
    let start = s.iter().position(|c| !is_ws(c))?;
    let end = s.iter().rposition(|c| !is_ws(c))? + 1;
    let mut s = &s[start..end];
    let neg = match s.first()? {
        b'-' => {
            s = &s[1..];
            true
        }
        b'+' => {
            s = &s[1..];
            false
        }
        _ => false,
    };
    if s.is_empty() || !s[0].is_ascii_digit() || !s[s.len() - 1].is_ascii_digit() {
        return None;
    }
    let mut v: i64 = 0;
    let mut prev_underscore = false;
    for &c in s {
        if c == b'_' {
            if prev_underscore {
                return None;
            }
            prev_underscore = true;
        } else if c.is_ascii_digit() {
            v = v.checked_mul(10)?.checked_add((c - b'0') as i64)?;
            prev_underscore = false;
        } else {
            return None;
        }
    }
    Some(if neg { -v } else { v })
}

/// `DDMMmmmN` / `DDDMMmmmE` (plus optional extra decimals of minutes) to degrees.
fn parse_coord(s: &[u8], deg_digits: usize, extra: &[u8]) -> Option<f64> {
    let deg = py_int(&s[..deg_digits])?;
    let mut minutes = s[deg_digits..deg_digits + 5].to_vec();
    minutes.extend_from_slice(extra);
    let m = py_int(&minutes)? as f64 / 10f64.powi(3 + extra.len() as i32);
    let val = deg as f64 + m / 60.0;
    Some(if matches!(s[s.len() - 1], b'S' | b'W') { -val } else { val })
}

/// First run of six ASCII digits `DDMMYY` after the record code.
fn parse_date(rest: &[u8]) -> Option<Date> {
    let w = rest.windows(6).find(|w| w.iter().all(u8::is_ascii_digit))?;
    let two = |i: usize| ((w[i] - b'0') * 10 + (w[i + 1] - b'0')) as u32;
    let (d, mo, y) = (two(0), two(2), two(4) as i32);
    Date::new(y + if y < 80 { 2000 } else { 1900 }, mo, d)
}

/// Value of an `H` record: text after the first `:` if any, else after the 5-character code.
fn h_value(line: &str) -> &str {
    match line.split_once(':') {
        Some((_, v)) => v,
        None => line.char_indices().nth(5).map_or("", |(i, _)| &line[i..]),
    }
}

fn clean_value(v: &str) -> Option<String> {
    let v = v.trim();
    (!PLACEHOLDERS.contains(&v.to_lowercase().as_str())).then(|| v.to_string())
}

fn is_line_break(c: char) -> bool {
    matches!(c, '\n' | '\r' | '\x0b' | '\x0c' | '\x1c' | '\x1d' | '\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}')
}

/// Parse the content of an IGC file. Never fails: lines that cannot be read are skipped.
pub fn parse_igc(raw: &[u8]) -> Track {
    let digest = Sha256::digest(raw);
    let mut src_hash = [0u8; 8];
    src_hash.copy_from_slice(&digest[..8]);
    // UTF-8 when valid, else Latin-1
    let text: Cow<str> = match std::str::from_utf8(raw) {
        Ok(s) => Cow::Borrowed(s),
        Err(_) => Cow::Owned(raw.iter().map(|&b| b as char).collect()),
    };

    let mut date = None;
    let mut meta = Meta::default();
    let (mut lad, mut lod): (Option<Range>, Option<Range>) = (None, None);
    let n_guess = raw.len() / 37;
    let mut t = Vec::with_capacity(n_guess);
    let mut lat = Vec::with_capacity(n_guess);
    let mut lon = Vec::with_capacity(n_guess);
    let mut alt_baro = Vec::with_capacity(n_guess);
    let mut alt_gnss = Vec::with_capacity(n_guess);
    let mut valid = Vec::with_capacity(n_guess);

    for line in text.split(is_line_break) {
        if line.is_empty() {
            continue;
        }
        // one byte per character, so that offsets are those of the text; non-ASCII becomes 0xFF
        let b: Cow<[u8]> = if line.is_ascii() {
            Cow::Borrowed(line.as_bytes())
        } else {
            Cow::Owned(line.chars().map(|c| if c.is_ascii() { c as u8 } else { 0xFF }).collect())
        };
        let b = b.as_ref();
        match b[0] {
            b'B' if b.len() >= 35 => {
                let ext = |range: Option<Range>| -> &[u8] {
                    let s = range.map_or(&[][..], |(a, e)| slice(b, a, e));
                    if s.iter().all(u8::is_ascii_digit) {
                        s
                    } else {
                        &[]
                    }
                };
                let fix = (|| {
                    let (hh, mm, ss) = (py_int(&b[1..3])?, py_int(&b[3..5])?, py_int(&b[5..7])?);
                    let la = parse_coord(&b[7..15], 2, ext(lad))?;
                    let lo = parse_coord(&b[15..24], 3, ext(lod))?;
                    Some((hh * 3600 + mm * 60 + ss, la, lo))
                })();
                let Some((time, la, lo)) = fix else { continue };
                t.push(time);
                lat.push(la);
                lon.push(lo);
                valid.push(b[24] == b'A');
                alt_baro.push(py_int(&b[25..30]).unwrap_or(0));
                alt_gnss.push(py_int(&b[30..35]).unwrap_or(0));
            }
            b'H' if b.len() >= 5 => {
                let code = [b[2].to_ascii_uppercase(), b[3].to_ascii_uppercase(), b[4].to_ascii_uppercase()];
                let slot = match &code {
                    b"DTE" => {
                        date = parse_date(&b[5..]).or(date);
                        continue;
                    }
                    b"PLT" => &mut meta.pilot,
                    b"GTY" => &mut meta.glider,
                    b"SIT" => &mut meta.site,
                    b"CCL" => &mut meta.class,
                    b"FTY" => &mut meta.logger,
                    _ => continue,
                };
                if slot.is_none() {
                    *slot = clean_value(h_value(line));
                }
            }
            b'I' if b.len() >= 3 => {
                let Some(n) = py_int(&b[1..3]) else { continue };
                for k in 0..n {
                    let s = slice(b, 3 + 7 * k, 10 + 7 * k);
                    let (Some(start), Some(end)) = (py_int(slice(s, 0, 2)), py_int(slice(s, 2, 4))) else { break };
                    match slice(s, 4, 7) {
                        b"LAD" => lad = Some((start - 1, end)),
                        b"LOD" => lod = Some((start - 1, end)),
                        _ => {}
                    }
                }
            }
            _ => {}
        }
    }

    // Midnight wrap: IGC times restart at 0 after 23:59:59.
    let mut days = 0;
    let mut prev = t.first().copied().unwrap_or(0);
    for v in t.iter_mut().skip(1) {
        if *v - prev < -12 * 3600 {
            days += 1;
        }
        prev = *v;
        *v += 86400 * days;
    }
    Track { date: date.unwrap_or(Date::EPOCH), t, lat, lon, alt_baro, alt_gnss, valid, meta, src_hash }
}

fn fmt_coord(out: &mut String, v: f64, deg_digits: usize, pos: char, neg: char) {
    let hemi = if v >= 0.0 { pos } else { neg };
    let thousandths = rnd(v.abs() * 60000.0); // 1/1000 minute
    let _ = write!(out, "{:0w$}{:05}{}", thousandths / 60000, thousandths % 60000, hemi, w = deg_digits);
}

fn fmt_alt(out: &mut String, a: i64) {
    let a = a.clamp(-9999, 99999);
    let _ = if a < 0 { write!(out, "-{:04}", -a) } else { write!(out, "{a:05}") };
}

/// One `B` record, without line ending.
pub fn format_b(out: &mut String, t: i64, lat: f64, lon: f64, baro: i64, gnss: i64, valid: bool) {
    let s = t.rem_euclid(86400);
    let _ = write!(out, "B{:02}{:02}{:02}", s / 3600, s / 60 % 60, s % 60);
    fmt_coord(out, lat, 2, 'N', 'S');
    fmt_coord(out, lon, 3, 'E', 'W');
    out.push(if valid { 'A' } else { 'V' });
    fmt_alt(out, baro);
    fmt_alt(out, gnss);
}

/// IGC text for a track (`A`, `H`, optional `L` comments, `B`). No `I` record, no `G`.
pub fn write_igc(track: &Track, comments: &[String], logger: &str) -> String {
    let mut out = String::with_capacity(64 + 37 * track.len());
    let d = track.date;
    let _ = write!(
        out,
        "A{logger}\r\nHFDTEDATE:{:02}{:02}{:02},01\r\nHFDTM100GPSDATUM:WGS-1984\r\n",
        d.day,
        d.month,
        d.year.rem_euclid(100)
    );
    let m = &track.meta;
    for (label, v) in [
        ("HFPLTPILOTINCHARGE", &m.pilot),
        ("HFGTYGLIDERTYPE", &m.glider),
        ("HFCCLCOMPETITIONCLASS", &m.class),
        ("HFSITSITE", &m.site),
        ("HFFTYFRTYPE", &m.logger),
    ] {
        if let Some(v) = v {
            let _ = write!(out, "{label}:{v}\r\n");
        }
    }
    for c in comments {
        let _ = write!(out, "L{logger}{c}\r\n");
    }
    for i in 0..track.len() {
        format_b(
            &mut out,
            track.t[i],
            track.lat[i],
            track.lon[i],
            track.alt_baro[i],
            track.alt_gnss[i],
            track.valid[i],
        );
        out.push_str("\r\n");
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ints() {
        assert_eq!(py_int(b" 12 "), Some(12));
        assert_eq!(py_int(b"-0042"), Some(-42));
        assert_eq!(py_int(b"1_0"), Some(10));
        assert_eq!(py_int(b""), None);
        assert_eq!(py_int(b"1a"), None);
        assert_eq!(py_int(b"_1"), None);
    }

    #[test]
    fn parse() {
        let igc = b"AXXX001\r\nHFDTE120726\r\nHFPLTPILOTINCHARGE: A. Pilot \r\nHFGTYGLIDERTYPE:not set\r\n\
                    I023637LAD3838LOD\r\n\
                    B2359584500000N00600000EA0148001500009\r\n\
                    B0000004500500N00600500WV0000000000\r\nBjunk\r\n";
        let tr = parse_igc(igc);
        assert_eq!(tr.date, Date::new(2026, 7, 12).unwrap());
        assert_eq!(tr.meta.pilot.as_deref(), Some("A. Pilot"));
        assert_eq!(tr.meta.glider, None);
        assert_eq!(tr.t, vec![86398, 86400]);
        assert!((tr.lat[0] - 45.0).abs() < 1e-12 && (tr.lon[0] - (6.0 + 0.0009 / 60.0)).abs() < 1e-12);
        assert!((tr.lat[1] - (45.0 + 0.5 / 60.0)).abs() < 1e-12 && tr.lon[1] < 0.0);
        assert_eq!((tr.alt_baro[0], tr.alt_gnss[0]), (1480, 1500));
        assert_eq!(tr.valid, vec![true, false]);
        assert_eq!(tr.period(), 2);
    }

    #[test]
    fn b_record() {
        let mut s = String::new();
        format_b(&mut s, 86400 + 3661, 45.5, -6.25, -12, 1500, true);
        assert_eq!(s, "B0101014530000N00615000WA-001201500");
    }
}
