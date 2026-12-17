"""Encoder: constrained polyline fitting of segments and spirals (FORMAT_IGZ § 4, § 5, PLAN)."""

from __future__ import annotations

import math

import numpy as np

from ..igc import Track
from .model import Flight, Gap, Ground, Leg, Path, Raw, segment_errors, sliding_centre
from .preprocess import Params, Prepared, ground_windows, prepare
from .segment import detect_spirals

_TOL = 1e-9


def _q_floor(v: float, step: float, lo: int, hi: int) -> int:
    return int(max(lo, min(hi, math.floor(v / step + 1e-9))))


def _q_ceil(v: float, step: float, lo: int, hi: int) -> int:
    return int(max(lo, min(hi, math.ceil(v / step - 1e-9))))


def _sat(v: float, lo: int, hi: int) -> int:
    return int(max(lo, min(hi, round(v))))


class _Encoder:
    def __init__(self, prep: Prepared, params: Params):
        self.p = prep
        self.par = params
        self.t = prep.t.astype(np.float64)
        self.x, self.y, self.z = prep.x, prep.y, prep.z
        self.elements: list = []
        self.legs: list[Leg] = []
        self.raw: Raw | None = None
        self.state = (0, 0, 0, int(round(prep.z[0])))

    # ------------------------------------------------------------------ emission

    def _flush_path(self):
        if self.legs:
            self.elements.append(Path(self.legs))
            self.legs = []

    def _flush_raw(self):
        if self.raw is not None:
            self.elements.append(self.raw)
            self.raw = None

    def flush(self):
        self._flush_path()
        self._flush_raw()

    def add_leg(self, leg: Leg):
        self._flush_raw()
        self.legs.append(leg)
        t, x, y, z = self.state
        self.state = (t + leg.dt, x + leg.dx, y + leg.dy, z + leg.dz)

    def add_raw(self, i: int):
        self._flush_path()
        if self.raw is None:
            self.raw = Raw([], [], [], [])
        s = (int(self.p.t[i]), int(round(self.x[i])), int(round(self.y[i])), int(round(self.z[i])))
        self.raw.t.append(s[0])
        self.raw.x.append(s[1])
        self.raw.y.append(s[2])
        self.raw.z.append(s[3])
        self.state = s

    def add_other(self, el):
        self.flush()
        self.elements.append(el)

    # ------------------------------------------------------------------ performance figures

    def _perf(self, i: int, k: int, dev: np.ndarray) -> dict:
        v = self.p.v[i:k + 1]
        vz = self.p.vz[i:k + 1]
        return dict(
            v_min=_q_floor(v.min(), 0.5, 0, 255), v_max=_q_ceil(v.max(), 0.5, 0, 255),
            vz_min=_q_floor(vz.min(), 0.1, -127, 127), vz_max=_q_ceil(vz.max(), 0.1, -127, 127),
            dev_mean=_sat(dev.mean(), 0, 255), dev_std=_sat(dev.std(), 0, 255),
        )

    # ------------------------------------------------------------------ greedy fitter

    def _node(self, i: int, k: int, a, px, py, pz):
        """Least-squares end node of a leg from ``a`` (at fix ``i``) over fixes ``i+1..k``."""
        ta = self.t[i]
        s = slice(i + 1, k + 1)
        u = (self.t[s] - ta) / (self.t[k] - ta)
        uu = float(np.dot(u, u))
        ok = ~np.isnan(px[s])
        if ok.any():
            uo = u[ok]
            den = float(np.dot(uo, uo))
            bx = a[1] + float(np.dot(uo, px[s][ok] - a[1])) / den
            by = a[2] + float(np.dot(uo, py[s][ok] - a[2])) / den
        else:
            bx, by = a[1], a[2]
        bz = a[3] + float(np.dot(u, pz[s] - a[3])) / uu
        return (int(self.p.t[k]), int(round(bx)), int(round(by)), int(round(bz)))

    def _test(self, i: int, k: int, a, px, py, pz):
        b = self._node(i, k, a, px, py, pz)
        s = slice(i, k + 1)
        tt = self.t[s]
        ok = ~np.isnan(px[s])
        xt, at, ez = segment_errors(tt, np.where(ok, px[s], a[1]), np.where(ok, py[s], a[2]), pz[s],
                                    a[0], a[1:], b[0], b[1:])
        par = self.par
        if (ez > par.eps_v + _TOL).any():
            return None
        if (xt[ok] > par.eps_xt + _TOL).any():
            return None
        if (a[1], a[2]) != (b[1], b[2]) and (at[ok] > par.eps_at + _TOL).any():
            return None
        return b

    def _greedy(self, i: int, j: int, a, px, py, pz, min_dur: float = 0.0):
        """Largest ``k`` in ``(i, j]`` such that the leg from ``a`` over fixes ``i..k`` holds."""
        t = self.t
        lo = i + 1
        if min_dur > 0:
            lo = int(np.searchsorted(t, t[i] + min_dur - _TOL, side="left"))
            lo = min(max(lo, i + 1), j)
        b = self._test(i, lo, a, px, py, pz)
        if b is None:
            return None, None
        good, gb = lo, b
        step = 1
        bad = None
        while good < j:
            cand = min(good + step, j)
            b = self._test(i, cand, a, px, py, pz)
            if b is None:
                bad = cand
                break
            good, gb = cand, b
            step *= 2
        if bad is not None:
            while bad - good > 1:
                mid = (good + bad) // 2
                b = self._test(i, mid, a, px, py, pz)
                if b is None:
                    bad = mid
                else:
                    good, gb = mid, b
        return good, gb

    # ------------------------------------------------------------------ pieces

    def fit_segments(self, i: int, j: int):
        """Segments (or RAW) over fixes ``i..j``; the state is at fix ``i``."""
        while i < j:
            a = self.state
            k, b = self._greedy(i, j, a, self.x, self.y, self.z)
            if k is None or k - i <= self.par.raw_max_fixes:
                kk = i + 1 if k is None else k
                for m in range(i + 1, kk + 1):
                    self.add_raw(m)
                i = kk
                continue
            s = slice(i, k + 1)
            xt, _, _ = segment_errors(self.t[s], self.x[s], self.y[s], self.z[s], a[0], a[1:], b[0], b[1:])
            leg = Leg(dt=b[0] - a[0], dx=b[1] - a[1], dy=b[2] - a[2], dz=b[3] - a[3], turns=0,
                      **self._perf(i, k, xt))
            self.add_leg(leg)
            i = k

    def fit_spiral(self, s: int, e: int) -> bool:
        """Spiral run over fixes ``s..e``: link, spiral legs, link. False if it cannot be fitted."""
        p = self.p
        t = self.t
        h_total = p.heading[e] - p.heading[s]
        q_total = int(round(4 * h_total / (2 * np.pi)))
        if q_total == 0:
            self.fail_reason = "zero turns"
            return False
        period = (t[e] - t[s]) / (abs(q_total) / 4.0)
        cx, cy, ok, ss = sliding_centre(t, self.x, self.y, p.heading, t[s], t[e])
        if ss.start != s or ss.stop != e + 1 or ok.sum() < 2:
            self.fail_reason = "centre undefined"
            return False
        px = np.full(len(t), np.nan)
        py = np.full(len(t), np.nan)
        px[s:e + 1] = cx
        py[s:e + 1] = cy
        # centre at entry, extrapolated from the first two turns
        tt = t[s:e + 1]
        m = ok & (tt <= t[s] + 2 * period)
        if m.sum() >= 2:
            cxs, cys = np.polyfit(tt[m] - t[s], cx[m], 1), np.polyfit(tt[m] - t[s], cy[m], 1)
            c0 = (cxs[1], cys[1])
        else:
            first = np.argmax(ok)
            c0 = (cx[first], cy[first])
        t0, x0, y0, z0 = self.state
        c0i = (int(round(c0[0])), int(round(c0[1])))
        entry = Leg(dt=0, dx=c0i[0] - x0, dy=c0i[1] - y0)
        node = (t0, c0i[0], c0i[1], z0)
        legs: list[Leg] = []
        bounds: list[tuple[int, int, tuple, tuple]] = []
        i = s
        while i < e:
            k = b = None
            for frac in (1.0, 0.5, 0.25):
                k, b = self._greedy(i, e, node, px, py, self.z, min_dur=period * frac)
                if k is not None:
                    break
            if k is None:
                self.fail_reason = f"leg of one turn fails at t={t[i]:.0f}"
                return False
            # avoid a final leg much shorter than one turn
            if k < e and t[e] - t[k] < period:
                k2, b2 = self._greedy_exact(i, e, node, px, py)
                if b2 is not None:
                    k, b = k2, b2
            bounds.append((i, k, node, b))
            node = b
            i = k
        h0 = p.heading[s]
        cum_prev = 0
        sign = 1 if q_total > 0 else -1
        for (i, k, a, b) in bounds:
            cum = int(round(4 * (p.heading[k] - h0) / (2 * np.pi)))
            q = cum - cum_prev
            cum_prev = cum
            if q == 0:
                q = sign
            sl = slice(i, k + 1)
            u = (t[sl] - a[0]) / (b[0] - a[0])
            mx = a[1] + u * (b[1] - a[1])
            my = a[2] + u * (b[2] - a[2])
            dev = np.hypot(self.x[sl] - mx, self.y[sl] - my)
            legs.append(Leg(dt=b[0] - a[0], dx=b[1] - a[1], dy=b[2] - a[2], dz=b[3] - a[3], turns=q,
                            **self._perf(i, k, dev)))
        q_sum = sum(g.turns for g in legs) / 4.0
        if abs(h_total - 2 * np.pi * q_sum) > np.pi:
            self.fail_reason = "turn count"
            return False
        exit_xy = (int(round(self.x[e])), int(round(self.y[e])))
        self.add_leg(entry)
        for g in legs:
            self.add_leg(g)
        _, xe, ye, _ = self.state
        self.add_leg(Leg(dt=0, dx=exit_xy[0] - xe, dy=exit_xy[1] - ye))
        return True

    def _greedy_exact(self, i, e, node, px, py):
        b = self._test(i, e, node, px, py, self.z)
        return (e, b) if b is not None else (None, None)

    def try_ground(self, s: int, e: int) -> bool:
        t, x, y, z = self.state
        sl = slice(s, e + 1)
        if (np.hypot(self.x[sl] - x, self.y[sl] - y) > self.par.eps_xt).any():
            return False
        if (np.abs(self.z[sl] - z) > self.par.eps_v).any():
            return False
        self.add_other(Ground(int(self.p.t[e]) - t))
        self.state = (int(self.p.t[e]), x, y, z)
        return True

    # ------------------------------------------------------------------ driver

    def run(self):
        p, par = self.p, self.par
        for n, (pa, pb) in enumerate(p.portions):
            if n > 0:
                t, x, y, z = self.state
                tgt = (int(p.t[pa]), int(round(self.x[pa])), int(round(self.y[pa])), int(round(self.z[pa])))
                self.add_other(Gap(tgt[0] - t, tgt[1] - x, tgt[2] - y, tgt[3] - z))
                self.state = tgt
            events = [("spiral", r.start, r.end) for r in detect_spirals(p, par, pa, pb)]
            for g0, g1 in ground_windows(p, pa, pb, par):
                if not any(not (g1 < s or g0 > e) for _, s, e in events):
                    events.append(("ground", g0, g1))
            events.sort(key=lambda ev: ev[1])
            cur = pa
            for kind, s, e in events:
                if s < cur:
                    continue
                if s > cur:
                    self.fit_segments(cur, s)
                done = self.fit_spiral(s, e) if kind == "spiral" else self.try_ground(s, e)
                if not done:
                    self.fit_segments(s, e)
                cur = e
            if cur < pb:
                self.fit_segments(cur, pb)
        self.flush()
        return self.elements


