# CLAUDE.md

`flightcompact`: Python toolbox for two compact formats of paragliding flights (IGC).

- **IGZ** (lossy, `.igz`, `.igzpack`): defined here. Code in `src/flightcompact/lossy/`, specification in
  [docs/FORMAT_IGZ.md](docs/FORMAT_IGZ.md).
- **IGCZ** (lossless, `.igcz`): defined upstream, <https://github.com/baptistemarchand/igcz> (format
  version 6, release v0.3.2, commit `7fefa5d`). Code in `src/flightcompact/lossless/` (a port),
  description in [docs/FORMAT_IGCZ.md](docs/FORMAT_IGCZ.md).

[FORMAT.md](FORMAT.md) is the index of both; modules and milestones in [PLAN.md](PLAN.md).

## Conventions

- Documents, code, comments and identifiers in English. Commit messages in French.
- **No reference to Claude or Anthropic in commits**: no `Co-Authored-By` trailer, no "Generated with"
  line, in commit messages and in pull request descriptions.
- IGZ: `docs/FORMAT_IGZ.md` is the source of truth: any change to the model or the binary layout goes
  there first.
- IGCZ: **upstream is the source of truth** (its `experiments/igcz.py`, `arith.py`, `codec.py`, `igc.py`,
  its `src/*.zig` and `experiments/primer.txt`). `docs/FORMAT_IGCZ.md` and `lossless/` only follow it:
  never change the IGCZ layout, the coder or `primer.txt` here. If they disagree with upstream, they are
  wrong. A new upstream format version means updating the document, the port, the test vectors and the
  pinned release together. Files must stay readable by upstream and the other way round.
- Vocabulary from FORMAT_IGZ § 1.2: fix, leg (segment or spiral), link, node, performance figures.

## Layout

- `src/flightcompact/`: package (`src/` layout); module roles in PLAN.md.
- `tests/`: pytest.
- `scripts/fetch_samples.sh`: downloads the sample IGC tracks into `data/samples/`.
- `scripts/fetch_corpus.py`: samples IGC tracks from flight databases (one `Provider` per site) into
  `data/corpus/<provider>/`; needs the operator's agreement, never run it unasked.
- `data/`: local data, git-ignored; also used for temporary renders.
- `docs/`: the two specifications, and the SVG figures referenced by FORMAT_IGZ.md;
  `scripts/make_example_figure.py` regenerates `docs/example_flight.svg`.

## Commands

Local conda environment in `.conda/` (git-ignored):

```sh
conda create -p ./.conda python=3.12 pip && ./.conda/bin/python -m pip install -e ".[plot]" pytest
./.conda/bin/python -m pytest          # 288 tests, ~70 s with the samples
./.conda/bin/igz --help
./.conda/bin/igz-bench --help          # sweep (rate-distortion), corpus (storage benchmark)
bash scripts/fetch_samples.sh          # sample tracks into data/samples/
```

`tests/test_samples.py` runs end to end on every sample and is skipped when `data/samples/` is empty.

Must stay usable on Linux and Windows: pure Python, no shell-only tooling in the package.
