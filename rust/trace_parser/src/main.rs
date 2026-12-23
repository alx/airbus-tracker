//! Toulouse ADS-B trace extractor.
//!
//! Reads readsb `trace_full_<hex>.json` files (gzip-compressed on disk, despite
//! the `.json` suffix) and emits compact Parquet with only the fields the
//! Toulouse project needs.
//!
//! Format reference: wiedehopf/readsb `README-json.md` §"trace jsons".
//!
//! Design notes:
//!  * The per-point "aircraft detail" object (index 8) is a large nested dict.
//!    We never deserialize it; we scan past the balanced braces and pull only
//!    `"flight"` (the callsign) out of it with a direct byte search.
//!  * Geography filtering happens while parsing, so out-of-region points never
//!    reach the table builder.
//!  * A point with a missing/invalid lat or lon is dropped and counted.
//!
//! Usage:
//!   trace_parser --in <dir-with-trace-files> --out <file.parquet>
//!                 --lat 43.6291 --lon 1.3638 --radius-km 30
//!                 [--date 2026-12-09] [--threads N]

use std::collections::HashMap;
use std::fs::File;
use std::io::{BufWriter, Read};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

use arrow::array::{ArrayRef, Float64Array, Int32Array, StringArray};
use arrow::datatypes::{DataType, Field, Schema};
use arrow::record_batch::RecordBatch;
use flate2::read::GzDecoder;
use rayon::prelude::*;

const EARTH_RADIUS_KM: f64 = 6371.0088;

// --------------------------------------------------------------------------
// Airport index for origin/destination (O/D) reconstruction.
//
// Raw traces are deleted after parsing, so anything not derived on the first
// pass is lost. O/D must therefore be computed HERE, while the full unclipped
// trace is still in memory: a locally clipped track ends at the 30 km edge and
// cannot say where an outbound aircraft actually went. We never persist
// out-of-region points, only the compact airport code pair.
// --------------------------------------------------------------------------

/// One reference airport.
#[derive(Clone)]
struct Airport {
    icao: String,
    iata: String,
    country: String,
    lat: f64,
    lon: f64,
    /// 0=large, 1=medium, 2=small, 3=seaplane, 4=heliport. Lower is treated as
    /// a more plausible O/D for a fixed-wing flight on near-ties.
    rank: u8,
}

impl Airport {
    fn code(&self) -> &str {
        if !self.icao.is_empty() {
            &self.icao
        } else {
            &self.iata
        }
    }
}

/// Global airport lookup, bucketed into a 1-degree grid.
///
/// One degree of latitude is ~111 km, so any airport inside the matching
/// radius is guaranteed to sit in the 3x3 cell neighbourhood of the point.
struct AirportIndex {
    buckets: HashMap<i32, Vec<u32>>,
    airports: Vec<Airport>,
    max_km: f64,
}

#[inline]
fn bucket_key(lat: f64, lon: f64) -> i32 {
    (lat.floor() as i32 + 90) * 360 + (lon.floor() as i32 + 180)
}

impl AirportIndex {
    /// Build from the JSON array we generate in data/reference/airports.json.
    fn from_json(raw: &[u8], max_km: f64) -> Result<Self, String> {
        let text = std::str::from_utf8(raw).map_err(|e| e.to_string())?;
        let mut airports: Vec<Airport> = Vec::new();
        for obj in text.split('{').skip(1) {
            let body = match obj.find('}') {
                Some(end) => &obj[..end],
                None => continue,
            };
            let mut icao = String::new();
            let mut iata = String::new();
            let mut country = String::new();
            let mut kind = String::new();
            let mut lat = f64::NAN;
            let mut lon = f64::NAN;
            for field in body.split(',') {
                let (k, v) = match field.split_once(':') {
                    Some(kv) => kv,
                    None => continue,
                };
                let key = k.trim().trim_matches('"');
                let val = v.trim().trim_matches('"');
                match key {
                    "icao" => icao = val.to_string(),
                    "iata" => iata = val.to_string(),
                    "cc" => country = val.to_string(),
                    "type" => kind = val.to_string(),
                    "lat" => lat = val.parse().unwrap_or(f64::NAN),
                    "lon" => lon = val.parse().unwrap_or(f64::NAN),
                    _ => {}
                }
            }
            if !(lat.is_finite() && lon.is_finite()) || (icao.is_empty() && iata.is_empty()) {
                continue;
            }
            let rank = match kind.as_str() {
                "large_airport" => 0,
                "medium_airport" => 1,
                "small_airport" => 2,
                "seaplane_base" => 3,
                _ => 4,
            };
            airports.push(Airport {
                icao,
                iata,
                country,
                lat,
                lon,
                rank,
            });
        }
        if airports.is_empty() {
            return Err("airport file produced no usable airports".to_string());
        }
        let mut buckets: HashMap<i32, Vec<u32>> = HashMap::with_capacity(airports.len() / 4 + 16);
        for (i, a) in airports.iter().enumerate() {
            buckets
                .entry(bucket_key(a.lat, a.lon))
                .or_default()
                .push(i as u32);
        }
        Ok(Self {
            buckets,
            airports,
            max_km,
        })
    }

    fn len(&self) -> usize {
        self.airports.len()
    }

    /// Nearest airport within `max_km`, preferring the larger airfield when two
    /// are comparably close so a parked aircraft is not attributed to a nearby
    /// heliport instead of the runway under its wheels.
    fn nearest(&self, lat: f64, lon: f64) -> Option<(&Airport, f64)> {
        let la = lat.floor() as i32;
        let lo = lon.floor() as i32;
        let mut best: Option<(usize, f64)> = None;
        for dla in -1..=1i32 {
            for dlo in -1..=1i32 {
                let mut lo2 = lo + dlo;
                if lo2 < -180 {
                    lo2 += 360;
                }
                if lo2 > 179 {
                    lo2 -= 360;
                }
                let key = (la + dla + 90) * 360 + (lo2 + 180);
                let Some(list) = self.buckets.get(&key) else {
                    continue;
                };
                for &idx in list {
                    let a = &self.airports[idx as usize];
                    let d = haversine_km(a.lat, a.lon, lat, lon);
                    if d > self.max_km {
                        continue;
                    }
                    let better = match best {
                        None => true,
                        Some((bi, bd)) => {
                            if d + 1.0 < bd {
                                true
                            } else {
                                d < bd + 1.0 && a.rank < self.airports[bi].rank
                            }
                        }
                    };
                    if better {
                        best = Some((idx as usize, d));
                    }
                }
            }
        }
        best.map(|(i, d)| (&self.airports[i], d))
    }
}

/// Per-aircraft O/D state accumulated while streaming a day's points.
///
/// Origin = first grounded point before the aircraft went airborne (takeoff).
/// Destination = first grounded point after being airborne (landing). We keep
/// the first/last of each plus a count, which describes the day without ever
/// storing a track.
#[derive(Default, Clone)]
struct OdState {
    // Compact boundary witnesses on the unclipped trace. A missing airport
    // remains a boundary so an unknown landing cannot join unrelated legs.
    boundaries: Vec<String>,
    peak: Option<i32>,
    dep_airport: Option<String>,
    dep_country: Option<String>,
    dep_ts: Option<f64>,
    dep_dist_km: Option<f64>,
    dep_in_region: bool,
    arr_airport: Option<String>,
    arr_country: Option<String>,
    arr_ts: Option<f64>,
    arr_dist_km: Option<f64>,
    arr_in_region: bool,
    /// Last takeoff of the day: the leg that actually left the base. This is
    /// what gives an outbound route (LFBO -> Madrid) on a single-day trace,
    /// where `dep_airport` alone would only say where the day started.
    last_dep_airport: Option<String>,
    last_dep_country: Option<String>,
    last_dep_ts: Option<f64>,
    last_dep_dist_km: Option<f64>,
    last_dep_in_region: bool,
    /// Distinct airports the aircraft was seen on the ground at that day.
    ground_airports: u8,
    /// Last airport seen while grounded, used to close an origin on takeoff.
    last_ground: Option<(String, String, f64, f64, bool)>,
    /// True while the aircraft has been airborne since its last grounded point.
    airborne: bool,
    saw_ground: bool,
}

