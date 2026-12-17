"""Distance from a flight to a point, computed on the legs without reconstructing fixes."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .model import (Flight, GapPiece, GroundPiece, RawPiece, SegmentPiece, SpiralPiece, Timeline)
from .reconstruct import projection


@dataclass
class Approach:
    distance: float  # m, horizontal, from the point to the model
    t: float  # s since t0, time of the closest approach
    kind: str  # segment, spiral, raw, ground
    margin: float  # m: the original track is within distance ± margin of the point

    def within(self, radius: float) -> str:
        """``yes``, ``no`` or ``maybe``: did the original track enter the cylinder?"""
        if self.distance + self.margin <= radius:
            return "yes"
        if self.distance - self.margin > radius:
            return "no"
        return "maybe"


def _geometry(flight: Flight):
    """Arrays of 2D segments a -> b with times, radius and margin per segment."""
    tl = Timeline(flight)
    ax, ay, bx, by, ta, tb, rad, mar, kind = [], [], [], [], [], [], [], [], []
    m_seg = float(np.hypot(flight.eps_xt, flight.eps_at))

    def add(a, b, t0, t1, r, m, k):
        ax.append(a[0]), ay.append(a[1]), bx.append(b[0]), by.append(b[1])
        ta.append(t0), tb.append(t1), rad.append(r), mar.append(m), kind.append(k)

    for p in tl.pieces:
        if isinstance(p, SegmentPiece):
            add(p.a, p.b, p.ta, p.tb, 0.0, m_seg, 0)
        elif isinstance(p, SpiralPiece):
            k = p.knots_xyz
            for i, g in enumerate(p.legs):
                add(k[i], k[i + 1], p.knots_t[i], p.knots_t[i + 1], float(g.dev_mean),
                    flight.eps_xt + 2.0 * g.dev_std, 1)
            # entry and exit links: the glider path is the circle, already covered by the radius
        elif isinstance(p, RawPiece):
            xyz, t = p.xyz, p.t
            for i in range(len(t) - 1):
                add(xyz[i], xyz[i + 1], t[i], t[i + 1], 0.0, 0.71, 2)
        elif isinstance(p, GroundPiece):
            add(p.p, p.p, p.ta, p.tb, 0.0, float(flight.eps_xt), 3)
        elif isinstance(p, GapPiece):
            pass
    f = np.asarray
    return (f(ax, float), f(ay, float), f(bx, float), f(by, float), f(ta, float), f(tb, float),
            f(rad, float), f(mar, float), f(kind, int))


_KINDS = ("segment", "spiral", "raw", "ground")


def closest_approach(flight: Flight, lat: float, lon: float) -> Approach:
    px, py = projection(flight).forward(lat, lon)
    ax, ay, bx, by, ta, tb, rad, mar, kind = _geometry(flight)
    if len(ax) == 0:
        return Approach(float("inf"), 0.0, "none", 0.0)
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    u = np.where(l2 > 0, ((px - ax) * dx + (py - ay) * dy) / np.where(l2 > 0, l2, 1.0), 0.0)
    u = np.clip(u, 0.0, 1.0)
    d = np.hypot(ax + u * dx - px, ay + u * dy - py)
    d = np.maximum(d - rad, 0.0)
    i = int(np.argmin(d))
    return Approach(float(d[i]), float(ta[i] + u[i] * (tb[i] - ta[i])), _KINDS[kind[i]], float(mar[i]))
