//! Numeric helpers with the semantics of the numpy functions used by the reference implementation.

/// Round half to even, as Python's `round` and `numpy.round`.
#[inline]
pub fn rnd(v: f64) -> i64 {
    v.round_ties_even() as i64
}

/// `numpy.searchsorted(a, v, side="left")`: first index `i` with `a[i] >= v`.
#[inline]
pub fn lower_bound(a: &[f64], v: f64) -> usize {
    a.partition_point(|&x| x < v)
}

/// `numpy.searchsorted(a, v, side="right")`: first index `i` with `a[i] > v`.
#[inline]
pub fn upper_bound(a: &[f64], v: f64) -> usize {
    a.partition_point(|&x| x <= v)
}

/// `numpy.interp(x, xp, fp)` for increasing `xp`.
pub fn interp(x: f64, xp: &[f64], fp: &[f64]) -> f64 {
    let n = xp.len();
    if n == 0 {
        return f64::NAN;
    }
    if x < xp[0] {
        return fp[0];
    }
    if x >= xp[n - 1] {
        return fp[n - 1];
    }
    let j = upper_bound(xp, x) - 1;
    if x == xp[j] {
        return fp[j];
    }
    let slope = (fp[j + 1] - fp[j]) / (xp[j + 1] - xp[j]);
    slope * (x - xp[j]) + fp[j]
}

/// `numpy.unwrap(p)`.
pub fn unwrap(p: &[f64]) -> Vec<f64> {
    use std::f64::consts::PI;
    let mut out = Vec::with_capacity(p.len());
    if p.is_empty() {
        return out;
    }
    out.push(p[0]);
    let mut cum = 0.0;
    for i in 1..p.len() {
        let dd = p[i] - p[i - 1];
        let mut ddmod = (dd + PI).rem_euclid(2.0 * PI) - PI;
        if ddmod == -PI && dd > 0.0 {
            ddmod = PI;
        }
        let correct = if dd.abs() < PI { 0.0 } else { ddmod - dd };
        cum += correct;
        out.push(p[i] + cum);
    }
    out
}

/// Inclusive index ranges where `mask` is true.
pub fn runs(mask: impl Iterator<Item = bool>) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    let mut start = None;
    let mut n = 0;
    for (i, m) in mask.enumerate() {
        n = i + 1;
        match (m, start) {
            (true, None) => start = Some(i),
            (false, Some(s)) => {
                out.push((s, i - 1));
                start = None;
            }
            _ => {}
        }
    }
    if let Some(s) = start {
        out.push((s, n - 1));
    }
    out
}

/// Least-squares line `y = slope · x + intercept` (`numpy.polyfit(x, y, 1)`).
pub fn linefit(x: &[f64], y: &[f64]) -> (f64, f64) {
    let n = x.len() as f64;
    let mx = x.iter().sum::<f64>() / n;
    let my = y.iter().sum::<f64>() / n;
    let mut sxx = 0.0;
    let mut sxy = 0.0;
    for (a, b) in x.iter().zip(y) {
        sxx += (a - mx) * (a - mx);
        sxy += (a - mx) * (b - my);
    }
    let slope = sxy / sxx;
    (slope, my - slope * mx)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn helpers() {
        assert_eq!(rnd(0.5), 0);
        assert_eq!(rnd(1.5), 2);
        assert_eq!(rnd(-2.5), -2);
        let xp = [0.0, 1.0, 3.0];
        let fp = [0.0, 10.0, 30.0];
        assert_eq!(interp(-1.0, &xp, &fp), 0.0);
        assert_eq!(interp(2.0, &xp, &fp), 20.0);
        assert_eq!(interp(5.0, &xp, &fp), 30.0);
        assert_eq!(interp(5.0, &[1.0], &[7.0]), 7.0);
        assert_eq!(runs([true, true, false, true].into_iter()), vec![(0, 1), (3, 3)]);
        let u = unwrap(&[3.0, -3.0, 3.0]);
        assert!((u[1] - (2.0 * std::f64::consts::PI - 3.0)).abs() < 1e-12 && (u[2] - 3.0).abs() < 1e-12);
        let (s, i) = linefit(&[0.0, 1.0, 2.0], &[1.0, 3.0, 5.0]);
        assert!((s - 2.0).abs() < 1e-12 && (i - 1.0).abs() < 1e-12);
    }
}
