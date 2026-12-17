//! Flight model: elements and legs, evaluation of the model, guarantee checking (FORMAT § 3, § 5).

use std::f64::consts::PI;

use crate::date::Date;
use crate::igc::Meta;
use crate::num::{interp, lower_bound, rnd, upper_bound};
use crate::preprocess::Prepared;

/// Element types in the file (FORMAT § 6.3).
pub const GROUND: u8 = 0;
pub const PATH: u8 = 1;
pub const RAW: u8 = 2;
pub const GAP: u8 = 3;

/// A leg (FORMAT § 3.1). `turns` is in quarter turns; `dt = 0` is a link.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Leg {
    pub dt: i64,
    pub dx: i64,
    pub dy: i64,
    pub dz: i64,
    pub turns: i64,
    /// 0.5 m/s.
    pub v_min: u8,
    pub v_max: u8,
    /// 0.1 m/s.
    pub vz_min: i8,
    pub vz_max: i8,
    /// m.
    pub dev_mean: u8,
    pub dev_std: u8,
}

impl Leg {
    pub fn link(dx: i64, dy: i64) -> Leg {
        Leg { dx, dy, ..Leg::default() }
    }

    pub fn is_link(&self) -> bool {
        self.dt == 0
    }

    pub fn is_spiral(&self) -> bool {
        self.dt > 0 && self.turns != 0
    }
}

/// Fixes as absolute integer states; the codec stores them as deltas.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct RawFixes {
    pub t: Vec<i64>,
    pub x: Vec<i64>,
    pub y: Vec<i64>,
    pub z: Vec<i64>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Element {
    Path(Vec<Leg>),
    Raw(RawFixes),
    Gap { dt: i64, dx: i64, dy: i64, dz: i64 },
    Ground { dt: i64 },
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Flight {
    pub date: Date,
    pub t0: i64,
    /// Origin, 1/60000 degree.
    pub lat0: i64,
    pub lon0: i64,
    pub z0: i64,
    pub period: i64,
    pub eps_xt: i64,
    pub eps_at: i64,
    pub eps_v: i64,
    pub alt_baro_ref: bool,
    /// Second altitude as (offset m, drift m/h) from the reference one.
    pub alt2: Option<(i64, i64)>,
    pub trimmed: bool,
    pub src_hash: [u8; 8],
    pub meta: Meta,
    pub elements: Vec<Element>,
    pub version: u8,
}

/// Counts shown by `volight inspect`.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Stats {
    pub elements: usize,
    pub segments: usize,
    pub spirals: usize,
    pub links: usize,
    pub raw_fixes: usize,
    pub gaps: usize,
    pub grounds: usize,
}

impl Flight {
    pub fn legs(&self) -> impl Iterator<Item = &Leg> {
        self.elements.iter().flat_map(|e| match e {
            Element::Path(legs) => legs.as_slice(),
            _ => &[],
        })
    }

    pub fn duration(&self) -> i64 {
        Timeline::new(self).t_end
    }

    pub fn stats(&self) -> Stats {
        let mut s = Stats { elements: self.elements.len(), ..Stats::default() };
        for e in &self.elements {
            match e {
                Element::Path(legs) => {
                    for g in legs {
                        if g.is_link() {
                            s.links += 1;
                        } else if g.is_spiral() {
                            s.spirals += 1;
                        } else {
                            s.segments += 1;
                        }
                    }
                }
                Element::Raw(r) => s.raw_fixes += r.t.len(),
                Element::Gap { .. } => s.gaps += 1,
                Element::Ground { .. } => s.grounds += 1,
            }
        }
        s
    }
}

// ------------------------------------------------------------------------------------- pieces

/// A run of spiral legs with its entry and exit links.
#[derive(Clone, Debug)]
pub struct SpiralPiece {
    pub ta: i64,
    pub tb: i64,
    /// Node times.
    pub knots_t: Vec<f64>,
    /// Centre nodes (x, y, z).
    pub knots: Vec<[f64; 3]>,
    pub legs: Vec<Leg>,
    /// Link glider -> centre.
    pub entry: (i64, i64),
    /// Link centre -> glider.
    pub exit: (i64, i64),
}

impl SpiralPiece {
    pub fn quarter_turns(&self) -> i64 {
        self.legs.iter().map(|g| g.turns).sum()
    }

    /// Centre of the spiral at time `t`.
    pub fn centre(&self, t: f64) -> [f64; 3] {
        let n = self.knots_t.len();
        if t <= self.knots_t[0] {
            return self.knots[0];
        }
        if t >= self.knots_t[n - 1] {
            return self.knots[n - 1];
        }
        let j = upper_bound(&self.knots_t, t) - 1;
        let (a, b) = (self.knots[j], self.knots[j + 1]);
        if t == self.knots_t[j] {
            return a;
        }
        let dx = self.knots_t[j + 1] - self.knots_t[j];
        let f = t - self.knots_t[j];
        [(b[0] - a[0]) / dx * f + a[0], (b[1] - a[1]) / dx * f + a[1], (b[2] - a[2]) / dx * f + a[2]]
    }

