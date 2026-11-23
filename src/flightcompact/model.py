"""Flight model: elements and legs, evaluation of the model, guarantee checking (FORMAT § 3, § 5)."""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field

import numpy as np

META_TAGS = {1: "pilot", 2: "glider", 3: "logger", 4: "site", 5: "class"}
META_KEYS = {v: k for k, v in META_TAGS.items()}

GROUND, PATH, RAW, GAP = 0, 1, 2, 3
# kinds returned by Timeline.evaluate
K_NONE, K_SEGMENT, K_SPIRAL, K_RAW, K_GROUND = 0, 1, 2, 3, 4


@dataclass
class Leg:
    """A leg (FORMAT § 3.1). ``turns`` is in quarter turns; ``dt = 0`` is a link."""

    dt: int
    dx: int
    dy: int
    dz: int = 0
    turns: int = 0
    v_min: int = 0  # 0.5 m/s
    v_max: int = 0
    vz_min: int = 0  # 0.1 m/s
    vz_max: int = 0
    dev_mean: int = 0  # m
    dev_std: int = 0

    @property
    def is_link(self) -> bool:
        return self.dt == 0

    @property
    def is_spiral(self) -> bool:
        return self.dt > 0 and self.turns != 0


@dataclass
class Path:
    legs: list[Leg]
    kind: int = PATH


@dataclass
class Raw:
    """Fixes as absolute integer states (t, x, y, z); the codec stores them as deltas."""

    t: list[int]
    x: list[int]
    y: list[int]
    z: list[int]
    kind: int = RAW


@dataclass
class Gap:
    dt: int
    dx: int
    dy: int
    dz: int
    kind: int = GAP


@dataclass
class Ground:
    dt: int
    kind: int = GROUND


Element = Path | Raw | Gap | Ground


@dataclass
class Flight:
    date: _dt.date
    t0: int
    lat0: int  # 1/60000 degree
    lon0: int
    z0: int
    period: int = 1
    eps_xt: int = 25
    eps_at: int = 50
    eps_v: int = 10
    alt_baro_ref: bool = False
    alt2: tuple[int, int] | None = None  # (offset m, drift m/h)
    trimmed: bool = False
    src_hash: bytes = b"\0" * 8
    meta: dict[str, str] = field(default_factory=dict)
    elements: list[Element] = field(default_factory=list)
    version: int = 1

    @property
    def duration(self) -> int:
        return Timeline(self).t_end

    def legs(self) -> list[Leg]:
        return [leg for el in self.elements if isinstance(el, Path) for leg in el.legs]

    def stats(self) -> dict[str, int]:
        legs = self.legs()
        return {
            "elements": len(self.elements),
            "segments": sum(1 for g in legs if g.dt > 0 and g.turns == 0),
            "spirals": sum(1 for g in legs if g.is_spiral),
            "links": sum(1 for g in legs if g.is_link),
            "raw_fixes": sum(len(e.t) for e in self.elements if isinstance(e, Raw)),
            "gaps": sum(1 for e in self.elements if isinstance(e, Gap)),
            "grounds": sum(1 for e in self.elements if isinstance(e, Ground)),
        }


# --------------------------------------------------------------------------- pieces


@dataclass
class SegmentPiece:
    ta: int
    tb: int
    a: tuple[int, int, int]
    b: tuple[int, int, int]
    leg: Leg


