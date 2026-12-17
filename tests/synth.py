"""Synthetic tracks with known ground truth."""

from __future__ import annotations

import datetime as dt

import numpy as np

from flightcompact.geo import Projection
from flightcompact.igc import Track

LAT0, LON0 = 45.0, 6.0


def basic_flight(radius=30.0, turns=4.25, climb=2.0, drift=(1.0, 0.5), noise=0.0, seed=0) -> Track:
    """Glide east 120 s, left spiral, glide north 150 s (FORMAT_IGZ § 3.4), one fix per second."""
    rng = np.random.default_rng(seed)
    xs, ys, zs = [], [], []
    x, y, z = 0.0, 0.0, 1500.0
    for _ in range(120):  # glide east at 10 m/s, -1 m/s
        xs.append(x), ys.append(y), zs.append(z)
        x += 10.0
        z -= 1.0
    # spiral: centre to the left of the heading (north of the glider), counter-clockwise
    cx, cy = x, y + radius
    dur = int(round(2 * np.pi * radius / 9.0 * turns))
    th0 = -np.pi / 2
    for k in range(dur):
        th = th0 + 2 * np.pi * turns * k / dur
        xs.append(cx + radius * np.cos(th)), ys.append(cy + radius * np.sin(th)), zs.append(z)
        cx += drift[0]
        cy += drift[1]
        z += climb
    th = th0 + 2 * np.pi * turns
    x, y = cx + radius * np.cos(th), cy + radius * np.sin(th)
    head = th + np.pi / 2
    for _ in range(150):
        xs.append(x), ys.append(y), zs.append(z)
        x += 9.5 * np.cos(head)
        y += 9.5 * np.sin(head)
        z -= 1.0
    xs, ys, zs = np.asarray(xs), np.asarray(ys), np.asarray(zs)
    if noise:
        xs += rng.normal(0, noise, len(xs))
        ys += rng.normal(0, noise, len(ys))
        zs += rng.normal(0, noise / 2, len(zs))
    lat, lon = Projection(LAT0, LON0).inverse(xs, ys)
    n = len(xs)
    t = 12 * 3600 + np.arange(n, dtype=np.int64)
    alt = np.round(zs).astype(np.int64)
    return Track(date=dt.date(2026, 7, 12), t=t, lat=lat, lon=lon, alt_baro=alt - 20, alt_gnss=alt,
                 valid=np.ones(n, dtype=bool), meta={"pilot": "A. Pilot", "glider": "Ozone Zeno"},
                 src_hash=b"synthetc")


def spiral_duration(radius=30.0, turns=4.25) -> int:
    return int(round(2 * np.pi * radius / 9.0 * turns))
