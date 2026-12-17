"""Cleaning and derived quantities (FORMAT_IGZ § 4, step 1)."""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field

import numpy as np

from ..geo import Projection, from_igc_units, to_igc_units
from ..igc import Track


@dataclass
class Params:
    """Encoder parameters. Tolerances go in the file header, the others only drive the encoder."""

    eps_xt: int = 25
    eps_at: int = 50
    eps_v: int = 10
    w_s: float = 5.0  # smoothing window for derivatives, s
    v_out: float = 40.0  # outlier rejection, m/s
    vz_out: float = 25.0
    gap_min: float = 10.0  # at least this, and at least 3 sampling periods
    v_takeoff: float = 3.0
    t_takeoff: float = 10.0
    t_ground: float = 60.0  # minimum duration of an intermediate GROUND element
    tr_in: float = 12.0  # deg/s
    tr_out: float = 6.0  # deg/s
    t_out: float = 5.0  # s
    turns_min: float = 1.5
    trim: bool = True
    anonymise: bool = False
    raw_max_fixes: int = 2  # a leg covering this many fixes or fewer is emitted as RAW


@dataclass
class Prepared:
    """Cleaned track in the local frame, with derived quantities.

    ``t`` is relative to ``t0`` (seconds since 00:00 UTC on ``date`` of the first kept fix).
    """

    date: _dt.date
    t0: int
    lat0: int  # 1/60000 degree
    lon0: int
    proj: Projection
    t: np.ndarray  # int64, relative to t0
    x: np.ndarray
    y: np.ndarray
    z: np.ndarray  # reference altitude
    alt_baro_ref: bool
    alt2: np.ndarray | None  # the other altitude, if usable
    period: int
    portions: list[tuple[int, int]]  # inclusive index ranges separated by recording gaps
    v: np.ndarray = field(default=None)  # ground speed, m/s
    vz: np.ndarray = field(default=None)
    heading: np.ndarray = field(default=None)  # unwrapped, rad, per portion
    turn_rate: np.ndarray = field(default=None)  # rad/s
    trimmed: bool = False
    meta: dict[str, str] = field(default_factory=dict)
    src_hash: bytes = b"\0" * 8

    def __len__(self) -> int:
        return len(self.t)

    @property
    def xy(self) -> np.ndarray:
        return np.column_stack([self.x, self.y])


def _usable(alt: np.ndarray) -> bool:
    return len(alt) > 0 and np.mean(alt == 0) < 0.5


def _portions(t: np.ndarray, gap: float) -> list[tuple[int, int]]:
    if len(t) == 0:
        return []
    cut = np.nonzero(np.diff(t) > gap)[0]
    starts = np.concatenate([[0], cut + 1])
    ends = np.concatenate([cut, [len(t) - 1]])
    return [(int(a), int(b)) for a, b in zip(starts, ends)]


