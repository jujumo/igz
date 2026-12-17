import numpy as np

from flightcompact.geo import Projection
from flightcompact.igc import parse_igc, write_igc

from synth import basic_flight


def test_projection_round_trip():
    p = Projection(45.5, 6.25)
    lat = 45.5 + np.linspace(-2, 2, 41)
    lon = 6.25 + np.linspace(-3, 3, 41)
    x, y = p.forward(lat, lon)
    la, lo = p.inverse(x, y)
    assert np.abs(la - lat).max() < 1e-9
    assert np.abs(lo - lon).max() < 1e-9
    assert p.forward(45.5, 6.25) == (0.0, 0.0)


def test_projection_is_nearly_euclidean():
    """A 1 km step north and east keeps its length within 0.01 % at 100 km from the origin."""
    p = Projection(45.0, 6.0)
    la, lo = p.inverse(np.array([0.0, 0.0, 1000.0]), np.array([1e5, 1e5 + 1000, 1e5]))
    x, y = p.forward(la, lo)
    assert abs(np.hypot(x[1] - x[0], y[1] - y[0]) - 1000) < 0.1
    assert abs(np.hypot(x[2] - x[0], y[2] - y[0]) - 1000) < 0.1


IGC = """AXCTabc
HFDTEDATE:310726,01
HFPLTPILOTINCHARGE: Jane Doe
HFGTYGLIDERTYPE:None
I023636LAD3737LOD
B2359594500000N00600000EA010000101012
B0000004500100S00600100WV-00120101534
B0000014500100N00600100EA0100001016
"""


def test_parse_igc():
    tr = parse_igc(IGC)
    assert tr.date.isoformat() == "2026-07-31"
    assert list(tr.t) == [86399, 86400, 86401]  # midnight wrap
    assert tr.meta["pilot"] == "Jane Doe"
    assert "glider" not in tr.meta  # placeholder dropped
    assert abs(tr.lat[0] - (45 + 0.0001 / 60)) < 1e-12
    assert abs(tr.lat[1] - -(45 + 0.1003 / 60)) < 1e-12  # LAD extra decimal
    assert abs(tr.lon[1] - -(6 + 0.1004 / 60)) < 1e-12
    assert list(tr.valid) == [True, False, True]
    assert list(tr.alt_baro) == [1000, -12, 1000]


def test_write_parse_round_trip():
    tr = basic_flight()
    tr2 = parse_igc(write_igc(tr))
    assert tr2.date == tr.date
    assert (tr2.t == tr.t).all()
    assert np.abs(tr2.lat - tr.lat).max() < 1e-5
    assert (tr2.alt_gnss == tr.alt_gnss).all()
    tr3 = parse_igc(write_igc(tr2))
    assert (tr3.lat == tr2.lat).all() and (tr3.lon == tr2.lon).all()
    assert tr3.meta["pilot"] == "A. Pilot"
