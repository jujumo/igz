//! Distance from a flight to a point, computed on the legs without reconstructing fixes.

use crate::model::{Flight, Piece, Timeline};
use crate::reconstruct::projection;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Verdict {
    Yes,
    No,
    Maybe,
}

impl Verdict {
    pub fn as_str(self) -> &'static str {
        match self {
            Verdict::Yes => "yes",
            Verdict::No => "no",
            Verdict::Maybe => "maybe",
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Approach {
    /// Horizontal distance from the point to the model, m.
    pub distance: f64,
    /// Time of the closest approach, s since t0.
    pub t: f64,
    /// `segment`, `spiral`, `raw`, `ground` or `none`.
    pub kind: &'static str,
    /// The original track is within `distance ± margin` of the point, m.
    pub margin: f64,
}

impl Approach {
    /// Did the original track enter the cylinder of this radius around the point?
    pub fn within(&self, radius: f64) -> Verdict {
        if self.distance + self.margin <= radius {
            Verdict::Yes
        } else if self.distance - self.margin > radius {
            Verdict::No
        } else {
            Verdict::Maybe
        }
    }
}

/// Closest approach of the flight to the point `(lat, lon)`, in degrees.
pub fn closest_approach(flight: &Flight, lat: f64, lon: f64) -> Approach {
    let (px, py) = projection(flight).forward(lat, lon);
    let mut best = Approach { distance: f64::INFINITY, t: 0.0, kind: "none", margin: 0.0 };
    // one 2D segment a -> b with times, a radius around it and the margin of the guarantee
    let mut visit = |a: [f64; 2], b: [f64; 2], ta: f64, tb: f64, radius: f64, margin: f64, kind: &'static str| {
        let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
        let l2 = dx * dx + dy * dy;
        let u = if l2 > 0.0 { (((px - a[0]) * dx + (py - a[1]) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
        let d = ((a[0] + u * dx - px).hypot(a[1] + u * dy - py) - radius).max(0.0);
        if d < best.distance {
            best = Approach { distance: d, t: ta + u * (tb - ta), kind, margin };
        }
    };
    let m_seg = (flight.eps_xt as f64).hypot(flight.eps_at as f64);
    for p in &Timeline::new(flight).pieces {
        match p {
            Piece::Segment { ta, tb, a, b, .. } => visit(
                [a[0] as f64, a[1] as f64],
                [b[0] as f64, b[1] as f64],
                *ta as f64,
                *tb as f64,
                0.0,
                m_seg,
                "segment",
            ),
            Piece::Spiral(s) => {
                // entry and exit links: the glider path is the circle, already covered by the radius
                for (i, g) in s.legs.iter().enumerate() {
                    let (a, b) = (s.knots[i], s.knots[i + 1]);
                    visit(
                        [a[0], a[1]],
                        [b[0], b[1]],
                        s.knots_t[i],
                        s.knots_t[i + 1],
                        g.dev_mean as f64,
                        flight.eps_xt as f64 + 2.0 * g.dev_std as f64,
                        "spiral",
                    );
                }
            }
            Piece::Raw { t, xyz, .. } => {
                for i in 0..t.len() - 1 {
                    visit([xyz[i][0], xyz[i][1]], [xyz[i + 1][0], xyz[i + 1][1]], t[i], t[i + 1], 0.0, 0.71, "raw");
                }
            }
            Piece::Ground { ta, tb, p } => {
                let q = [p[0] as f64, p[1] as f64];
                visit(q, q, *ta as f64, *tb as f64, 0.0, flight.eps_xt as f64, "ground");
            }
            Piece::Gap { .. } => {}
        }
    }
    best
}
