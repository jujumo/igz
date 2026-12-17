"""Adaptive binary range coder and the number model built on it (FORMAT_IGCZ § 8 to § 10).

The coder stores yes/no answers, each with a probability learned as it goes (the design of LZMA's
range coder). A number, the error of a guess, becomes a short series of questions:

    1. was the guess exact?
    2. was the error negative?
    3. how many binary digits does it have?   (one "more digits?" at a time)
    4. what are those digits?

Each question has its own probabilities, with one set per context (the size of the last two errors).
"""

from __future__ import annotations

from .errors import Corrupt, NumberTooLarge
from .varint import INT64_MAX, INT64_MIN

PROB_BITS = 11
PROB_ONE = 1 << PROB_BITS
PROB_INIT = PROB_ONE // 2
MOVE = 5  # each answer moves its probability 1/32 of the way
TOP = 1 << 24
MASK32 = 0xFFFFFFFF

CONTEXTS = 8  # size of the last two errors: 0, 1, 2-3, 4-7, ..., 64+
MAX_DIGITS = 64
LEARNED_DIGITS = 6  # digits after the leading 1 that get learned odds; later ones cost one bit each


class RangeEncoder:
    def __init__(self) -> None:
        self.low = 0  # up to 33 bits: bit 32 is a pending carry
        self.range = MASK32
        self.cache = 0
        self.cache_size = 1
        self.out = bytearray()

    def _shift_low(self) -> None:
        low = self.low
        if low < 0xFF000000 or low > MASK32:
            # The top byte is final (or a carry just made it final): write it and the pending 0xFF bytes.
            carry = low >> 32
            temp = self.cache
            while True:
                self.out.append((temp + carry) & 0xFF)
                temp = 0xFF
                self.cache_size -= 1
                if self.cache_size == 0:
                    break
            self.cache = (low >> 24) & 0xFF
        self.cache_size += 1
        self.low = (low & 0x00FFFFFF) << 8

    def bit(self, probs: list[int], i: int, bit: int) -> None:
        """Stores one answer using, then updating, the probability ``probs[i]`` (of a 0)."""
        p = probs[i]
        bound = (self.range >> PROB_BITS) * p
        if bit:
            self.low += bound
            self.range -= bound
            probs[i] = p - (p >> MOVE)
        else:
            self.range = bound
            probs[i] = p + ((PROB_ONE - p) >> MOVE)
        while self.range < TOP:
            self.range <<= 8
            self._shift_low()

    def direct(self, value: int, nbits: int) -> None:
        """Stores ``nbits`` bits, most significant first, each as likely 0 as 1."""
        for k in range(nbits - 1, -1, -1):
            self.range >>= 1
            if (value >> k) & 1:
                self.low += self.range
            while self.range < TOP:
                self.range <<= 8
                self._shift_low()

    def finish(self) -> bytes:
        for _ in range(5):
            self._shift_low()
        return bytes(self.out)


class RangeDecoder:
    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos
        self.range = MASK32
        self.code = 0
        for _ in range(5):
            self.code = (self.code << 8) | self._next_byte()

    def _next_byte(self) -> int:
        # Past the end the stream reads as zeros.
        b = self.data[self.pos] if self.pos < len(self.data) else 0
        self.pos += 1
        return b

    def bit(self, probs: list[int], i: int) -> int:
        p = probs[i]
        bound = (self.range >> PROB_BITS) * p
        if self.code < bound:
            self.range = bound
            probs[i] = p + ((PROB_ONE - p) >> MOVE)
            b = 0
        else:
            self.code -= bound
            self.range -= bound
            probs[i] = p - (p >> MOVE)
            b = 1
        while self.range < TOP:
            self.range <<= 8
            self.code = ((self.code << 8) | self._next_byte()) & MASK32
        return b

    def direct(self, nbits: int) -> int:
        value = 0
        for _ in range(nbits):
            self.range >>= 1
            b = 0
            if self.code >= self.range:
                self.code -= self.range
                b = 1
            value = (value << 1) | b
            while self.range < TOP:
                self.range <<= 8
                self.code = ((self.code << 8) | self._next_byte()) & MASK32
        return value


