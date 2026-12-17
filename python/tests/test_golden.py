"""Golden vectors of ``testdata/``, shared with the Rust tests (``scripts/make_golden.py``)."""

from pathlib import Path

import pytest

from flightcompact.codec import encode_flight
from flightcompact.fit import encode_track
from flightcompact.igc import read_igc

TESTDATA = Path(__file__).parent.parent.parent / "testdata"
CASES = sorted(TESTDATA.glob("*.igc"))


def test_vectors_present():
    assert CASES


@pytest.mark.parametrize("igc", CASES, ids=lambda p: p.stem)
def test_same_bytes(igc):
    flight, _ = encode_track(read_igc(igc))
    assert encode_flight(flight) == igc.with_suffix(".igz").read_bytes()
