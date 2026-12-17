//! Encoder: constrained polyline fitting of segments and spirals (FORMAT § 4, § 5).

use std::f64::consts::PI;

use crate::error::Result;
use crate::igc::{Meta, Track};
use crate::model::{fix_state, sliding_centre, Element, Flight, Leg, LegLine, RawFixes};
use crate::num::{linefit, lower_bound, rnd};
use crate::preprocess::{ground_windows, prepare, Params, Prepared};
use crate::segment::detect_spirals;

const TOL: f64 = 1e-9;

/// Integer state `(t, x, y, z)`: a node of the model.
type State = [i64; 4];

fn q_floor(v: f64, step: f64, lo: i64, hi: i64) -> i64 {
    ((v / step + 1e-9).floor() as i64).clamp(lo, hi)
}

fn q_ceil(v: f64, step: f64, lo: i64, hi: i64) -> i64 {
    ((v / step - 1e-9).ceil() as i64).clamp(lo, hi)
}

fn sat(v: f64, lo: i64, hi: i64) -> i64 {
    rnd(v).clamp(lo, hi)
}

fn xyz(s: State) -> [f64; 3] {
    [s[1] as f64, s[2] as f64, s[3] as f64]
}

struct Encoder<'a> {
    p: &'a Prepared,
    par: &'a Params,
    elements: Vec<Element>,
    legs: Vec<Leg>,
    raw: Option<RawFixes>,
    state: State,
}

impl<'a> Encoder<'a> {
    fn new(p: &'a Prepared, par: &'a Params) -> Self {
        Encoder { p, par, elements: Vec::new(), legs: Vec::new(), raw: None, state: [0, 0, 0, rnd(p.z[0])] }
    }

    // ------------------------------------------------------------------ emission

    fn flush_path(&mut self) {
        if !self.legs.is_empty() {
            self.elements.push(Element::Path(std::mem::take(&mut self.legs)));
        }
    }

    fn flush_raw(&mut self) {
        if let Some(raw) = self.raw.take() {
            self.elements.push(Element::Raw(raw));
        }
    }

    fn flush(&mut self) {
        self.flush_path();
        self.flush_raw();
    }

    fn add_leg(&mut self, leg: Leg) {
        self.flush_raw();
        let s = self.state;
        self.state = [s[0] + leg.dt, s[1] + leg.dx, s[2] + leg.dy, s[3] + leg.dz];
        self.legs.push(leg);
    }

    fn add_raw(&mut self, i: usize) {
        self.flush_path();
        let s = fix_state(self.p, i);
        let raw = self.raw.get_or_insert_with(RawFixes::default);
        raw.t.push(s[0]);
        raw.x.push(s[1]);
        raw.y.push(s[2]);
        raw.z.push(s[3]);
        self.state = s;
    }

    fn add_other(&mut self, el: Element) {
        self.flush();
        self.elements.push(el);
    }

    // ------------------------------------------------------------------ performance figures

    /// Leg from `a` to `b` over fixes `i..=k`, with its performance figures; `dev` is the
    /// deviation of each of those fixes.
    fn leg(&self, a: State, b: State, turns: i64, i: usize, k: usize, dev: &[f64]) -> Leg {
        let min = |v: &[f64]| v.iter().copied().fold(f64::INFINITY, f64::min);
        let max = |v: &[f64]| v.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let (v, vz) = (&self.p.v[i..=k], &self.p.vz[i..=k]);
        let n = dev.len() as f64;
        let mean = dev.iter().sum::<f64>() / n;
        let std = (dev.iter().map(|d| (d - mean) * (d - mean)).sum::<f64>() / n).sqrt();
        Leg {
            dt: b[0] - a[0],
            dx: b[1] - a[1],
            dy: b[2] - a[2],
            dz: b[3] - a[3],
            turns,
            v_min: q_floor(min(v), 0.5, 0, 255) as u8,
            v_max: q_ceil(max(v), 0.5, 0, 255) as u8,
            vz_min: q_floor(min(vz), 0.1, -127, 127) as i8,
            vz_max: q_ceil(max(vz), 0.1, -127, 127) as i8,
            dev_mean: sat(mean, 0, 255) as u8,
            dev_std: sat(std, 0, 255) as u8,
        }
    }

