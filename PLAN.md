# Development plan — `flightcompact` toolbox

Python toolbox converting IGC → IGZ (`.igz`, `.igzpack`) and reconstructing IGZ → IGC, following
the specification in [FORMAT.md](FORMAT.md).

## Technical choices

- `uv` project, `src/` layout, Python ≥ 3.11.
- Dependencies: `numpy`, `zstandard`; `pytest`; `matplotlib` optional (plots).
- In-house IGC parser and writer: small, and we need control over `I` extensions and over writing.

## Modules

```
src/flightcompact/
  igc.py          IGC reading/writing (H, I, B) -> Track (numpy arrays)
  geo.py          local stereographic projection and its inverse
  preprocess.py   cleaning, gaps, take-off/landing, speed, heading, turn rate, vario
  segment.py      spiral detection (FORMAT § 4)
  fit.py          constrained 4D polyline (fixes or sliding centre), links, performance figures
  model.py        Flight / Leg dataclasses, evaluation of p(t), guarantee checking
  codec.py        .igz binary serialisation (varints, CRC)
  pack.py         .igzpack archive (zstd dictionary, index)
  baseline.py     lossless baseline (deltas + zstd)
  metrics.py      similarity metrics, score, rate–distortion
  kml.py          IGZ -> KML export: legs as tubes and cylinders, colour-coded speeds
  cli.py          igz encode | decode | eval | pack | inspect | plot | kml
tests/
data/samples/     sample tracks (not in git)
```

## Milestones

| Milestone | Content | Exit criterion |
|---|---|---|
| **M0** | Project skeleton. 38 varied public tracks via `scripts/fetch_samples.sh` (test files of `igc-xc-score` and `igc_lib`: a dozen loggers, periods from 1 to 8 s, flights from 0.1 to 11 h, intermediate landings, duplicate fixes, 2 sailplane tracks). | done |
| **M1** | `FORMAT.md` v0. | done |
| **M2** | `igc.py`, `geo.py`, `baseline.py`, geometric metrics. | exact IGC ↔ Track round trip; IGC assumptions checked (extensions, period); size of the lossless baseline per flight |
| **M3** | `preprocess.py`, `segment.py`, `igz plot`. | spirals plotted on all samples, § 4 thresholds calibrated by eye |
| **M4** | `fit.py`, `RAW` fallback. | § 5 guarantees asserted on all samples |
| **M5** | `model.py`, `codec.py`, IGC reconstruction. | bit-exact model ↔ bytes round trip; reconstructed IGC readable |
| **M6** | `pack.py`, full CLI, rate–distortion bench. | per-flight table and curves; `FORMAT.md` v1 frozen |
| **M7** | `kml.py`, `igz kml`. | KML of every sample opens in Google Earth; spirals and segments readable, colours match the performance figures |

Mass downloading of tracks is out of scope: it depends on the terms of use of the source sites and will
plug into `igz encode` / `igz pack`.

## KML export

`igz kml flight.igz -o flight.kml` draws the flight straight from the legs, without reconstructing the
fixes, in absolute altitude (`altitudeMode absolute`).

- **Spiral → cylinder.** KML has no cylinder primitive: a spiral is drawn as an oblique cylinder whose
  axis goes from the centre at entry to the centre at exit (drift and climb), radius `dev_mean`. The
  wall is a set of `Polygon` quads between rings of 24 vertices, one ring per turn plus entry and exit,
  semi-transparent; the axis is drawn as a line.
- **Segment → line.** A `LineString` from node to node, width growing with `dev_mean` so that the
  deviation band stays visible. Links are drawn thin and grey.
- **Colour code.** Two folders, toggled in the viewer, share the same geometry:
  - *Vertical speed*: `dz/dt` of the leg on a diverging scale, sink in blue, zero in white, climb from
    yellow to red; spirals carry the information (climb rate of the thermal);
  - *Horizontal speed*: `(v_min + v_max)/2` on a sequential scale; segments carry the information.
  
  Scale bounds are options with defaults (−3 to +5 m/s vertical, 0 to 60 km/h horizontal); a
  `ScreenOverlay` legend shows each scale.
- **Description balloons.** Each leg carries its performance figures (duration, speed and
  vertical-speed ranges, `dev_mean ± dev_std`, number of turns) and the flight carries its metadata.
- **Size.** One placemark per leg: a 3 h flight gives a few hundred placemarks, well within what
  Google Earth renders smoothly. `--kmz` writes the zipped variant.

## Key algorithms

- **A single fitter**: greedy opening-window simplification — the current leg is extended as long as
  `eps_xt`, `eps_at` and `eps_v` hold, otherwise a node is placed. Nodes are rounded to the metre
  *before* checking (closed loop).
  - segment: applied to the fixes;
  - spiral: applied to the sliding centre (mean over one turn), `turns` = cumulative heading change of
    the leg, minimum leg duration: one turn; links placed at entry and exit.
- **Performance figures**: computed per leg on the original fixes once the splitting is final.
- **Fallback**: if a fitted portion costs more bytes than its `RAW` encoding, or if splitting reaches
  the minimum duration without meeting the guarantees, it is emitted as `RAW`.

## Verification

- Unit tests: varints and zigzag; projection and inverse; synthetic spirals and segments with known
  ground truth (parameters recovered, guarantees met); corrupt files rejected (CRC, version).
- End-to-end tests on `data/samples/`: `encode → decode → eval`, no bound violation, idempotence.
- Bench: per flight, `.igz` size, ratio vs IGC and vs the lossless baseline, § 9 metrics; rate–distortion
  curves sweeping the tolerances.
- Overall success criterion: ratio clearly above the lossless baseline at default tolerances, with no
  bound violation.
