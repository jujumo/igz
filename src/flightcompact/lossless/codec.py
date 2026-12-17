"""IGCZ: an .igc file to bytes and back, byte for byte (docs/FORMAT_IGCZ.md).

The first part is bytes, every number written as a varint:

    "IGCZ" version
    line ending              0 = "\\n", 1 = "\\r\\n"
    other lines              count, then their texts: lengths flag (+ lengths), size, texts joined
                             by "\\n" and deflated with the primer as a preset dictionary
    fix count
    invalid fixes            count, then their indexes (as changes)
    extension fields         mode 0: field count, then per field: width, kind (0 number, 1 text)
                             mode 1 (no field layout fits): nothing
                             then size + deflated text: text fields (mode 0) or all tails (mode 1)

The second part is one range-coded stream, one column after the other:

    time, lat, lng, pressure_alt, gnss_alt
    mode 0: number of fields of each fix, then each number field (on the fixes that have it)
    mode 1: tail length of each fix
    position of each other line (index of the fix it comes before)

"Other lines" are every line that is not a regular B-line, kept as raw text.
"""

from __future__ import annotations

import zlib
from importlib import resources
from itertools import accumulate

from .bline import TAIL_START, Fix, format_b, format_number, is_midnight_rollover, parse
from .errors import Corrupt, MidnightRollover, NotIgcz, UnsupportedVersion
from .rangecoder import RangeDecoder, RangeEncoder, read_column, write_column
from .varint import Reader, encode_number

MAGIC = b"IGCZ"
VERSION = 6
# Typical header text known to both sides. Part of the format: it must be the upstream file, byte for byte.
PRIMER = resources.files(__package__).joinpath("primer.txt").read_bytes()
PRIMER_SHA256 = "e1cd4a895b0a6969adc3edd4c29d957a21a3295ab6038877b7cbde0e772dd025"

COLUMNS = ("time", "lat", "lng", "pressure_alt", "gnss_alt")
NUMBER, TEXT = 0, 1
MAX_NUMBER_WIDTH = 12  # wider fields stay text: their values could overflow the coder
# A range-coded number costs at least 0.022 bit (probabilities saturate at 2017/2048), so a stream
# cannot hold more than 364 numbers per byte: larger counts can only come from a damaged file.
MAX_NUMBERS_PER_BYTE = 512
MAX_TAIL_BYTES = 1 << 31


# --------------------------------------------------------------------------- deflate with the primer


def _deflate(data: bytes) -> bytes:
    c = zlib.compressobj(9, zlib.DEFLATED, -15, zdict=PRIMER)  # -15: raw deflate, no header or checksum
    return c.compress(data) + c.flush()


def _inflate(data: bytes) -> bytes:
    d = zlib.decompressobj(-15, zdict=PRIMER)
    try:
        out = d.decompress(data) + d.flush()
    except zlib.error as e:
        raise Corrupt(f"damaged text block: {e}") from None
    if not d.eof:
        raise Corrupt("truncated text block")
    return out


# --------------------------------------------------------------------------- encoder


class _Writer:
    def __init__(self) -> None:
        self.buf = bytearray()

    def num(self, n: int) -> None:
        self.buf += encode_number(n)

    def blob(self, data: bytes) -> None:
        self.num(len(data))
        self.buf += data


def _write_texts(w: _Writer, lines: list[str]) -> None:
    # With "\r\n" line endings a line may contain a lone "\n"; then joining is ambiguous: store the lengths.
    with_lengths = any("\n" in line for line in lines)
    w.num(1 if with_lengths else 0)
    if with_lengths:
        for line in lines:
            w.num(len(line))
    w.blob(_deflate("\n".join(lines).encode("latin-1")))


def _i_record_widths(other_lines: list[str]) -> list[int] | None:
    """Widths of the extension fields declared by the first I-record, or None."""
    i_line = next((line for line in other_lines if line.startswith("I")), None)
    if i_line is None:
        return None
    try:
        widths = []
        expected_start = TAIL_START + 1  # the I-record counts bytes from 1
        # int() is deliberately the lenient Python one (spaces, sign, "_"): it is what upstream uses.
        for k in range(int(i_line[1:3])):
            field = i_line[3 + 7 * k : 10 + 7 * k]
            start, end = int(field[0:2]), int(field[2:4])
            if start != expected_start or end < start:
                return None
            widths.append(end - start + 1)
            expected_start = end + 1
    except ValueError:
        return None
    return widths