    // ------------------------------------------------------------------ greedy fitter

    /// Least-squares end node of a leg from `a` (at fix `i`) over fixes `i+1..=k`.
    ///
    /// `px`, `py` are the horizontal positions to follow; NaN marks fixes without one.
    fn node(&self, i: usize, k: usize, a: State, px: &[f64], py: &[f64]) -> State {
        let (t, pz) = (&self.p.t, &self.p.z);
        let [_, ax, ay, az] = a.map(|v| v as f64);
        let (ta, span) = (t[i], t[k] - t[i]);
        let (mut uu, mut den, mut sx, mut sy, mut sz) = (0.0, 0.0, 0.0, 0.0, 0.0);
        for m in i + 1..=k {
            let u = (t[m] - ta) / span;
            uu += u * u;
            sz += u * (pz[m] - az);
            if !px[m].is_nan() {
                den += u * u;
                sx += u * (px[m] - ax);
                sy += u * (py[m] - ay);
            }
        }
        let (bx, by) = if den > 0.0 { (ax + sx / den, ay + sy / den) } else { (ax, ay) };
        [t[k] as i64, rnd(bx), rnd(by), rnd(az + sz / uu)]
    }

    /// End node of the leg from `a` over fixes `i..=k`, if it holds the tolerances.
    fn test(&self, i: usize, k: usize, a: State, px: &[f64], py: &[f64]) -> Option<State> {
        let b = self.node(i, k, a, px, py);
        let (t, pz) = (&self.p.t, &self.p.z);
        let line = LegLine::new(a[0] as f64, xyz(a), b[0] as f64, xyz(b));
        let (eps_xt, eps_at, eps_v) =
            (self.par.eps_xt as f64 + TOL, self.par.eps_at as f64 + TOL, self.par.eps_v as f64 + TOL);
        let check_at = !line.is_vertical();
        for m in i..=k {
            let ok = !px[m].is_nan();
            let pos = if ok { [px[m], py[m], pz[m]] } else { [a[1] as f64, a[2] as f64, pz[m]] };
            let (xt, at, ez) = line.errors(t[m], pos);
            if ez > eps_v || (ok && (xt > eps_xt || (check_at && at > eps_at))) {
                return None;
            }
        }
        Some(b)
    }

    /// Largest `k` in `(i, j]` such that the leg from `a` over fixes `i..=k` holds.
    fn greedy(&self, i: usize, j: usize, a: State, px: &[f64], py: &[f64], min_dur: f64) -> Option<(usize, State)> {
        let t = &self.p.t;
        let mut lo = i + 1;
        if min_dur > 0.0 {
            lo = lower_bound(t, t[i] + min_dur - TOL).max(i + 1).min(j);
        }
        let mut gb = self.test(i, lo, a, px, py)?;
        let mut good = lo;
        let mut step = 1;
        let mut bad = None;
        while good < j {
            let cand = (good + step).min(j);
            match self.test(i, cand, a, px, py) {
                Some(b) => (good, gb) = (cand, b),
                None => {
                    bad = Some(cand);
                    break;
                }
            }
            step *= 2;
        }
        if let Some(mut bad) = bad {
            while bad - good > 1 {
                let mid = (good + bad) / 2;
                match self.test(i, mid, a, px, py) {
                    Some(b) => (good, gb) = (mid, b),
                    None => bad = mid,
                }
            }
        }
        Some((good, gb))
    }

    // ------------------------------------------------------------------ pieces

    /// Segments (or RAW) over fixes `i..=j`; the state is at fix `i`.
    fn fit_segments(&mut self, mut i: usize, j: usize) {
        let p = self.p;
        while i < j {
            let a = self.state;
            match self.greedy(i, j, a, &p.x, &p.y, 0.0) {
                Some((k, b)) if k - i > self.par.raw_max_fixes => {
                    let line = LegLine::new(a[0] as f64, xyz(a), b[0] as f64, xyz(b));
                    let dev: Vec<f64> = (i..=k).map(|m| line.errors(p.t[m], [p.x[m], p.y[m], p.z[m]]).0).collect();
                    let leg = self.leg(a, b, 0, i, k, &dev);
                    self.add_leg(leg);
                    i = k;
                }
                found => {
                    let k = found.map_or(i + 1, |(k, _)| k);
                    for m in i + 1..=k {
                        self.add_raw(m);
                    }
                    i = k;
                }
            }
        }
    }