    /// Start angle and signed angle swept by the synthesised glider.
    fn sweep(&self) -> (f64, f64) {
        let (ex, ey) = (self.entry.0 as f64, self.entry.1 as f64);
        let (ox, oy) = (self.exit.0 as f64, self.exit.1 as f64);
        let th_in = if self.entry != (0, 0) { (-ey).atan2(-ex) } else { 0.0 };
        let th_out = if self.exit != (0, 0) { oy.atan2(ox) } else { th_in };
        let base = th_out - th_in;
        let k = ((2.0 * PI * self.quarter_turns() as f64 / 4.0 - base) / (2.0 * PI)).round_ties_even();
        (th_in, base + 2.0 * PI * k)
    }

    /// Turn radius of each leg: `dev_mean` capped to `v_max / ω` (FORMAT § 8).
    pub fn radii(&self) -> Vec<f64> {
        let omega = self.sweep().1.abs() / (self.tb - self.ta).max(1) as f64;
        self.legs
            .iter()
            .map(|g| {
                let r = g.dev_mean as f64;
                if omega > 0.0 {
                    r.min(g.v_max as f64 * 0.5 / omega)
                } else {
                    r
                }
            })
            .collect()
    }

    /// Evaluator of the synthesised glider position around the centre (FORMAT § 8).
    fn glider(&self) -> Glider<'_> {
        let dur = (self.tb - self.ta).max(1) as f64;
        let (th_in, delta) = self.sweep();
        let radii = self.radii();
        let mid: Vec<f64> = self.knots_t.windows(2).map(|w| (w[0] + w[1]) / 2.0).collect();
        // radial offsets reaching the ends of the entry and exit links
        let q4 = (dur / (delta.abs() / (PI / 2.0)).max(1.0)).min(dur / 2.0);
        let mut fades = Vec::new();
        let ends =
            [(self.entry, self.ta, th_in, 0, 1.0), (self.exit, self.tb, th_in + delta, self.legs.len() - 1, -1.0)];
        for (link, t_end, angle, k, sign) in ends {
            if link == (0, 0) {
                continue;
            }
            let g = &self.legs[k];
            let off = (link.0 as f64).hypot(link.1 as f64) - radii[k];
            let v = ((g.v_min as f64 + g.v_max as f64) * 0.25).max(1.0);
            let fade = (off.abs() / v).clamp(q4, dur / 2.0);
            fades.push(Fade { t_end: t_end as f64, sign, fade, ox: off * angle.cos(), oy: off * angle.sin() });
        }
        Glider { piece: self, dur, th_in, delta, radii, mid, fades }
    }
}

struct Fade {
    t_end: f64,
    sign: f64,
    fade: f64,
    ox: f64,
    oy: f64,
}

struct Glider<'a> {
    piece: &'a SpiralPiece,
    dur: f64,
    th_in: f64,
    delta: f64,
    radii: Vec<f64>,
    /// Middle time of each leg: the radius is blended between them.
    mid: Vec<f64>,
    fades: Vec<Fade>,
}

impl Glider<'_> {
    fn at(&self, t: f64) -> [f64; 3] {
        let c = self.piece.centre(t);
        let th = self.th_in + self.delta * (t - self.piece.ta as f64) / self.dur;
        let r = interp(t, &self.mid, &self.radii);
        let (mut px, mut py) = (c[0] + r * th.cos(), c[1] + r * th.sin());
        for f in &self.fades {
            let w = (1.0 - f.sign * (t - f.t_end) / f.fade).clamp(0.0, 1.0);
            px += w * f.ox;
            py += w * f.oy;
        }
        [px, py, c[2]]
    }
}

#[derive(Clone, Debug)]
pub enum Piece {
    Segment {
        ta: i64,
        tb: i64,
        a: [i64; 3],
        b: [i64; 3],
        leg: Leg,
    },
    Spiral(SpiralPiece),
    /// `t` and `xyz` include the state before the element as first row.
    Raw {
        ta: i64,
        tb: i64,
        t: Vec<f64>,
        xyz: Vec<[f64; 3]>,
    },
    Ground {
        ta: i64,
        tb: i64,
        p: [i64; 3],
    },
    /// `end` is the state at the end of the gap (a fix of the original track).
    Gap {
        ta: i64,
        tb: i64,
        end: [i64; 3],
    },
}