@dataclass
class SpiralPiece:
    ta: int
    tb: int
    knots_t: np.ndarray  # node times
    knots_xyz: np.ndarray  # centre nodes (x, y, z)
    legs: list[Leg]
    entry: tuple[int, int]  # link glider -> centre
    exit: tuple[int, int]  # link centre -> glider

    @property
    def quarter_turns(self) -> int:
        return sum(g.turns for g in self.legs)

    def centre(self, t):
        t = np.asarray(t, dtype=np.float64)
        return (np.interp(t, self.knots_t, self.knots_xyz[:, 0]),
                np.interp(t, self.knots_t, self.knots_xyz[:, 1]),
                np.interp(t, self.knots_t, self.knots_xyz[:, 2]))

    def radii(self) -> np.ndarray:
        """Turn radius of each leg: ``dev_mean`` capped to ``v_max / ω`` (FORMAT § 8)."""
        omega = abs(self._sweep()[1]) / max(self.tb - self.ta, 1)
        r = np.array([float(g.dev_mean) for g in self.legs])
        if omega > 0:
            r = np.minimum(r, np.array([g.v_max * 0.5 for g in self.legs]) / omega)
        return r

    def _sweep(self) -> tuple[float, float]:
        """Start angle and signed angle swept by the synthesised glider."""
        ex, ey = self.entry
        ox, oy = self.exit
        th_in = float(np.arctan2(-ey, -ex)) if (ex or ey) else 0.0
        th_out = float(np.arctan2(oy, ox)) if (ox or oy) else th_in
        base = th_out - th_in
        k = np.round((2 * np.pi * self.quarter_turns / 4.0 - base) / (2 * np.pi))
        return th_in, base + 2 * np.pi * k

    def glider(self, t):
        """Synthesised glider position around the centre (FORMAT § 8)."""
        t = np.asarray(t, dtype=np.float64)
        cx, cy, cz = self.centre(t)
        dur = max(self.tb - self.ta, 1)
        th_in, delta = self._sweep()
        th = th_in + delta * (t - self.ta) / dur
        # radius: per-leg realistic radius, blended between leg middles
        tt = self.knots_t
        kt = (tt[:-1] + tt[1:]) / 2.0
        radii = self.radii()
        r = np.interp(t, kt, radii)
        px, py = cx + r * np.cos(th), cy + r * np.sin(th)
        # radial offsets reaching the ends of the entry and exit links
        q4 = min(dur / max(abs(delta) / (np.pi / 2), 1.0), dur / 2.0)
        th_out = th_in + delta
        for link, t_end, angle, r_end, g, sign in ((self.entry, self.ta, th_in, radii[0], self.legs[0], 1),
                                                  (self.exit, self.tb, th_out, radii[-1], self.legs[-1], -1)):
            if not (link[0] or link[1]):
                continue
            off = float(np.hypot(*link)) - r_end
            v = max((g.v_min + g.v_max) * 0.25, 1.0)
            fade = float(np.clip(abs(off) / v, q4, dur / 2.0))
            w = np.clip(1.0 - sign * (t - t_end) / fade, 0.0, 1.0)
            px = px + w * off * np.cos(angle)
            py = py + w * off * np.sin(angle)
        return px, py, cz


@dataclass
class RawPiece:
    ta: int
    tb: int
    t: np.ndarray
    xyz: np.ndarray  # includes the state before the element as first row


@dataclass
class GroundPiece:
    ta: int
    tb: int
    p: tuple[int, int, int]


@dataclass
class GapPiece:
    ta: int
    tb: int
    end: tuple[int, int, int]  # state at the end of the gap (a fix of the original track)