impl OdState {
    fn boundary(&mut self, kind: &str, ts: f64, airport: Option<(&str, &str, f64)>) {
        let (code, country, distance) = airport.unwrap_or(("", "", -1.0));
        self.boundaries.push(format!(
            "{kind},{ts},{code},{country},{distance:.3},{}",
            self.peak.unwrap_or(-1)
        ));
        self.peak = None;
    }

    /// Record one point, in timestamp order, for this aircraft.
    fn observe(
        &mut self,
        on_ground: bool,
        lat: f64,
        lon: f64,
        ts: f64,
        in_region: bool,
        idx: &AirportIndex,
    ) {
        if on_ground {
            let airport = idx.nearest(lat, lon);
            if self.airborne {
                self.boundary(
                    "A",
                    ts,
                    airport.map(|(a, d)| (a.code(), a.country.as_str(), d)),
                );
            }
            self.last_ground = self.last_ground.take().filter(|_| airport.is_some());
            if let Some((a, d)) = airport {
                self.saw_ground = true;
                let code = a.code().to_string();
                let cc = a.country.clone();
                let changed = match &self.last_ground {
                    Some((prev, _, _, _, _)) => prev != &code,
                    None => true,
                };
                if changed && self.ground_airports < u8::MAX {
                    self.ground_airports += 1;
                }
                // A grounded point after an airborne stretch closes a landing.
                if self.airborne && self.arr_airport.is_none() {
                    self.arr_airport = Some(code.clone());
                    self.arr_country = Some(cc.clone());
                    self.arr_ts = Some(ts);
                    self.arr_dist_km = Some(d);
                    self.arr_in_region = in_region;
                }
                self.last_ground = Some((code, cc, ts, d, in_region));
            }
            self.airborne = false;
        } else {
            // First airborne point after a grounded stretch closes an origin.
            if !self.airborne {
                let ground = self
                    .last_ground
                    .take()
                    .filter(|g| (0.0..=900.0).contains(&(ts - g.2)));
                if let Some((code, cc, gts, gd, gir)) = ground {
                    self.boundary("D", gts, Some((&code, &cc, gd)));
                    if self.dep_airport.is_none() {
                        self.dep_airport = Some(code.clone());
                        self.dep_country = Some(cc.clone());
                        self.dep_ts = Some(gts);
                        self.dep_dist_km = Some(gd);
                        self.dep_in_region = gir;
                    }
                    // Every takeoff overwrites this, so after the loop it holds
                    // the final departure of the day.
                    self.last_dep_airport = Some(code);
                    self.last_dep_country = Some(cc);
                    self.last_dep_ts = Some(gts);
                    self.last_dep_dist_km = Some(gd);
                    self.last_dep_in_region = gir;
                } else {
                    self.boundary("D", ts, None);
                }
            }
            self.airborne = true;
        }
    }
}

/// readsb flag bit: this point is the start of a new leg (flight separation).
const FLAG_NEW_LEG: i64 = 0b10;
/// readsb flag bit: position is stale (no fix for 20 s before this point).
const FLAG_STALE: i64 = 0b01;

#[derive(Clone, Copy)]
struct Area {
    lat: f64,
    lon: f64,
    radius_km: f64,
}

impl Area {
    /// Great-circle distance test. Uses a cheap bounding box first, then the
    /// exact haversine so we never over-report at region corners.
    #[inline]
    fn contains(&self, lat: f64, lon: f64) -> bool {
        // 1 deg latitude ~ 111.32 km; longitude shrinks by cos(lat).
        let dlat_km = (lat - self.lat).abs() * 111.32;
        if dlat_km > self.radius_km {
            return false;
        }
        let coslat = (self.lat.to_radians()).cos().abs().max(1e-6);
        let dlon_km = (lon - self.lon).abs() * 111.32 * coslat;
        if dlon_km > self.radius_km {
            return false;
        }
        haversine_km(self.lat, self.lon, lat, lon) <= self.radius_km
    }
}

#[inline]
fn haversine_km(lat1: f64, lon1: f64, lat2: f64, lon2: f64) -> f64 {
    let (p1, p2) = (lat1.to_radians(), lat2.to_radians());
    let dp = p2 - p1;
    let dl = (lon2 - lon1).to_radians();
    let a = (dp / 2.0).sin().powi(2) + p1.cos() * p2.cos() * (dl / 2.0).sin().powi(2);
    2.0 * EARTH_RADIUS_KM * a.sqrt().clamp(0.0, 1.0).asin()
}

/// Columnar accumulator for one day's Toulouse observations.
#[derive(Default)]
struct DayFeatures {
    icao: Vec<String>,
    registration: Vec<Option<String>>,
    actype: Vec<Option<String>>,
    description: Vec<Option<String>>,
    callsign: Vec<Option<String>>,
    ts_utc: Vec<f64>,
    lat: Vec<f64>,
    lon: Vec<f64>,
    alt_ft: Vec<Option<i32>>,
    on_ground: Vec<bool>,
    gs_kt: Vec<Option<f64>>,
    track_deg: Vec<Option<f64>>,
    vrate_fpm: Vec<Option<f64>>,
    new_leg: Vec<bool>,
    stale: Vec<bool>,
    source: Vec<Option<String>>,
    dist_km: Vec<f64>,
    file: Vec<String>,
}

struct FileStats {
    path: String,
    points_total: u64,
    points_kept: u64,
    points_rejected: u64,
    bytes_in: u64,
    /// Origin/destination observed for this file's aircraft (one file = one
    /// aircraft's full trace for the day).
    od: OdState,
}

// --------------------------------------------------------------------------
// Minimal JSON cursor
// --------------------------------------------------------------------------
struct Json<'a> {
    b: &'a [u8],
    i: usize,
}

impl<'a> Json<'a> {
    fn new(b: &'a [u8]) -> Self {
        Self { b, i: 0 }
    }

    #[inline]
    fn skip_ws(&mut self) {
        while self.i < self.b.len() {
            match self.b[self.i] {
                b' ' | b'\t' | b'\n' | b'\r' => self.i += 1,
                _ => break,
            }
        }
    }

    #[inline]
    fn peek(&self) -> Option<u8> {
        self.b.get(self.i).copied()
    }

    #[inline]
    fn eat(&mut self, c: u8) -> bool {
        self.skip_ws();
        if self.peek() == Some(c) {
            self.i += 1;
            true
        } else {
            false
        }
    }

    /// Skip any JSON value without allocating (strings, numbers, nesting).
    fn skip_value(&mut self) -> bool {
        self.skip_ws();
        match self.peek() {
            Some(b'"') => {
                self.skip_string();
                true
            }
            Some(b'{') => self.skip_balanced(b'{', b'}'),
            Some(b'[') => self.skip_balanced(b'[', b']'),
            Some(_) => {
                while self.i < self.b.len() {
                    match self.b[self.i] {
                        b',' | b'}' | b']' | b' ' | b'\t' | b'\n' | b'\r' => break,
                        _ => self.i += 1,
                    }
                }
                true
            }
            None => false,
        }
    }

    fn skip_string(&mut self) {
        if self.peek() != Some(b'"') {
            return;
        }
        self.i += 1;
        while self.i < self.b.len() {
            match self.b[self.i] {
                b'\\' => self.i += 2,
                b'"' => {
                    self.i += 1;
                    return;
                }
                _ => self.i += 1,
            }
        }
    }

    fn skip_balanced(&mut self, open: u8, close: u8) -> bool {
        let mut depth = 0i32;
        while self.i < self.b.len() {
            match self.b[self.i] {
                b'"' => {
                    self.skip_string();
                    continue;
                }
                c if c == open => depth += 1,
                c if c == close => {
                    depth -= 1;
                    if depth == 0 {
                        self.i += 1;
                        return true;
                    }
                }
                _ => {}
            }
            self.i += 1;
        }
        false
    }

