"""Similarity metrics between the original track and the model (FORMAT_IGZ § 9)."""

from __future__ import annotations

import dataclasses
import math

import numpy as np

from .model import (K_GROUND, K_NONE, K_RAW, K_SEGMENT, Flight, Timeline,
                    check_guarantees, sliding_centre)
from .preprocess import Params, Prepared, derive
from .segment import detect_spirals

# Noticeable error for each metric (the τ_i of § 9). All weights are equal.
SCALES = {
    "vert_rms": 5.0,  # m
    "horiz_rms": 10.0,  # m, segments only
    "frechet": 25.0,  # m, segments only
    "centre_rms": 10.0,  # m
    "radius_err": 5.0,  # m
    "turns_err": 0.5,  # turns
    "vario_rmse": 0.5,  # m/s, 10 s smoothing
    "speed_rmse": 1.0,  # m/s, segments only
    "heading_rms": 10.0,  # degrees, segments only
    "spiral_iou_loss": 0.1,  # 1 - IoU
    "gain_err": 10.0,  # m per thermal
    "drift_err": 0.3,  # m/s per thermal
    "distance_rel": 0.02,  # relative error on distance flown
    "max_alt_err": 10.0,  # m
}


def _stats(e: np.ndarray, prefix: str) -> dict[str, float]:
    if len(e) == 0:
        return {}
    return {f"{prefix}_rms": float(np.sqrt(np.mean(e ** 2))),
            f"{prefix}_p95": float(np.percentile(e, 95)),
            f"{prefix}_max": float(np.max(e))}


def discrete_frechet(p: np.ndarray, q: np.ndarray) -> float:
    """Discrete Fréchet distance between two polylines (n×2, m×2), by anti-diagonals."""
    n, m = len(p), len(q)
    if n == 0 or m == 0:
        return 0.0
    d = np.hypot(p[:, None, 0] - q[None, :, 0], p[:, None, 1] - q[None, :, 1])
    ca = np.full((n, m), np.inf)
    ca[0, 0] = d[0, 0]
    for k in range(1, n + m - 1):
        i = np.arange(max(0, k - m + 1), min(n, k + 1))
        j = k - i
        best = np.full(len(i), np.inf)
        mi = i > 0
        best[mi] = np.minimum(best[mi], ca[i[mi] - 1, j[mi]])
        mj = j > 0
        best[mj] = np.minimum(best[mj], ca[i[mj], j[mj] - 1])
        mij = mi & mj
        best[mij] = np.minimum(best[mij], ca[i[mij] - 1, j[mij] - 1])
        ca[i, j] = np.maximum(best, d[i, j])
    return float(ca[-1, -1])


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    d = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    return list(zip(np.nonzero(d == 1)[0].tolist(), (np.nonzero(d == -1)[0] - 1).tolist()))


def _iou(a: list[tuple[int, int]], b: list[tuple[int, int]], n: int) -> float:
    ma = np.zeros(n, dtype=bool)
    mb = np.zeros(n, dtype=bool)
    for s, e in a:
        ma[s:e + 1] = True
    for s, e in b:
        mb[s:e + 1] = True
    union = (ma | mb).sum()
    return 1.0 if union == 0 else float((ma & mb).sum() / union)


def score(metrics: dict[str, float]) -> float:
    keys = [k for k in SCALES if k in metrics and not math.isnan(metrics[k])]
    if not keys:
        return 1.0
    return float(math.exp(-sum(metrics[k] / SCALES[k] for k in keys) / len(keys)))