class Timeline:
    """The flight as a list of time pieces in the local frame, for evaluation."""

    def __init__(self, flight: Flight):
        self.flight = flight
        self.pieces: list = []
        t, x, y, z = 0, 0, 0, flight.z0
        for el in flight.elements:
            if isinstance(el, Gap):
                t, x, y, z = t + el.dt, x + el.dx, y + el.dy, z + el.dz
                self.pieces.append(GapPiece(t - el.dt, t, (x, y, z)))
            elif isinstance(el, Ground):
                self.pieces.append(GroundPiece(t, t + el.dt, (x, y, z)))
                t += el.dt
            elif isinstance(el, Raw):
                ts = np.asarray([t] + list(el.t), dtype=np.int64)
                xyz = np.column_stack([[x] + list(el.x), [y] + list(el.y), [z] + list(el.z)])
                self.pieces.append(RawPiece(t, int(ts[-1]), ts, xyz.astype(np.float64)))
                t, x, y, z = int(el.t[-1]), int(el.x[-1]), int(el.y[-1]), int(el.z[-1])
            elif isinstance(el, Path):
                legs = el.legs
                i = 0
                while i < len(legs):
                    g = legs[i]
                    if g.is_link and i + 1 < len(legs) and legs[i + 1].is_spiral:
                        entry = (g.dx, g.dy)
                        x, y = x + g.dx, y + g.dy
                        i += 1
                        run = []
                        while i < len(legs) and legs[i].is_spiral:
                            run.append(legs[i])
                            i += 1
                        kt = [t]
                        kxyz = [(x, y, z)]
                        for s in run:
                            t, x, y, z = t + s.dt, x + s.dx, y + s.dy, z + s.dz
                            kt.append(t)
                            kxyz.append((x, y, z))
                        ex = (0, 0)
                        if i < len(legs) and legs[i].is_link:
                            ex = (legs[i].dx, legs[i].dy)
                            i += 1
                        self.pieces.append(SpiralPiece(kt[0], t, np.asarray(kt, dtype=np.float64),
                                                       np.asarray(kxyz, dtype=np.float64), run,
                                                       entry, ex))
                        x, y = x + ex[0], y + ex[1]
                        continue
                    if g.is_link:
                        x, y = x + g.dx, y + g.dy
                    elif g.is_spiral:  # spiral without entry link
                        kt = [t, t + g.dt]
                        kxyz = [(x, y, z), (x + g.dx, y + g.dy, z + g.dz)]
                        self.pieces.append(SpiralPiece(t, t + g.dt, np.asarray(kt, dtype=np.float64),
                                                       np.asarray(kxyz, dtype=np.float64), [g],
                                                       (0, 0), (0, 0)))
                        t, x, y, z = t + g.dt, x + g.dx, y + g.dy, z + g.dz
                    else:
                        b = (x + g.dx, y + g.dy, z + g.dz)
                        self.pieces.append(SegmentPiece(t, t + g.dt, (x, y, z), b, g))
                        t, (x, y, z) = t + g.dt, b
                    i += 1
        self.t_end = t
        self.state_end = (t, x, y, z)

    def evaluate(self, times, centre: bool = False):
        """Model position at ``times`` (relative to t0): x, y, z, kind.

        Inside spirals, the synthesised glider position is returned, or the centre if ``centre``.
        Times inside gaps or outside the flight give NaN and kind ``K_NONE``.
        """
        times = np.asarray(times, dtype=np.float64)
        n = len(times)
        x = np.full(n, np.nan)
        y = np.full(n, np.nan)
        z = np.full(n, np.nan)
        kind = np.zeros(n, dtype=np.int8)
        for k, p in enumerate(self.pieces):
            lo = np.searchsorted(times, p.ta, side="left")
            hi = np.searchsorted(times, p.tb, side="right")
            if hi <= lo:
                continue
            sel = slice(lo, hi)
            free = kind[sel] == 0
            if not free.any():
                continue
            tt = times[sel][free]
            if isinstance(p, SegmentPiece):
                dur = p.tb - p.ta
                u = (tt - p.ta) / dur if dur else np.zeros_like(tt)
                xs = p.a[0] + u * (p.b[0] - p.a[0])
                ys = p.a[1] + u * (p.b[1] - p.a[1])
                zs = p.a[2] + u * (p.b[2] - p.a[2])
                kk = K_SEGMENT
            elif isinstance(p, SpiralPiece):
                xs, ys, zs = p.centre(tt) if centre else p.glider(tt)
                kk = K_SPIRAL
            elif isinstance(p, RawPiece):
                xs = np.interp(tt, p.t, p.xyz[:, 0])
                ys = np.interp(tt, p.t, p.xyz[:, 1])
                zs = np.interp(tt, p.t, p.xyz[:, 2])
                kk = K_RAW
            elif isinstance(p, GroundPiece):
                xs = np.full(len(tt), p.p[0], dtype=np.float64)
                ys = np.full(len(tt), p.p[1], dtype=np.float64)
                zs = np.full(len(tt), p.p[2], dtype=np.float64)
                kk = K_GROUND
            else:  # gap: only its end point is defined
                m = tt == p.tb
                if not m.any():
                    continue
                idx = np.arange(lo, hi)[free][m]
                x[idx], y[idx], z[idx] = p.end
                kind[idx] = K_RAW
                continue
            idx = np.arange(lo, hi)[free]
            x[idx], y[idx], z[idx] = xs, ys, zs
            kind[idx] = kk
        return x, y, z, kind

    def gaps(self) -> list[tuple[int, int]]:
        return [(p.ta, p.tb) for p in self.pieces if isinstance(p, GapPiece)]

    def spirals(self) -> list[SpiralPiece]:
        return [p for p in self.pieces if isinstance(p, SpiralPiece)]


# --------------------------------------------------------------------------- geometry helpers