    /// Read a JSON string body, unescaping only the escapes readsb emits.
    fn read_string(&mut self) -> Option<String> {
        if !self.eat(b'"') {
            return None;
        }
        let start = self.i;
        while self.i < self.b.len() {
            match self.b[self.i] {
                b'\\' => {
                    // Escaped string: fall back to a full unescape.
                    return self.read_string_escaped(start);
                }
                b'"' => {
                    let s = std::str::from_utf8(&self.b[start..self.i])
                        .ok()?
                        .to_string();
                    self.i += 1;
                    return Some(s);
                }
                _ => self.i += 1,
            }
        }
        None
    }

    fn read_string_escaped(&mut self, start: usize) -> Option<String> {
        let mut out = String::with_capacity(32);
        out.push_str(std::str::from_utf8(&self.b[start..self.i]).ok()?);
        while self.i < self.b.len() {
            match self.b[self.i] {
                b'\\' => {
                    let esc = *self.b.get(self.i + 1)?;
                    match esc {
                        b'n' => out.push('\n'),
                        b't' => out.push('\t'),
                        b'r' => out.push('\r'),
                        b'"' => out.push('"'),
                        b'\\' => out.push('\\'),
                        b'/' => out.push('/'),
                        b'u' => {
                            let hex = self.b.get(self.i + 2..self.i + 6)?;
                            let code =
                                u32::from_str_radix(std::str::from_utf8(hex).ok()?, 16).ok()?;
                            out.push(char::from_u32(code).unwrap_or('\u{fffd}'));
                            self.i += 4;
                        }
                        _ => {}
                    }
                    self.i += 2;
                }
                b'"' => {
                    self.i += 1;
                    return Some(out);
                }
                _ => {
                    let rest = &self.b[self.i..];
                    let len = utf8_len(rest[0]);
                    out.push_str(
                        std::str::from_utf8(&rest[..len.min(rest.len())]).unwrap_or("\u{fffd}"),
                    );
                    self.i += len.min(rest.len()).max(1);
                }
            }
        }
        None
    }

    fn read_number(&mut self) -> Option<f64> {
        self.skip_ws();
        // Consume a JSON literal that is not a number (readsb emits `null`
        // liberally). Failing to advance here desynchronised every column that
        // followed a null, which silently dropped callsigns and position
        // sources for all on-ground points.
        if self.b[self.i..].starts_with(b"null") {
            self.i += 4;
            return None;
        }
        let start = self.i;
        if self.peek() == Some(b'-') {
            self.i += 1;
        }
        while let Some(c) = self.peek() {
            match c {
                b'0'..=b'9' | b'.' | b'e' | b'E' | b'+' | b'-' => self.i += 1,
                _ => break,
            }
        }
        if start == self.i {
            return None;
        }
        std::str::from_utf8(&self.b[start..self.i])
            .ok()?
            .parse()
            .ok()
    }
}

#[inline]
fn utf8_len(first: u8) -> usize {
    match first {
        0x00..=0x7f => 1,
        0xc0..=0xdf => 2,
        0xe0..=0xef => 3,
        _ => 4,
    }
}

// --------------------------------------------------------------------------
// Trace file parsing
// --------------------------------------------------------------------------
struct TraceMeta {
    icao: String,
    registration: Option<String>,
    actype: Option<String>,
    description: Option<String>,
    base_ts: f64,
}

/// Pull only `"flight"` out of the nested aircraft-detail object bytes.
fn extract_flight(detail: &[u8]) -> Option<String> {
    let needle = b"\"flight\"";
    let pos = find_sub(detail, needle)?;
    let mut j = Json::new(detail);
    j.i = pos + needle.len();
    if !j.eat(b':') {
        return None;
    }
    let s = j.read_string()?;
    let trimmed = s.trim().trim_end_matches('\0').trim();
    if trimmed.is_empty() {
        None
    } else {
        Some(trimmed.to_string())
    }
}

fn find_sub(hay: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() || hay.len() < needle.len() {
        return None;
    }
    let first = needle[0];
    let mut i = 0;
    while i + needle.len() <= hay.len() {
        if hay[i] == first && &hay[i..i + needle.len()] == needle {
            return Some(i);
        }
        i += 1;
    }
    None
}

fn parse_trace(
    raw: &[u8],
    area: Area,
    file_label: &str,
    feats: &mut DayFeatures,
    stats: &mut FileStats,
    airports: Option<&AirportIndex>,
) -> bool {
    let mut j = Json::new(raw);
    if !j.eat(b'{') {
        return false;
    }
    let mut meta = TraceMeta {
        icao: String::new(),
        registration: None,
        actype: None,
        description: None,
        base_ts: 0.0,
    };
    let mut have_trace = false;

    loop {
        j.skip_ws();
        match j.peek() {
            Some(b'}') | None => break,
            Some(b'"') => {}
            _ => return have_trace,
        }
        let key = match j.read_string() {
            Some(k) => k,
            None => return have_trace,
        };
        if !j.eat(b':') {
            return have_trace;
        }
        match key.as_str() {
            "icao" => meta.icao = j.read_string().unwrap_or_default(),
            "r" => meta.registration = j.read_string().filter(|s| !s.is_empty()),
            "t" => meta.actype = j.read_string().filter(|s| !s.is_empty()),
            "desc" => meta.description = j.read_string().filter(|s| !s.is_empty()),
            "timestamp" => meta.base_ts = j.read_number().unwrap_or(0.0),
            "trace" => {
                have_trace = true;
                if !parse_points(&mut j, &meta, area, file_label, feats, stats, airports) {
                    break;
                }
            }
            _ => {
                if !j.skip_value() {
                    return have_trace;
                }
            }
        }
        j.skip_ws();
        if j.peek() == Some(b',') {
            j.i += 1;
        }
    }
    have_trace && !meta.icao.is_empty()
}

fn parse_points(
    j: &mut Json,
    meta: &TraceMeta,
    area: Area,
    file_label: &str,
    feats: &mut DayFeatures,
    stats: &mut FileStats,
    airports: Option<&AirportIndex>,
) -> bool {
    if !j.eat(b'[') {
        return false;
    }
    loop {
        j.skip_ws();
        match j.peek() {
            Some(b']') => {
                j.i += 1;
                return true;
            }
            None => return false,
            _ => {}
        }
        if !j.eat(b'[') {
            return false;
        }
        // Column layout (readsb README-json.md):
        // 0 offset_s, 1 lat, 2 lon, 3 alt|"ground"|null, 4 gs, 5 track,
        // 6 flags, 7 vrate, 8 detail obj|null, 9 source, 10.. geom extras
        let offset = j.read_number();
        j.eat(b',');
        let lat = j.read_number();
        j.eat(b',');
        let lon = j.read_number();
        j.eat(b',');
        let (alt_ft, on_ground) = read_altitude(j);
        j.eat(b',');
        let gs = j.read_number();
        j.eat(b',');
        let track = j.read_number();
        j.eat(b',');
        let flags = j.read_number().map(|v| v as i64).unwrap_or(0);
        j.eat(b',');
        let vrate = j.read_number();

        // Detail object: extract callsign only, never materialize the dict.
        let mut callsign: Option<String> = None;
        j.skip_ws();
        if j.peek() == Some(b',') {
            j.i += 1;
        }
        j.skip_ws();
        if j.peek() == Some(b'{') {
            let start = j.i;
            if !j.skip_balanced(b'{', b'}') {
                return false;
            }
            callsign = extract_flight(&j.b[start..j.i]);
        } else {
            j.skip_value();
        }

        // Position source (col 9).
        let mut source: Option<String> = None;
        j.skip_ws();
        if j.peek() == Some(b',') {
            j.i += 1;
            j.skip_ws();
            if j.peek() == Some(b'"') {
                source = j.read_string().filter(|s| !s.is_empty());
            } else {
                j.skip_value();
            }
        }
        // Consume remaining columns (10..13) up to the closing bracket.
        loop {
            j.skip_ws();
            match j.peek() {
                Some(b',') => {
                    j.i += 1;
                    j.skip_value();
                }
                Some(b']') => {
                    j.i += 1;
                    break;
                }
                None => return false,
                _ => {
                    j.skip_value();
                }
            }
        }

        // This point is fully read: account for it before moving on.
        // (Previously the last point of each file was dropped here.)
        stats.points_total += 1;

        // O/D is derived from the FULL trace, before the region filter below
        // discards out-of-region points. A locally clipped track would end at
        // the 30 km edge and leave every outbound destination unknown.
        if let (Some(idx), Some(off), Some(la), Some(lo)) = (airports, offset, lat, lon) {
            if (-90.0..=90.0).contains(&la) && (-180.0..=180.0).contains(&lo) {
                let ts = meta.base_ts + off;
                let in_region = haversine_km(area.lat, area.lon, la, lo) <= area.radius_km;
                if on_ground || alt_ft.is_some() {
                    stats.od.observe(on_ground, la, lo, ts, in_region, idx);
                    if !on_ground {
                        stats.od.peak = stats.od.peak.max(alt_ft);
                    }
                }
            }
        }

        match (offset, lat, lon) {
            (Some(offset), Some(lat), Some(lon))
                if (-90.0..=90.0).contains(&lat) && (-180.0..=180.0).contains(&lon) =>
            {
                let dist = haversine_km(area.lat, area.lon, lat, lon);
                if dist <= area.radius_km {
                    stats.points_kept += 1;
                    feats.icao.push(meta.icao.clone());
                    feats.registration.push(meta.registration.clone());
                    feats.actype.push(meta.actype.clone());
                    feats.description.push(meta.description.clone());
                    feats.callsign.push(callsign);
                    feats.ts_utc.push(meta.base_ts + offset);
                    feats.lat.push(lat);
                    feats.lon.push(lon);
                    feats.alt_ft.push(alt_ft);
                    feats.on_ground.push(on_ground);
                    feats.gs_kt.push(gs);
                    feats.track_deg.push(track);
                    feats.vrate_fpm.push(vrate);
                    feats.new_leg.push(flags & FLAG_NEW_LEG != 0);
                    feats.stale.push(flags & FLAG_STALE != 0);
                    feats.source.push(source);
                    feats.dist_km.push(dist);
                    feats.file.push(file_label.to_string());
                }
            }
            // Missing offset/lat/lon, or coordinates out of range.
            _ => stats.points_rejected += 1,
        }

        // Points are separated by a comma inside the outer trace array.
        j.skip_ws();
        if j.peek() == Some(b',') {
            j.i += 1;
        } else {
            j.skip_ws();
            if j.peek() == Some(b']') {
                j.i += 1;
                return true;
            }
        }
    }
}