impl Piece {
    pub fn span(&self) -> (i64, i64) {
        match self {
            Piece::Segment { ta, tb, .. }
            | Piece::Raw { ta, tb, .. }
            | Piece::Ground { ta, tb, .. }
            | Piece::Gap { ta, tb, .. } => (*ta, *tb),
            Piece::Spiral(s) => (s.ta, s.tb),
        }
    }
}

/// What the model is at a given time (`Timeline::evaluate`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    None,
    Segment,
    Spiral,
    Raw,
    Ground,
}

// ------------------------------------------------------------------------------------- corners

/// Bank of the realistic turn used for U-turn loops (FORMAT § 8), rad.
const BANK_DEG: f64 = 30.0;
const G: f64 = 9.81;
/// Change of heading above which a corner may become a racket loop, degrees.
const U_TURN_DEG: f64 = 120.0;

type V2 = [f64; 2];

fn add(a: V2, b: V2) -> V2 {
    [a[0] + b[0], a[1] + b[1]]
}
fn sub(a: V2, b: V2) -> V2 {
    [a[0] - b[0], a[1] - b[1]]
}
fn mul(a: V2, k: f64) -> V2 {
    [a[0] * k, a[1] * k]
}
fn dot(a: V2, b: V2) -> f64 {
    a[0] * b[0] + a[1] * b[1]
}
fn norm(a: V2) -> f64 {
    (a[0] * a[0] + a[1] * a[1]).sqrt()
}
fn angle(c: V2, p: V2) -> f64 {
    (p[1] - c[1]).atan2(p[0] - c[0])
}

/// Curve replacing the node between two consecutive segments (FORMAT § 8), flown at constant speed
/// from `ta` to `tb` along the polyline `xy` (`s`: cumulative length, from 0 to 1).
#[derive(Clone, Debug)]
pub struct Corner {
    pub ta: f64,
    pub tb: f64,
    xs: Vec<f64>,
    ys: Vec<f64>,
    s: Vec<f64>,
    pub radius: f64,
    pub racket: bool,
}

impl Corner {
    pub fn position(&self, t: f64) -> (f64, f64) {
        let u = (t - self.ta) / (self.tb - self.ta);
        (interp(u, &self.s, &self.xs), interp(u, &self.s, &self.ys))
    }
}

fn arc(centre: V2, r: f64, th0: f64, sweep: f64, n: usize) -> Vec<V2> {
    (0..n)
        .map(|i| {
            let f = if i == n - 1 { 1.0 } else { i as f64 * (1.0 / (n - 1) as f64) };
            let th = th0 + f * sweep;
            [centre[0] + r * th.cos(), centre[1] + r * th.sin()]
        })
        .collect()
}

/// Signed angle from `th0` to `th1` turning in `direction` (+1 left, -1 right), in (0, 2π].
fn sweep_to(th0: f64, th1: f64, direction: f64) -> f64 {
    let d = (direction * (th1 - th0)).rem_euclid(2.0 * PI);
    direction * if d > 1e-9 { d } else { 2.0 * PI }
}

fn polyline_length(xy: &[V2]) -> f64 {
    xy.windows(2).map(|w| (w[1][0] - w[0][0]).hypot(w[1][1] - w[0][1])).sum()
}

/// Racket loop at node `n`: an arc turning away from the turn, a loop of radius `r` whose tip is
/// `n`, an arc back onto the second segment, all of radius `r`.
///
/// Returns the polyline, the distance from the node to the tangency points on the segments, and
/// the length of the loop.
fn racket(n: V2, e1: V2, e2: V2, b: V2, side: f64, r: f64) -> (Vec<V2>, f64, f64) {
    let centre = sub(n, mul(b, r));
    let mut dist: f64 = 0.0;
    let mut joins = [([0.0; 2], [0.0; 2], [0.0; 2]); 2];
    for (k, (e, sign)) in [(e1, -1.0), (e2, 1.0)].into_iter().enumerate() {
        let nl = [-e[1], e[0]];
        let rel = sub(centre, n);
        let (c_long, c_lat) = (dot(rel, e), dot(rel, nl) * side); // lateral > 0 on the turn side
        let lead_long = c_long + sign * ((2.0 * r).powi(2) - (c_lat + r).powi(2)).max(0.0).sqrt();
        let foot = add(n, mul(e, lead_long));
        let lead = sub(foot, mul(nl, side * r));
        let to_centre = sub(centre, lead);
        let touch = add(lead, mul(to_centre, r / norm(to_centre)));
        joins[k] = (lead, foot, touch);
        dist = dist.max(lead_long.abs());
    }
    let [(l_in, f_in, t_in), (l_out, f_out, t_out)] = joins;
    let a0 = angle(l_in, f_in);
    let mut xy = arc(l_in, r, a0, sweep_to(a0, angle(l_in, t_in), -side), 24);
    let a1 = angle(centre, t_in);
    xy.extend_from_slice(&arc(centre, r, a1, sweep_to(a1, angle(centre, t_out), side), 48)[1..]);
    let a2 = angle(l_out, t_out);
    xy.extend_from_slice(&arc(l_out, r, a2, sweep_to(a2, angle(l_out, f_out), -side), 24)[1..]);
    let len = polyline_length(&xy);
    (xy, dist, len)
}

