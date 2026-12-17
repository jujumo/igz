"""IGCZ: lossless, byte-exact compression of IGC files (``.igcz``), specified in docs/FORMAT_IGCZ.md.

The format is not defined here. Its source of truth is Baptiste Marchand's IGCZ project,
https://github.com/baptistemarchand/igcz (0BSD licence): this package is a pure-Python port of its
reference implementation (``experiments/``), at format version 6 (upstream release v0.3.2, commit
7fefa5d), and ``primer.txt`` is its preset dictionary, unchanged. Files written here must decode
upstream and the other way round; if they do not, this package is wrong.

    from flightcompact.lossless import encode, decode
    packed = encode(igc_bytes)
    assert decode(packed) == igc_bytes
"""

from .codec import MAGIC, VERSION, decode, encode
from .errors import Corrupt, IgczError, MidnightRollover, NotIgcz, NumberTooLarge, UnsupportedVersion

__all__ = ["MAGIC", "VERSION", "Corrupt", "IgczError", "MidnightRollover", "NotIgcz", "NumberTooLarge",
           "UnsupportedVersion", "decode", "encode"]
