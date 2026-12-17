"""Spiral detection (FORMAT_IGZ § 4, step 2)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .preprocess import Params, Prepared


@dataclass
class SpiralRun:
    start: int  # fix index, inclusive
    end: int  # fix index, inclusive
    sign: int  # +1 left (counter-clockwise), -1 right

    def turns(self, prep: Prepared) -> float:
        """Cumulative heading change, in turns (signed)."""
        return float(prep.heading[self.end] - prep.heading[self.start]) / (2 * np.pi)


def detect_spirals(prep: Prepared, params: Params | None = None,
                   a: int | None = None, b: int | None = None) -> list[SpiralRun]:
    """Spiral runs inside fixes ``a..b`` (default: each portion of the track)."""
    p = params or Params()
    if a is None:
        out = []
        for pa, pb in prep.portions:
            out.extend(detect_spirals(prep, p, pa, pb))
        return out
    t = prep.t
    rate = prep.turn_rate
    tr_in, tr_out = np.radians(p.tr_in), np.radians(p.tr_out)
    runs: list[SpiralRun] = []
    i = a
    while i <= b:
        if abs(rate[i]) < tr_in:
            i += 1
            continue
        sign = 1 if rate[i] > 0 else -1
        start = i
        last_good = i
        j = i + 1
        while j <= b:
            if sign * rate[j] >= tr_out:
                last_good = j
            elif t[j] - t[last_good] >= p.t_out:
                break
            j += 1
        end = last_good
        run = SpiralRun(start, end, sign)
        if end > start and sign * run.turns(prep) >= p.turns_min:
            runs.append(run)
        i = end + 1
    return runs
