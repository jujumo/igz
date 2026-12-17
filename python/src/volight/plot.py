"""Plots of an original track against its model (needs matplotlib: ``pip install .[plot]``)."""

from __future__ import annotations

import numpy as np

from .model import K_GROUND, K_RAW, K_SEGMENT, K_SPIRAL, Flight, Timeline
from .preprocess import Prepared
from .reconstruct import sample_times


def plot(path: str, flight: Flight | None = None, prep: Prepared | None = None, spirals=None,
         title: str = "") -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (ax_map, ax_alt) = plt.subplots(1, 2, figsize=(16, 7), gridspec_kw={"width_ratios": [1.1, 1]})
    if prep is not None:
        ax_map.plot(prep.x / 1000, prep.y / 1000, color="0.6", lw=0.6, label="original")
        ax_alt.plot(prep.t / 60, prep.z, color="0.6", lw=0.8, label="original")
        for r in spirals or []:
            s = slice(r.start, r.end + 1)
            ax_map.plot(prep.x[s] / 1000, prep.y[s] / 1000, color="tab:orange", lw=0.8)
            ax_alt.axvspan(prep.t[r.start] / 60, prep.t[r.end] / 60, color="tab:orange", alpha=0.15, lw=0)
    if flight is not None:
        tl = Timeline(flight)
        times = sample_times(flight, 1, tl)
        x, y, z, kind = tl.evaluate(times)
        colours = {K_SEGMENT: "tab:blue", K_SPIRAL: "tab:red", K_RAW: "tab:green", K_GROUND: "k"}
        for k, c in colours.items():
            m = kind == k
            if m.any():
                xx = np.where(m, x, np.nan)
                yy = np.where(m, y, np.nan)
                ax_map.plot(xx / 1000, yy / 1000, color=c, lw=0.7,
                            label={K_SEGMENT: "segments", K_SPIRAL: "spirals (synthesised)",
                                   K_RAW: "raw", K_GROUND: "ground"}[k])
        for sp in tl.spirals():
            ax_map.plot(sp.knots_xyz[:, 0] / 1000, sp.knots_xyz[:, 1] / 1000, color="darkred", lw=1.5)
        ax_alt.plot(times / 60, np.where(kind > 0, z, np.nan), color="tab:blue", lw=0.8, label="model")
        nodes_t, nodes_z = [], []
        for p in tl.pieces:
            if hasattr(p, "a"):
                nodes_t += [p.ta, p.tb]
                nodes_z += [p.a[2], p.b[2]]
        ax_alt.plot(np.asarray(nodes_t) / 60, nodes_z, ".", color="tab:blue", ms=2)
    ax_map.set_aspect("equal")
    ax_map.set_xlabel("x east (km)")
    ax_map.set_ylabel("y north (km)")
    ax_map.legend(loc="best", fontsize=8)
    ax_alt.set_xlabel("time since start (min)")
    ax_alt.set_ylabel("altitude (m)")
    ax_alt.legend(loc="best", fontsize=8)
    fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)