def segment_errors(tt, px, py, pz, ta, a, tb, b):
    """Cross-track, along-track and vertical errors of points against leg ``a -> b`` (§ 5.1)."""
    dur = tb - ta
    u = (tt - ta) / dur if dur else np.zeros_like(tt, dtype=np.float64)
    dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    rx, ry = px - a[0], py - a[1]
    ez = np.abs(pz - (a[2] + u * dz))
    length = np.hypot(dx, dy)
    if length == 0:
        d = np.hypot(rx, ry)
        return d, np.zeros_like(d), ez
    ex, ey = dx / length, dy / length
    xt = np.abs(rx * ey - ry * ex)
    at = np.abs((rx - u * dx) * ex + (ry - u * dy) * ey)
    return xt, at, ez


def sliding_centre(t, x, y, heading, ts: float, te: float):
    """Centre of the spiral: mean position over one full turn of heading centred on each fix (§ 5.2).

    For the fix at ``t_i`` with unwrapped heading ``H_i``, the window is ``[t_lo, t_hi]`` where the
    heading equals ``H_i - π`` and ``H_i + π``; positions are averaged over time on that window,
    positions and heading being linear between fixes. Defined only if the window fits in ``[ts, te]``.
    Returns ``cx, cy, defined, slice`` for the fixes whose time lies in ``[ts, te]``.
    """
    t = np.asarray(t, dtype=np.float64)
    lo_i = int(np.searchsorted(t, ts, side="left"))
    hi_i = int(np.searchsorted(t, te, side="right"))
    sl = slice(lo_i, hi_i)
    tt, xs, ys = t[sl], np.asarray(x[sl], dtype=np.float64), np.asarray(y[sl], dtype=np.float64)
    n = len(tt)
    nan = np.full(n, np.nan)
    if n < 2:
        return nan, nan.copy(), np.zeros(n, dtype=bool), sl
    h = np.asarray(heading[sl], dtype=np.float64)
    sign = 1.0 if h[-1] >= h[0] else -1.0
    sh = np.maximum.accumulate(sign * (h - h[0]))  # non-decreasing heading progress
    defined = (sh - np.pi >= 0.0) & (sh + np.pi <= sh[-1])
    # time at which the heading progress reaches a value (first crossing)
    uniq, first = np.unique(sh, return_index=True)
    def time_at(v):
        return np.interp(v, uniq, tt[first])
    t_lo = time_at(sh - np.pi)
    t_hi = time_at(sh + np.pi)
    # cumulative time integrals of x and y (trapezoids), evaluated exactly on linear pieces
    dt = np.diff(tt)
    ix = np.concatenate([[0.0], np.cumsum(dt * (xs[1:] + xs[:-1]) / 2)])
    iy = np.concatenate([[0.0], np.cumsum(dt * (ys[1:] + ys[:-1]) / 2)])

    def integral(v, cum, vals):
        k = np.clip(np.searchsorted(tt, v, side="right") - 1, 0, n - 2)
        f = v - tt[k]
        slope = (vals[k + 1] - vals[k]) / np.where(dt[k] > 0, dt[k], 1.0)
        return cum[k] + f * (vals[k] + 0.5 * slope * f)

    span = np.where(t_hi > t_lo, t_hi - t_lo, 1.0)
    cx = (integral(t_hi, ix, xs) - integral(t_lo, ix, xs)) / span
    cy = (integral(t_hi, iy, ys) - integral(t_lo, iy, ys)) / span
    defined &= t_hi > t_lo
    cx[~defined] = np.nan
    cy[~defined] = np.nan
    return cx, cy, defined, sl


# --------------------------------------------------------------------------- guarantees


