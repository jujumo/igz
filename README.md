# flightcompact

**IGZ** ("IGC zip", extension `.igz`): a compact, lossy representation of paragliding flights recorded
as IGC, and a Python toolbox to convert IGC → IGZ and IGZ → IGC.

> **Status**: specification and project skeleton only. The encoder, decoder and CLI described below
> are not implemented yet; see [PLAN.md](PLAN.md) for the milestones.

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

**Option 2: conda**

```sh
conda create -n flightcompact python=3.12
conda activate flightcompact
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

Planned command-line interface (not implemented yet):

```sh
igz encode flight.igc -o flight.igz                       # IGC -> IGZ, default tolerances
igz encode flight.igc --eps-xt 50 --eps-at 100 --eps-v 20 # coarser, smaller
igz decode flight.igz -o flight.igc                       # IGZ -> plausible IGC track
igz eval flight.igc flight.igz                            # similarity metrics, bound checks
igz inspect flight.igz                                    # header, legs, sizes
igz plot flight.igc flight.igz                            # original vs reconstructed
igz pack *.igz -o corpus.igzpack                          # corpus archive with random access
```

The option names above are indicative and will be fixed with the CLI.

## Documentation

- [FORMAT.md](FORMAT.md) — flight model, guarantees, binary format, reconstruction, metrics.
- [PLAN.md](PLAN.md) — modules and development milestones.
