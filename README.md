# flightcompact

A Python toolbox for two compact formats of paragliding flights recorded as IGC:

- **IGZ** ("IGC zip", extension `.igz`): a **lossy** flight model with bounded error, a few kilobytes per
  flight, designed here for machine learning. `flightcompact.lossy`, spec in
  [docs/FORMAT_IGZ.md](docs/FORMAT_IGZ.md).
- **IGCZ** (extension `.igcz`): a **lossless** encoding, about 20 times smaller than IGC, that gives back
  the exact bytes of the file. The format is [Baptiste Marchand's IGCZ](https://github.com/baptistemarchand/igcz),
  which is its source of truth; `flightcompact.lossless` is a pure-Python port of it, and
  [docs/FORMAT_IGCZ.md](docs/FORMAT_IGCZ.md) a specification detailed enough to re-implement it in
  another language.

[FORMAT.md](FORMAT.md) compares the two.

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
[docs/FORMAT_IGZ.md](docs/FORMAT_IGZ.md).

When every byte matters (archiving, proof of flight: the `G` signature must survive), use the lossless
IGCZ format instead: see [Lossless: IGCZ](#lossless-igcz).

![Original, compact and reconstructed tracks in Google Earth](docs/google_earth.jpg)

*A flight in Google Earth (`igz kml flight.igz --igc flight.igc --reconstructed --kmz`): the original
IGC track in red; the IGZ model as tubes for the segments (radius: mean lateral deviation) and
cylinders for the thermals (radius: mean turn radius; axis: drift of the spiral centre), coloured by
vertical speed; and the track reconstructed from the model in blue, with corners rounded and U-turns
drawn as racket loops.*

## Install

Requires Python ≥ 3.11. The package is pure Python (numpy, zstandard; the lossless codec needs the
standard library only), so the same steps work on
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
igz encode flight.igc --lossless --check                   # IGC -> flight.igcz (IGCZ), byte-exact
igz decode flight.igcz -o flight.igc                       # IGCZ -> the original IGC file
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
from flightcompact.lossy import encode_track, encode_flight, decode_flight, to_igc
from flightcompact.lossy.query import closest_approach

flight, prep = encode_track(read_igc("flight.igc"))
data = encode_flight(flight)                      # bytes of the .igz file
igc_text = to_igc(decode_flight(data))
print(closest_approach(flight, 45.80, 6.21).within(500))
```

At default tolerances a flight costs about 1.9 kB per hour, 87 times less than IGC and 2.4 times less
than the lossless baseline (see [Benchmark](#benchmark) and FORMAT_IGZ § 6.5).

## Lossless: IGCZ

```python
from flightcompact.lossless import encode, decode

packed = encode(igc_bytes)            # bytes of the .igcz file
assert decode(packed) == igc_bytes    # the exact original file
```

- **Source of truth**: the format is defined by <https://github.com/baptistemarchand/igcz> (0BSD
  licence, by Baptiste Marchand): its Python reference implementation, its Zig library and its preset
  dictionary. This repository follows format version 6 as of upstream release v0.3.2 and does not
  change it. `src/flightcompact/lossless/primer.txt` is the upstream dictionary, byte for byte.
- **Compatible files**: `.igcz` files written here are read by the upstream tools (CLI, PyPI `igcz`,
  npm `@baptistemrchnd/igcz`, web converter) and the other way round. On 482 tracks the output is
  byte-identical to the upstream Python reference.
- **How it works**: B-records become columns of numbers, each value is predicted from the previous
  ones and an adaptive range coder stores the errors; every other line is deflated with a preset
  dictionary of common header text. Details in [docs/FORMAT_IGCZ.md](docs/FORMAT_IGCZ.md).
- **Limits**: a flight across midnight UTC is refused by the format. The pure-Python codec handles
  3 to 4 MB of IGC per second; for speed use the upstream Zig build (about 100 MB/s).
- `encode --lossless` and `decode` are the only commands for IGCZ; `eval`, `inspect`, `plot`, `kml`,
  `pack` and `near` work on the lossy model.

## Benchmark

`igz-bench corpus` on 441 personal paragliding flights (551.6 h, 87.5 MB of IGC, 1 s sampling),
default tolerances 25 / 50 / 10 m. Two references: **refA** is the raw IGC files, **refB** the
realistic standard way to store them, a solid `tar.xz`. Columns `refA / variant` and `refB / variant`
are how many times smaller than the reference the variant is.

| Variant | Lossless | Random access | Size | refA / variant | refB / variant |
|---|---|---|---|---|---|
| IGC files (refA) | yes | yes | 87.47 MB | × 1.0 | × 0.10 |
| IGC, B records only | yes | yes | 85.73 MB | × 1.0 | × 0.11 |
| IGC, zstd -19 per file | yes | yes | 12.73 MB | × 6.9 | × 0.71 |
| IGC, xz -9 per file | yes | yes | 9.40 MB | × 9.3 | × 0.97 |
| IGC, zstd -19 per file + shared dictionary | yes | yes | 11.55 MB | × 7.6 | × 0.79 |
| IGC, solid tar + zstd -19 --long=27 | yes | no | 12.53 MB | × 7.0 | × 0.72 |
| IGC, solid tar + xz -9e (refB) | yes | no | 9.09 MB | × 9.6 | × 1.00 |
| fixes only, deltas + zstd per flight (baseline) | yes | yes | 2.45 MB | × 35.8 | × 3.72 |
| fixes only, deltas, solid zstd --long | yes | no | 2.41 MB | × 36.3 | × 3.77 |
| IGZ files | no | yes | 1.01 MB | × 86.9 | × 9.03 |
| .igzpack (shared dictionary) | no | yes | 835.99 kB | × 104.6 | × 10.87 |
| .igzpack + xz -9e | no | no | 818.95 kB | × 106.8 | × 11.10 |

- **IGC files (refA)**: the raw IGC files, uncompressed.
- **IGC, B records only**: only the `B` lines (fixes) are kept; headers and other records are dropped.
- **IGC, zstd -19 per file**: each IGC file compressed on its own with zstd level 19.
- **IGC, xz -9 per file**: each IGC file compressed on its own with xz (LZMA), slower but tighter.
- **IGC, zstd -19 per file + shared dictionary**: files still compressed one by one, with a zstd
  dictionary trained on the corpus so that patterns common to all files are not relearned in each.
- **IGC, solid tar + zstd -19 --long=27**: all files in one `tar`, compressed as a single stream with
  a 128 MB window; reading one flight means decompressing the archive.
- **IGC, solid tar + xz -9e (refB)**: the same solid archive compressed with xz at its extreme preset;
  what one would naturally do to archive a set of IGC files.
- **fixes only, deltas + zstd per flight (baseline)**: the fixes (time, position, altitudes) decoded,
  coded as differences between consecutive fixes and compressed with zstd per flight; the reference
  lossless codec dedicated to tracks.
- **fixes only, deltas, solid zstd --long**: the same delta coding, all flights compressed as one stream.
- **IGZ files**: one lossy `.igz` file per flight, within the guaranteed tolerances.
- **.igzpack (shared dictionary)**: all IGZ flights in one archive with a shared zstd dictionary,
  each flight still readable on its own.
- **.igzpack + xz -9e**: the `.igzpack` compressed again with xz; it gains only 2 %, so the IGZ
  payload is already close to incompressible.

IGZ is 2.4 times smaller than the lossless baseline; the ratio to IGC grows with flight duration
(× 79 under 1 h, × 92 over 3 h).

## Documentation

- [FORMAT.md](FORMAT.md) — the two formats side by side, and where each is defined.
- [docs/FORMAT_IGZ.md](docs/FORMAT_IGZ.md) — lossy IGZ: flight model, guarantees, binary format,
  reconstruction, metrics.
- [docs/FORMAT_IGCZ.md](docs/FORMAT_IGCZ.md) — lossless IGCZ: byte layout, range coder, test vectors
  (describes the upstream format).
- [PLAN.md](PLAN.md) — modules and development milestones.
