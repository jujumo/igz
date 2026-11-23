# flightcompact

**IGZ** ("IGC zip", extension `.igz`): a compact, lossy representation of paragliding flights recorded
as IGC, and a Python toolbox to convert IGC → IGZ and IGZ → IGC.

> **Status**: format v0 and toolbox implemented and tested on 38 sample tracks; thresholds and
> metric scales are not calibrated yet. See [PLAN.md](PLAN.md).

## Motivation

Training models on flight tracks takes a very large number of flights, and IGC is a verbose format:
one text line per GPS fix, about 400 kB for a three-hour flight. `flightcompact` is a lossy compressed
format designed for machine-learning methods rather than for flight validation.

- **Small.** A flight is described as a sequence of *legs* — straight segments and thermalling
  spirals — instead of a list of fixes. The target is a few kilobytes per flight, so that a large
  corpus fits on a local disk.
- **Level of detail chosen at encoding time.** The tolerances (lateral, along-track and vertical
  deviation) are encoder parameters stored in the file header. Each target application picks its own
  trade-off between size and fidelity, and the loss is bounded by those tolerances.
- **A plausible track can be regenerated.** Decoding produces a regular IGC track that respects the
  tolerances. Spirals are re-synthesised from their climb rate, drift, radius and number of turns: the
  exact position on the circle is not kept, the shape and the statistics of the flight are.
- **Fast distance queries.** Positions are stored in a local Euclidean plane, in metres. The distance
  from a track to a point (a take-off, a turnpoint, a cylinder around a site) is computed directly on
  the legs, without reconstructing the fixes and without per-fix trigonometry.

The format, its guarantees and the similarity metrics used to evaluate the loss are specified in
[FORMAT.md](FORMAT.md).

![Original, compact and reconstructed tracks in Google Earth](docs/google_earth.jpg)

*A flight in Google Earth (`igz kml flight.igz --igc flight.igc --reconstructed --kmz`): the original
IGC track in red; the IGZ model as tubes for the segments (radius: mean lateral deviation) and
cylinders for the thermals (radius: mean turn radius; axis: drift of the spiral centre), coloured by
vertical speed; and the track reconstructed from the model in blue, with corners rounded and U-turns
drawn as racket loops.*

## Install

Requires Python ≥ 3.11. The package is pure Python (numpy, zstandard), so the same steps work on
Linux, macOS and Windows; only the environment activation command differs.

```sh
git clone https://github.com/jujumo/igz.git
cd igz
```

**Option 1: venv** (standard library)

```sh
python -m venv .venv
source .venv/bin/activate        # Linux / macOS
.venv\Scripts\activate           # Windows (cmd or PowerShell)
```

**Option 2: conda**, environment local to the project (in `.conda/`, git-ignored)

```sh
conda create -p ./.conda python=3.12 pip
conda activate ./.conda
```

Then, in the activated environment:

```sh
python -m pip install --upgrade pip
python -m pip install -e ".[plot]"   # drop [plot] to skip matplotlib
python -m pip install pytest
python -m pytest
```

Sample tracks for development (38 public IGC files, stored in `data/samples/`, not in git). The
script needs bash: on Windows, run it from Git Bash or WSL.

```sh
bash scripts/fetch_samples.sh
```

## Usage

```sh
igz encode flight.igc -o flight.igz                        # IGC -> IGZ, default tolerances
igz encode *.igc -d out/ --eps-xt 50 --eps-at 100 --eps-v 20  # coarser, smaller
igz encode flight.igc --no-pilot --check                   # anonymised, guarantees asserted
igz decode flight.igz -o flight.igc                        # IGZ -> plausible IGC track
igz eval flight.igc flight.igz                             # similarity metrics, guarantee check
igz inspect flight.igz --legs                              # header, statistics, legs
igz plot flight.igc flight.igz -o flight.png               # original vs model (matplotlib)
igz kml flight.igz --kmz                                   # Google Earth: cylinders, speed colours
igz kml flight.igz --igc flight.igc --reconstructed --no-segments --kmz  # original (red), cylinders, rebuilt (blue)
igz pack out/*.igz -o corpus.igzpack                       # archive with shared zstd dictionary
igz pack new/*.igz -o corpus.igzpack --append
igz ls corpus.igzpack                                      # list flights
igz unpack corpus.igzpack -d out/ --name some-flight       # random access
igz near corpus.igzpack --lat 45.80 --lon 6.21 --radius 500   # flights passing near a point
igz-bench sweep data/samples/*/*.igc --sweep 0.5,1,2,4 --csv bench.csv  # rate–distortion
igz-bench corpus data/corpus -o data/benchmark/run1                     # storage vs IGC and lossless packs
```

`igz near` answers `yes`, `no` or `maybe` from the legs and the guaranteed tolerances, without
reconstructing the fixes; archives are first filtered by the bounding box stored in their index.

From Python:

```python
from flightcompact.igc import read_igc
from flightcompact.fit import encode_track
from flightcompact.codec import encode_flight, decode_flight
from flightcompact.reconstruct import to_igc
from flightcompact.query import closest_approach

flight, prep = encode_track(read_igc("flight.igc"))
data = encode_flight(flight)                      # bytes of the .igz file
igc_text = to_igc(decode_flight(data))
print(closest_approach(flight, 45.80, 6.21).within(500))
```

At default tolerances a flight costs about 1.8 kB per hour, 80 times less than IGC and 2 times less
than the lossless baseline (FORMAT § 6.5).

## Documentation

- [FORMAT.md](FORMAT.md) — flight model, guarantees, binary format, reconstruction, metrics.
- [PLAN.md](PLAN.md) — modules and development milestones.