class Model:
    """The learned probabilities of one column."""

    def __init__(self) -> None:
        self.exact = [PROB_INIT] * CONTEXTS
        self.negative = [PROB_INIT] * (CONTEXTS * 3)
        self.more_digits = [[PROB_INIT] * MAX_DIGITS for _ in range(CONTEXTS)]
        # One binary tree per digit count; node 1 is the root, node 0 is unused.
        self.digits = [[PROB_INIT] * (2 << LEARNED_DIGITS) for _ in range(MAX_DIGITS)]


def _context(e1: int, e2: int) -> int:
    return min((abs(e1) + abs(e2)).bit_length(), CONTEXTS - 1)


def _sign_context(ctx: int, e1: int) -> int:
    return ctx * 3 + (0 if e1 < 0 else 1 if e1 == 0 else 2)


def _write_error(enc: RangeEncoder, m: Model, e: int, e1: int, e2: int) -> None:
    ctx = _context(e1, e2)
    enc.bit(m.exact, ctx, 1 if e != 0 else 0)
    if e == 0:
        return
    enc.bit(m.negative, _sign_context(ctx, e1), 1 if e < 0 else 0)

    magnitude = abs(e)
    n = magnitude.bit_length()
    if n >= MAX_DIGITS:
        raise NumberTooLarge(f"number too large: {e}")
    more = m.more_digits[ctx]
    for i in range(n - 1):
        enc.bit(more, i, 1)
    enc.bit(more, n - 1, 0)

    # The leading digit is always 1: send the n-1 digits after it.
    learned = min(n - 1, LEARNED_DIGITS)
    tree = m.digits[n]
    node = 1
    for k in range(n - 2, n - 2 - learned, -1):
        b = (magnitude >> k) & 1
        enc.bit(tree, node, b)
        node = node * 2 + b
    rest = n - 1 - learned
    if rest:
        enc.direct(magnitude & ((1 << rest) - 1), rest)


def _read_error(dec: RangeDecoder, m: Model, e1: int, e2: int) -> int:
    ctx = _context(e1, e2)
    if not dec.bit(m.exact, ctx):
        return 0
    negative = dec.bit(m.negative, _sign_context(ctx, e1))

    more = m.more_digits[ctx]
    n = 1
    while dec.bit(more, n - 1):
        n += 1
        if n >= MAX_DIGITS:
            raise Corrupt("number with too many digits")

    learned = min(n - 1, LEARNED_DIGITS)
    tree = m.digits[n]
    node = 1
    for _ in range(learned):
        node = node * 2 + dec.bit(tree, node)
    magnitude = node  # the leading 1 plus the learned digits
    rest = n - 1 - learned
    if rest:
        magnitude = (magnitude << rest) | dec.direct(rest)
    return -magnitude if negative else magnitude


def write_column(enc: RangeEncoder, values: list[int], slope: bool) -> None:
    """``slope`` guesses "same change as last time"; otherwise "same value as last time"."""
    m = Model()
    prev = prev_change = 0
    e1 = e2 = 0
    for v in values:
        change = v - prev
        e = change - (prev_change if slope else 0)
        _write_error(enc, m, e, e1, e2)
        e2, e1 = e1, e
        prev_change = change
        prev = v


def read_column(dec: RangeDecoder, count: int, slope: bool) -> list[int]:
    m = Model()
    values = []
    prev = prev_change = 0
    e1 = e2 = 0
    for _ in range(count):
        e = _read_error(dec, m, e1, e2)
        v = prev + (prev_change if slope else 0) + e
        change = v - prev
        # Other implementations work on 64-bit integers: what overflows there is refused here too.
        if not (INT64_MIN <= v <= INT64_MAX and INT64_MIN <= change <= INT64_MAX):
            raise Corrupt("number out of the 64-bit range")
        values.append(v)
        e2, e1 = e1, e
        prev_change = change
        prev = v
    return values
