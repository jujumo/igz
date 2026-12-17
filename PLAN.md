# Development plan — `flightcompact` toolbox

Python toolbox converting IGC → IGZ (`.igz`, `.igzpack`) and reconstructing IGZ → IGC, following
the specification in [docs/FORMAT_IGZ.md](docs/FORMAT_IGZ.md); and a lossless IGCZ codec (`.igcz`)
following the upstream format described in [docs/FORMAT_IGCZ.md](docs/FORMAT_IGCZ.md). Section
numbers below (FORMAT § n) refer to FORMAT_IGZ.

## Technical choices

- `src/` layout, Python ≥ 3.11; local conda environment `.conda/` (or venv, or `uv`), see README.
- Dependencies: `numpy`, `zstandard`; `pytest`; `matplotlib` optional (plots).
- In-house IGC parser and writer: small, and we need control over `I` extensions and over writing.

## Modules

```
src/flightcompact/
  igc.py          IGC reading/writing (H, I, B) -> Track (numpy arrays)
  geo.py          local stereographic projection and its inverse
  baseline.py     lossless baseline (deltas + zstd)
  benchmark.py    igz-bench sweep | corpus: rate-distortion sweep; storage over a corpus vs IGC, lossless packs and IGCZ
  cli.py          igz encode [--lossless] | decode | eval | inspect | plot | kml | pack | unpack | ls | near
  lossy/          IGZ, the lossy model (docs/FORMAT_IGZ.md)
    preprocess.py   cleaning, gaps, take-off/landing, speed, heading, turn rate, vario
    segment.py      spiral detection (FORMAT § 4)
    fit.py          encoder: constrained 4D polyline (fixes or sliding centre), links, RAW, figures
    model.py        Flight / Leg dataclasses, Timeline evaluation, sliding centre, guarantee checking
    codec.py        .igz binary serialisation (varints, CRC)
    pack.py         .igzpack archive (zstd dictionary, index)
    reconstruct.py  IGZ -> regular-rate Track / IGC, synthesised spirals (FORMAT § 8)
    metrics.py      similarity metrics, score S (FORMAT § 9)
    query.py        distance from a flight to a point, on the legs
    kml.py          IGZ -> KML export: segments as tubes, spirals as cylinders, colour-coded speeds
    plot.py         PNG of original vs model (matplotlib)
  lossless/       IGCZ, byte-exact (docs/FORMAT_IGCZ.md; port of github.com/baptistemarchand/igcz, format v6)
    varint.py       zigzag varints and the reader of the byte part
    rangecoder.py   adaptive binary range coder, number model, columns
    bline.py        regular B-lines <-> fixes
    codec.py        encode / decode of a whole file
    primer.txt      upstream preset dictionary for deflate (part of the format, never edited)
tests/
data/samples/     sample tracks (not in git)
```

## Milestones

| Milestone | Content | Exit criterion |
|---|---|---|
| **M0** | Project skeleton. 38 varied public tracks via `scripts/fetch_samples.sh` (test files of `igc-xc-score` and `igc_lib`: a dozen loggers, periods from 1 to 8 s, flights from 0.1 to 11 h, intermediate landings, duplicate fixes, 2 sailplane tracks). | done |
| **M1** | `FORMAT.md` v0. | done |
| **M2** | `igc.py`, `geo.py`, `baseline.py`, geometric metrics. | done: IGC ↔ Track round trip (`LAD`/`LOD`, midnight, date formats); baseline measured |
| **M3** | `preprocess.py`, `segment.py`, `igz plot`. | done in code; § 4 thresholds still to be calibrated by eye with `igz plot` |
| **M4** | `fit.py`, `RAW` fallback. | done: no violation on the 38 samples, at 0.5× to 4× the default tolerances |
| **M5** | `model.py`, `codec.py`, IGC reconstruction. | done |
| **M6** | `pack.py`, full CLI, rate–distortion bench. | done: `igz-bench sweep`, measured sizes in FORMAT § 6.5; `FORMAT.md` v1 not frozen yet |
| **M7** | `kml.py`, `igz kml`. | done in code; to be checked by eye in Google Earth |
| **M8** | `benchmark.py`, `igz-bench corpus`. | done in code, checked on 10 samples; to be run on ~1000 flights (± 5 % on the IGC/IGZ ratio), corpus from `scripts/fetch_corpus.py` |