fn corner(p: (i64, i64, [i64; 3], [i64; 3]), q: (i64, i64, [i64; 3], [i64; 3]), eps_xt: f64) -> Option<Corner> {
    let (pta, ptb, pa, pb) = p;
    let (qta, qtb, _, qb) = q;
    let a = [pa[0] as f64, pa[1] as f64];
    let n = [pb[0] as f64, pb[1] as f64];
    let c = [qb[0] as f64, qb[1] as f64];
    let (d1, d2) = (sub(n, a), sub(c, n));
    let (l1, l2) = (d1[0].hypot(d1[1]), d2[0].hypot(d2[1]));
    if l1 == 0.0 || l2 == 0.0 || ptb <= pta || qtb <= qta {
        return None;
    }
    let (dur1, dur2) = ((ptb - pta) as f64, (qtb - qta) as f64);
    let (e1, e2) = ([d1[0] / l1, d1[1] / l1], [d2[0] / l2, d2[1] / l2]);
    let cross = e1[0] * e2[1] - e1[1] * e2[0];
    let alpha = cross.abs().atan2(dot(e1, e2)); // change of heading, 0..π
    if alpha < 1e-3 {
        return None;
    }
    let side = if cross >= 0.0 { 1.0 } else { -1.0 }; // left turn (an exact U-turn is taken to the left)
    let half = alpha / 2.0;
    let v = (l1 / dur1 + l2 / dur2) / 2.0;
    let tan_bank = BANK_DEG.to_radians().tan();
    let r_real = v * v / (G * tan_bank);
    let lmax = l1.min(l2) / 2.0;
    let mut r = 0.0;
    if alpha < PI - 1e-3 {
        r = (lmax / half.tan()).min(eps_xt / (1.0 / half.cos() - 1.0));
    }
    let (xy, d, is_racket);
    if alpha <= U_TURN_DEG.to_radians() || r >= r_real {
        if r <= 0.0 {
            return None;
        }
        d = r * half.tan();
        let start = sub(n, mul(e1, d));
        let centre = add(start, mul([-e1[1], e1[0]], side * r));
        let th0 = angle(centre, start);
        xy = arc(centre, r, th0, side * alpha, 24);
        is_racket = false;
    } else {
        // racket: loop of realistic radius whose tip is the node, joined to both segments by arcs
        let b = sub(e1, e2);
        let b = mul(b, 1.0 / norm(b)); // towards the tip of the turn
        let (_, d_unit, len_unit) = racket(n, e1, e2, b, side, 1.0);
        let h = 1.0 / (l1 / dur1) + 1.0 / (l2 / dur2);
        let v_loop = len_unit / (d_unit * h); // constant speed over the loop, whatever its size
        r = (v_loop * v_loop / (G * tan_bank)).min(eps_xt).min(lmax / d_unit);
        if r <= 0.0 {
            return None;
        }
        let (pts, dd, _) = racket(n, e1, e2, b, side, r);
        xy = pts;
        d = dd;
        is_racket = true;
    }
    let mut s = Vec::with_capacity(xy.len());
    let mut cum = 0.0;
    s.push(0.0);
    for w in xy.windows(2) {
        cum += (w[1][0] - w[0][0]).hypot(w[1][1] - w[0][1]);
        s.push(cum);
    }
    if cum <= 0.0 {
        return None;
    }
    for v in &mut s {
        *v /= cum;
    }
    Some(Corner {
        ta: ptb as f64 - d / l1 * dur1,
        tb: qta as f64 + d / l2 * dur2,
        xs: xy.iter().map(|p| p[0]).collect(),
        ys: xy.iter().map(|p| p[1]).collect(),
        s,
        radius: r,
        racket: is_racket,
    })
}

// ------------------------------------------------------------------------------------- timeline

/// The flight as a list of time pieces in the local frame, for evaluation.
#[derive(Clone, Debug)]
pub struct Timeline {
    pub pieces: Vec<Piece>,
    pub corners: Vec<Corner>,
    pub t_end: i64,
    /// State `(t, x, y, z)` after the last element.
    pub state_end: [i64; 4],
}

/// Model positions at given times (`Timeline::evaluate`). NaN where `kind` is `Kind::None`.
pub struct Evaluation {
    pub x: Vec<f64>,
    pub y: Vec<f64>,
    pub z: Vec<f64>,
    pub kind: Vec<Kind>,
}

