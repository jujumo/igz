//! Cleaning and derived quantities (FORMAT § 4, step 1).

use crate::date::Date;
use crate::error::{Error, Result};
use crate::geo::{from_igc_units, to_igc_units, Projection};
use crate::igc::{Meta, Track};
use crate::num::{lower_bound, runs, unwrap, upper_bound};

/// Encoder parameters. The tolerances go in the file header, the others only drive the encoder.
#[derive(Clone, Debug)]
pub struct Params {
    /// Cross-track tolerance, m.
    pub eps_xt: i64,
    /// Along-track tolerance, m.
    pub eps_at: i64,
    /// Altitude tolerance, m.
    pub eps_v: i64,
    /// Smoothing window for derivatives, s.
    pub w_s: f64,
    /// Outlier rejection, horizontal speed, m/s.
    pub v_out: f64,
    /// Outlier rejection, vertical speed, m/s.
    pub vz_out: f64,
    /// Minimum recording gap, s (and at least 3 sampling periods).
    pub gap_min: f64,
    pub v_takeoff: f64,
    pub t_takeoff: f64,
    /// Minimum duration of an intermediate GROUND element, s.
    pub t_ground: f64,
    /// Turn rate entering a spiral, deg/s.
    pub tr_in: f64,
    /// Turn rate leaving a spiral, deg/s.
    pub tr_out: f64,
    pub t_out: f64,
    pub turns_min: f64,
    /// Trim the ground time before take-off and after landing.
    pub trim: bool,
    /// Omit the pilot name.
    pub anonymise: bool,
    /// A leg covering this many fixes or fewer is emitted as RAW.
    pub raw_max_fixes: usize,
}

impl Default for Params {
    fn default() -> Self {
        Params {
            eps_xt: 25,
            eps_at: 50,
            eps_v: 10,
            w_s: 5.0,
            v_out: 40.0,
            vz_out: 25.0,
            gap_min: 10.0,
            v_takeoff: 3.0,
            t_takeoff: 10.0,
            t_ground: 60.0,
            tr_in: 12.0,
            tr_out: 6.0,
            t_out: 5.0,
            turns_min: 1.5,
            trim: true,
            anonymise: false,
            raw_max_fixes: 2,
        }
    }
}

/// Cleaned track in the local frame, with derived quantities.
///
/// `t` is relative to `t0` (seconds since 00:00 UTC on `date` of the first kept fix).
#[derive(Clone, Debug)]
pub struct Prepared {
    pub date: Date,
    pub t0: i64,
    /// Origin, 1/60000 degree.
    pub lat0: i64,
    pub lon0: i64,
    /// Time of each fix relative to `t0`, s (whole numbers).
    pub t: Vec<f64>,
    pub x: Vec<f64>,
    pub y: Vec<f64>,
    /// Reference altitude.
    pub z: Vec<f64>,
    pub alt_baro_ref: bool,
    /// The other altitude, if usable.
    pub alt2: Option<Vec<f64>>,
    pub period: i64,
    /// Inclusive index ranges separated by recording gaps.
    pub portions: Vec<(usize, usize)>,
    /// Ground speed, m/s.
    pub v: Vec<f64>,
    pub vz: Vec<f64>,
    /// Unwrapped heading, rad, per portion.
    pub heading: Vec<f64>,
    /// Turn rate, rad/s.
    pub turn_rate: Vec<f64>,
    pub trimmed: bool,
    pub meta: Meta,
    pub src_hash: [u8; 8],
}

impl Prepared {
    pub fn len(&self) -> usize {
        self.t.len()
    }

    pub fn is_empty(&self) -> bool {
        self.t.is_empty()
    }
}

fn usable(alt: &[i64], keep: &[bool]) -> bool {
    let (mut n, mut zeros) = (0usize, 0usize);
    for (a, k) in alt.iter().zip(keep) {
        if *k {
            n += 1;
            zeros += (*a == 0) as usize;
        }
    }
    n > 0 && (zeros as f64 / n as f64) < 0.5
}

