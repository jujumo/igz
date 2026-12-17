#!/usr/bin/env python3
"""Compares the Rust encoder with the Python reference on IGC files.

    python scripts/compare_impl.py data/samples [--igz target/release/igz]

Every ``.igc`` file under the given directories is encoded by both. Files whose ``.igz`` bytes differ
are listed; the Rust output is then decoded by Python and checked against the guarantees of FORMAT § 5,
so that a difference in rounding is told apart from a real fault.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from flightcompact.codec import decode_flight, encode_flight
from flightcompact.fit import encode_track
from flightcompact.igc import read_igc
from flightcompact.model import check_guarantees

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dirs", nargs="+", type=Path)
    ap.add_argument("--igz", type=Path, default=ROOT / "target" / "release" / "igz", help="Rust binary")
    a = ap.parse_args()
    same = different = faults = 0
    with tempfile.TemporaryDirectory() as tmp:
        for n, d in enumerate(a.dirs):
            out = Path(tmp) / str(n)
            subprocess.run([str(a.igz), "convert", str(d), "-d", str(out)], stdout=subprocess.DEVNULL)
            for igc in sorted(p for p in d.rglob("*") if p.suffix.lower() == ".igc"):
                rust = out / igc.relative_to(d).with_suffix(".igz")
                try:
                    flight, prep = encode_track(read_igc(igc))
                    ref = encode_flight(flight)
                except Exception as e:  # noqa: BLE001: both must fail on the same files
                    if rust.exists():
                        faults += 1
                        print(f"FAULT {igc}: Python fails ({e}), Rust does not")
                    else:
                        same += 1
                    continue
                if not rust.exists():
                    faults += 1
                    print(f"FAULT {igc}: Rust fails, Python does not")
                    continue
                data = rust.read_bytes()
                if data == ref:
                    same += 1
                    continue
                different += 1
                try:
                    violations = check_guarantees(decode_flight(data), prep)
                except Exception as e:  # noqa: BLE001
                    violations = [f"cannot be decoded: {e}"]
                if violations:
                    faults += 1
                print(f"{'FAULT' if violations else 'differs'} {igc}: {len(ref)} bytes (Python), {len(data)} (Rust), "
                      f"{len(violations)} violations" + "".join(f"\n    {v}" for v in violations[:3]))
    print(f"{same} identical, {different} different, {faults} faults")
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
