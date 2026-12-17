# volight

**Volight** ("vol" + "light", extension `.vlt`): a compact, lossy representation of paragliding flights recorded
as IGC, with two implementations of the same format in this repository:

- **`volight`, a native command-line tool written in Rust** (`crates/`): one self-contained program for
  Linux, macOS and Windows, made to convert large corpora (about 4 ms per flight and per core). This is
  the one to install and to run at scale.
- **`volight`, a Python toolbox** (`python/`): the reference implementation, where the format is
  designed and evaluated (similarity metrics, plots, KML export, benchmarks). Its command is `volight-py`.

Both write the same bytes: see [Two implementations](#two-implementations).

> **Status**: format v0 and toolbox implemented and tested on 38 sample tracks; thresholds and
> metric scales are not calibrated yet. See [PLAN.md](PLAN.md).

## Motivation

Training models on flight tracks takes a very large number of flights, and IGC is a verbose format:
one text line per GPS fix, about 400 kB for a three-hour flight. `volight` is a lossy compressed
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

*A flight in Google Earth (`volight-py kml flight.vlt --igc flight.igc --reconstructed --kmz`): the original
IGC track in red; the Volight model as tubes for the segments (radius: mean lateral deviation) and
cylinders for the thermals (radius: mean turn radius; axis: drift of the spiral centre), coloured by
vertical speed; and the track reconstructed from the model in blue, with corners rounded and U-turns
drawn as racket loops.*

## Install

```sh
git clone https://github.com/jujumo/volight.git
cd volight
```

### The `volight` tool (Rust)

Needs the Rust toolchain (<https://rustup.rs>, Rust ≥ 1.77) and a C compiler (for zstd). The same
commands work on Linux, macOS and Windows:

```sh
cargo install --path crates/volight-cli      # builds and installs `volight` in ~/.cargo/bin
cargo test                               # unit tests and golden vectors
```

Tagged releases build ready-made binaries for Linux, macOS and Windows
(`.github/workflows/release.yml`).

### The Python toolbox

Requires Python ≥ 3.11. The package is pure Python (numpy, zstandard), so the same steps work on
Linux, macOS and Windows; only the environment activation command differs.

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
python -m pip install -e "python/[plot]"   # drop [plot] to skip matplotlib
python -m pip install pytest
python -m pytest python
```

Sample tracks for development (38 public IGC files, stored in `data/samples/`, not in git). The
script needs bash: on Windows, run it from Git Bash or WSL.

```sh
bash scripts/fetch_samples.sh
```

## Usage

### `volight` (Rust)

```sh
volight convert corpus/ -d out/                                # every .igc under corpus/ -> out/**/*.vlt, all cores
volight convert corpus/ -o corpus.vltpack                      # same, into one archive
volight convert corpus/ -d out/ --check -j 8                   # guarantees checked, 8 threads
volight encode flight.igc -o flight.vlt                        # IGC -> Volight, default tolerances
volight encode a.igc b.igc -d out/ --eps-xt 50 --eps-at 100 --eps-v 20  # coarser, smaller
volight encode flight.igc --no-pilot --check                   # anonymised, guarantees asserted
volight decode flight.vlt -o flight.igc                        # Volight -> plausible IGC track
volight inspect flight.vlt --legs                              # header, statistics, legs
volight pack out/*.vlt -o corpus.vltpack                       # archive with shared zstd dictionary
volight pack new/*.vlt -o corpus.vltpack --append
volight ls corpus.vltpack                                      # list flights
volight unpack corpus.vltpack -d out/ --name some-flight       # random access
volight near corpus.vltpack --lat 45.80 --lon 6.21 --radius 500   # flights passing near a point
```

`volight convert` keeps the sub-directories of its input, skips the flights whose `.vlt` file already
exists (so an interrupted run can be started again; `--force` converts everything), reports the
flights that cannot be converted and goes on, and ends with a non-zero status if any failed.

`volight near` answers `yes`, `no` or `maybe` from the legs and the guaranteed tolerances, without
reconstructing the fixes; archives are first filtered by the bounding box stored in their index.

### `volight-py` (Python)

`volight-py` has the same `encode`, `decode`, `inspect`, `pack`, `unpack`, `ls` and `near` commands (no
`convert`), plus the evaluation tools:

```sh
volight-py eval flight.igc flight.vlt                             # similarity metrics, guarantee check
volight-py plot flight.igc flight.vlt -o flight.png               # original vs model (matplotlib)
volight-py kml flight.vlt --kmz                                   # Google Earth: cylinders, speed colours
volight-py kml flight.vlt --igc flight.igc --reconstructed --no-segments --kmz  # original (red), cylinders, rebuilt (blue)
volight-bench sweep data/samples/*/*.igc --sweep 0.5,1,2,4 --csv bench.csv  # rate–distortion
volight-bench corpus data/corpus -o data/benchmark/run1                     # storage vs IGC and lossless packs
```

From Python:

```python
from volight.igc import read_igc
from volight.fit import encode_track
from volight.codec import encode_flight, decode_flight
from volight.reconstruct import to_igc
from volight.query import closest_approach

flight, prep = encode_track(read_igc("flight.igc"))
data = encode_flight(flight)                      # bytes of the .vlt file
igc_text = to_igc(decode_flight(data))
print(closest_approach(flight, 45.80, 6.21).within(500))
```

At default tolerances a flight costs about 1.9 kB per hour, 87 times less than IGC and 2.4 times less
than the lossless baseline (see [Benchmark](#benchmark) and FORMAT § 6.5).

## Benchmark

`volight-bench corpus` on 441 personal paragliding flights (551.6 h, 87.5 MB of IGC, 1 s sampling),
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
| Volight files | no | yes | 1.01 MB | × 86.9 | × 9.03 |
| .vltpack (shared dictionary) | no | yes | 835.99 kB | × 104.6 | × 10.87 |
| .vltpack + xz -9e | no | no | 818.95 kB | × 106.8 | × 11.10 |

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
- **Volight files**: one lossy `.vlt` file per flight, within the guaranteed tolerances.
- **.vltpack (shared dictionary)**: all Volight flights in one archive with a shared zstd dictionary,
  each flight still readable on its own.
- **.vltpack + xz -9e**: the `.vltpack` compressed again with xz; it gains only 2 %, so the Volight
  payload is already close to incompressible.

Volight is 2.4 times smaller than the lossless baseline; the ratio to IGC grows with flight duration
(× 79 under 1 h, × 92 over 3 h).

## Two implementations

The format is defined by [FORMAT.md](FORMAT.md). The Python package is its reference implementation;
the Rust crates follow it function by function and are expected to write **the same bytes**.

- `testdata/` holds golden vectors: small synthetic IGC files and the `.vlt` bytes written by Python
  (`scripts/make_golden.py`). `cargo test` and `pytest` both check them.
- `scripts/compare_impl.py <dirs>` encodes every IGC file of a directory with both and lists the
  differences; the Rust output of a differing file is checked against the guarantees of FORMAT § 5.
- Measured: identical bytes on the 41 sample tracks, on 443 personal tracks and on 795 of 796 flights
  drawn from the FFVL database. The remaining one differs by 1 m on one node: a value half-way between
  two integers, rounded the other way because the two languages do not add floating-point numbers in the
  same order. Both files respect the tolerances.
- Archives and reconstructed IGC tracks were identical on the 41 samples.
- Speed, 4000 FFVL flights (1.4 GB of IGC), 16 cores: 2.9 s with Rust, guarantees checked (4 ms per
  flight and per core), against about 0.25 s per flight for Python.

A change of the format goes to FORMAT.md first, then to Python, then to Rust, then
`scripts/make_golden.py` is run again.

## Documentation

- [FORMAT.md](FORMAT.md) — flight model, guarantees, binary format, reconstruction, metrics.
- [PLAN.md](PLAN.md) — modules and development milestones.