def derive(t, x, y, z, portions, w_s):
    """Smoothed ground speed, vertical speed, unwrapped heading and turn rate."""
    n = len(t)
    v = np.zeros(n)
    vz = np.zeros(n)
    head = np.zeros(n)
    rate = np.zeros(n)
    tf = t.astype(np.float64)
    for a, b in portions:
        tt = tf[a:b + 1]
        idx = np.arange(len(tt))
        lo = np.searchsorted(tt, tt - w_s / 2.0, side="left")
        hi = np.searchsorted(tt, tt + w_s / 2.0, side="right") - 1
        # at least one neighbour on each side when possible
        lo = np.minimum(lo, np.maximum(idx - 1, 0))
        hi = np.maximum(hi, np.minimum(idx + 1, len(tt) - 1))
        dt = tt[hi] - tt[lo]
        ok = dt > 0
        dts = np.where(ok, dt, 1.0)
        xs, ys, zs = x[a:b + 1], y[a:b + 1], z[a:b + 1]
        vx = np.where(ok, (xs[hi] - xs[lo]) / dts, 0.0)
        vy = np.where(ok, (ys[hi] - ys[lo]) / dts, 0.0)
        v[a:b + 1] = np.hypot(vx, vy)
        vz[a:b + 1] = np.where(ok, (zs[hi] - zs[lo]) / dts, 0.0)
        psi = np.arctan2(vy, vx)
        # hold the heading when nearly stationary, so that noise does not add turns
        slow = v[a:b + 1] < 1.5
        if slow.any() and not slow.all():
            keep = np.where(~slow, idx, 0)
            keep = np.maximum.accumulate(keep)
            first = np.argmax(~slow)
            keep[:first] = first
            psi = psi[keep]
        h = np.unwrap(psi)
        head[a:b + 1] = h
        r = np.where(ok, (h[hi] - h[lo]) / dts, 0.0)
        r[slow] = 0.0
        rate[a:b + 1] = r
    return v, vz, head, rate


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Inclusive index ranges where ``mask`` is True."""
    if len(mask) == 0:
        return []
    d = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    starts = np.nonzero(d == 1)[0]
    ends = np.nonzero(d == -1)[0] - 1
    return list(zip(starts.tolist(), ends.tolist()))


def prepare(track: Track, params: Params | None = None) -> Prepared:
    """Clean a track, trim ground time and project it to the local frame."""
    p = params or Params()
    t = track.t.copy()
    lat, lon = track.lat.copy(), track.lon.copy()
    baro, gnss = track.alt_baro.astype(np.float64), track.alt_gnss.astype(np.float64)

    keep = np.ones(len(t), dtype=bool)
    if len(t) and np.mean(track.valid) >= 0.5:
        keep &= track.valid
    # GNSS altitude may be zero on invalid fixes; reference altitude choice
    use_gnss = _usable(track.alt_gnss[keep]) if keep.any() else False
    z_all = gnss if use_gnss else baro
    alt2_all = None
    if use_gnss and _usable(track.alt_baro[keep]):
        alt2_all = baro
    elif not use_gnss and _usable(track.alt_gnss[keep]):
        alt2_all = gnss
    if use_gnss:
        keep &= gnss != 0

    idx = np.nonzero(keep)[0]
    # strictly increasing time (duplicate fixes: keep the first)
    if len(idx):
        tt = t[idx]
        inc = np.concatenate([[True], tt[1:] > np.maximum.accumulate(tt)[:-1]])
        idx = idx[inc]

    # outliers by implied speed, against the last kept fix
    if len(idx):
        tmp = Projection(lat[idx[0]], lon[idx[0]])
        xx, yy = tmp.forward(lat[idx], lon[idx])
        zz = z_all[idx]
        tt = t[idx]
        good = np.zeros(len(idx), dtype=bool)
        good[0] = True
        last = 0
        rejected = 0
        for i in range(1, len(idx)):
            dt = tt[i] - tt[last]
            dh = np.hypot(xx[i] - xx[last], yy[i] - yy[last])
            dv = abs(zz[i] - zz[last])
            if (dh <= p.v_out * dt and dv <= p.vz_out * dt) or rejected >= 10:
                good[i] = True
                last = i
                rejected = 0
            else:
                rejected += 1
        idx = idx[good]

    period = track.period
    gap = max(p.gap_min, 3.0 * period)

    # take-off / landing trimming
    trimmed = False
    if p.trim and len(idx) > 2:
        tmp = Projection(lat[idx[0]], lon[idx[0]])
        xx, yy = tmp.forward(lat[idx], lon[idx])
        tt = t[idx]
        por = _portions(tt, gap)
        v, *_ = derive(tt, xx, yy, z_all[idx], por, p.w_s)
        runs = [(a, b) for a, b in _runs(v > p.v_takeoff) if tt[b] - tt[a] >= p.t_takeoff]
        if runs:
            a, b = runs[0][0], runs[-1][1]
            if a > 0 or b < len(idx) - 1:
                trimmed = True
            idx = idx[a:b + 1]

    if len(idx) == 0:
        raise ValueError("no usable fix in track")

    lat0 = to_igc_units(lat[idx[0]])
    lon0 = to_igc_units(lon[idx[0]])
    proj = Projection(from_igc_units(lat0), from_igc_units(lon0))
    x, y = proj.forward(lat[idx], lon[idx])
    tabs = t[idx]
    day_shift, t0 = divmod(int(tabs[0]), 86400)
    date = track.date + _dt.timedelta(days=day_shift)
    trel = (tabs - tabs[0]).astype(np.int64)
    z = z_all[idx].astype(np.float64)
    por = _portions(trel, gap)
    v, vz, head, rate = derive(trel, x, y, z, por, p.w_s)
    meta = dict(track.meta)
    if p.anonymise:
        meta.pop("pilot", None)
    return Prepared(
        date=date, t0=t0, lat0=lat0, lon0=lon0, proj=proj, t=trel, x=x, y=y, z=z,
        alt_baro_ref=not use_gnss, alt2=None if alt2_all is None else alt2_all[idx].astype(np.float64),
        period=period, portions=por, v=v, vz=vz, heading=head, turn_rate=rate, trimmed=trimmed,
        meta=meta, src_hash=track.src_hash,
    )


def ground_windows(prep: Prepared, a: int, b: int, params: Params) -> list[tuple[int, int]]:
    """Stationary candidate windows inside fixes ``a..b`` (low speed for at least ``t_ground``)."""
    out = []
    for s, e in _runs(prep.v[a:b + 1] < params.v_takeoff):
        s, e = s + a, e + a
        if prep.t[e] - prep.t[s] >= params.t_ground:
            out.append((s, e))
    return out