#[inline]
fn read_altitude(j: &mut Json) -> (Option<i32>, bool) {
    j.skip_ws();
    match j.peek() {
        Some(b'"') => {
            let s = j.read_string().unwrap_or_default();
            (None, s.eq_ignore_ascii_case("ground"))
        }
        Some(_) => {
            let v = j.read_number();
            (v.map(|f| f as i32), false)
        }
        None => (None, false),
    }
}

fn read_gzip(path: &Path) -> std::io::Result<Vec<u8>> {
    let mut raw = Vec::new();
    File::open(path)?.read_to_end(&mut raw)?;
    // Archive files are gzip despite the .json suffix (magic 1f 8b). Tolerate
    // plain JSON too, so a decompressed input keeps working.
    if raw.len() >= 2 && raw[0] == 0x1f && raw[1] == 0x8b {
        let mut out = Vec::with_capacity(raw.len() * 6);
        GzDecoder::new(&raw[..]).read_to_end(&mut out)?;
        Ok(out)
    } else {
        Ok(raw)
    }
}

fn collect_files(root: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(rd) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in rd.flatten() {
            let p = entry.path();
            if p.is_dir() {
                stack.push(p);
            } else if p.extension().map(|e| e == "json").unwrap_or(false) {
                // Partial tracks are prefixed with '~' by readsb; keep them but
                // they will simply contribute fewer points.
                out.push(p);
            }
        }
    }
    out.sort();
    out
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let mut input: Option<PathBuf> = None;
    let mut output: Option<PathBuf> = None;
    let mut area = Area {
        lat: 43.6291,
        lon: 1.3638,
        radius_km: 30.0,
    };
    let mut threads = rayon::current_num_threads();
    // Archive date (YYYY-MM-DD). Required for the daily tier, which is the
    // artifact the year loop actually accumulates.
    let mut date: Option<String> = None;
    let mut daily_out: Option<PathBuf> = None;
    // Airport reference table for origin/destination reconstruction.
    let mut airports_path: Option<PathBuf> = None;
    let mut airport_km: f64 = 8.0;

    let mut k = 1;
    while k < args.len() {
        let a = args[k].as_str();
        let need = |k: usize| -> String {
            args.get(k + 1).cloned().unwrap_or_else(|| {
                eprintln!("error: {a} needs a value");
                std::process::exit(2);
            })
        };
        match a {
            "--in" => input = Some(PathBuf::from(need(k))),
            "--out" => output = Some(PathBuf::from(need(k))),
            "--lat" => area.lat = need(k).parse().unwrap_or(area.lat),
            "--lon" => area.lon = need(k).parse().unwrap_or(area.lon),
            "--radius-km" => area.radius_km = need(k).parse().unwrap_or(area.radius_km),
            "--threads" => threads = need(k).parse().unwrap_or(threads),
            "--date" => date = Some(need(k)),
            "--daily-out" => daily_out = Some(PathBuf::from(need(k))),
            "--airports" => airports_path = Some(PathBuf::from(need(k))),
            "--airport-match-km" => airport_km = need(k).parse().unwrap_or(airport_km),
            "--help" | "-h" => {
                println!(
                    "trace_parser --in DIR --out FILE.parquet [--date YYYY-MM-DD \
--daily-out FILE.parquet] [--lat F --lon F --radius-km F] [--threads N] \
[--airports airports.json] [--airport-match-km F]"
                );
                return;
            }
            other => {
                eprintln!("error: unknown argument {other}");
                std::process::exit(2);
            }
        }
        k += 2;
    }

    let (Some(input), Some(output)) = (input, output) else {
        eprintln!("error: --in and --out are required");
        std::process::exit(2);
    };
    if let Some(d) = date.as_deref() {
        if d.len() != 10
            || !d
                .bytes()
                .enumerate()
                .all(|(i, b)| b.is_ascii_digit() || (i == 4 || i == 7) && b == b'-')
        {
            eprintln!("error: --date must be YYYY-MM-DD, got {d:?}");
            std::process::exit(2);
        }
    }

    // Airport table is optional: without it the parser behaves exactly as
    // before and simply emits no O/D columns.
    let airport_index: Option<AirportIndex> = match airports_path.as_deref() {
        None => None,
        Some(path) => match std::fs::read(path) {
            Ok(raw) => match AirportIndex::from_json(&raw, airport_km) {
                Ok(idx) => {
                    eprintln!(
                        "airports: {} entries within {:.1} km match radius",
                        idx.len(),
                        airport_km
                    );
                    Some(idx)
                }
                Err(e) => {
                    eprintln!("error: {:?}: {e}", path);
                    std::process::exit(2);
                }
            },
            Err(e) => {
                eprintln!("error: cannot read airports {:?}: {e}", path);
                std::process::exit(2);
            }
        },
    };

    rayon::ThreadPoolBuilder::new()
        .num_threads(threads.max(1))
        .build_global()
        .ok();

    let files = collect_files(&input);
    if files.is_empty() {
        eprintln!("error: no .json trace files under {}", input.display());
        std::process::exit(1);
    }
    eprintln!(
        "parsing {} files under {} (radius {} km around {:.4},{:.4})",
        files.len(),
        input.display(),
        area.radius_km,
        area.lat,
        area.lon
    );

    let t0 = std::time::Instant::now();
    let total_in = AtomicU64::new(0);
    let per_file: Vec<(FileStats, DayFeatures)> = files
        .par_iter()
        .map(|path| {
            let label = path
                .strip_prefix(&input)
                .unwrap_or(path)
                .to_string_lossy()
                .to_string();
            let mut feats = DayFeatures::default();
            let size = std::fs::metadata(path).map(|m| m.len()).unwrap_or(0);
            total_in.fetch_add(size, Ordering::Relaxed);
            let mut stats = FileStats {
                path: label.clone(),
                points_total: 0,
                points_kept: 0,
                points_rejected: 0,
                bytes_in: size,
                od: OdState::default(),
            };
            match read_gzip(path) {
                Ok(buf) => {
                    parse_trace(
                        &buf,
                        area,
                        &label,
                        &mut feats,
                        &mut stats,
                        airport_index.as_ref(),
                    );
                }
                Err(e) => eprintln!("warning: cannot read {}: {e}", path.display()),
            }
            (stats, feats)
        })
        .collect();

    let mut merged = DayFeatures::default();
    let mut file_rows: Vec<FileStats> = Vec::with_capacity(per_file.len());
    // Per-aircraft O/D, keyed by ICAO. A hex may appear in more than one trace
    // file, so records are merged rather than overwritten.
    let mut od_by_icao: HashMap<String, OdState> = HashMap::new();
    for (stats, feats) in per_file {
        if let Some(icao) = feats.icao.first() {
            if stats.od.saw_ground || stats.od.dep_airport.is_some() {
                let entry = od_by_icao.entry(icao.clone()).or_default();
                merge_od(entry, &stats.od);
            }
        }
        merge_into(&mut merged, feats);
        file_rows.push(stats);
    }
    let elapsed = t0.elapsed();

    let total_points: u64 = file_rows.iter().map(|f| f.points_total).sum();
    let kept: u64 = file_rows.iter().map(|f| f.points_kept).sum();
    let rejected: u64 = file_rows.iter().map(|f| f.points_rejected).sum();
    let in_bytes = total_in.load(Ordering::Relaxed);

    if let Err(e) = write_parquet(&output, &merged) {
        eprintln!("error: writing parquet: {e}");
        std::process::exit(1);
    }

    // Daily tier: one small row per aircraft for the day. This is what the
    // year loop accumulates, so the 3.6 GB archive can be discarded after each
    // day is parsed.
    //
    // One trace file is one aircraft's day, so the per-file O/D state is that
    // aircraft's O/D. `od_by_icao` is filled in the merge loop above.
    let mut daily_facts = collapse_daily(&merged, area.radius_km, &od_by_icao);
    if airport_index.is_none() {
        for fact in &mut daily_facts {
            fact.boundaries = "unavailable".into();
        }
    }
    let mut daily_rows = daily_facts.len();
    if let Some(path) = daily_out.as_deref() {
        let d = date.clone().unwrap_or_else(|| "unknown".to_string());
        if let Err(e) = write_daily_parquet(path, &d, &daily_facts) {
            eprintln!("error: writing daily parquet: {e}");
            std::process::exit(1);
        }
        eprintln!(
            "daily: wrote {} aircraft facts to {}",
            daily_facts.len(),
            path.display()
        );
    } else {
        daily_rows = 0;
    }

    let secs = elapsed.as_secs_f64();
    let summary = serde_json_like_summary(
        files.len(),
        in_bytes,
        total_points,
        kept,
        rejected,
        merged.icao.len(),
        daily_rows,
        secs,
    );
    println!("{summary}");
    eprintln!(
        "done: {} files, {:.1} MB in, {} points, {} kept near Toulouse, {} rejected, \
         {} distinct aircraft, {:.1}s ({:.1} MB/s)",
        files.len(),
        in_bytes as f64 / 1e6,
        total_points,
        kept,
        rejected,
        distinct_count(&merged.icao),
        secs,
        (in_bytes as f64 / 1e6) / secs.max(1e-9),
    );
}