impl Timeline {
    pub fn new(flight: &Flight) -> Timeline {
        let mut pieces = Vec::new();
        let (mut t, mut x, mut y, mut z) = (0i64, 0i64, 0i64, flight.z0);
        for el in &flight.elements {
            match el {
                Element::Gap { dt, dx, dy, dz } => {
                    pieces.push(Piece::Gap { ta: t, tb: t + dt, end: [x + dx, y + dy, z + dz] });
                    (t, x, y, z) = (t + dt, x + dx, y + dy, z + dz);
                }
                Element::Ground { dt } => {
                    pieces.push(Piece::Ground { ta: t, tb: t + dt, p: [x, y, z] });
                    t += dt;
                }
                Element::Raw(r) => {
                    let Some(&last) = r.t.last() else { continue };
                    let mut ts = vec![t as f64];
                    let mut xyz = vec![[x as f64, y as f64, z as f64]];
                    for i in 0..r.t.len() {
                        ts.push(r.t[i] as f64);
                        xyz.push([r.x[i] as f64, r.y[i] as f64, r.z[i] as f64]);
                    }
                    pieces.push(Piece::Raw { ta: t, tb: last, t: ts, xyz });
                    let k = r.t.len() - 1;
                    (t, x, y, z) = (last, r.x[k], r.y[k], r.z[k]);
                }
                Element::Path(legs) => {
                    let mut i = 0;
                    while i < legs.len() {
                        let g = &legs[i];
                        if g.is_link() && i + 1 < legs.len() && legs[i + 1].is_spiral() {
                            let entry = (g.dx, g.dy);
                            x += g.dx;
                            y += g.dy;
                            i += 1;
                            let ta = t;
                            let mut knots_t = vec![t as f64];
                            let mut knots = vec![[x as f64, y as f64, z as f64]];
                            let mut run = Vec::new();
                            while i < legs.len() && legs[i].is_spiral() {
                                let s = &legs[i];
                                (t, x, y, z) = (t + s.dt, x + s.dx, y + s.dy, z + s.dz);
                                knots_t.push(t as f64);
                                knots.push([x as f64, y as f64, z as f64]);
                                run.push(s.clone());
                                i += 1;
                            }
                            let mut exit = (0, 0);
                            if i < legs.len() && legs[i].is_link() {
                                exit = (legs[i].dx, legs[i].dy);
                                i += 1;
                            }
                            pieces.push(Piece::Spiral(SpiralPiece {
                                ta,
                                tb: t,
                                knots_t,
                                knots,
                                legs: run,
                                entry,
                                exit,
                            }));
                            x += exit.0;
                            y += exit.1;
                            continue;
                        }
                        if g.is_link() {
                            x += g.dx;
                            y += g.dy;
                        } else if g.is_spiral() {
                            // spiral without entry link
                            let b = [x + g.dx, y + g.dy, z + g.dz];
                            pieces.push(Piece::Spiral(SpiralPiece {
                                ta: t,
                                tb: t + g.dt,
                                knots_t: vec![t as f64, (t + g.dt) as f64],
                                knots: vec![[x as f64, y as f64, z as f64], [b[0] as f64, b[1] as f64, b[2] as f64]],
                                legs: vec![g.clone()],
                                entry: (0, 0),
                                exit: (0, 0),
                            }));
                            (t, x, y, z) = (t + g.dt, b[0], b[1], b[2]);
                        } else {
                            let b = [x + g.dx, y + g.dy, z + g.dz];
                            pieces.push(Piece::Segment { ta: t, tb: t + g.dt, a: [x, y, z], b, leg: g.clone() });
                            (t, x, y, z) = (t + g.dt, b[0], b[1], b[2]);
                        }
                        i += 1;
                    }
                }
            }
        }
        if flight.elements.is_empty() {
            // single-fix track: the origin node alone (FORMAT § 3)
            pieces.push(Piece::Ground { ta: 0, tb: 0, p: [0, 0, flight.z0] });
        }
        let mut corners = Vec::new();
        for w in pieces.windows(2) {
            if let (
                Piece::Segment { ta: pta, tb: ptb, a: pa, b: pb, .. },
                Piece::Segment { ta: qta, tb: qtb, a: qa, b: qb, .. },
            ) = (&w[0], &w[1])
            {
                if ptb == qta && pb == qa {
                    corners.extend(corner((*pta, *ptb, *pa, *pb), (*qta, *qtb, *qa, *qb), flight.eps_xt as f64));
                }
            }
        }
        Timeline { pieces, corners, t_end: t, state_end: [t, x, y, z] }
    }

