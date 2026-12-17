"""Whole numbers in as few bytes as possible (FORMAT_IGCZ § 3.1).

Zigzag folds the sign in (0, -1, 1, -2, 2... become 0, 1, 2, 3, 4...), then 7 bits per byte,
least significant group first, with the high bit meaning "more bytes follow". Values are 64-bit.
"""

from __future__ import annotations

from .errors import Corrupt

MASK64 = (1 << 64) - 1
INT64_MIN = -(1 << 63)
INT64_MAX = (1 << 63) - 1


def zigzag(n: int) -> int:
    return 2 * n if n >= 0 else -2 * n - 1


def unzigzag(z: int) -> int:
    return z >> 1 if z & 1 == 0 else -((z + 1) >> 1)


def encode_number(n: int) -> bytes:
    if not INT64_MIN <= n <= INT64_MAX:
        raise OverflowError(f"not a 64-bit number: {n}")
    x = zigzag(n)
    out = bytearray()
    while x >= 0x80:
        out.append((x & 0x7F) | 0x80)
        x >>= 7
    out.append(x)
    return bytes(out)


class Reader:
    """Reads the byte-oriented first part of a file. Every failure is ``Corrupt``."""

    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos

    def num(self) -> int:
        x = 0
        shift = 0
        while True:
            if self.pos >= len(self.data) or shift >= 64:
                raise Corrupt("truncated or oversized number")
            byte = self.data[self.pos]
            self.pos += 1
            x |= (byte & 0x7F) << shift
            if byte < 0x80:
                return unzigzag(x & MASK64)
            shift += 7

    def len(self) -> int:
        """A number that must be a count or a length."""
        n = self.num()
        if n < 0:
            raise Corrupt("negative count")
        return n

    def bytes(self, size: int) -> bytes:
        if size > len(self.data) - self.pos:
            raise Corrupt("truncated block")
        chunk = self.data[self.pos : self.pos + size]
        self.pos += size
        return chunk