def _tail_layout(other_lines: list[str], tails: list[str]) -> list[int] | None:
    """Field widths such that every tail is exactly its first few fields, or None if there is none."""
    longest = max(map(len, tails), default=0)
    declared = _i_record_widths(other_lines)
    candidates = []
    if declared is not None:
        candidates.append(declared)
        if longest > sum(declared):
            # Some loggers write more than their I-record declares: one extra field for the rest.
            candidates.append(declared + [longest - sum(declared)])
    candidates.append([longest] if longest else [])
    for widths in candidates:
        bounds = set(accumulate(widths, initial=0))
        if all(len(t) in bounds for t in tails):
            return widths
    return None


def _is_number_field(values: list[str], width: int) -> bool:
    """True if every value comes back identical once read as a number and formatted again."""
    if width > MAX_NUMBER_WIDTH:
        return False
    try:
        return all(format_number(int(v), width) == v for v in values)
    except ValueError:
        return False


def _write_tail(w: _Writer, tails: list[str], other_lines: list[str]) -> list[list[int]]:
    """Writes the extension layout and raw text. Returns the columns for the coded part."""
    widths = _tail_layout(other_lines, tails)
    if widths is None:
        w.num(1)
        raw_text = "".join(tails)
        columns = [[len(t) for t in tails]]
    else:
        w.num(0)
        w.num(len(widths))
        field_count = {}
        for i, bound in enumerate(accumulate(widths, initial=0)):
            field_count.setdefault(bound, i)
        present = [field_count[len(t)] for t in tails]
        columns = [present]
        raw_parts: list[str] = []
        offset = 0
        for index, width in enumerate(widths):
            values = [t[offset : offset + width] for t, n in zip(tails, present) if n > index]
            w.num(width)
            if _is_number_field(values, width):
                w.num(NUMBER)
                columns.append([int(v) for v in values])
            else:
                w.num(TEXT)
                raw_parts += values
            offset += width
        raw_text = "".join(raw_parts)
    # Usually empty: skip deflate's own bytes then.
    w.blob(_deflate(raw_text.encode("latin-1")) if raw_text else b"")
    return columns


def encode(igc: bytes) -> bytes:
    """Encodes the bytes of an .igc file.

    Raises ``MidnightRollover`` for a flight whose clock jumps back by more than 12 hours.
    """
    text = bytes(igc).decode("latin-1")  # never fails, and maps each byte to one character
    crlf = "\r\n" in text

    fixes: list[Fix] = []
    other_lines: list[str] = []
    positions: list[int] = []  # index of the fix each other line comes before
    for line in text.split("\r\n" if crlf else "\n"):
        fix = parse(line)
        if fix is None:
            other_lines.append(line)
            positions.append(len(fixes))
            continue
        if fixes and is_midnight_rollover(fixes[-1].time, fix.time):
            raise MidnightRollover("midnight rollover")
        fixes.append(fix)

    w = _Writer()
    w.buf += MAGIC + bytes([VERSION])
    w.num(1 if crlf else 0)

    w.num(len(other_lines))
    _write_texts(w, other_lines)

    w.num(len(fixes))

    invalid = [i for i, f in enumerate(fixes) if f.valid == "V"]
    w.num(len(invalid))
    previous = 0
    for i in invalid:
        w.num(i - previous)
        previous = i

    tail_columns = _write_tail(w, [f.tail for f in fixes], other_lines)

    enc = RangeEncoder()
    for name in COLUMNS:
        write_column(enc, [getattr(f, name) for f in fixes], slope=True)
    for values in tail_columns:
        write_column(enc, values, slope=False)
    write_column(enc, positions, slope=False)
    return bytes(w.buf) + enc.finish()


# --------------------------------------------------------------------------- decoder


def _read_texts(r: Reader, count: int) -> list[str]:
    with_lengths = r.num() == 1
    lengths = [r.len() for _ in range(count)] if with_lengths else []
    text = _inflate(r.bytes(r.len())).decode("latin-1")
    if count == 0:
        return []
    if not with_lengths:
        lines = text.split("\n")
        if len(lines) != count:
            raise Corrupt("wrong number of lines in the text block")
        return lines
    lines, offset = [], 0
    for n in lengths:
        if offset + n > len(text):
            raise Corrupt("text block shorter than its lines")
        lines.append(text[offset : offset + n])
        offset += n + 1
    return lines