    /// Model position at increasing `times` (relative to t0).
    ///
    /// Inside spirals, the synthesised glider position is returned, or the centre if `centre`. With
    /// `smooth`, corners between segments are rounded (FORMAT § 8); without, the legs are evaluated
    /// as they are. Times inside gaps or outside the flight give NaN and `Kind::None`.
    pub fn evaluate(&self, times: &[f64], centre: bool, smooth: bool) -> Evaluation {
        let n = times.len();
        let mut ev =
            Evaluation { x: vec![f64::NAN; n], y: vec![f64::NAN; n], z: vec![f64::NAN; n], kind: vec![Kind::None; n] };
        for p in &self.pieces {
            let (ta, tb) = p.span();
            let lo = lower_bound(times, ta as f64);
            let hi = upper_bound(times, tb as f64);
            let glider = match p {
                Piece::Spiral(s) if !centre => Some(s.glider()),
                _ => None,
            };
            for i in lo..hi {
                if ev.kind[i] != Kind::None {
                    continue;
                }
                let t = times[i];
                let (pos, kind) = match p {
                    Piece::Segment { a, b, .. } => {
                        let dur = (tb - ta) as f64;
                        let u = if dur != 0.0 { (t - ta as f64) / dur } else { 0.0 };
                        let f = |k: usize| a[k] as f64 + u * (b[k] - a[k]) as f64;
                        ([f(0), f(1), f(2)], Kind::Segment)
                    }
                    Piece::Spiral(s) => (glider.as_ref().map_or_else(|| s.centre(t), |g| g.at(t)), Kind::Spiral),
                    Piece::Raw { t: ts, xyz, .. } => {
                        let j = (upper_bound(ts, t) - 1).min(ts.len() - 2);
                        let (a, b) = (xyz[j], xyz[j + 1]);
                        let f = |k: usize| {
                            if t == ts[j] {
                                a[k]
                            } else if t >= ts[j + 1] {
                                b[k]
                            } else {
                                (b[k] - a[k]) / (ts[j + 1] - ts[j]) * (t - ts[j]) + a[k]
                            }
                        };
                        ([f(0), f(1), f(2)], Kind::Raw)
                    }
                    Piece::Ground { p, .. } => ([p[0] as f64, p[1] as f64, p[2] as f64], Kind::Ground),
                    Piece::Gap { end, .. } => {
                        // only its end point is defined
                        if t != tb as f64 {
                            continue;
                        }
                        ([end[0] as f64, end[1] as f64, end[2] as f64], Kind::Raw)
                    }
                };
                (ev.x[i], ev.y[i], ev.z[i], ev.kind[i]) = (pos[0], pos[1], pos[2], kind);
            }
        }
        if smooth {
            for c in &self.corners {
                for i in lower_bound(times, c.ta)..upper_bound(times, c.tb) {
                    if ev.kind[i] == Kind::Segment {
                        (ev.x[i], ev.y[i]) = c.position(times[i]);
                    }
                }
            }
        }
        ev
    }

    /// Time spans of the recording gaps.
    pub fn gaps(&self) -> Vec<(i64, i64)> {
        self.pieces.iter().filter(|p| matches!(p, Piece::Gap { .. })).map(Piece::span).collect()
    }
}

// ------------------------------------------------------------------------------------- geometry

/// Cross-track, along-track and vertical errors of one point against the leg `a -> b` (§ 5.1).
///
/// `u` is the fraction of the leg duration elapsed at the time of the point. For a leg of zero
/// length, the cross-track error is the distance to the node and the along-track error is zero.
#[inline]
pub fn point_errors(u: f64, p: [f64; 3], a: [f64; 3], d: [f64; 3], length: f64) -> (f64, f64, f64) {
    let (rx, ry) = (p[0] - a[0], p[1] - a[1]);
    let ez = (p[2] - (a[2] + u * d[2])).abs();
    if length == 0.0 {
        return (rx.hypot(ry), 0.0, ez);
    }
    let (ex, ey) = (d[0] / length, d[1] / length);
    let xt = (rx * ey - ry * ex).abs();
    let at = ((rx - u * d[0]) * ex + (ry - u * d[1]) * ey).abs();
    (xt, at, ez)
}

/// A leg `a -> b` between two times, ready to measure errors against.
#[derive(Clone, Copy, Debug)]
pub struct LegLine {
    ta: f64,
    dur: f64,
    a: [f64; 3],
    d: [f64; 3],
    length: f64,
}

impl LegLine {
    pub fn new(ta: f64, a: [f64; 3], tb: f64, b: [f64; 3]) -> LegLine {
        let d = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
        LegLine { ta, dur: tb - ta, a, d, length: d[0].hypot(d[1]) }
    }

    /// True if both nodes have the same horizontal position.
    pub fn is_vertical(&self) -> bool {
        self.d[0] == 0.0 && self.d[1] == 0.0
    }

    /// `(cross-track, along-track, vertical)` errors of point `p` at time `t`.
    #[inline]
    pub fn errors(&self, t: f64, p: [f64; 3]) -> (f64, f64, f64) {
        let u = if self.dur != 0.0 { (t - self.ta) / self.dur } else { 0.0 };
        point_errors(u, p, self.a, self.d, self.length)
    }
}