fn distinct_count(v: &[String]) -> usize {
    let mut s: Vec<&str> = v.iter().map(|x| x.as_str()).collect();
    s.sort_unstable();
    s.dedup();
    s.len()
}

fn merge_into(acc: &mut DayFeatures, mut f: DayFeatures) {
    acc.icao.append(&mut f.icao);
    acc.registration.append(&mut f.registration);
    acc.actype.append(&mut f.actype);
    acc.description.append(&mut f.description);
    acc.callsign.append(&mut f.callsign);
    acc.ts_utc.append(&mut f.ts_utc);
    acc.lat.append(&mut f.lat);
    acc.lon.append(&mut f.lon);
    acc.alt_ft.append(&mut f.alt_ft);
    acc.on_ground.append(&mut f.on_ground);
    acc.gs_kt.append(&mut f.gs_kt);
    acc.track_deg.append(&mut f.track_deg);
    acc.vrate_fpm.append(&mut f.vrate_fpm);
    acc.new_leg.append(&mut f.new_leg);
    acc.stale.append(&mut f.stale);
    acc.source.append(&mut f.source);
    acc.dist_km.append(&mut f.dist_km);
    acc.file.append(&mut f.file);
}

fn serde_json_like_summary(
    files: usize,
    bytes: u64,
    total: u64,
    kept: u64,
    rejected: u64,
    rows: usize,
    daily_rows: usize,
    secs: f64,
) -> String {
    format!(
        "{{\"files\":{files},\"bytes_in\":{bytes},\"points_total\":{total},\
\"points_kept\":{kept},\"points_rejected\":{rejected},\"rows\":{rows},\
\"daily_aircraft\":{daily_rows},\"seconds\":{secs:.3}}}"
    )
}

fn write_parquet(path: &Path, f: &DayFeatures) -> Result<(), Box<dyn std::error::Error>> {
    let schema = std::sync::Arc::new(Schema::new(vec![
        Field::new("icao", DataType::Utf8, false),
        Field::new("registration", DataType::Utf8, true),
        Field::new("actype", DataType::Utf8, true),
        Field::new("description", DataType::Utf8, true),
        Field::new("callsign", DataType::Utf8, true),
        Field::new("ts_utc", DataType::Float64, false),
        Field::new("lat", DataType::Float64, false),
        Field::new("lon", DataType::Float64, false),
        Field::new("alt_ft", DataType::Int32, true),
        Field::new("on_ground", DataType::Boolean, false),
        Field::new("gs_kt", DataType::Float64, true),
        Field::new("track_deg", DataType::Float64, true),
        Field::new("vrate_fpm", DataType::Float64, true),
        Field::new("new_leg", DataType::Boolean, false),
        Field::new("stale", DataType::Boolean, false),
        Field::new("source", DataType::Utf8, true),
        Field::new("dist_km", DataType::Float64, false),
        Field::new("src_file", DataType::Utf8, false),
    ]));

    let cols: Vec<ArrayRef> = vec![
        std::sync::Arc::new(StringArray::from(f.icao.clone())),
        std::sync::Arc::new(StringArray::from(f.registration.clone())),
        std::sync::Arc::new(StringArray::from(f.actype.clone())),
        std::sync::Arc::new(StringArray::from(f.description.clone())),
        std::sync::Arc::new(StringArray::from(f.callsign.clone())),
        std::sync::Arc::new(Float64Array::from(f.ts_utc.clone())),
        std::sync::Arc::new(Float64Array::from(f.lat.clone())),
        std::sync::Arc::new(Float64Array::from(f.lon.clone())),
        std::sync::Arc::new(Int32Array::from(f.alt_ft.clone())),
        std::sync::Arc::new(arrow::array::BooleanArray::from(f.on_ground.clone())),
        std::sync::Arc::new(Float64Array::from(f.gs_kt.clone())),
        std::sync::Arc::new(Float64Array::from(f.track_deg.clone())),
        std::sync::Arc::new(Float64Array::from(f.vrate_fpm.clone())),
        std::sync::Arc::new(arrow::array::BooleanArray::from(f.new_leg.clone())),
        std::sync::Arc::new(arrow::array::BooleanArray::from(f.stale.clone())),
        std::sync::Arc::new(StringArray::from(f.source.clone())),
        std::sync::Arc::new(Float64Array::from(f.dist_km.clone())),
        std::sync::Arc::new(StringArray::from(f.file.clone())),
    ];

    let batch = RecordBatch::try_new(schema.clone(), cols)?;
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let file = File::create(path)?;
    let w = BufWriter::new(file);
    let props = parquet::file::properties::WriterProperties::builder()
        .set_compression(parquet::basic::Compression::ZSTD(
            parquet::basic::ZstdLevel::try_new(9)?,
        ))
        .build();
    let mut writer = parquet::arrow::ArrowWriter::try_new(w, schema, Some(props))?;
    writer.write(&batch)?;
    writer.close()?;
    Ok(())
}

