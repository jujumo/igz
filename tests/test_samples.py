"""End-to-end tests on the sample tracks (``scripts/fetch_samples.sh``); skipped when absent."""

from functools import lru_cache
from pathlib import Path

import numpy as np
import pytest

from flightcompact.lossy.codec import decode_flight, encode_flight
from flightcompact.lossy.fit import encode_track
from flightcompact.igc import parse_igc, read_igc
from flightcompact.lossy.model import K_SPIRAL, Timeline, check_guarantees
from flightcompact.lossy.pack import PackReader, append_pack, write_pack
from flightcompact.lossy.reconstruct import to_igc

SAMPLES = sorted((Path(__file__).parent.parent / "data" / "samples").glob("*/*.igc"))
pytestmark = pytest.mark.skipif(not SAMPLES, reason="no sample tracks (run scripts/fetch_samples.sh)")


@pytest.mark.parametrize("path", SAMPLES, ids=[p.stem for p in SAMPLES])
def test_sample(path):
    tr = read_igc(path)
    flight, prep = encode_track(tr)
    assert check_guarantees(flight, prep) == []
    b = encode_flight(flight)
    f2 = decode_flight(b)
    assert encode_flight(f2) == b
    assert len(b) < path.stat().st_size / 10
    assert to_igc(f2).count("\nB") > 0


def test_pack(tmp_path):
    items = []
    for p in SAMPLES[:12]:
        f, _ = encode_track(read_igc(p))
        items.append((p.stem, encode_flight(f)))
    arc = tmp_path / "a.igzpack"
    write_pack(arc, items[:10])
    append_pack(arc, items[10:])
    pr = PackReader(arc)
    assert len(pr) == 12
    for i, (name, b) in enumerate(items):
        assert pr.entries[i].name == name
        assert pr.blob(i) == b
    assert pr.blob(pr.find(items[11][0])) == items[11][1]


# --------------------------------------------------------------------------- spatial proximity

IGC_QUANT = 2.0  # m, rounding of B records to 1/1000 minute
WINDOW = 60.0  # s, only the part of the other track within this time window is searched


def polyline_distance(qt, qx, qy, pt, px, py, window=WINDOW):
    """Horizontal distance of each query point to the polyline ``(px, py)``, restricted to the
    polyline pieces overlapping ``[qt - window, qt + window]``."""
    ax, ay, dx, dy = px[:-1], py[:-1], np.diff(px), np.diff(py)
    l2 = np.where(dx * dx + dy * dy > 0, dx * dx + dy * dy, 1.0)
    lo = np.searchsorted(pt[1:], qt - window, side="left")
    hi = np.searchsorted(pt[:-1], qt + window, side="right")
    width = int((hi - lo).max(initial=0))
    out = np.full(len(qt), np.inf)
    if width == 0:
        return out
    chunk = max(1, 2_000_000 // width)
    for c in range(0, len(qt), chunk):
        sl = slice(c, c + chunk)
        j = lo[sl, None] + np.arange(width)
        valid = j < hi[sl, None]
        j = np.minimum(j, len(ax) - 1)
        rx, ry = qx[sl, None] - ax[j], qy[sl, None] - ay[j]
        u = np.clip((rx * dx[j] + ry * dy[j]) / l2[j], 0.0, 1.0)
        d = np.hypot(rx - u * dx[j], ry - u * dy[j])
        out[sl] = np.where(valid, d, np.inf).min(axis=1)
    return out


@lru_cache(maxsize=None)
def _proximity(path):
    """Distances reconstructed -> original and original -> reconstructed, with spiral masks.

    The reconstructed track is the IGC text written by ``to_igc`` at 1 s, parsed back and projected
    in the frame of the cleaned original track.
    """
    flight, prep = encode_track(read_igc(path))
    flight = decode_flight(encode_flight(flight))
    rec = parse_igc(to_igc(flight, period=1))
    rx, ry = prep.proj.forward(rec.lat, rec.lon)
    rt = (rec.t - flight.t0).astype(np.float64)
    ot = prep.t.astype(np.float64)
    tl = Timeline(flight)
    _, _, _, rk = tl.evaluate(rt)
    _, _, _, ok = tl.evaluate(ot)
    d_rec = polyline_distance(rt, rx, ry, ot, prep.x, prep.y)
    d_orig = polyline_distance(ot, prep.x, prep.y, rt, rx, ry)
    bound = float(np.hypot(flight.eps_xt, flight.eps_at)) + IGC_QUANT
    return d_rec, rk == K_SPIRAL, d_orig, ok == K_SPIRAL, bound


def _report(d, mask, bound):
    bad = mask & (d > bound)
    return f"{int(bad.sum())}/{int(mask.sum())} points beyond {bound:.1f} m (max {d[mask].max():.1f} m)"


@pytest.mark.parametrize("path", SAMPLES, ids=[p.stem for p in SAMPLES])
def test_sample_proximity(path):
    """Outside spirals, every reconstructed point lies within the approximation distance
    ``hypot(eps_xt, eps_at)`` of the original track, and every original fix within that distance of
    the reconstructed track (FORMAT_IGZ § 5.1, § 5.4)."""
    d_rec, spi_rec, d_orig, spi_orig, bound = _proximity(path)
    assert d_rec[~spi_rec].max(initial=0) <= bound, "reconstructed: " + _report(d_rec, ~spi_rec, bound)
    assert d_orig[~spi_orig].max(initial=0) <= bound, "original: " + _report(d_orig, ~spi_orig, bound)


@pytest.mark.xfail(reason="spiral positions are synthesised and not bounded per fix (FORMAT_IGZ § 5.2); "
                          "the last leg of a run often absorbs the exit glide (large dev_mean, long exit "
                          "link), so the synthesised circle spirals away from the track", strict=False)
@pytest.mark.parametrize("path", SAMPLES, ids=[p.stem for p in SAMPLES])
def test_sample_proximity_spirals(path):
    """Same check inside spirals."""
    d_rec, spi_rec, d_orig, spi_orig, bound = _proximity(path)
    assert d_rec[spi_rec].max(initial=0) <= bound, "reconstructed: " + _report(d_rec, spi_rec, bound)
    assert d_orig[spi_orig].max(initial=0) <= bound, "original: " + _report(d_orig, spi_orig, bound)
