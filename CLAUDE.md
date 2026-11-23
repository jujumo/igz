# CLAUDE.md

IGZ: compact, lossy format for paragliding flights (IGC), and the `flightcompact` Python toolbox.
Specification in [FORMAT.md](FORMAT.md), modules and milestones in [PLAN.md](PLAN.md).

## Conventions

- Documents, code, comments and identifiers in English. Commit messages in French.
- **No reference to Claude or Anthropic in commits**: no `Co-Authored-By` trailer, no "Generated with"
  line, in commit messages and in pull request descriptions.
- Keep FORMAT.md as the source of truth: any change to the model or the binary layout goes there first.
- Vocabulary from FORMAT.md § 1.2: fix, leg (segment or spiral), link, node, performance figures.

## Layout

- `src/flightcompact/`: package (`src/` layout); module roles in PLAN.md.
- `tests/`: pytest.
- `scripts/fetch_samples.sh`: downloads the sample IGC tracks into `data/samples/`.
- `data/`: local data, git-ignored; also used for temporary renders.
- `docs/`: SVG figures referenced by FORMAT.md; `scripts/make_example_figure.py` regenerates
  `docs/example_flight.svg`.

## Commands

Local conda environment in `.conda/` (git-ignored):

```sh
conda create -p ./.conda python=3.12 pip && ./.conda/bin/python -m pip install -e ".[plot]" pytest
./.conda/bin/python -m pytest          # 145 tests, ~40 s with the samples
./.conda/bin/igz --help
bash scripts/fetch_samples.sh          # sample tracks into data/samples/
```

`tests/test_samples.py` runs end to end on every sample and is skipped when `data/samples/` is empty.

Must stay usable on Linux and Windows: pure Python, no shell-only tooling in the package.