def evaluate(flight: Flight, prep: Prepared, params: Params | None = None) -> dict[str, float]:
    """All § 9 metrics, the composite score ``S`` and the number of guarantee violations."""
    par = params or Params()
    tl = Timeline(flight)
    t = prep.t.astype(np.float64)
    x, y, z, kind = tl.evaluate(t)
    ok = kind != K_NONE
    out: dict[str, float] = {"fixes": float(len(t)), "coverage": float(ok.mean()) if len(t) else 0.0}

    # synchronised geometry
    ez = np.abs(z[ok] - prep.z[ok])
    out.update(_stats(ez, "vert"))
    seg = ok & np.isin(kind, (K_SEGMENT, K_RAW, K_GROUND))
    eh = np.hypot(x[seg] - prep.x[seg], y[seg] - prep.y[seg])
    out.update(_stats(eh, "horiz"))

    # unsynchronised geometry, segments only
    fr = 0.0
    for s, e in _runs(seg):
        idx = np.arange(s, e + 1)
        if len(idx) > 800:
            idx = idx[np.linspace(0, len(idx) - 1, 800).astype(int)]
        fr = max(fr, discrete_frechet(np.column_stack([prep.x[idx], prep.y[idx]]),
                                      np.column_stack([x[idx], y[idx]])))
    out["frechet"] = fr

    # spirals and thermals
    c_err, r_err, n_err, g_err, d_err = [], [], [], [], []
    for sp in tl.spirals():
        q = sp.quarter_turns / 4.0
        if q == 0:
            continue
        cx, cy, dfd, ss = sliding_centre(t, prep.x, prep.y, prep.heading, sp.ta, sp.tb)
        mx, my, _ = sp.centre(t[ss])
        if dfd.any():
            c_err.append(np.hypot(cx[dfd] - mx[dfd], cy[dfd] - my[dfd]))
            r_orig = np.hypot(prep.x[ss][dfd] - cx[dfd], prep.y[ss][dfd] - cy[dfd]).mean()
            w = np.diff(sp.knots_t)
            r_model = float(np.dot(w, [g.dev_mean for g in sp.legs]) / w.sum())
            r_err.append(abs(r_orig - r_model))
            first, last = np.argmax(dfd), len(dfd) - 1 - np.argmax(dfd[::-1])
            tt = t[ss]
            if tt[last] > tt[first]:
                drift_o = np.hypot(cx[last] - cx[first], cy[last] - cy[first]) / (tt[last] - tt[first])
                k = sp.knots_xyz
                drift_m = np.hypot(k[-1, 0] - k[0, 0], k[-1, 1] - k[0, 1]) / (sp.tb - sp.ta)
                d_err.append(abs(drift_o - drift_m))
        i0, i1 = np.searchsorted(t, sp.ta), np.searchsorted(t, sp.tb)
        if i1 < len(t):
            h = (prep.heading[i1] - prep.heading[i0]) / (2 * np.pi)
            n_err.append(abs(h - q))
            g_err.append(abs((prep.z[i1] - prep.z[i0]) - (sp.knots_xyz[-1, 2] - sp.knots_xyz[0, 2])))
    if c_err:
        c = np.concatenate(c_err)
        out["centre_rms"] = float(np.sqrt(np.mean(c ** 2)))
        out["centre_max"] = float(c.max())
        out["radius_err"] = float(np.mean(r_err))
    if n_err:
        out["turns_err"] = float(np.mean(n_err))
        out["gain_err"] = float(np.mean(g_err))
    if d_err:
        out["drift_err"] = float(np.mean(d_err))
    out["spirals"] = float(len(tl.spirals()))

    # dynamics: derivatives of the reconstruction at the original times
    xr = np.where(ok, x, prep.x)
    yr = np.where(ok, y, prep.y)
    zr = np.where(ok, z, prep.z)
    vo, vzo, ho, _ = derive(prep.t, prep.x, prep.y, prep.z, prep.portions, 10.0)
    vr, vzr, hr, _ = derive(prep.t, xr, yr, zr, prep.portions, 10.0)
    out["vario_rmse"] = float(np.sqrt(np.mean((vzo[ok] - vzr[ok]) ** 2)))
    if ok.sum() > 2 and np.std(vzo[ok]) > 0 and np.std(vzr[ok]) > 0:
        out["vario_corr"] = float(np.corrcoef(vzo[ok], vzr[ok])[0, 1])
    vs, vzs, hs, rs = derive(prep.t, xr, yr, zr, prep.portions, par.w_s)
    if seg.any():
        out["speed_rmse"] = float(np.sqrt(np.mean((prep.v[seg] - vs[seg]) ** 2)))
        moving = seg & (prep.v > 3.0)
        if moving.any():
            dh = np.angle(np.exp(1j * (prep.heading[moving] - hs[moving])))
            out["heading_rms"] = float(np.degrees(np.sqrt(np.mean(dh ** 2))))

    # structure: re-segment the reconstruction
    recon = dataclasses.replace(prep, x=xr, y=yr, z=zr, v=vs, vz=vzs, heading=hs, turn_rate=rs)
    a = [(r.start, r.end) for r in detect_spirals(prep, par)]
    b = [(r.start, r.end) for r in detect_spirals(recon, par)]
    out["spiral_iou"] = _iou(a, b, len(t))
    out["spiral_iou_loss"] = 1.0 - out["spiral_iou"]

    # flight quantities
    def length(px, py, m):
        dd = np.hypot(np.diff(px), np.diff(py))
        return float(dd[m[1:] & m[:-1]].sum())

    lo = length(prep.x, prep.y, ok)
    lr = length(xr, yr, ok)
    out["distance"] = lo
    out["distance_rel"] = abs(lr - lo) / lo if lo > 0 else 0.0
    out["max_alt_err"] = float(abs(np.max(prep.z[ok]) - np.max(zr[ok]))) if ok.any() else 0.0
    gain_o = float(np.clip(np.diff(_smooth(prep.z, 10)), 0, None).sum())
    gain_r = float(np.clip(np.diff(_smooth(zr, 10)), 0, None).sum())
    out["cum_gain_rel"] = abs(gain_r - gain_o) / gain_o if gain_o > 0 else 0.0
    do = np.hypot(prep.x - prep.x[0], prep.y - prep.y[0]).max()
    dr = np.hypot(xr - xr[0], yr - yr[0]).max()
    out["max_dist_err"] = float(abs(do - dr))

    out["violations"] = float(len(check_guarantees(flight, prep)))
    out["S"] = score(out)
    return out


def _smooth(v: np.ndarray, n: int) -> np.ndarray:
    if len(v) < n:
        return v
    k = np.ones(n) / n
    return np.convolve(v, k, mode="valid")