def _alt2_model(prep: Prepared) -> tuple[int, int] | None:
    if prep.alt2 is None:
        return None
    d = prep.alt2 - prep.z
    th = prep.t / 3600.0
    if len(d) >= 2 and np.ptp(th) > 0:
        drift, off = np.polyfit(th, d, 1)
    else:
        drift, off = 0.0, float(np.mean(d))
    return int(round(off)), int(round(drift))


def encode_prepared(prep: Prepared, params: Params | None = None) -> Flight:
    par = params or Params()
    enc = _Encoder(prep, par)
    elements = enc.run()
    meta = {k: v for k, v in prep.meta.items() if k in ("pilot", "glider", "logger", "site", "class")}
    return Flight(
        date=prep.date, t0=prep.t0, lat0=prep.lat0, lon0=prep.lon0, z0=int(round(prep.z[0])),
        period=prep.period, eps_xt=par.eps_xt, eps_at=par.eps_at, eps_v=par.eps_v,
        alt_baro_ref=prep.alt_baro_ref, alt2=_alt2_model(prep), trimmed=prep.trimmed,
        src_hash=prep.src_hash, meta=meta, elements=elements,
    )


def encode_track(track: Track, params: Params | None = None) -> tuple[Flight, Prepared]:
    par = params or Params()
    prep = prepare(track, par)
    return encode_prepared(prep, par), prep