def _read_tail(r: Reader) -> tuple[list[tuple[int, int]] | None, str]:
    fields = None
    if r.num() == 0:
        fields = []
        for _ in range(r.len()):
            width = r.len()
            fields.append((width, r.num()))
    size = r.len()
    raw_text = _inflate(r.bytes(size)).decode("latin-1") if size else ""
    return fields, raw_text


def _decode_tails(dec: RangeDecoder, count: int, fields: list[tuple[int, int]] | None, raw_text: str) -> list[str]:
    if fields is None:
        tails, offset = [], 0
        for n in read_column(dec, count, slope=False):
            if n < 0 or n > len(raw_text) - offset:
                raise Corrupt("extension text shorter than the tails")
            tails.append(raw_text[offset : offset + n])
            offset += n
        return tails

    present = read_column(dec, count, slope=False)
    ends = list(accumulate((width for width, _ in fields), initial=0))  # where each field ends in a tail
    total = 0
    for n in present:
        if n < 0 or n > len(fields):
            raise Corrupt("fix with more fields than the layout")
        total += ends[n]
    if total > MAX_TAIL_BYTES:
        raise Corrupt("implausibly large extensions")

    parts: list[list[str]] = [[] for _ in range(count)]
    offset = 0
    for index, (width, kind) in enumerate(fields):
        owners = [i for i in range(count) if present[i] > index]
        if kind == NUMBER:
            values = [format_number(v, width) for v in read_column(dec, len(owners), slope=False)]
            if any(len(v) != width for v in values):
                raise Corrupt("number wider than its field")
        else:
            if width * len(owners) > len(raw_text) - offset:
                raise Corrupt("extension text shorter than its fields")
            values = [raw_text[offset + k * width : offset + (k + 1) * width] for k in range(len(owners))]
            offset += len(owners) * width
        for i, v in zip(owners, values):
            parts[i].append(v)
    return ["".join(p) for p in parts]


def decode(data: bytes) -> bytes:
    """Rebuilds the exact bytes of the original .igc file.

    Raises ``NotIgcz``, ``UnsupportedVersion`` or ``Corrupt`` (all ``IgczError``, a ``ValueError``).
    """
    data = bytes(data)
    if len(data) < len(MAGIC) + 1 or not data.startswith(MAGIC):
        raise NotIgcz("not an IGCZ file")
    if data[len(MAGIC)] != VERSION:
        raise UnsupportedVersion(f"IGCZ version {data[len(MAGIC)]}, only version {VERSION} is supported")
    max_count = MAX_NUMBERS_PER_BYTE * (len(data) + 16)

    r = Reader(data, len(MAGIC) + 1)
    eol = "\r\n" if r.num() == 1 else "\n"

    other_count = r.len()
    if other_count > max_count:
        raise Corrupt("implausible line count")
    other_texts = _read_texts(r, other_count)

    count = r.len()
    if count > max_count:
        raise Corrupt("implausible fix count")
    invalid = set()
    index = 0
    for _ in range(r.len()):
        index += r.num()
        if not 0 <= index < count:
            raise Corrupt("invalid fix index out of range")
        invalid.add(index)

    fields, raw_text = _read_tail(r)

    dec = RangeDecoder(data, r.pos)
    time, lat, lng, pressure_alt, gnss_alt = (read_column(dec, count, slope=True) for _ in COLUMNS)
    tails = _decode_tails(dec, count, fields, raw_text)
    positions = read_column(dec, other_count, slope=False)

    lines = []
    k = 0
    for i in range(count + 1):
        while k < other_count and positions[k] == i:
            lines.append(other_texts[k])
            k += 1
        if i < count:
            lines.append(format_b(Fix(time[i], lat[i], lng[i], "V" if i in invalid else "A",
                                      pressure_alt[i], gnss_alt[i], tails[i])))
    if k != other_count:
        raise Corrupt("line position out of order or out of range")
    try:
        return eol.join(lines).encode("latin-1")
    except UnicodeEncodeError:  # cannot happen: every piece is latin-1 text or ASCII digits
        raise Corrupt("damaged text") from None
