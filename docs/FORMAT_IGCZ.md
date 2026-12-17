# FORMAT — IGCZ, lossless compact encoding of IGC files

Format version: **6**. Extension `.igcz`. For the lossy companion format (IGZ), see
[FORMAT_IGZ.md](FORMAT_IGZ.md); overview in [../FORMAT.md](../FORMAT.md).

> **Source of truth.** IGCZ is defined by Baptiste Marchand's project,
> <https://github.com/baptistemarchand/igcz> (0BSD licence), not by this document. The normative
> material is its Python reference implementation (`experiments/igcz.py`, `arith.py`, `codec.py`,
> `igc.py`), its Zig library (`src/igcz.zig`, `arith.zig`, `varint.zig`, `bline.zig`, `deflate.zig`)
> and its preset dictionary (`experiments/primer.txt`).
>
> This document describes format version 6 as found in upstream release **v0.3.2** (commit
> `7fefa5d`). It is a description written so that the codec can be re-implemented in another language
> without reading that code; it does not define a format of its own. If it disagrees with upstream,
> upstream is right and this document must be corrected. A new upstream format version means updating
> this document, `flightcompact.lossless` and the pinned release together.

## 1. Scope and conventions

IGCZ turns the bytes of an IGC file into a much smaller file (about 20 times), from which the
**exact original bytes** are rebuilt: every record, line ending, extension and signature.

- **Bytes, not text.** The input is a byte string. Where this document says "character" or "text",
  one character is one byte (as if decoded with ISO-8859-1). No Unicode handling is involved.
- **Integers** are signed 64-bit unless stated otherwise. `a >> n` is a logical shift on unsigned
  values. `bitlen(x)` is the number of binary digits of `x ≥ 0` (`bitlen(0) = 0`, `bitlen(1) = 1`,
  `bitlen(5) = 3`).
- **Decoders are fully specified**: a file has exactly one decoding, or is an error. The only latitude
  is a resource limit on absurd counts in damaged files (§ 12).
- **Encoders have some freedom**: the deflate streams (§ 3.3) may be produced by any deflate
  compressor, and the extension layout (§ 7) may be chosen differently. Two encoders therefore need
  not produce identical files; compatibility is checked by decoding, never by comparing encoded
  bytes. An encoder following this document with zlib at level 9 produces the same bytes as the
  Python reference implementation.
- There is **no checksum** and no length field for the whole file: a truncated or altered file may
  decode without error to different content. Store a hash next to the file if that matters.

The fixed strings and numbers of the format:

| Name | Value |
|---|---|
| magic | the 4 bytes `IGCZ` (`49 47 43 5A`) |
| version | one byte, `06` |
| primer | upstream `experiments/primer.txt`: 32,761 bytes, SHA-256 `e1cd4a895b0a6969adc3edd4c29d957a21a3295ab6038877b7cbde0e772dd025` |

## 2. File overview

A file is two parts, one after the other, with no padding and no separator:

1. a **byte part**: magic, version, then varints (§ 3.1) and deflated text blocks (§ 3.3);
2. a **coded part**: a single range-coded stream (§ 8) running to the end of the file, holding
   columns of numbers (§ 10).

The IGC file is first split into lines (§ 4). Each line is either a **fix** (a regular B-record,
§ 5), stored as numbers in columns, or an **other line** (anything else), stored as raw text.

| # | Item | Encoding | Section |
|---|---|---|---|
| 1 | magic `IGCZ` | 4 bytes | § 6.1 |
| 2 | version `6` | 1 byte | § 6.1 |
| 3 | line ending | varint: 0 = LF, 1 = CRLF | § 6.2 |
| 4 | other line count `L` | varint | § 6.3 |
| 5 | lengths flag | varint: 0 or 1 | § 6.3 |
| 6 | line lengths (only if flag = 1) | `L` varints | § 6.3 |
| 7 | other lines text | blob: deflate of the lines joined by LF | § 6.3 |
| 8 | fix count `N` | varint | § 6.4 |
| 9 | invalid fix count `V` | varint | § 6.5 |
| 10 | invalid fix indexes | `V` varints, each the difference with the previous index | § 6.5 |
| 11 | tail mode | varint: 0 = fields, 1 = raw tails | § 6.6 |
| 12 | field count `F` (mode 0 only) | varint | § 6.6 |
| 13 | fields (mode 0 only) | `F` × (varint width, varint kind: 0 = number, 1 = text) | § 6.6 |
| 14 | tail text | blob: deflate, or size 0 when the text is empty | § 6.6 |
| 15 | coded part | range-coded columns, to the end of the file | § 8 – § 10 |