fn portions(t: &[f64], gap: f64) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    if t.is_empty() {
        return out;
    }
    let mut start = 0;
    for i in 1..t.len() {
        if t[i] - t[i - 1] > gap {
            out.push((start, i - 1));
            start = i;
        }
    }
    out.push((start, t.len() - 1));
    out
}

/// Smoothed ground speed, vertical speed, unwrapped heading and turn rate.
pub struct Derived {
    pub v: Vec<f64>,
    pub vz: Vec<f64>,
    pub heading: Vec<f64>,
    pub turn_rate: Vec<f64>,
}

pub fn derive(t: &[f64], x: &[f64], y: &[f64], z: &[f64], portions: &[(usize, usize)], w_s: f64) -> Derived {
    let n = t.len();
    let mut d = Derived { v: vec![0.0; n], vz: vec![0.0; n], heading: vec![0.0; n], turn_rate: vec![0.0; n] };
    for &(a, b) in portions {
        let (tt, xs, ys, zs) = (&t[a..=b], &x[a..=b], &y[a..=b], &z[a..=b]);
        let m = tt.len();
        let mut lo = vec![0usize; m];
        let mut hi = vec![0usize; m];
        let mut psi = vec![0.0; m];
        let mut ok = vec![false; m];
        let mut dts = vec![1.0; m];
        let v = &mut d.v[a..=b];
        for i in 0..m {
            // at least one neighbour on each side when possible
            lo[i] = lower_bound(tt, tt[i] - w_s / 2.0).min(i.saturating_sub(1));
            hi[i] = (upper_bound(tt, tt[i] + w_s / 2.0) - 1).max((i + 1).min(m - 1));
            let dt = tt[hi[i]] - tt[lo[i]];
            ok[i] = dt > 0.0;
            let (mut vx, mut vy) = (0.0, 0.0);
            if ok[i] {
                dts[i] = dt;
                vx = (xs[hi[i]] - xs[lo[i]]) / dt;
                vy = (ys[hi[i]] - ys[lo[i]]) / dt;
                d.vz[a + i] = (zs[hi[i]] - zs[lo[i]]) / dt;
            }
            v[i] = vx.hypot(vy);
            psi[i] = vy.atan2(vx);
        }
        // hold the heading when nearly stationary, so that noise does not add turns
        let slow: Vec<bool> = v.iter().map(|&s| s < 1.5).collect();
        if let Some(first) = slow.iter().position(|s| !s) {
            if slow.iter().any(|&s| s) {
                let held = psi.clone();
                let mut keep = first;
                for i in 0..m {
                    if !slow[i] {
                        keep = i;
                    }
                    psi[i] = held[keep];
                }
            }
        }
        let h = unwrap(&psi);
        for i in 0..m {
            d.heading[a + i] = h[i];
            if ok[i] && !slow[i] {
                d.turn_rate[a + i] = (h[hi[i]] - h[lo[i]]) / dts[i];
            }
        }
    }
    d
}

