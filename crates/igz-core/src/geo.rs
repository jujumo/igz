//! Local stereographic projection (FORMAT § 2).

pub const WGS84_A: f64 = 6378137.0;
pub const WGS84_E2: f64 = 0.00669437999014;

/// Gaussian radius of curvature of WGS84 at latitude `lat0`, m.
pub fn gaussian_radius(lat0_deg: f64) -> f64 {
    let s = lat0_deg.to_radians().sin();
    WGS84_A * (1.0 - WGS84_E2).sqrt() / (1.0 - WGS84_E2 * s * s)
}

/// Stereographic projection onto the plane tangent at `(lat0, lon0)`, in metres.
#[derive(Clone, Debug)]
pub struct Projection {
    pub lat0: f64,
    pub lon0: f64,
    pub r0: f64,
    s0: f64,
    c0: f64,
}

impl Projection {
    pub fn new(lat0: f64, lon0: f64) -> Self {
        let phi0 = lat0.to_radians();
        Projection { lat0, lon0, r0: gaussian_radius(lat0), s0: phi0.sin(), c0: phi0.cos() }
    }

    /// Degrees to metres east and north of the origin.
    pub fn forward(&self, lat: f64, lon: f64) -> (f64, f64) {
        let phi = lat.to_radians();
        let dl = (lon - self.lon0).to_radians();
        let (sp, cp, cd) = (phi.sin(), phi.cos(), dl.cos());
        let k = 2.0 / (1.0 + self.s0 * sp + self.c0 * cp * cd);
        let x = self.r0 * k * cp * dl.sin();
        let y = self.r0 * k * (self.c0 * sp - self.s0 * cp * cd);
        (x, y)
    }

    /// Metres to degrees `(lat, lon)`.
    pub fn inverse(&self, x: f64, y: f64) -> (f64, f64) {
        let rho = x.hypot(y);
        let c = 2.0 * (rho / (2.0 * self.r0)).atan();
        let (sc, cc) = (c.sin(), c.cos());
        let ratio = if rho > 0.0 { y * sc * self.c0 / rho } else { 0.0 };
        let lat = (cc * self.s0 + ratio).clamp(-1.0, 1.0).asin().to_degrees();
        let mut lon = if rho > 0.0 {
            self.lon0 + (x * sc).atan2(rho * self.c0 * cc - y * self.s0 * sc).to_degrees()
        } else {
            self.lon0
        };
        lon = (lon + 180.0).rem_euclid(360.0) - 180.0;
        (lat, lon)
    }
}

/// Degrees to 1/60000 degree (1/1000 minute, the IGC unit).
pub fn to_igc_units(deg: f64) -> i64 {
    crate::num::rnd(deg * 60000.0)
}

pub fn from_igc_units(v: i64) -> f64 {
    v as f64 / 60000.0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip() {
        let p = Projection::new(45.0, 6.0);
        for (lat, lon) in [(45.0, 6.0), (45.3, 6.4), (44.1, 5.2), (46.9, 8.0)] {
            let (x, y) = p.forward(lat, lon);
            let (la, lo) = p.inverse(x, y);
            assert!((la - lat).abs() < 1e-9 && (lo - lon).abs() < 1e-9);
        }
        let (x, y) = p.forward(45.0, 6.0 + 1.0 / 60.0);
        assert!(y.abs() < 1.0 && (x - 1313.0).abs() < 5.0, "{x} {y}");
    }
}
