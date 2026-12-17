"""Local stereographic projection (FORMAT_IGZ § 2)."""

from __future__ import annotations

import numpy as np

WGS84_A = 6378137.0
WGS84_E2 = 0.00669437999014


def gaussian_radius(lat0_deg: float) -> float:
    """Gaussian radius of curvature of WGS84 at latitude ``lat0``, m."""
    s = np.sin(np.radians(lat0_deg))
    return WGS84_A * np.sqrt(1 - WGS84_E2) / (1 - WGS84_E2 * s * s)


class Projection:
    """Stereographic projection onto the plane tangent at ``(lat0, lon0)``, in metres."""

    def __init__(self, lat0: float, lon0: float):
        self.lat0 = float(lat0)
        self.lon0 = float(lon0)
        self.r0 = float(gaussian_radius(lat0))
        self._s0 = np.sin(np.radians(lat0))
        self._c0 = np.cos(np.radians(lat0))

    def forward(self, lat, lon):
        phi = np.radians(np.asarray(lat, dtype=np.float64))
        dl = np.radians(np.asarray(lon, dtype=np.float64) - self.lon0)
        sp, cp, cd = np.sin(phi), np.cos(phi), np.cos(dl)
        k = 2.0 / (1.0 + self._s0 * sp + self._c0 * cp * cd)
        x = self.r0 * k * cp * np.sin(dl)
        y = self.r0 * k * (self._c0 * sp - self._s0 * cp * cd)
        return x, y

    def inverse(self, x, y):
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        rho = np.hypot(x, y)
        c = 2.0 * np.arctan(rho / (2.0 * self.r0))
        sc, cc = np.sin(c), np.cos(c)
        with np.errstate(invalid="ignore", divide="ignore"):
            ratio = np.where(rho > 0, y * sc * self._c0 / np.where(rho > 0, rho, 1.0), 0.0)
        lat = np.degrees(np.arcsin(np.clip(cc * self._s0 + ratio, -1.0, 1.0)))
        lon = self.lon0 + np.degrees(np.arctan2(x * sc, rho * self._c0 * cc - y * self._s0 * sc))
        lon = np.where(rho > 0, lon, self.lon0)
        lon = (lon + 180.0) % 360.0 - 180.0
        return lat, lon


def to_igc_units(deg: float) -> int:
    """Degrees -> 1/60000 degree (1/1000 minute, IGC unit)."""
    return int(round(deg * 60000.0))


def from_igc_units(v: int) -> float:
    return v / 60000.0