/// Centre of the spiral: mean position over one full turn of heading centred on each fix (§ 5.2).
///
/// For the fix at `t_i` with unwrapped heading `H_i`, the window is `[t_lo, t_hi]` where the
/// heading equals `H_i - π` and `H_i + π`; positions are averaged over time on that window,
/// positions and heading being linear between fixes. Defined only if the window fits in the run.
/// The slices cover the fixes of the run; the result has one `Some((cx, cy))` or `None` per fix.
pub fn sliding_centre(tt: &[f64], xs: &[f64], ys: &[f64], h: &[f64]) -> Vec<Option<(f64, f64)>> {
    let n = tt.len();
    if n < 2 {
        return vec![None; n];
    }
    let sign = if h[n - 1] >= h[0] { 1.0 } else { -1.0 };
    // non-decreasing heading progress
    let mut sh = Vec::with_capacity(n);
    let mut top = f64::NEG_INFINITY;
    for v in h {
        top = top.max(sign * (v - h[0]));
        sh.push(top);
    }
    let total = sh[n - 1];
    // time at which the heading progress first reaches a value
    let mut uniq = Vec::with_capacity(n);
    let mut first_t = Vec::with_capacity(n);
    for i in 0..n {
        if i == 0 || sh[i] != sh[i - 1] {
            uniq.push(sh[i]);
            first_t.push(tt[i]);
        }
    }
    // cumulative time integrals of x and y (trapezoids), evaluated exactly on linear pieces
    let mut ix = Vec::with_capacity(n);
    let mut iy = Vec::with_capacity(n);
    ix.push(0.0);
    iy.push(0.0);
    for k in 1..n {
        let dt = tt[k] - tt[k - 1];
        ix.push(ix[k - 1] + dt * (xs[k] + xs[k - 1]) / 2.0);
        iy.push(iy[k - 1] + dt * (ys[k] + ys[k - 1]) / 2.0);
    }
    let integral = |v: f64, cum: &[f64], vals: &[f64]| -> f64 {
        let k = upper_bound(tt, v).saturating_sub(1).min(n - 2);
        let f = v - tt[k];
        let dt = tt[k + 1] - tt[k];
        let slope = (vals[k + 1] - vals[k]) / if dt > 0.0 { dt } else { 1.0 };
        cum[k] + f * (vals[k] + 0.5 * slope * f)
    };
    (0..n)
        .map(|i| {
            let t_lo = interp(sh[i] - PI, &uniq, &first_t);
            let t_hi = interp(sh[i] + PI, &uniq, &first_t);
            if !(sh[i] - PI >= 0.0 && sh[i] + PI <= total && t_hi > t_lo) {
                return None;
            }
            let span = t_hi - t_lo;
            Some((
                (integral(t_hi, &ix, xs) - integral(t_lo, &ix, xs)) / span,
                (integral(t_hi, &iy, ys) - integral(t_lo, &iy, ys)) / span,
            ))
        })
        .collect()
}

// ------------------------------------------------------------------------------------- guarantees

fn max_of(v: impl Iterator<Item = f64>) -> f64 {
    v.fold(f64::NEG_INFINITY, f64::max)
}