Next steps: calibrate the § 4 thresholds and the § 9 scales on a larger corpus, reduce the number of
segment legs in active air (the main cost), then freeze `FORMAT.md` v1.

Corpus download lives outside the package, in `scripts/fetch_corpus.py`: one `Provider` subclass per
flight database (FFVL CFD first; XContest and others to come), random sampling over seasons, sequential
requests spaced by the site's crawl delay, resumable through `manifest.csv`. Only for sites whose
operator has agreed to it.

## KML export

`igz kml flight.igz -o flight.kml` draws the flight straight from the legs, without reconstructing the
fixes, in absolute altitude (`altitudeMode absolute`).

- **Spiral → cylinder.** KML has no cylinder primitive: a spiral is drawn as an oblique cylinder whose
  axis goes from the centre at entry to the centre at exit (drift and climb), radius `dev_mean`. The
  wall is a set of `Polygon` quads between rings of 20 vertices, one ring per turn plus entry and exit,
  semi-transparent; the axis is drawn as a line.
- **Segment → line.** A `LineString` from node to node, width growing with `dev_mean` so that the
  deviation band stays visible. Links are drawn thin and grey.
- **Colour code.** Two folders, toggled in the viewer, share the same geometry:
  - *Vertical speed*: `dz/dt` of the leg on a diverging scale, sink in blue, zero in white, climb from
    yellow to red; spirals carry the information (climb rate of the thermal);
  - *Horizontal speed*: `(v_min + v_max)/2` on a sequential scale; segments carry the information.
  
  The two folders form a radio group. Scale bounds are options (`--vz-range`, `--v-range`, defaults
  −3 to +5 m/s and 0 to 60 km/h); the legend of both scales is in the document description (a
  `ScreenOverlay` would need an image file).
- **Description balloons.** Each leg carries its performance figures (duration, speed and
  vertical-speed ranges, `dev_mean ± dev_std`, number of turns) and the flight carries its metadata.
- **Size.** One placemark per leg: a 3 h flight gives a few hundred placemarks, well within what
  Google Earth renders smoothly. `--kmz` writes the zipped variant.

## Key algorithms

- **A single fitter**: greedy opening-window simplification — the current leg is extended as long as
  `eps_xt`, `eps_at` and `eps_v` hold, otherwise a node is placed. Nodes are rounded to the metre
  *before* checking (closed loop).
  - segment: applied to the fixes;
  - spiral: applied to the sliding centre (mean over one turn of heading), `turns` = cumulative
    heading change, rounded cumulatively so that the run total stays within ⅛ turn; minimum leg
    duration one turn, then ½ and ¼ turn if one turn cannot hold; links at entry and exit.
  - search: the end of a leg is found by doubling then bisection; the end node is the least-squares
    fit of the leg through its fixed start node.
- **Performance figures**: computed per leg on the original fixes once the splitting is final.
- **Fallback**: a segment covering 2 fixes or fewer is emitted as `RAW` fixes instead (cheaper); a
  spiral run that cannot be fitted is encoded as segments.
- **Ground**: an intermediate stationary period (speed < `V_TAKEOFF` for 60 s, all fixes within the
  tolerances of the current state) becomes a `GROUND` element.

## Verification

- Unit tests: varints and zigzag; projection and inverse; synthetic spirals and segments with known
  ground truth (parameters recovered, guarantees met); corrupt files rejected (CRC, version).
- End-to-end tests on `data/samples/`: `encode → decode → eval`, no bound violation, idempotence.
- Bench: per flight, `.igz` size, ratio vs IGC and vs the lossless baseline, § 9 metrics; rate–distortion
  curves sweeping the tolerances.
- Overall success criterion: ratio clearly above the lossless baseline at default tolerances, with no
  bound violation.