    /// Spiral run over fixes `s..=e`: link, spiral legs, link. False if it cannot be fitted.
    fn fit_spiral(&mut self, s: usize, e: usize) -> bool {
        let p = self.p;
        let t = &p.t;
        let h_total = p.heading[e] - p.heading[s];
        let q_total = rnd(4.0 * h_total / (2.0 * PI));
        if q_total == 0 {
            return false;
        }
        let period = (t[e] - t[s]) / (q_total.abs() as f64 / 4.0);
        let centres = sliding_centre(&t[s..=e], &p.x[s..=e], &p.y[s..=e], &p.heading[s..=e]);
        if centres.iter().flatten().count() < 2 {
            return false;
        }
        let mut px = vec![f64::NAN; t.len()];
        let mut py = vec![f64::NAN; t.len()];
        for (m, c) in centres.iter().enumerate() {
            if let Some((cx, cy)) = c {
                (px[s + m], py[s + m]) = (*cx, *cy);
            }
        }
        // centre at entry, extrapolated from the first two turns
        let (mut ft, mut fx, mut fy) = (Vec::new(), Vec::new(), Vec::new());
        for m in s..=e {
            if !px[m].is_nan() && t[m] <= t[s] + 2.0 * period {
                ft.push(t[m] - t[s]);
                fx.push(px[m]);
                fy.push(py[m]);
            }
        }
        let c0 = if ft.len() >= 2 {
            (linefit(&ft, &fx).1, linefit(&ft, &fy).1)
        } else {
            let first = (s..=e).find(|&m| !px[m].is_nan()).unwrap();
            (px[first], py[first])
        };
        let [t0, x0, y0, z0] = self.state;
        let c0 = (rnd(c0.0), rnd(c0.1));
        let entry = Leg::link(c0.0 - x0, c0.1 - y0);
        let mut node = [t0, c0.0, c0.1, z0];
        let mut bounds: Vec<(usize, usize, State, State)> = Vec::new();
        let mut i = s;
        while i < e {
            let Some((mut k, mut b)) =
                [1.0, 0.5, 0.25].into_iter().find_map(|frac| self.greedy(i, e, node, &px, &py, period * frac))
            else {
                return false;
            };
            // avoid a final leg much shorter than one turn
            if k < e && t[e] - t[k] < period {
                if let Some(b2) = self.test(i, e, node, &px, &py) {
                    (k, b) = (e, b2);
                }
            }
            bounds.push((i, k, node, b));
            node = b;
            i = k;
        }
        let h0 = p.heading[s];
        let mut cum_prev = 0;
        let sign = if q_total > 0 { 1 } else { -1 };
        let mut legs = Vec::with_capacity(bounds.len());
        for &(i, k, a, b) in &bounds {
            let cum = rnd(4.0 * (p.heading[k] - h0) / (2.0 * PI));
            let mut q = cum - cum_prev;
            cum_prev = cum;
            if q == 0 {
                q = sign;
            }
            // deviation: distance of the glider to the moving centre, that is the turn radius
            let dev: Vec<f64> = (i..=k)
                .map(|m| {
                    let u = (t[m] - a[0] as f64) / (b[0] - a[0]) as f64;
                    let mx = a[1] as f64 + u * (b[1] - a[1]) as f64;
                    let my = a[2] as f64 + u * (b[2] - a[2]) as f64;
                    (p.x[m] - mx).hypot(p.y[m] - my)
                })
                .collect();
            legs.push(self.leg(a, b, q, i, k, &dev));
        }
        let q_sum = legs.iter().map(|g| g.turns).sum::<i64>() as f64 / 4.0;
        if (h_total - 2.0 * PI * q_sum).abs() > PI {
            return false;
        }
        self.add_leg(entry);
        for g in legs {
            self.add_leg(g);
        }
        let exit = Leg::link(rnd(p.x[e]) - self.state[1], rnd(p.y[e]) - self.state[2]);
        self.add_leg(exit);
        true
    }