Columns of the coded part, in order: `time`, `lat`, `lng`, `pressure_alt`, `gnss_alt` (`N` values
each); then in mode 0 the number of fields of each fix (`N` values) followed by one column per
number field, or in mode 1 the tail length of each fix (`N` values); finally the position of each
other line (`L` values).

## 3. Primitives

### 3.1 Varint

A signed 64-bit integer `n` is written in 1 to 10 bytes:

1. **zigzag**: `z = 2n` if `n ≥ 0`, else `z = −2n − 1` (so 0, −1, 1, −2, 2… become 0, 1, 2, 3, 4…;
   in two's complement, `z = (n << 1) XOR (n >> 63)` with an arithmetic right shift). `z` is an
   unsigned 64-bit value.
2. **7 bits per byte, least significant group first**: while `z ≥ 128`, emit `(z AND 127) OR 128`
   and shift `z` right by 7; then emit `z`.

```
read_varint():
    z = 0; shift = 0
    loop:
        if no byte left or shift >= 64: fail Corrupt
        b = next byte
        z = z OR ((b AND 127) << shift)        # keep the low 64 bits only
        if b < 128: break
        shift = shift + 7
    return (z >> 1) if z is even else −((z + 1) >> 1)
```

Examples: `0` → `00`, `−1` → `01`, `1` → `02`, `63` → `7E`, `−64` → `7F`, `64` → `80 01`,
`300` → `D8 04`.

A varint used as a **count, length, size or width** must not be negative (else Corrupt).

### 3.2 Blob

A blob is a varint `size` followed by `size` bytes. A size larger than what is left of the file is
Corrupt.

### 3.3 Deflate with the primer

Text blocks are **raw deflate** streams (RFC 1951: no zlib or gzip header, no checksum, 32 KiB
window) compressed with the **primer as preset dictionary**: before the first byte of the text, the
compressor's history window already contains the 32,761 bytes of the primer, so matches may point
back into it. The primer is typical IGC header text; it must be the upstream file byte for byte
(check its SHA-256, and keep version control from converting its line endings).

With zlib this is `deflateInit2(level, Z_DEFLATED, windowBits = −15, …)` +
`deflateSetDictionary(primer)` and `inflateInit2(−15)` + `inflateSetDictionary(primer)`
(Python: `zlib.compressobj(9, zlib.DEFLATED, -15, zdict=primer)`, `zlib.decompressobj(-15, zdict=primer)`).

With a deflate library that has no preset dictionary:

- **Decompress**: build `00`, `F9 7F`, `06 80`, the primer, then the blob. The first five bytes are
  the header of a non-final *stored* block of 32,761 bytes (`LEN = 0x7FF9` little-endian, then its
  one's complement). Inflate this as one raw deflate stream and drop the first 32,761 bytes of the
  output.
- **Compress**: feed the primer, do a sync flush (output aligned to a byte, history kept), discard
  everything written so far, then feed the text and finish; the blob is what is written after the
  flush.

The stream must be complete (its final block present and ended inside the blob), else Corrupt.
Bytes of the blob after the end of the final block are ignored. The compression level is free. The deflate of an empty text is 2 bytes with zlib (`03 00`).

## 4. Splitting the IGC file into lines

1. The line ending is **CRLF** (`0D 0A`) if that sequence occurs anywhere in the file, else **LF**
   (`0A`).
2. Split the file on every occurrence of the line ending. A file of `k` line endings gives `k + 1`
   lines; a file ending with a line ending therefore has a last, empty line, and an empty file is
   one empty line. Lines may be empty. In a CRLF file a line may contain a lone `0A`; a lone `0D`
   is an ordinary byte in both cases.
3. Going through the lines in order, each line that is a regular B-line (§ 5) is a **fix**; every
   other line is an **other line**, and its **position** is the number of fixes seen before it (the
   index of the fix it comes before; `N` for lines after the last fix).

Decoding is the reverse: the lines, in their original order, joined by the line ending.

Fixes are numbered from 0. Positions are non-decreasing, between 0 and `N`.

## 5. Regular B-lines

### 5.1 Layout

A B-record is at least 35 bytes; the **head** is the first 35, the **tail** (extension fields) is
whatever follows, possibly empty.

| Bytes (0-based) | Content |
|---|---|
| 0 | `B` |
| 1–2, 3–4, 5–6 | `HH`, `MM`, `SS`: UTC time |
| 7–8, 9–13 | latitude: degrees `DD`, then minutes × 1000 `MMmmm` |
| 14 | `N` or `S` |
| 15–17, 18–22 | longitude: degrees `DDD`, then minutes × 1000 `MMmmm` |
| 23 | `E` or `W` |
| 24 | validity: `A` or `V` |
| 25–29 | pressure altitude, metres |
| 30–34 | GNSS altitude, metres |
| 35– | tail |

### 5.2 The fix

| Value | Definition |
|---|---|
| `time` | `HH × 3600 + MM × 60 + SS` |
| `lat` | `DD × 60000 + MMmmm`, negated for `S` |
| `lng` | `DDD × 60000 + MMmmm`, negated for `W` |
| `valid` | `A` or `V` |
| `pressure_alt`, `gnss_alt` | the 5-character field as a number |
| `tail` | bytes from 35 on |

### 5.3 Formatting

`pad(v, w)` writes the integer `v` in decimal, zero-padded to **at least** `w` characters, the minus
sign counting in the width: `pad(7, 3)` = `007`, `pad(−34, 5)` = `-0034`, `pad(−5, 2)` = `-5`,
`pad(123456, 2)` = `123456`. (C: `%0*d`; Python: `f"{v:0{w}d}"`.)

```
format_head(fix):
    h = floor(fix.time / 3600);  r = fix.time − 3600 × h          # floor division, r in 0..3599
    return "B" + pad(h, 2) + pad(floor(r / 60), 2) + pad(r mod 60, 2)
         + pad(floor(|fix.lat| / 60000), 2) + pad(|fix.lat| mod 60000, 5) + ("S" if fix.lat < 0 else "N")
         + pad(floor(|fix.lng| / 60000), 3) + pad(|fix.lng| mod 60000, 5) + ("W" if fix.lng < 0 else "E")
         + fix.valid + pad(fix.pressure_alt, 5) + pad(fix.gnss_alt, 5)

format_b(fix) = format_head(fix) + fix.tail
```

A decoder applies `format_b` to whatever numbers it decoded, without checking ranges.

### 5.4 Which lines are regular

A line is a **regular B-line** when it is at least 35 bytes long, starts with `B`, and
`format_head` of its fix gives back its first 35 bytes exactly. Every numeric field is read as
decimal digits with an optional leading `-`. Spelled out, the head must match all of:

- `HH`: two digits (00–99, not limited to 23), or `-` and a digit 1–9;
- `MM` and `SS`: two digits, value below 60;
- latitude: two digits, then five digits of value below 60000, then `N` or `S`; `S` only when the
  latitude is not zero;
- longitude: three digits, then five digits below 60000, then `E` or `W`; `W` only when the
  longitude is not zero;
- validity `A` or `V`;
- each altitude: five digits, or `-` and four digits that are not all zero (`-0001` is −1;
  `-0000`, `+0001`, ` 1234` are not regular).

Any other line starting with `B` (too short, minutes of 60 or more, unknown validity or
hemisphere…) is an other line and is stored as text. The tail is not examined here.

### 5.5 Midnight

An encoder **refuses** a file in which a fix has `time < previous fix time − 43200` (the clock
jumps back by more than 12 hours: a flight across midnight UTC); no file is produced. The previous
fix is the one before it in fix order, whatever other lines lie between them. A step back of exactly
43,200 s or less is accepted. A decoder does not check this.

## 6. The byte part

### 6.1 Magic and version

The bytes `49 47 43 5A` then the byte `06`. The version is a plain byte, not a varint.

Decoder: fewer than 5 bytes, or another magic → *not an IGCZ file*; another version byte →
*unsupported version*.

### 6.2 Line ending

Varint `1` for CRLF, `0` for LF. A decoder treats the value 1 as CRLF and any other value as LF.

### 6.3 Other lines

1. Varint `L`: number of other lines.
2. Varint **lengths flag**: 1 if at least one other line contains the byte `0A` (possible only in
   a CRLF file), else 0. A decoder treats 1 as "lengths present" and any other value as absent.
3. If the flag is 1: `L` varints, the length in bytes of each line.
4. A blob: the deflate (§ 3.3) of the lines joined by a single `0A` (no trailing `0A`). The blob is
   present even when `L = 0` (it then holds the deflate of an empty text).

Decoder, with `text` the inflated blob:

- `L = 0`: no line (the text is ignored);
- flag 0: split `text` on `0A`; the result must be exactly `L` lines, else Corrupt;
- flag 1: with `start = 0`, for each stored length `n` in order: if `start + n` exceeds the length of
  `text`, Corrupt; the line is the `n` bytes from `start`; then `start = start + n + 1` (the `0A` is
  skipped without being checked).

The positions of these lines are in the coded part (§ 10).

### 6.4 Fix count

Varint `N`.

### 6.5 Invalid fixes

Varint `V`: the number of fixes whose validity is `V`. Then `V` varints: the indexes of those
fixes in increasing order, each written as its difference with the previous one (the first as its
difference with 0). Every other fix has validity `A`.

Decoder: each index, after adding the difference, must be in `0 … N − 1`, else Corrupt.

### 6.6 Tails (extension fields)

The tails are stored in one of two modes. Varint **mode**: a decoder treats 0 as mode 0 and any
other value as mode 1.

**Mode 0 — fields.** There is a list of `F` fields with widths `w₀ … w_F₋₁` (in bytes), and the
tail of every fix is exactly the concatenation of its first `p` fields, `0 ≤ p ≤ F` (`p` is
per fix: some fixes may lack their last fields).

- varint `F`;
- for each field: varint width, varint kind (0 = **number**; any other value, written as 1, =
  **text**);
- a number field is stored in the coded part: for each fix that has the field, the field read as a
  decimal number, which `pad(value, width)` turns back into the original characters;
- text fields go to the tail text: for each text field in field order, the characters of that
  field for every fix that has it, in fix order (all the values of the first text field, then all
  those of the second, …), concatenated with no separator.

**Mode 1 — raw tails.** Nothing more in the layout; the tail text is all the tails concatenated in
fix order, and the coded part holds the length of each.

**Tail text.** In both modes a blob follows: the deflate (§ 3.3) of the tail text, or a blob of
**size 0** (no deflate stream at all) when the tail text is empty. A decoder inflates only when the
size is not 0.

## 7. Choosing the tail layout (encoder)

Any mode 0 layout in which every tail is a whole number of leading fields is valid, and mode 1 is
always valid; a decoder only follows what the file declares. This section describes the choice of
the reference implementation, which gives the best compression and identical files.

### 7.1 Widths declared by the I-record

Take the **first other line starting with `I`** (wherever it is in the file). An I-record is `I`,
a two-character field count `NN`, then `NN` entries of 7 characters `SSFFCCC` (start byte, finish
byte, three-letter code; bytes of the B-record counted from 1). Its declared widths are obtained as:

```
count = int(line[1..3])
expected_start = 36
for k in 0 .. count − 1:
    entry = line[3 + 7k .. 10 + 7k]
    start = int(entry[0..2]);  finish = int(entry[2..4])
    if start ≠ expected_start or finish < start: no declared widths
    append (finish − start + 1) to widths
    expected_start = finish + 1
```

Slices are clamped to the line (a slice past its end is shorter or empty). If any `int` fails
there is no declaration. `int` is Python's `int()` applied to the text as ISO-8859-1 characters:
optional surrounding whitespace (bytes `09`–`0D`, `1C`–`1F`, `20`, `85`, `A0`), an optional `+` or
`-`, then ASCII digits, optionally with single `_` between digits (not leading, trailing or
doubled); the Zig implementation mirrors it exactly so that both pick the same layout. A negative
or zero count gives an empty list of widths, which is still a declaration.

### 7.2 Candidates

Let `longest` be the length of the longest tail (0 if there is no fix). Try, in this order, and
keep the first list of widths for which **every tail length is one of the cumulative sums**
`0, w₀, w₀ + w₁, …`:

1. the declared widths, if there is a declaration (even an empty list);
2. if there is a declaration and `longest` exceeds the sum of its widths: the declared widths plus one extra
   field of width `longest − sum` (some loggers write more than their I-record declares);
3. a single field of width `longest`, or no field at all when `longest = 0`.

If none fits, use mode 1.

### 7.3 Number or text

A field is a **number** field when its width is at most **12** and, for every fix that has it, the
field's characters `v` satisfy `pad(int(v), width) = v`; that is, `v` is either `width` digits, or
`-` followed by `width − 1` digits that are not all zero. Otherwise it is a text field. A field
that no fix has is a number field (if its width is at most 12).

## 8. The range coder

The coded part is produced by a binary adaptive range coder, the one used by LZMA.

- A **probability** is an 11-bit number `p` (1 … 2047 in practice), the chance out of 2048 that the
  next bit is **0**. Every probability starts at **1024**. After coding a 0, `p = p + ((2048 − p) >> 5)`;
  after coding a 1, `p = p − (p >> 5)`.
- **Direct bits** are coded without a probability, one bit of output each.

### 8.1 Encoder

State: `low` (unsigned, at least 33 bits), `range` (unsigned 32 bits, initially `0xFFFFFFFF`),
`cache` (a byte, initially 0), `cache_size` (initially 1), and the output bytes.

```
shift_low():
    if low < 0xFF000000 or low > 0xFFFFFFFF:
        carry = low >> 32                         # 0 or 1
        b = cache
        repeat:
            output (b + carry) AND 0xFF
            b = 0xFF
            cache_size = cache_size − 1
        until cache_size = 0
        cache = (low >> 24) AND 0xFF
    cache_size = cache_size + 1
    low = (low AND 0x00FFFFFF) << 8

normalize():
    while range < 0x01000000:
        range = range << 8
        shift_low()

encode_bit(p, bit):                               # p is a reference to a probability
    bound = (range >> 11) × p
    if bit = 0:
        range = bound
        p = p + ((2048 − p) >> 5)
    else:
        low = low + bound
        range = range − bound
        p = p − (p >> 5)
    normalize()

encode_direct(value, nbits):                      # most significant bit first
    for k = nbits − 1 down to 0:
        range = range >> 1
        if bit k of value is 1: low = low + range
        normalize()

finish():
    5 times: shift_low()
```

The first byte of the stream is always `00`, and a stream with no number at all is five `00` bytes.
The stream ends with the file; nothing follows it.

### 8.2 Decoder

State: `range` (unsigned 32 bits, initially `0xFFFFFFFF`) and `code` (unsigned, **at least 40
bits**). `next_byte()` returns the next byte of the file, or **0 once the end of the file is
passed** (never an error).

`init` keeps all five bytes: `code` is not truncated to 32 bits there, only in `normalize`. In a
file written by an encoder the first byte is `00`, so `code` is simply bytes 2 to 5; in a damaged
file a non-zero first byte must stay in `code` (it makes the first comparisons fail towards 1 until
the first normalisation), or the decoder would not give the same result as the others.

```
init():
    code = 0
    5 times: code = (code << 8) OR next_byte()    # 40 bits, no mask

normalize():
    while range < 0x01000000:
        range = range << 8
        code = ((code << 8) OR next_byte()) AND 0xFFFFFFFF

decode_bit(p):
    bound = (range >> 11) × p
    if code < bound:
        range = bound
        p = p + ((2048 − p) >> 5)
        bit = 0
    else:
        code = code − bound
        range = range − bound
        p = p − (p >> 5)
        bit = 1
    normalize()
    return bit

decode_direct(nbits):
    value = 0
    repeat nbits times:
        range = range >> 1
        if code >= range: code = code − range; b = 1  else: b = 0
        value = (value << 1) OR b
        normalize()
    return value
```

## 9. Coding one number

Columns are sequences of signed integers. Each value is predicted from the previous ones (§ 10) and
only the **error** `e = value − prediction` is coded, with a **model**: a set of probabilities
private to the column.

### 9.1 The model

| Table | Size | Use |
|---|---|---|
| `exact[c]` | 8 | is the error non-zero? |
| `negative[s]` | 24 | is the error negative? |
| `more[c][i]` | 8 × 64 | does the magnitude have more than `i + 1` binary digits? |
| `digit[n][node]` | 64 × 128 | the digits after the leading one, for a magnitude of `n` digits |

All probabilities start at 1024. `digit[n]` is a binary tree stored as an array: node 1 is the
root, the children of `node` are `2 × node` and `2 × node + 1`; only nodes 1 to 63 are ever used.

### 9.2 Context

With `e1` the previous error of the column and `e2` the one before (both 0 at the start of a column):

```
c = min(bitlen(|e1| + |e2|), 7)                    # 0, 1, 2–3, 4–7, 8–15, 16–31, 32–63, 64 and more
s = 3 × c + (0 if e1 < 0, 1 if e1 = 0, 2 if e1 > 0)
```

### 9.3 Writing an error

```
write_error(e, e1, e2):
    c, s as above
    encode_bit(exact[c], 1 if e ≠ 0 else 0)
    if e = 0: return
    encode_bit(negative[s], 1 if e < 0 else 0)

    m = |e|;  n = bitlen(m)                        # n ≥ 1
    if n ≥ 64: refuse (number too large)
    for i = 0 .. n − 2: encode_bit(more[c][i], 1)  # unary: n − 1 ones, then a zero
    encode_bit(more[c][n − 1], 0)

    # The leading digit of m is 1 and is not sent. The n − 1 digits after it follow, most
    # significant first: the first min(n − 1, 6) through the tree, the others as direct bits.
    learned = min(n − 1, 6)
    node = 1
    for k = n − 2 down to n − 1 − learned:
        b = bit k of m
        encode_bit(digit[n][node], b)
        node = 2 × node + b
    rest = n − 1 − learned
    if rest > 0: encode_direct(m AND (2^rest − 1), rest)
```

### 9.4 Reading an error

```
read_error(e1, e2):
    c, s as above
    if decode_bit(exact[c]) = 0: return 0
    neg = decode_bit(negative[s])

    n = 1
    while decode_bit(more[c][n − 1]) = 1:
        n = n + 1
        if n ≥ 64: fail Corrupt

    learned = min(n − 1, 6)
    node = 1
    repeat learned times: node = 2 × node + decode_bit(digit[n][node])
    m = node                                       # the leading 1 and the learned digits
    rest = n − 1 − learned
    if rest > 0: m = (m << rest) OR decode_direct(rest)
    return −m if neg = 1 else m
```

Example: `e = −5` in context `c`: `exact[c]` ← 1, `negative[s]` ← 1, `m = 5 = 101₂`, `n = 3`:
`more[c][0]` ← 1, `more[c][1]` ← 1, `more[c][2]` ← 0; then the digits `0`, `1` after the leading
one: `digit[3][1]` ← 0, `digit[3][2]` ← 1.

## 10. Columns

### 10.1 Coding a column

Each column starts with a **fresh model** (all probabilities 1024) and fresh state. The range coder
itself is not reset: all columns share one stream.

```
write_column(values, slope):                      read_column(count, slope):
    prev = 0; prev_change = 0; e1 = 0; e2 = 0         prev = 0; prev_change = 0; e1 = 0; e2 = 0
    for v in values:                                  repeat count times:
        change = v − prev                                 e = read_error(e1, e2)
        e = change − (prev_change if slope else 0)        v = prev + (prev_change if slope else 0) + e
        write_error(e, e1, e2)                            output v
        e2 = e1; e1 = e                                   e2 = e1; e1 = e
        prev_change = change; prev = v                    prev_change = v − prev; prev = v
```

With `slope`, the prediction is "the same change as last time" (`prev + prev_change`); without, it
is "the same value as last time" (`prev`). The first value of a column is predicted as 0.

A decoder working with 64-bit integers fails with Corrupt if `v` or `v − prev` overflows.

### 10.2 Order of the columns

| # | Column | Values | `slope` | Count |
|---|---|---|---|---|
| 1 | `time` | seconds, § 5.2 | yes | `N` |
| 2 | `lat` | | yes | `N` |
| 3 | `lng` | | yes | `N` |
| 4 | `pressure_alt` | | yes | `N` |
| 5 | `gnss_alt` | | yes | `N` |
| 6 (mode 0) | `present` | number of fields `p` in the tail of each fix | no | `N` |
| 7… (mode 0) | one column per **number** field, in field order | the field's value for each fix having it (`p >` field index), in fix order | no | number of such fixes |
| 6 (mode 1) | tail lengths | length in bytes of the tail of each fix | no | `N` |
| last | positions | position (§ 4) of each other line, in line order | no | `L` |

Text fields have no column. The number of values of a number-field column is not stored: it follows
from `present`.

## 11. Decoding, step by step

1. Check the magic and the version (§ 6.1).
2. Read the line ending (§ 6.2).
3. Read `L` and the texts of the other lines (§ 6.3).
4. Read `N`, then the set of invalid fix indexes (§ 6.5).
5. Read the tail mode, the fields in mode 0, and the tail text (§ 6.6).
6. Start the range decoder at the next byte (§ 8.2).
7. Read `time`, `lat`, `lng`, `pressure_alt`, `gnss_alt`: `N` values each, with `slope`.
8. Rebuild the tails:
   - mode 1: read `N` lengths (no slope); cut the tail text into consecutive pieces of those
     lengths. A negative length, or one reaching past the end of the text, is Corrupt.
   - mode 0: read `present` (`N` values, no slope); each must be in `0 … F`, else Corrupt. Then,
     for each field index `j` in order, with `owners` the fixes having `present > j`, in fix order:
     - number field: read `count(owners)` values (no slope); the piece of each owner is
       `pad(value, width)`, which must be exactly `width` characters long, else Corrupt;
     - text field: the pieces are the next `count(owners)` consecutive runs of `width` bytes of the
       tail text; running past its end is Corrupt.

     The tail of a fix is its pieces concatenated in field order.
9. Read the positions: `L` values, no slope.
10. Rebuild the lines:

```
k = 0
for i = 0 .. N:
    while k < L and position[k] = i: emit other line k; k = k + 1
    if i < N: emit format_b(fix i)                 # valid = "V" if i is in the invalid set, else "A"
if k ≠ L: fail Corrupt                             # a position out of order or out of range
```

11. The output is the emitted lines joined by the line ending (none after the last line).

Bytes left unused are ignored: in the tail text, in the other lines text when `L = 0`, in a blob
after the end of its deflate stream, and in the file after what the range decoder consumed.

## 12. Errors and limits

Decoder errors:

| Error | When |
|---|---|
| not an IGCZ file | shorter than 5 bytes, or not starting with `IGCZ` |
| unsupported version | version byte other than 6 |
| Corrupt | a varint truncated or longer than 10 bytes; a negative count, length, size or width; a blob larger than the rest of the file; an invalid or incomplete deflate stream; a wrong number of lines in the other lines text, or a line past its end; an invalid fix index outside `0 … N − 1`; an error of 64 binary digits or more; a 64-bit overflow in a column; `present` outside `0 … F`; a number wider than its field; tail text too short; a position that leaves other lines unplaced |

Names of these errors in the implementations: `NotIgcz`, `UnsupportedVersion`, `Corrupt` (decoder),
`MidnightRollover`, `NumberTooLarge` (encoder). The upstream Python reference raises
`UnsupportedFlight` for the midnight rollover and plain `ValueError` otherwise.

A damaged file must give an error or some output, never a crash.

**Resource limit (implementation-defined).** Since the range decoder reads zeros past the end of
the file, a few bytes can declare billions of fixes or lines: an all-zero coded part decodes as
"every guess exact" for any `N`. The format sets no limit; the Zig decoder simply fails when memory
runs out. A decoder may refuse `N` or `L` above a bound of its own, as Corrupt, provided no file
written by an encoder can reach it: a coded number costs at least 0.022 bit (a probability
saturates at 2017/2048), so a file cannot hold more than 364 numbers per byte in any column.
`flightcompact.lossless` refuses `N` or `L` above `512 × (file length + 16)`, and reconstructed
tails above 2 GiB. This is the only point where two decoders may differ, and only on damaged files.

Encoder errors: midnight rollover (§ 5.5); number too large (an error of 64 binary digits or more;
it cannot arise from B-lines, whose fields are at most 12 digits wide).

## 13. Worked example and test vectors

Each vector is an IGC file (shown with C escapes) and its encoding by the reference implementation
(zlib level 9). A decoder must turn the hex back into the IGC bytes; an encoder may produce other
bytes (§ 1) as long as they decode to the same file.

### 13.1 Two fixes, annotated

```
AXSR\nHFDTE130621\nI023638TAS3940SIU\nB1159204549164N00614910EA011700130802507\nB1159214549168N00614909EA011680130602607\n
```

117 bytes → 81 bytes:

```
49 47 43 5A                              magic "IGCZ"
06                                       version 6
00                                       line ending: LF
08                                       L = 4 other lines: "AXSR", "HFDTE130621", "I023638TAS3940SIU", ""
00                                       lengths flag: no
1A                                       blob size 13
83 F8 1B 7A D0 B9 99 91 21 96 54 04 00   deflate of "AXSR\nHFDTE130621\nI023638TAS3940SIU\n"
04                                       N = 2 fixes
00                                       V = 0 invalid fixes
00                                       tail mode 0
04                                       F = 2 fields (I-record: bytes 36–38 and 39–40)
06 00                                    field 0: width 3, number   ("025", "026")
04 00                                    field 1: width 2, number   ("07", "07")
00                                       tail text: size 0 (no text field)
00 BF FF 90 4C 7F FF CA 4B 98 8C B7 7D   coded part (50 bytes), columns:
FA AC BB 8F FB F4 83 76 4A A8 DD 49 97     time          43160, 43161
B3 FD BE 5E 19 78 D3 E8 33 22 E0 76 63     lat           2749164, 2749168
28 86 8C 29 19 28 1B 47 E2 68 00           lng           374910, 374909
                                           pressure_alt  1170, 1168
                                           gnss_alt      1308, 1306
                                           present       2, 2
                                           field 0       25, 26
                                           field 1       7, 7
                                           positions     0, 0, 0, 2
```

The last other line is the empty line after the final line ending, at position 2 (after both fixes).

### 13.2 Vectors

**CRLF, an invalid fix, no final line ending** (85 → 70 bytes; `N = 2`, `V = 1`, no field):

```
HFDTE130621\r\nB1159203349164S07014910WV0117001308\r\nB1159213349168S07014909WA0116801306
4947435a0602020010839d716e6664080004020000000000bfff904c7fffca4babcaff5c109de66feb6c7bbd87548e78f4d1e7fd1d5068d2cb1accb226cd02a4c2683d89fc00
```

**Mode 1** (117 → 73 bytes; tails of 5, 3 and 1 characters fit no field layout):

```
B1159204549164N00614910EA011700130802507\nB1159214549168N00614909EA0116801306025\nB1159224549168N00614909EA01168013060\n
4947435a0600020004030006000210333032353007110000bfff904c7fffca4b7ac85bc1059434a7fe0a7231a72636d4c6abd8fdad749ab56c44bad8b172fd35da0324afc4ad5be000
```

**Negative altitudes, a number field and a text field** (100 → 69 bytes):

```
I023638FXA3940SIU\nB1159202109191S05516887EA-0001-0003025ab\nB1159212109191S05516884EA00002-0001026cd\n
4947435a0600040008c3cc650004000004060004020c4b4c4a4e010000bfff904c7fffca4babcafeec7c1c422fddc69bea7fa3f2b5cc21ffef7b0cc656d44647dd571b0000
```

**No fix** (5 → 23 bytes):

```
AXSR\n
4947435a060004000803fb1b0000000000000000000000
```

**Empty file** (0 → 21 bytes; one empty other line):

```

4947435a0600020004030000000000000000000000
```

These vectors are checked by `tests/test_lossless.py`.

## 14. Versioning

The version byte changes with any change to the layout, to the coding or to the primer; a decoder
supports exactly the versions it knows and refuses the others. Versions are decided upstream.

## 15. Implementations

| Implementation | Language | Where |
|---|---|---|
| reference | Python | upstream `experiments/igcz.py` |
| library, CLI, WebAssembly, PyPI `igcz`, npm `@baptistemrchnd/igcz` | Zig | upstream `src/` |
| `flightcompact.lossless` | pure Python (standard library only) | this repository; port of the reference, with the error checks of the Zig decoder |

Differences that do not affect valid files: the upstream Python decoder does not validate its input
(damaged files raise arbitrary exceptions), while the Zig decoder and `flightcompact.lossless`
report the errors of § 12; Zig's deflate output differs from zlib's (about 0.1 % larger).
