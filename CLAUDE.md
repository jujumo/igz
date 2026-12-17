# CLAUDE.md

Volight: compact, lossy format for paragliding flights (IGC), with two implementations: the `volight` native
tool in Rust (`crates/`, the one that is distributed) and the `volight` Python toolbox (`python/`,
the reference implementation). Specification in [FORMAT.md](FORMAT.md), modules and milestones in
[PLAN.md](PLAN.md).

## Conventions

- Documents, code, comments and identifiers in English. Commit messages in French.
- **No reference to Claude or Anthropic in commits**: no `Co-Authored-By` trailer, no "Generated with"
  line, in commit messages and in pull request descriptions.
- Keep FORMAT.md as the source of truth: any change to the model or the binary layout goes there first.
- Python is the reference: a change of the model or of the encoder is made in Python first, then ported
  to Rust, which must write the same bytes; then run `scripts/make_golden.py` and commit `testdata/`.
- Neither language calls the other. They share only FORMAT.md and `testdata/`.
- Rust: `cargo fmt` and `cargo clippy --all-targets` clean; numpy semantics (round half to even,
  `interp`, `unwrap`, `searchsorted`) live in `crates/volight-core/src/num.rs`, use them rather than `f64::round`.
- Vocabulary from FORMAT.md § 1.2: fix, leg (segment or spiral), link, node, performance figures.

## Layout

- `Cargo.toml`: Rust workspace. `crates/volight-core/`: library (same module names as the Python package).
  `crates/volight-cli/`: the `volight` binary (clap, rayon).
- `python/`: the `volight` package (`python/src/` layout, `python/pyproject.toml`) and its pytest
  suite in `python/tests/`; module roles in PLAN.md. Its command is `volight-py`.
- `testdata/`: golden vectors (`.igc` and the expected `.vlt`), written by `scripts/make_golden.py`,
  checked by both test suites.
- `scripts/compare_impl.py`: encodes a directory of IGC files with both implementations and compares.
- `scripts/fetch_samples.sh`: downloads the sample IGC tracks into `data/samples/`.
- `scripts/fetch_corpus.py`: samples IGC tracks from flight databases (one `Provider` per site) into
  `data/corpus/<provider>/`; needs the operator's agreement, never run it unasked.
- `data/`: local data, git-ignored; also used for temporary renders.
- `docs/`: SVG figures referenced by FORMAT.md; `scripts/make_example_figure.py` regenerates
  `docs/example_flight.svg`.
- `.github/workflows/`: `ci.yml` (tests on Linux, macOS, Windows), `release.yml` (binaries on a tag).

## Commands

Rust:

```sh
cargo test                             # unit tests and golden vectors
cargo build --release                  # target/release/volight
./target/release/volight --help
```

Python, local conda environment in `.conda/` (git-ignored):

```sh
conda create -p ./.conda python=3.12 pip && ./.conda/bin/python -m pip install -e "python/[plot]" pytest
./.conda/bin/python -m pytest python   # ~55 s with the samples
./.conda/bin/volight-py --help
./.conda/bin/volight-bench --help          # sweep (rate-distortion), corpus (storage benchmark)
bash scripts/fetch_samples.sh          # sample tracks into data/samples/
./.conda/bin/python scripts/compare_impl.py data/samples   # Rust against Python, needs the release build
```

`python/tests/test_samples.py` runs end to end on every sample and is skipped when `data/samples/` is empty.

Must stay usable on Linux, macOS and Windows: the Python package is pure Python, the Rust crates use no
platform-specific code, and no shell-only tooling in either.
