"""Lossless baseline: B fixes at IGC resolution, second-order deltas, varints, zstd (FORMAT_IGZ § 6.5).

The baseline keeps time, latitude and longitude (1/1000 minute, ``LAD``/``LOD`` extras dropped),
validity, pressure and GNSS altitudes of every fix. It is the size a lossy format must beat.
"""

from __future__ import annotations

import numpy as np
import zstandard

from .lossy.codec import Writer
from .igc import Track


def baseline_raw(track: Track) -> bytes:
    """Delta-coded columns as varints, before entropy coding (to be compressed alone or as a pack)."""
    cols = [
        track.t.astype(np.int64),
        np.round(track.lat * 60000).astype(np.int64),
        np.round(track.lon * 60000).astype(np.int64),
        track.alt_baro.astype(np.int64),
        track.alt_gnss.astype(np.int64),
        track.valid.astype(np.int64),
    ]
    w = Writer()
    w.uv(len(track.t))
    # column-wise: second-order deltas for t, lat, lon, altitudes; first-order for validity
    for k, c in enumerate(cols):
        d = np.diff(c, prepend=0)
        if k < 5:
            d = np.diff(d, prepend=0)
        for v in d.tolist():
            w.sv(v)
    return w.bytes()


def baseline_bytes(track: Track, level: int = 19) -> bytes:
    return zstandard.ZstdCompressor(level=level).compress(baseline_raw(track))


def baseline_size(track: Track, level: int = 19) -> int:
    return len(baseline_bytes(track, level))