def check_guarantees(flight: Flight, prep, tol: float = 1e-6) -> list[str]:
    """List of violations of § 5 by ``flight`` against the cleaned original track ``prep``."""
    out: list[str] = []
    eps_xt, eps_at, eps_v = flight.eps_xt + tol, flight.eps_at + tol, flight.eps_v + tol
    t = prep.t.astype(np.float64)
    x, y, z = prep.x, prep.y, prep.z
    tl = Timeline(flight)
    covered = np.zeros(len(t), dtype=bool)

    def sel(ta, tb):
        lo = np.searchsorted(t, ta, side="left")
        hi = np.searchsorted(t, tb, side="right")
        return slice(lo, hi)

    for p in tl.pieces:
        s = sel(p.ta, p.tb)
        if isinstance(p, GapPiece):
            inner = (t[s] > p.ta) & (t[s] < p.tb)
            if inner.any():
                out.append(f"gap [{p.ta},{p.tb}]: {int(inner.sum())} fixes inside")
            j = np.searchsorted(t, p.tb)
            if j < len(t) and t[j] == p.tb:
                d = np.abs(np.array([x[j], y[j], z[j]]) - np.array(p.end))
                if (d > 0.5 + tol).any():
                    out.append(f"gap end {p.tb}: error {d.max():.2f} m")
                covered[j] = True
            continue
        covered[s] = True
        if isinstance(p, SegmentPiece):
            xt, at, ez = segment_errors(t[s], x[s], y[s], z[s], p.ta, p.a, p.tb, p.b)
            if (xt > eps_xt).any():
                out.append(f"segment [{p.ta},{p.tb}]: cross-track {xt.max():.1f} m")
            if p.a[:2] != p.b[:2] and (at > eps_at).any():
                out.append(f"segment [{p.ta},{p.tb}]: along-track {at.max():.1f} m")
            if (ez > eps_v).any():
                out.append(f"segment [{p.ta},{p.tb}]: altitude {ez.max():.1f} m")
        elif isinstance(p, SpiralPiece):
            q = p.quarter_turns / 4.0
            if q == 0:
                out.append(f"spiral [{p.ta},{p.tb}]: zero turns")
                continue
            cx, cy, ok, ss = sliding_centre(t, x, y, prep.heading, p.ta, p.tb)
            mx, my, mz = p.centre(t[ss])
            for k in range(len(p.legs)):
                ka, kb = p.knots_t[k], p.knots_t[k + 1]
                m = ok & (t[ss] >= ka) & (t[ss] <= kb)
                if m.any():
                    a = tuple(p.knots_xyz[k])
                    b = tuple(p.knots_xyz[k + 1])
                    xt, at, _ = segment_errors(t[ss][m], cx[m], cy[m], np.zeros(m.sum()), ka, a, kb, b)
                    if (xt > eps_xt).any() or ((a[:2] != b[:2]) and (at > eps_at).any()):
                        out.append(f"spiral [{ka:.0f},{kb:.0f}]: centre {max(xt.max(), at.max()):.1f} m")
            ez = np.abs(z[ss] - mz)
            if (ez > eps_v).any():
                out.append(f"spiral [{p.ta},{p.tb}]: altitude {ez.max():.1f} m")
            if prep.heading is not None:
                i0 = np.searchsorted(t, p.ta)
                i1 = np.searchsorted(t, p.tb)
                if i1 < len(t) and t[i0] == p.ta and t[i1] == p.tb:
                    h = prep.heading[i1] - prep.heading[i0]
                    if abs(h - 2 * np.pi * q) > np.pi + tol:
                        out.append(f"spiral [{p.ta},{p.tb}]: turns {h / 2 / np.pi:.2f} vs {q:.2f}")
        elif isinstance(p, RawPiece):
            raw_t = p.t[1:]
            idx = np.searchsorted(t, raw_t)
            idx = np.minimum(idx, len(t) - 1)
            bad = t[idx] != raw_t
            if bad.any():
                out.append(f"raw [{p.ta},{p.tb}]: {int(bad.sum())} fixes without original")
            d = np.abs(np.column_stack([x[idx], y[idx], z[idx]]) - p.xyz[1:])
            if (d > 0.5 + tol).any():
                out.append(f"raw [{p.ta},{p.tb}]: error {d.max():.2f} m")
            inner = np.setdiff1d(t[s], p.t)
            if len(inner):
                out.append(f"raw [{p.ta},{p.tb}]: {len(inner)} original fixes not coded")
        elif isinstance(p, GroundPiece):
            d = np.hypot(x[s] - p.p[0], y[s] - p.p[1])
            ez = np.abs(z[s] - p.p[2])
            if (d > eps_xt).any() or (ez > eps_v).any():
                out.append(f"ground [{p.ta},{p.tb}]: {d.max():.1f} m, {ez.max():.1f} m")
    if not covered.all():
        out.append(f"{int((~covered).sum())} fixes not covered by the model")
    return out
