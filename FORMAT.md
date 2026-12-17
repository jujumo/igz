# FORMAT — two compact formats for IGC flights

This repository works with two formats. They answer different needs and share nothing at the byte
level.

| | **IGZ** (lossy) | **IGCZ** (lossless) |
|---|---|---|
| Specification | [docs/FORMAT_IGZ.md](docs/FORMAT_IGZ.md) | [docs/FORMAT_IGCZ.md](docs/FORMAT_IGCZ.md) |
| Source of truth | this repository: `docs/FORMAT_IGZ.md` | upstream: <https://github.com/baptistemarchand/igcz> (format version 6) |
| Extension, magic | `.igz` (`IGZF`), archive `.igzpack` (`IGZP`) | `.igcz` (`IGCZ`) |
| Decoding gives | a plausible IGC track within the encoder's tolerances | the exact bytes of the original IGC file |
| What is kept | a flight model: legs (segments, spirals), performance figures, a few metadata | everything: every record, extensions, signature, line endings |
| What is lost | individual fixes, extensions, events, signature (`G`) | nothing |
| Size | about 1.9 kB per flight hour at default tolerances | about 20 times smaller than IGC |
| Use | machine learning on large corpora, distance queries on legs | archiving, proof of flight |
| Python package | `flightcompact.lossy` | `flightcompact.lossless` |
| Command line | `igz encode`, `igz decode`, … | `igz encode --lossless`, `igz decode` |

## Source of truth

- **IGZ** is defined here. Any change to the model or to the binary layout goes into
  [docs/FORMAT_IGZ.md](docs/FORMAT_IGZ.md) first, then into `flightcompact.lossy`.
- **IGCZ** is defined by Baptiste Marchand's project, <https://github.com/baptistemarchand/igcz>
  (0BSD licence): its Python reference implementation (`experiments/igcz.py`, `arith.py`, `codec.py`,
  `igc.py`), its Zig library (`src/`) and its preset dictionary (`experiments/primer.txt`).
  [docs/FORMAT_IGCZ.md](docs/FORMAT_IGCZ.md) describes format version 6 as of upstream release
  v0.3.2 (commit `7fefa5d`), and `flightcompact.lossless` is a port of it. Neither defines a format
  of its own: where they disagree with upstream, upstream is right and they must be corrected.
