//! Spiral detection (FORMAT § 4, step 2).

use std::f64::consts::PI;

use crate::preprocess::{Params, Prepared};

#[derive(Clone, Copy, Debug)]
pub struct SpiralRun {
    /// First fix, inclusive.
    pub start: usize,
    /// Last fix, inclusive.
    pub end: usize,
    /// +1 left (counter-clockwise), -1 right.
    pub sign: i32,
}

impl SpiralRun {
    /// Cumulative heading change, in turns (signed).
    pub fn turns(&self, prep: &Prepared) -> f64 {
        (prep.heading[self.end] - prep.heading[self.start]) / (2.0 * PI)
    }
}

/// Spiral runs inside fixes `a..=b`.
pub fn detect_spirals(prep: &Prepared, p: &Params, a: usize, b: usize) -> Vec<SpiralRun> {
    let (t, rate) = (&prep.t, &prep.turn_rate);
    let (tr_in, tr_out) = (p.tr_in.to_radians(), p.tr_out.to_radians());
    let mut out = Vec::new();
    let mut i = a;
    while i <= b {
        if rate[i].abs() < tr_in {
            i += 1;
            continue;
        }
        let sign = if rate[i] > 0.0 { 1 } else { -1 };
        let mut last_good = i;
        let mut j = i + 1;
        while j <= b {
            if sign as f64 * rate[j] >= tr_out {
                last_good = j;
            } else if t[j] - t[last_good] >= p.t_out {
                break;
            }
            j += 1;
        }
        let run = SpiralRun { start: i, end: last_good, sign };
        if run.end > run.start && sign as f64 * run.turns(prep) >= p.turns_min {
            out.push(run);
        }
        i = last_good + 1;
    }
    out
}
