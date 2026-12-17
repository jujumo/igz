import numpy as np
import pytest

from flightcompact.lossy.codec import decode_flight, encode_flight
from flightcompact.lossy.fit import encode_track
from flightcompact.igc import parse_igc
from flightcompact.lossy.kml import to_kml
from flightcompact.lossy.metrics import evaluate
from flightcompact.lossy.model import check_guarantees
from flightcompact.lossy.preprocess import Params
from flightcompact.lossy.query import closest_approach
from flightcompact.lossy.reconstruct import to_igc, to_track

from synth import LAT0, LON0, basic_flight


@pytest.fixture(scope="module")
def encoded():
    tr = basic_flight(noise=1.0)
    flight, prep = encode_track(tr)
    return tr, flight, prep


def test_guarantees(encoded):
    _, flight, prep = encoded
    assert check_guarantees(flight, prep) == []


def test_structure_and_parameters(encoded):
    _, flight, _ = encoded
    legs = flight.legs()
    spirals = [g for g in legs if g.is_spiral]
    assert spirals, "the thermal must be encoded as a spiral"
    turns = sum(g.turns for g in spirals) / 4
    assert abs(turns - 4.25) <= 0.5
    dt = sum(g.dt for g in spirals)
    climb = sum(g.dz for g in spirals) / dt
    assert abs(climb - 2.0) < 0.3
    radius = np.average([g.dev_mean for g in spirals], weights=[g.dt for g in spirals])
    assert abs(radius - 30) < 5
    drift = np.hypot(sum(g.dx for g in spirals), sum(g.dy for g in spirals)) / dt
    assert abs(drift - np.hypot(1.0, 0.5)) < 0.3
    # a smooth flight needs few legs
    assert len([g for g in legs if g.dt and not g.turns]) <= 8


def test_size_and_round_trip(encoded):
    tr, flight, _ = encoded
    b = encode_flight(flight)
    assert len(b) < 250
    f2 = decode_flight(b)
    assert encode_flight(f2) == b
    assert f2.meta == {"pilot": "A. Pilot", "glider": "Ozone Zeno"}
    assert f2.date == tr.date and f2.t0 == 12 * 3600


def test_reconstruction(encoded):
    tr, flight, _ = encoded
    text = to_igc(flight)
    assert "HFDTEDATE:120726,01" in text
    assert "HFPLTPILOTINCHARGE:A. Pilot" in text
    back = parse_igc(text)
    assert back.t[0] == tr.t[0] and back.t[-1] == tr.t[-1]
    assert np.abs(back.alt_gnss - tr.alt_gnss).max() <= 10 + 1
    # second altitude reconstructed from the affine offset
    assert np.abs((back.alt_baro - back.alt_gnss) - (-20)).max() <= 1


def test_metrics(encoded):
    _, flight, prep = encoded
    m = evaluate(flight, prep)
    assert m["violations"] == 0
    assert m["vert_max"] <= 10 + 1e-6
    assert m["spiral_iou"] > 0.8
    assert 0 < m["S"] <= 1


def test_idempotence(encoded):
    """Re-encoding the reconstructed track gives an equivalent model."""
    _, flight, _ = encoded
    f2, _ = encode_track(to_track(flight))
    s1, s2 = flight.stats(), f2.stats()
    assert s2["spirals"] >= 1
    t1 = sum(g.turns for g in flight.legs()) / 4
    t2 = sum(g.turns for g in f2.legs()) / 4
    assert abs(t1 - t2) <= 0.5
    assert s2["segments"] <= s1["segments"] + 2


def test_tolerances_drive_size():
    tr = basic_flight(noise=3.0, seed=2)
    sizes = []
    for k in (0.5, 1, 2):
        par = Params(eps_xt=int(25 * k), eps_at=int(50 * k), eps_v=int(10 * k))
        f, prep = encode_track(tr, par)
        assert check_guarantees(f, prep) == []
        sizes.append(len(encode_flight(f)))
    assert sizes[0] >= sizes[1] >= sizes[2]


def test_kml_and_query(encoded):
    import xml.dom.minidom

    track, flight, _ = encoded
    doc = xml.dom.minidom.parseString(to_kml(flight))
    assert doc.getElementsByTagName("Polygon"), "spirals are drawn as cylinders"
    assert len(doc.getElementsByTagName("Folder")) == 3  # model, with its two colourings
    doc = xml.dom.minidom.parseString(to_kml(flight, original=track, reconstructed=True))
    names = [n.firstChild.data for n in doc.getElementsByTagName("name")]
    assert "Original IGC track" in names and "Reconstructed track" in names
    ap = closest_approach(flight, LAT0, LON0)  # the take-off
    assert ap.distance < 2 and ap.within(100) == "yes"
    far = closest_approach(flight, LAT0 + 0.5, LON0)
    assert far.within(1000) == "no"


@pytest.mark.parametrize("deg", [180.0, 150.0, 125.0])
def test_racket_loop(deg):
    """The racket loop leaves the first segment and joins the second tangentially, with its tip on the
    node and a smooth heading (FORMAT_IGZ § 8)."""
    from flightcompact.lossy.model import _racket

    a = np.radians(deg)
    e1, e2 = np.array([1.0, 0.0]), np.array([np.cos(a), np.sin(a)])
    b = (e1 - e2) / np.linalg.norm(e1 - e2)
    xy, d, _ = _racket(np.zeros(2), e1, e2, b, 1.0, 10.0)
    assert np.allclose(xy[0], -d * e1, atol=1e-6) and np.allclose(xy[-1], d * e2, atol=1e-6)
    h = np.unwrap(np.arctan2(*np.diff(xy, axis=0).T[::-1]))
    assert abs(h[0]) < 0.1 and abs(h[-1] - a) < 0.1
    assert np.abs(np.diff(h)).max() < np.radians(10)
    assert abs(np.max(xy @ b)) < 0.1  # tip on the node


def test_single_fix_flight():
    igc = b"AXXX001\r\nHFDTEDATE:150624,01\r\nB1200004500000N00600000EA0150001500\r\n"
    flight, prep = encode_track(parse_igc(igc))
    assert flight.elements == [] and check_guarantees(flight, prep) == []
    tr = to_track(decode_flight(encode_flight(flight)))
    assert len(tr.t) == 1 and tr.t[0] == 12 * 3600
    assert abs(tr.lat[0] - 45) < 1e-9 and abs(tr.lon[0] - 6) < 1e-9
    assert closest_approach(flight, 45.0, 6.0).within(100) == "yes"
