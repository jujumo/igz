#!/usr/bin/env python3
"""Writes the golden vectors of ``testdata/``: small synthetic IGC files and the ``.igz`` bytes that the
Python reference implementation produces for them at default tolerances.

    python scripts/make_golden.py

Both test suites read ``testdata/``: the Rust encoder must write the same bytes (``cargo test``).
Run it again after a change of the format or of the encoder, and commit the result.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python" / "tests"))

from synth import basic_flight  # noqa: E402

from flightcompact.codec import encode_flight  # noqa: E402
from flightcompact.fit import encode_track  # noqa: E402
from flightcompact.igc import parse_igc, write_igc  # noqa: E402

CASES = {
    "clean": dict(),
    "noisy": dict(noise=3.0, seed=1),
    "tight_right_drift": dict(radius=18.0, turns=7.5, climb=3.5, drift=(-2.0, 1.5), noise=2.0, seed=2),
    "wide_sink": dict(radius=60.0, turns=2.75, climb=-1.5, drift=(0.5, -3.0), noise=5.0, seed=3),
}


def main() -> None:
    out = ROOT / "testdata"
    out.mkdir(exist_ok=True)
    for name, kw in CASES.items():
        igc = write_igc(basic_flight(**kw)).encode("ascii")
        flight, _ = encode_track(parse_igc(igc))
        data = encode_flight(flight)
        (out / f"{name}.igc").write_bytes(igc)
        (out / f"{name}.igz").write_bytes(data)
        print(f"{name}: {len(igc)} -> {len(data)} bytes, {flight.stats()}")


if __name__ == "__main__":
    main()