// Keep HashMap/Read imports honest for future extensions without warnings.
#[allow(dead_code)]
fn _unused(_: HashMap<String, String>) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_every_boundary_before_clipping() {
        let idx = AirportIndex::from_json(
            br#"[{"icao":"LFBO","cc":"FR","lat":43.63,"lon":1.36},{"icao":"LEMD","cc":"ES","lat":40.47,"lon":-3.56}]"#, 8.0
        ).unwrap();
        let mut od = OdState::default();
        for (t, ground, lat, lon) in [
            (0., true, 43.63, 1.36),
            (30., false, 43.63, 1.36),
            (3000., true, 40.47, -3.56),
            (3980., true, 40.47, -3.56),
            (4000., false, 40.47, -3.56),
            (7000., true, 43.63, 1.36),
        ] {
            od.observe(ground, lat, lon, t, true, &idx);
        }
        assert_eq!(
            od.boundaries
                .iter()
                .map(|s| s.split(',').nth(2).unwrap())
                .collect::<Vec<_>>(),
            ["LFBO", "LEMD", "LEMD", "LFBO"]
        );
    }

    fn tls() -> Area {
        Area {
            lat: 43.6291,
            lon: 1.3638,
            radius_km: 30.0,
        }
    }

    fn empty_stats() -> FileStats {
        FileStats {
            path: "t".into(),
            points_total: 0,
            points_kept: 0,
            points_rejected: 0,
            bytes_in: 0,
            od: OdState::default(),
        }
    }

    /// A real readsb ground row: column 8 (detail) is null, so every later
    /// column used to desync before read_number learned to consume `null`.
    #[test]
    fn ground_rows_keep_callsign_and_source_alignment() {
        let json = br#"{"icao":"38933b","r":"F-WZGF","t":"A359","timestamp":1796795800.0,
            "trace":[[32.2,43.630096,1.35341,"ground",0.0,233.4,0,null,null,"adsb_icao",null,null,null,null],
                     [33.5,43.630100,1.35350,1200,150.0,90.0,0,null,
                      {"type":"adsb_icao","flight":"AIB02GF "},"adsb_icao",1200,null,null,null]]}"#;
        let mut feats = DayFeatures::default();
        let mut stats = empty_stats();
        assert!(parse_trace(json, tls(), "f", &mut feats, &mut stats, None));
        assert_eq!(stats.points_total, 2);
        assert_eq!(stats.points_kept, 2);
        assert_eq!(feats.icao.len(), 2);
        // Both rows must carry a position source; the ground one is column 9
        // reached only if the null at column 8 advanced the cursor.
        assert_eq!(feats.source[0].as_deref(), Some("adsb_icao"));
        assert_eq!(feats.source[1].as_deref(), Some("adsb_icao"));
        assert!(feats.on_ground[0]);
        assert_eq!(feats.alt_ft[0], None);
        assert_eq!(feats.alt_ft[1], Some(1200));
        // Callsign is pulled out of the nested detail object, trimmed.
        assert_eq!(feats.callsign[1].as_deref(), Some("AIB02GF"));
    }

    /// The final point of a trace must be counted (off-by-one regression).
    #[test]
    fn last_point_of_trace_is_counted() {
        let json = br#"{"icao":"abc123","timestamp":1000.0,"trace":[
            [0.0,43.63,1.36,1000,100,90,0,null,null,"adsb_icao",null,null,null,null],
            [10.0,43.64,1.37,2000,120,95,0,null,null,"adsb_icao",null,null,null,null]]}"#;
        let mut feats = DayFeatures::default();
        let mut stats = empty_stats();
        assert!(parse_trace(json, tls(), "f", &mut feats, &mut stats, None));
        assert_eq!(stats.points_total, 2, "last point must not be dropped");
        assert_eq!(feats.ts_utc, vec![1000.0, 1010.0]);
    }

    #[test]
    fn points_outside_radius_are_excluded_but_counted() {
        // Paris ~ 588 km from Toulouse.
        let json = br#"{"icao":"paris1","timestamp":1000.0,"trace":[
            [0.0,48.8566,2.3522,1000,100,90,0,null,null,"adsb_icao",null,null,null,null]]}"#;
        let mut feats = DayFeatures::default();
        let mut stats = empty_stats();
        assert!(parse_trace(json, tls(), "f", &mut feats, &mut stats, None));
        assert_eq!(stats.points_total, 1);
        assert_eq!(stats.points_kept, 0);
        assert!(feats.icao.is_empty());
    }

    #[test]
    fn invalid_coordinates_are_rejected() {
        let json = br#"{"icao":"bad","timestamp":1000.0,"trace":[
            [0.0,null,1.36,1000,100,90,0,null,null,"adsb_icao",null,null,null,null],
            [1.0,43.63,null,1000,100,90,0,null,null,"adsb_icao",null,null,null,null]]}"#;
        let mut feats = DayFeatures::default();
        let mut stats = empty_stats();
        assert!(parse_trace(json, tls(), "f", &mut feats, &mut stats, None));
        assert_eq!(stats.points_total, 2);
        assert_eq!(stats.points_rejected, 2);
        assert_eq!(stats.points_kept, 0);
    }

    #[test]
    fn haversine_matches_known_distance() {
        // LFBO to Paris CDG is roughly 605 km.
        let d = haversine_km(43.6291, 1.3638, 49.0097, 2.5479);
        assert!((580.0..640.0).contains(&d), "got {d}");
    }

    #[test]
    fn area_respects_haversine_not_just_bbox() {
        let a = Area {
            lat: 0.0,
            lon: 0.0,
            radius_km: 100.0,
        };
        assert!(a.contains(0.5, 0.0));
        // Corner of the bounding box is farther than the radius.
        assert!(!a.contains(0.89, 0.89));
    }

    #[test]
    fn null_literal_does_not_desync() {
        let mut j = Json::new(b"null, 42");
        assert_eq!(j.read_number(), None);
        assert_eq!(j.i, 4);
        assert!(j.eat(b','));
        assert_eq!(j.read_number(), Some(42.0));
    }

    #[test]
    fn flight_extracted_from_detail_object() {
        let d = br#"{"type":"adsb_icao","flight":"AIB02GF ","nic":8}"#;
        assert_eq!(extract_flight(d).as_deref(), Some("AIB02GF"));
        assert_eq!(extract_flight(br#"{"type":"adsb_icao"}"#), None);
        assert_eq!(extract_flight(br#"{"flight":"   "}"#), None);
    }
}

// --------------------------------------------------------------------------
// Minimal daily tier
//
// The website does not need every position. For the year it needs, per day:
// which aircraft showed up, how many local flights, whether it was on the
// ground at LFBO, and a handful of representative points for the map.
//
// Storing that per day keeps the whole year's dataset small enough that the
// 3.6 GB daily archive can be downloaded, parsed, and deleted one day at a
// time. Nothing requires the full year on disk.
// --------------------------------------------------------------------------

/// One aircraft's activity on one day: the atomic fact the site aggregates.
#[derive(Default, Clone)]
struct DailyAircraftFact {
    boundaries: String,
    icao: String,
    registration: Option<String>,
    actype: Option<String>,
    // First non-empty callsign of the day (kept for compatibility).
    callsign: Option<String>,
    // ALL distinct non-empty callsigns seen that day, sorted and joined by
    // '|'. `callsign` alone is first-wins: an aircraft can taxi under its
    // registration (FWCGO) and then fly under a test callsign (AIB01GO), and
    // first-wins drops the test callsign (MSN701, 2026-12-15). This column
    // keeps everything the points saw, so the classifier can match any of
    // them without re-downloading the archive.
    callsigns: Vec<String>,
    first_ts: f64,
    last_ts: f64,
    points: u32,
    local_points: u32,
    was_on_ground: bool,
    max_alt_ft: Option<i32>,
    max_gs_kt: Option<f64>,
    min_dist_km: f64,
    new_leg_count: u32,
    /// Bitmask of the position sources seen for this aircraft that day.
    sources: u8,

    // --- Origin / destination (see OdState) ---
    /// Airport the aircraft departed from (first takeoff of the day).
    dep_airport: Option<String>,
    dep_country: Option<String>,
    dep_ts: Option<f64>,
    dep_dist_km: Option<f64>,
    dep_in_region: bool,
    /// Airport the aircraft arrived at (first landing after being airborne).
    arr_airport: Option<String>,
    arr_country: Option<String>,
    arr_ts: Option<f64>,
    arr_dist_km: Option<f64>,
    arr_in_region: bool,
    /// Last departure of the day (the leg that left the base).
    last_dep_airport: Option<String>,
    last_dep_country: Option<String>,
    last_dep_ts: Option<f64>,
    /// Distinct airports the aircraft was grounded at during the day.
    ground_airports: u8,
}

/// Source bit flags, so per-aircraft source mix costs one byte.
const SRC_ADSB: u8 = 1 << 0;
const SRC_ADSR: u8 = 1 << 1;
const SRC_MLAT: u8 = 1 << 2;
const SRC_TISB: u8 = 1 << 3;
const SRC_OTHER: u8 = 1 << 4;

#[inline]
fn source_bit(s: Option<&str>) -> u8 {
    match s {
        Some("adsb_icao") | Some("adsb_icao_nt") => SRC_ADSB,
        Some("adsr_icao") => SRC_ADSR,
        Some("mlat") => SRC_MLAT,
        Some(v) if v.starts_with("tisb") => SRC_TISB,
        Some(_) => SRC_OTHER,
        None => 0,
    }
}

/// Collapse kept points into one row per aircraft for the day.
fn collapse_daily(
    f: &DayFeatures,
    radius_km: f64,
    od_by_icao: &HashMap<String, OdState>,
) -> Vec<DailyAircraftFact> {
    let mut out: Vec<DailyAircraftFact> = Vec::new();
    let mut index: std::collections::HashMap<&str, usize> = std::collections::HashMap::new();
    for i in 0..f.icao.len() {
        let entry = match index.get(f.icao[i].as_str()) {
            Some(&pos) => pos,
            None => {
                out.push(DailyAircraftFact {
                    // A zero minimum would silently win every comparison and
                    // make every aircraft look like it sat on the runway.
                    min_dist_km: f64::MAX,
                    // Likewise a zero first_ts wins every `.min()` and pins
                    // the aircraft's first observation to the epoch.
                    first_ts: f64::MAX,
                    last_ts: f64::MIN,
                    ..Default::default()
                });
                let pos = out.len() - 1;
                index.insert(f.icao[i].as_str(), pos);
                pos
            }
        };
        let rec = &mut out[entry];
        let ts = f.ts_utc[i];
        rec.icao = f.icao[i].clone();
        if rec.registration.is_none() {
            rec.registration = f.registration[i].clone();
        }
        if rec.actype.is_none() {
            rec.actype = f.actype[i].clone();
        }
        // Prefer the first non-empty callsign seen; it identifies the flight.
        // Trim here as well as at extraction, so a whitespace-only callsign
        // cannot win the slot and hide the real one.
        if rec.callsign.is_none() {
            rec.callsign = f.callsign[i]
                .as_deref()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_string);
        }
        // Keep the full set too: an aircraft can change callsign mid-day
        // (ground taxi under FW* then a test flight under AIB*), and the
        // first-wins slot above would drop the test flight's callsign.
        if let Some(cs) = f.callsign[i]
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            if !rec.callsigns.iter().any(|c| c == cs) {
                rec.callsigns.push(cs.to_string());
            }
        }
        rec.first_ts = rec.first_ts.min(ts);
        rec.last_ts = rec.last_ts.max(ts);
        rec.points += 1;
        if f.dist_km[i] <= radius_km {
            rec.local_points += 1;
        }
        rec.was_on_ground |= f.on_ground[i];
        rec.max_alt_ft = match (f.alt_ft[i], rec.max_alt_ft) {
            (Some(a), Some(b)) => Some(a.max(b)),
            (Some(a), None) => Some(a),
            (None, b) => b,
        };
        rec.max_gs_kt = match (f.gs_kt[i], rec.max_gs_kt) {
            (Some(a), Some(b)) => Some(a.max(b)),
            (Some(a), None) => Some(a),
            (None, b) => b,
        };
        rec.min_dist_km = rec.min_dist_km.min(f.dist_km[i]);
        if f.new_leg[i] {
            rec.new_leg_count += 1;
        }
        rec.sources |= source_bit(f.source.get(i).and_then(|o| o.as_deref()));
    }
    // Attach the origin/destination observed on the full trace. Only aircraft
    // that were actually grounded somewhere can have an O/D.
    for rec in out.iter_mut() {
        if let Some(od) = od_by_icao.get(&rec.icao) {
            rec.boundaries = od.boundaries.join(";");
            rec.dep_airport = od.dep_airport.clone();
            rec.dep_country = od.dep_country.clone();
            rec.dep_ts = od.dep_ts;
            rec.dep_dist_km = od.dep_dist_km;
            rec.dep_in_region = od.dep_in_region;
            rec.arr_airport = od.arr_airport.clone();
            rec.arr_country = od.arr_country.clone();
            rec.arr_ts = od.arr_ts;
            rec.arr_dist_km = od.arr_dist_km;
            rec.arr_in_region = od.arr_in_region;
            rec.last_dep_airport = od.last_dep_airport.clone();
            rec.last_dep_country = od.last_dep_country.clone();
            rec.last_dep_ts = od.last_dep_ts;
            rec.ground_airports = od.ground_airports;
        }
    }
    out.sort_by(|a, b| a.icao.cmp(&b.icao));
    out
}

fn write_daily_parquet(
    path: &Path,
    date: &str,
    facts: &[DailyAircraftFact],
) -> Result<(), Box<dyn std::error::Error>> {
    let schema = std::sync::Arc::new(Schema::new(vec![
        Field::new("date", DataType::Utf8, false),
        Field::new("icao", DataType::Utf8, false),
        Field::new("registration", DataType::Utf8, true),
        Field::new("actype", DataType::Utf8, true),
        Field::new("callsign", DataType::Utf8, true),
        // All distinct callsigns of the day, sorted, '|'-joined.
        Field::new("callsigns", DataType::Utf8, true),
        Field::new("first_ts", DataType::Float64, false),
        Field::new("last_ts", DataType::Float64, false),
        Field::new("points", DataType::Int32, false),
        Field::new("local_points", DataType::Int32, false),
        Field::new("was_on_ground", DataType::Boolean, false),
        Field::new("max_alt_ft", DataType::Int32, true),
        Field::new("max_gs_kt", DataType::Float64, true),
        Field::new("min_dist_km", DataType::Float64, false),
        Field::new("new_leg_count", DataType::Int32, false),
        Field::new("source_mask", DataType::Int32, false),
        // Origin / destination, derived from the full (unclipped) trace.
        Field::new("dep_airport", DataType::Utf8, true),
        Field::new("dep_country", DataType::Utf8, true),
        Field::new("dep_ts", DataType::Float64, true),
        Field::new("dep_dist_km", DataType::Float64, true),
        Field::new("dep_in_region", DataType::Boolean, false),
        Field::new("arr_airport", DataType::Utf8, true),
        Field::new("arr_country", DataType::Utf8, true),
        Field::new("arr_ts", DataType::Float64, true),
        Field::new("arr_dist_km", DataType::Float64, true),
        Field::new("arr_in_region", DataType::Boolean, false),
        Field::new("last_dep_airport", DataType::Utf8, true),
        Field::new("last_dep_country", DataType::Utf8, true),
        Field::new("last_dep_ts", DataType::Float64, true),
        Field::new("boundaries", DataType::Utf8, false),
        Field::new("ground_airports", DataType::Int32, false),
    ]));

    let dates: Vec<String> = std::iter::repeat_n(date.to_string(), facts.len()).collect();
    let cols: Vec<ArrayRef> = vec![
        std::sync::Arc::new(StringArray::from(dates)),
        std::sync::Arc::new(StringArray::from(
            facts.iter().map(|f| f.icao.clone()).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts
                .iter()
                .map(|f| f.registration.clone())
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts.iter().map(|f| f.actype.clone()).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts.iter().map(|f| f.callsign.clone()).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts
                .iter()
                .map(|f| {
                    if f.callsigns.is_empty() {
                        None
                    } else {
                        let mut v = f.callsigns.clone();
                        v.sort();
                        Some(v.join("|"))
                    }
                })
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Float64Array::from(
            facts.iter().map(|f| f.first_ts).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Float64Array::from(
            facts.iter().map(|f| f.last_ts).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Int32Array::from(
            facts.iter().map(|f| f.points as i32).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Int32Array::from(
            facts
                .iter()
                .map(|f| f.local_points as i32)
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(arrow::array::BooleanArray::from(
            facts.iter().map(|f| f.was_on_ground).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Int32Array::from(
            facts.iter().map(|f| f.max_alt_ft).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Float64Array::from(
            facts.iter().map(|f| f.max_gs_kt).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Float64Array::from(
            facts.iter().map(|f| f.min_dist_km).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Int32Array::from(
            facts
                .iter()
                .map(|f| f.new_leg_count as i32)
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Int32Array::from(
            facts.iter().map(|f| f.sources as i32).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts
                .iter()
                .map(|f| f.dep_airport.clone())
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts
                .iter()
                .map(|f| f.dep_country.clone())
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Float64Array::from(
            facts.iter().map(|f| f.dep_ts).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Float64Array::from(
            facts.iter().map(|f| f.dep_dist_km).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(arrow::array::BooleanArray::from(
            facts.iter().map(|f| f.dep_in_region).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts
                .iter()
                .map(|f| f.arr_airport.clone())
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts
                .iter()
                .map(|f| f.arr_country.clone())
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Float64Array::from(
            facts.iter().map(|f| f.arr_ts).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Float64Array::from(
            facts.iter().map(|f| f.arr_dist_km).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(arrow::array::BooleanArray::from(
            facts.iter().map(|f| f.arr_in_region).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts
                .iter()
                .map(|f| f.last_dep_airport.clone())
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts
                .iter()
                .map(|f| f.last_dep_country.clone())
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Float64Array::from(
            facts.iter().map(|f| f.last_dep_ts).collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(StringArray::from(
            facts
                .iter()
                .map(|f| f.boundaries.clone())
                .collect::<Vec<_>>(),
        )),
        std::sync::Arc::new(Int32Array::from(
            facts
                .iter()
                .map(|f| f.ground_airports as i32)
                .collect::<Vec<_>>(),
        )),
    ];

    let batch = RecordBatch::try_new(schema.clone(), cols)?;
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let file = File::create(path)?;
    let props = parquet::file::properties::WriterProperties::builder()
        .set_compression(parquet::basic::Compression::ZSTD(
            parquet::basic::ZstdLevel::try_new(9)?,
        ))
        .build();
    let mut w = parquet::arrow::ArrowWriter::try_new(BufWriter::new(file), schema, Some(props))?;
    w.write(&batch)?;
    w.close()?;
    Ok(())
}

#[cfg(test)]
mod daily_tests {
    use super::*;

    fn feats() -> DayFeatures {
        let mut f = DayFeatures::default();
        // Two aircraft: "aaa" appears twice, "bbb" once. `on_ground` is passed
        // explicitly because readsb reports it independently of the altitude
        // field: a ground point has no altitude, but a null altitude does not
        // imply the aircraft was on the ground.
        for (ic, ts, d, alt, on_ground, cs) in [
            ("aaa", 100.0, 0.01, Some(500), false, Some("AIB1  ")),
            ("aaa", 200.0, 5.0, Some(9000), false, None),
            ("bbb", 150.0, 0.02, Some(300), false, None),
        ] {
            f.icao.push(ic.to_string());
            f.callsign.push(cs.map(String::from));
            f.ts_utc.push(ts);
            f.dist_km.push(d);
            f.alt_ft.push(alt);
            f.on_ground.push(on_ground);
            f.gs_kt.push(Some(250.0));
            f.track_deg.push(None);
            f.vrate_fpm.push(None);
            f.new_leg.push(false);
            f.stale.push(false);
            f.source.push(Some("adsb_icao".to_string()));
            f.registration.push(None);
            f.actype.push(Some("A319".to_string()));
            f.description.push(None);
        }
        f
    }

    #[test]
    fn collapse_groups_by_icao_with_correct_min_distance() {
        let facts = collapse_daily(&feats(), 30.0, &HashMap::new());
        assert_eq!(facts.len(), 2);
        let a = facts.iter().find(|x| x.icao == "aaa").unwrap();
        // Regression: the minimum used to stay 0.0 for every aircraft.
        assert!((a.min_dist_km - 0.01).abs() < 1e-9, "got {}", a.min_dist_km);
        assert_eq!(a.points, 2);
        assert_eq!(a.first_ts, 100.0);
        assert_eq!(a.last_ts, 200.0);
        // First non-empty callsign is retained.
        assert_eq!(a.callsign.as_deref(), Some("AIB1"));
    }

    #[test]
    fn aircraft_never_on_ground_stays_false() {
        let facts = collapse_daily(&feats(), 30.0, &HashMap::new());
        let b = facts.iter().find(|x| x.icao == "bbb").unwrap();
        assert_eq!(b.points, 1);
        assert!(!b.was_on_ground);
        assert_eq!(b.max_alt_ft, Some(300));
    }

    #[test]
    fn source_bitmask_encodes_each_source() {
        assert_eq!(source_bit(Some("adsb_icao")), SRC_ADSB);
        assert_eq!(source_bit(Some("adsr_icao")), SRC_ADSR);
        assert_eq!(source_bit(Some("mlat")), SRC_MLAT);
        assert_eq!(source_bit(Some("tisb_trackfile")), SRC_TISB);
        assert_eq!(source_bit(Some("weird")), SRC_OTHER);
        assert_eq!(source_bit(None), 0);
    }
}

/// Fold one file's O/D state into the aircraft's record.
///
/// Files can repeat an ICAO, so this keeps the earliest departure, the first
/// arrival, and the widest ground-airport count rather than overwriting.
fn merge_od(dst: &mut OdState, src: &OdState) {
    dst.boundaries.extend_from_slice(&src.boundaries);
    if src.dep_airport.is_some() {
        let take = match (&dst.dep_airport, dst.dep_ts, src.dep_ts) {
            (None, _, _) => true,
            (Some(_), Some(d), Some(s)) => s < d,
            (Some(_), _, _) => false,
        };
        if take {
            dst.dep_airport = src.dep_airport.clone();
            dst.dep_country = src.dep_country.clone();
            dst.dep_ts = src.dep_ts;
            dst.dep_dist_km = src.dep_dist_km;
            dst.dep_in_region = src.dep_in_region;
        }
    }
    if src.arr_airport.is_some() {
        let take = match (&dst.arr_airport, dst.arr_ts, src.arr_ts) {
            (None, _, _) => true,
            (Some(_), Some(d), Some(s)) => s < d,
            (Some(_), _, _) => false,
        };
        if take {
            dst.arr_airport = src.arr_airport.clone();
            dst.arr_country = src.arr_country.clone();
            dst.arr_ts = src.arr_ts;
            dst.arr_dist_km = src.arr_dist_km;
            dst.arr_in_region = src.arr_in_region;
        }
    }
    if src.last_dep_airport.is_some() {
        let take = match (dst.last_dep_ts, src.last_dep_ts) {
            (None, _) => true,
            (Some(d), Some(s)) => s > d,
            (Some(_), None) => false,
        };
        if take {
            dst.last_dep_airport = src.last_dep_airport.clone();
            dst.last_dep_country = src.last_dep_country.clone();
            dst.last_dep_ts = src.last_dep_ts;
            dst.last_dep_dist_km = src.last_dep_dist_km;
            dst.last_dep_in_region = src.last_dep_in_region;
        }
    }
    dst.ground_airports = dst.ground_airports.max(src.ground_airports);
    dst.saw_ground |= src.saw_ground;
}