/// Violations of FORMAT § 5 by `flight` against the cleaned original track `prep`.
pub fn check_guarantees(flight: &Flight, prep: &Prepared, tol: f64) -> Vec<String> {
    let mut out = Vec::new();
    let (eps_xt, eps_at, eps_v) = (flight.eps_xt as f64 + tol, flight.eps_at as f64 + tol, flight.eps_v as f64 + tol);
    let (t, x, y, z) = (&prep.t, &prep.x, &prep.y, &prep.z);
    let n = t.len();
    let tl = Timeline::new(flight);
    let mut covered = vec![false; n];
    for p in &tl.pieces {
        let (ta, tb) = p.span();
        let (lo, hi) = (lower_bound(t, ta as f64), upper_bound(t, tb as f64));
        if let Piece::Gap { end, .. } = p {
            let inner = (lo..hi).filter(|&i| t[i] > ta as f64 && t[i] < tb as f64).count();
            if inner > 0 {
                out.push(format!("gap [{ta},{tb}]: {inner} fixes inside"));
            }
            let j = lower_bound(t, tb as f64);
            if j < n && t[j] == tb as f64 {
                let d = max_of(
                    [x[j] - end[0] as f64, y[j] - end[1] as f64, z[j] - end[2] as f64].into_iter().map(f64::abs),
                );
                if d > 0.5 + tol {
                    out.push(format!("gap end {tb}: error {d:.2} m"));
                }
                covered[j] = true;
            }
            continue;
        }
        covered[lo..hi].fill(true);
        match p {
            Piece::Segment { a, b, .. } => {
                let line = LegLine::new(ta as f64, a.map(|v| v as f64), tb as f64, b.map(|v| v as f64));
                let (mut xt, mut at, mut ez) = (0.0f64, 0.0f64, 0.0f64);
                for i in lo..hi {
                    let e = line.errors(t[i], [x[i], y[i], z[i]]);
                    (xt, at, ez) = (xt.max(e.0), at.max(e.1), ez.max(e.2));
                }
                if xt > eps_xt {
                    out.push(format!("segment [{ta},{tb}]: cross-track {xt:.1} m"));
                }
                if !line.is_vertical() && at > eps_at {
                    out.push(format!("segment [{ta},{tb}]: along-track {at:.1} m"));
                }
                if ez > eps_v {
                    out.push(format!("segment [{ta},{tb}]: altitude {ez:.1} m"));
                }
            }
            Piece::Spiral(s) => {
                let q = s.quarter_turns() as f64 / 4.0;
                if q == 0.0 {
                    out.push(format!("spiral [{ta},{tb}]: zero turns"));
                    continue;
                }
                let centres = sliding_centre(&t[lo..hi], &x[lo..hi], &y[lo..hi], &prep.heading[lo..hi]);
                for k in 0..s.legs.len() {
                    let (ka, kb) = (s.knots_t[k], s.knots_t[k + 1]);
                    let line = LegLine::new(ka, s.knots[k], kb, s.knots[k + 1]);
                    let (mut xt, mut at) = (0.0f64, 0.0f64);
                    for i in lo..hi {
                        if let (Some((cx, cy)), true) = (centres[i - lo], t[i] >= ka && t[i] <= kb) {
                            let e = line.errors(t[i], [cx, cy, 0.0]);
                            (xt, at) = (xt.max(e.0), at.max(e.1));
                        }
                    }
                    if xt > eps_xt || (!line.is_vertical() && at > eps_at) {
                        out.push(format!("spiral [{ka:.0},{kb:.0}]: centre {:.1} m", xt.max(at)));
                    }
                }
                let ez = max_of((lo..hi).map(|i| (z[i] - s.centre(t[i])[2]).abs()));
                if ez > eps_v {
                    out.push(format!("spiral [{ta},{tb}]: altitude {ez:.1} m"));
                }
                let (i0, i1) = (lower_bound(t, ta as f64), lower_bound(t, tb as f64));
                if i1 < n && t[i0] == ta as f64 && t[i1] == tb as f64 {
                    let h = prep.heading[i1] - prep.heading[i0];
                    if (h - 2.0 * PI * q).abs() > PI + tol {
                        out.push(format!("spiral [{ta},{tb}]: turns {:.2} vs {q:.2}", h / 2.0 / PI));
                    }
                }
            }
            Piece::Raw { t: ts, xyz, .. } => {
                let (mut missing, mut worst) = (0, 0.0f64);
                for (rt, p) in ts.iter().zip(xyz).skip(1) {
                    let j = lower_bound(t, *rt).min(n - 1);
                    if t[j] != *rt {
                        missing += 1;
                    }
                    worst = worst.max(max_of([x[j] - p[0], y[j] - p[1], z[j] - p[2]].into_iter().map(f64::abs)));
                }
                if missing > 0 {
                    out.push(format!("raw [{ta},{tb}]: {missing} fixes without original"));
                }
                if worst > 0.5 + tol {
                    out.push(format!("raw [{ta},{tb}]: error {worst:.2} m"));
                }
                let uncoded = (lo..hi).filter(|&i| ts.binary_search_by(|v| v.total_cmp(&t[i])).is_err()).count();
                if uncoded > 0 {
                    out.push(format!("raw [{ta},{tb}]: {uncoded} original fixes not coded"));
                }
            }
            Piece::Ground { p, .. } => {
                let d = max_of((lo..hi).map(|i| (x[i] - p[0] as f64).hypot(y[i] - p[1] as f64)));
                let ez = max_of((lo..hi).map(|i| (z[i] - p[2] as f64).abs()));
                if d > eps_xt || ez > eps_v {
                    out.push(format!("ground [{ta},{tb}]: {d:.1} m, {ez:.1} m"));
                }
            }
            Piece::Gap { .. } => {}
        }
    }
    let uncovered = covered.iter().filter(|c| !**c).count();
    if uncovered > 0 {
        out.push(format!("{uncovered} fixes not covered by the model"));
    }
    out
}

/// Rounded integer state `(t, x, y, z)` of a fix.
pub(crate) fn fix_state(prep: &Prepared, i: usize) -> [i64; 4] {
    [prep.t[i] as i64, rnd(prep.x[i]), rnd(prep.y[i]), rnd(prep.z[i])]
}