    /// GROUND element over fixes `s..=e`, if they all stay within the tolerances of the state.
    fn try_ground(&mut self, s: usize, e: usize) -> bool {
        let p = self.p;
        let [t, x, y, z] = self.state;
        let (eps_xt, eps_v) = (self.par.eps_xt as f64, self.par.eps_v as f64);
        if (s..=e).any(|m| (p.x[m] - x as f64).hypot(p.y[m] - y as f64) > eps_xt || (p.z[m] - z as f64).abs() > eps_v) {
            return false;
        }
        let te = p.t[e] as i64;
        self.add_other(Element::Ground { dt: te - t });
        self.state = [te, x, y, z];
        true
    }

    // ------------------------------------------------------------------ driver

    fn run(mut self) -> Vec<Element> {
        let (p, par) = (self.p, self.par);
        for (n, &(pa, pb)) in p.portions.iter().enumerate() {
            if n > 0 {
                let s = self.state;
                let tgt = fix_state(p, pa);
                self.add_other(Element::Gap {
                    dt: tgt[0] - s[0],
                    dx: tgt[1] - s[1],
                    dy: tgt[2] - s[2],
                    dz: tgt[3] - s[3],
                });
                self.state = tgt;
            }
            // (is a spiral, first fix, last fix)
            let mut events: Vec<(bool, usize, usize)> =
                detect_spirals(p, par, pa, pb).iter().map(|r| (true, r.start, r.end)).collect();
            for (g0, g1) in ground_windows(p, pa, pb, par) {
                if !events.iter().any(|&(_, s, e)| !(g1 < s || g0 > e)) {
                    events.push((false, g0, g1));
                }
            }
            events.sort_by_key(|ev| ev.1);
            let mut cur = pa;
            for (spiral, s, e) in events {
                if s < cur {
                    continue;
                }
                if s > cur {
                    self.fit_segments(cur, s);
                }
                let done = if spiral { self.fit_spiral(s, e) } else { self.try_ground(s, e) };
                if !done {
                    self.fit_segments(s, e);
                }
                cur = e;
            }
            if cur < pb {
                self.fit_segments(cur, pb);
            }
        }
        self.flush();
        self.elements
    }
}

/// Second altitude as an offset (m) and a drift (m/h) from the reference altitude.
fn alt2_model(prep: &Prepared) -> Option<(i64, i64)> {
    let alt2 = prep.alt2.as_ref()?;
    let d: Vec<f64> = alt2.iter().zip(&prep.z).map(|(a, z)| a - z).collect();
    let th: Vec<f64> = prep.t.iter().map(|t| t / 3600.0).collect();
    let (drift, off) = if d.len() >= 2 && th[th.len() - 1] > th[0] {
        linefit(&th, &d)
    } else {
        (0.0, d.iter().sum::<f64>() / d.len() as f64)
    };
    Some((rnd(off), rnd(drift)))
}

/// Encode a cleaned track.
pub fn encode_prepared(prep: &Prepared, par: &Params) -> Flight {
    let elements = Encoder::new(prep, par).run();
    let m = &prep.meta;
    Flight {
        date: prep.date,
        t0: prep.t0,
        lat0: prep.lat0,
        lon0: prep.lon0,
        z0: rnd(prep.z[0]),
        period: prep.period,
        eps_xt: par.eps_xt,
        eps_at: par.eps_at,
        eps_v: par.eps_v,
        alt_baro_ref: prep.alt_baro_ref,
        alt2: alt2_model(prep),
        trimmed: prep.trimmed,
        src_hash: prep.src_hash,
        meta: Meta {
            pilot: m.pilot.clone(),
            glider: m.glider.clone(),
            logger: m.logger.clone(),
            site: m.site.clone(),
            class: m.class.clone(),
        },
        elements,
        version: crate::codec::VERSION,
    }
}

/// Clean and encode a track; the cleaned track is returned for guarantee checking.
pub fn encode_track(track: &Track, par: &Params) -> Result<(Flight, Prepared)> {
    let prep = prepare(track, par)?;
    Ok((encode_prepared(&prep, par), prep))
}
