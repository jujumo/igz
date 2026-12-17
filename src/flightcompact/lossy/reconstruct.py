"""Reconstruction of an IGC track from the model (FORMAT_IGZ § 8)."""

from __future__ import annotations

import numpy as np

from ..geo import Projection, from_igc_units
from ..igc import Track, write_igc
from .model import Flight, Timeline


def projection(flight: Flight) -> Projection:
    return Projection(from_igc_units(flight.lat0), from_igc_units(flight.lon0))


def sample_times(flight: Flight, period: int | None = None, tl: Timeline | None = None) -> np.ndarray:
    """Regular times ``k · period`` (relative to t0), none strictly inside a gap."""
    tl = tl or Timeline(flight)
    period = period or flight.period or 1
    times = np.arange(0, tl.t_end + 1, period, dtype=np.int64)
    if len(times) == 0 or times[-1] != tl.t_end:
        times = np.append(times, tl.t_end)
    keep = np.ones(len(times), dtype=bool)
    extra = []
    for ta, tb in tl.gaps():
        keep &= ~((times > ta) & (times < tb))
        extra.append(tb)
    times = np.unique(np.concatenate([times[keep], np.asarray(extra, dtype=np.int64)]))
    return times


def to_track(flight: Flight, period: int | None = None) -> Track:
    tl = Timeline(flight)
    times = sample_times(flight, period, tl)
    x, y, z, kind = tl.evaluate(times)
    ok = kind != 0
    times, x, y, z = times[ok], x[ok], y[ok], z[ok]
    lat, lon = projection(flight).inverse(x, y)
    zr = np.round(z).astype(np.int64)
    if flight.alt2 is not None:
        off, drift = flight.alt2
        z2 = np.round(z + off + drift * times / 3600.0).astype(np.int64)
    else:
        z2 = np.zeros_like(zr)
    baro, gnss = (zr, z2) if flight.alt_baro_ref else (z2, zr)
    return Track(date=flight.date, t=times + flight.t0, lat=lat, lon=lon, alt_baro=baro,
                 alt_gnss=gnss, valid=np.ones(len(times), dtype=bool), meta=dict(flight.meta))


def to_igc(flight: Flight, period: int | None = None) -> str:
    tr = to_track(flight, period)
    comments = [f"IGZ reconstructed track, format v{flight.version}, eps_xt={flight.eps_xt} m "
                f"eps_at={flight.eps_at} m eps_v={flight.eps_v} m"]
    return write_igc(tr, comments=comments)