/// Clean a track, trim the ground time and project it to the local frame.
pub fn prepare(track: &Track, p: &Params) -> Result<Prepared> {
    let n = track.len();
    let mut keep = vec![true; n];
    if n > 0 && track.valid.iter().filter(|&&v| v).count() as f64 / n as f64 >= 0.5 {
        keep.copy_from_slice(&track.valid);
    }
    // GNSS altitude may be zero on invalid fixes; choice of the reference altitude
    let use_gnss = usable(&track.alt_gnss, &keep);
    let (z_all, other) = if use_gnss { (&track.alt_gnss, &track.alt_baro) } else { (&track.alt_baro, &track.alt_gnss) };
    let has_alt2 = usable(other, &keep);
    if use_gnss {
        for (k, g) in keep.iter_mut().zip(&track.alt_gnss) {
            *k &= *g != 0;
        }
    }

    // strictly increasing time (duplicate fixes: keep the first)
    let mut idx: Vec<usize> = Vec::with_capacity(n);
    let mut t_max = i64::MIN;
    for i in (0..n).filter(|&i| keep[i]) {
        if idx.is_empty() || track.t[i] > t_max {
            idx.push(i);
        }
        t_max = t_max.max(track.t[i]);
    }

    let project = |idx: &[usize]| -> (Vec<f64>, Vec<f64>) {
        let tmp = Projection::new(track.lat[idx[0]], track.lon[idx[0]]);
        idx.iter().map(|&i| tmp.forward(track.lat[i], track.lon[i])).unzip()
    };

    // outliers by implied speed, against the last kept fix
    if !idx.is_empty() {
        let (xx, yy) = project(&idx);
        let mut good = Vec::with_capacity(idx.len());
        good.push(idx[0]);
        let (mut last, mut rejected) = (0, 0);
        for i in 1..idx.len() {
            let dt = (track.t[idx[i]] - track.t[idx[last]]) as f64;
            let dh = (xx[i] - xx[last]).hypot(yy[i] - yy[last]);
            let dv = (z_all[idx[i]] - z_all[idx[last]]).abs() as f64;
            if (dh <= p.v_out * dt && dv <= p.vz_out * dt) || rejected >= 10 {
                good.push(idx[i]);
                last = i;
                rejected = 0;
            } else {
                rejected += 1;
            }
        }
        idx = good;
    }

    let period = track.period();
    let gap = p.gap_min.max(3.0 * period as f64);

    // take-off / landing trimming
    let mut trimmed = false;
    if p.trim && idx.len() > 2 {
        let (xx, yy) = project(&idx);
        let tt: Vec<f64> = idx.iter().map(|&i| track.t[i] as f64).collect();
        let zz: Vec<f64> = idx.iter().map(|&i| z_all[i] as f64).collect();
        let v = derive(&tt, &xx, &yy, &zz, &portions(&tt, gap), p.w_s).v;
        let flying: Vec<(usize, usize)> = runs(v.iter().map(|&s| s > p.v_takeoff))
            .into_iter()
            .filter(|&(a, b)| tt[b] - tt[a] >= p.t_takeoff)
            .collect();
        if let (Some(first), Some(last)) = (flying.first(), flying.last()) {
            let (a, b) = (first.0, last.1);
            trimmed = a > 0 || b < idx.len() - 1;
            idx = idx[a..=b].to_vec();
        }
    }

    if idx.is_empty() {
        return Err(Error::Encode("no usable fix in track".into()));
    }

    let lat0 = to_igc_units(track.lat[idx[0]]);
    let lon0 = to_igc_units(track.lon[idx[0]]);
    let proj = Projection::new(from_igc_units(lat0), from_igc_units(lon0));
    let (x, y): (Vec<f64>, Vec<f64>) = idx.iter().map(|&i| proj.forward(track.lat[i], track.lon[i])).unzip();
    let t_abs = track.t[idx[0]];
    let (day_shift, t0) = (t_abs.div_euclid(86400), t_abs.rem_euclid(86400));
    let t: Vec<f64> = idx.iter().map(|&i| (track.t[i] - t_abs) as f64).collect();
    let z: Vec<f64> = idx.iter().map(|&i| z_all[i] as f64).collect();
    let por = portions(&t, gap);
    let d = derive(&t, &x, &y, &z, &por, p.w_s);
    let mut meta = track.meta.clone();
    if p.anonymise {
        meta.pilot = None;
    }
    Ok(Prepared {
        date: track.date.add_days(day_shift),
        t0,
        lat0,
        lon0,
        t,
        x,
        y,
        z,
        alt_baro_ref: !use_gnss,
        alt2: has_alt2.then(|| idx.iter().map(|&i| other[i] as f64).collect()),
        period,
        portions: por,
        v: d.v,
        vz: d.vz,
        heading: d.heading,
        turn_rate: d.turn_rate,
        trimmed,
        meta,
        src_hash: track.src_hash,
    })
}

/// Stationary candidate windows inside fixes `a..=b` (low speed for at least `t_ground`).
pub fn ground_windows(prep: &Prepared, a: usize, b: usize, p: &Params) -> Vec<(usize, usize)> {
    runs(prep.v[a..=b].iter().map(|&s| s < p.v_takeoff))
        .into_iter()
        .map(|(s, e)| (s + a, e + a))
        .filter(|&(s, e)| prep.t[e] - prep.t[s] >= p.t_ground)
        .collect()
}
