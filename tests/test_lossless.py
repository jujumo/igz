"""IGCZ lossless codec: cases ported from upstream (experiments/test_igcz.py and the Zig tests)."""

import hashlib
from pathlib import Path

import pytest

from flightcompact.lossless import (MAGIC, VERSION, Corrupt, IgczError, MidnightRollover, NotIgcz, NumberTooLarge,
                                    UnsupportedVersion, decode, encode)
from flightcompact.lossless import rangecoder as rc
from flightcompact.lossless.bline import format_b, format_number, parse
from flightcompact.lossless.codec import PRIMER, PRIMER_SHA256, _deflate, _inflate
from flightcompact.lossless.varint import INT64_MAX, INT64_MIN, Reader, encode_number

SAMPLES = sorted((Path(__file__).parent.parent / "data" / "samples").glob("**/*.igc"))
HEADER = "AXSR\nHFDTE130621\nI023638TAS3940SIU"


def flight(*lines, eol="\n", final_eol=True):
    text = eol.join(lines)
    return (text + eol if final_eol else text).encode("latin-1")


def round_trip(raw):
    packed = encode(raw)
    assert decode(packed) == raw
    return packed


# --------------------------------------------------------------------------- primer


def test_primer_is_the_upstream_file():
    assert len(PRIMER) == 32761
    assert hashlib.sha256(PRIMER).hexdigest() == PRIMER_SHA256


# --------------------------------------------------------------------------- varint


@pytest.mark.parametrize("n", [0, 1, -1, 63, -64, 64, -65, 127, 128, 10**9, -(10**9), INT64_MAX, INT64_MIN])
def test_varint_round_trip(n):
    data = encode_number(n)
    r = Reader(data)
    assert r.num() == n and r.pos == len(data)


def test_varint_known_bytes():
    assert [encode_number(n) for n in (0, -1, 1, -2, 63, -64, 64, 300)] == [
        b"\x00", b"\x01", b"\x02", b"\x03", b"\x7e", b"\x7f", b"\x80\x01", b"\xd8\x04"]
    assert len(encode_number(INT64_MIN)) == 10


def test_varint_small_numbers_take_one_byte():
    assert all(len(encode_number(n)) == 1 for n in range(-64, 64))


def test_varint_damaged():
    with pytest.raises(Corrupt):
        Reader(b"\x80").num()
    with pytest.raises(Corrupt):
        Reader(b"\x80" * 10 + b"\x01").num()
    with pytest.raises(Corrupt):
        Reader(b"\x01").len()
    with pytest.raises(Corrupt):
        Reader(b"ab").bytes(3)


# --------------------------------------------------------------------------- range coder

COLUMN_CASES = [
    [],
    [0],
    [5] * 200,
    [2_749_164, 2_749_168, 2_749_171, -5_000_000, 0, 3, 2**40, -(2**40)],
    [(i * 7919) % 1000 - 500 for i in range(3000)],
]


def test_columns_round_trip():
    enc = rc.RangeEncoder()
    for values in COLUMN_CASES:
        for slope in (True, False):
            rc.write_column(enc, values, slope)
    enc.direct(0b1011, 4)  # a marker right after, to check the decoder stays in step
    dec = rc.RangeDecoder(enc.finish())
    for values in COLUMN_CASES:
        for slope in (True, False):
            assert rc.read_column(dec, len(values), slope) == values
    assert dec.direct(4) == 0b1011


def test_carry_heavy_stream():
    # Answers that go against the learned odds push carries through runs of 0xFF bytes.
    answers = [(i * 2654435761 >> 7) % 97 == 0 for i in range(50_000)] + [True] * 3000
    probs = [rc.PROB_INIT]
    enc = rc.RangeEncoder()
    for a in answers:
        enc.bit(probs, 0, a)
    dec = rc.RangeDecoder(enc.finish())
    probs = [rc.PROB_INIT]
    assert [bool(dec.bit(probs, 0)) for _ in answers] == answers


def test_first_byte_of_a_stream_is_zero():
    enc = rc.RangeEncoder()
    rc.write_column(enc, [3, 1, 4, 1, 5], False)
    assert enc.finish()[0] == 0


def test_empty_stream_is_five_zero_bytes():
    assert rc.RangeEncoder().finish() == bytes(5)


def test_exact_guesses_are_nearly_free():
    enc = rc.RangeEncoder()
    rc.write_column(enc, list(range(0, 30_000, 3)), slope=True)
    assert len(enc.finish()) < 100  # 10,000 numbers


def test_too_large_numbers_are_refused():
    with pytest.raises(NumberTooLarge):
        rc.write_column(rc.RangeEncoder(), [INT64_MAX, -1], False)  # second error: 64 binary digits
    enc = rc.RangeEncoder()
    rc.write_column(enc, [INT64_MAX, 0], False)  # 63 digits fit
    assert rc.read_column(rc.RangeDecoder(enc.finish()), 2, False) == [INT64_MAX, 0]


# --------------------------------------------------------------------------- B-lines


@pytest.mark.parametrize("line", [
    "B1159204549164N00614910EA011700130802507",
    "B1159203349164S07014910WV011700130802507",
    "B1159202109191S05516887EA-0001-000302507",
    "B1159204549164N00614910EA0117001308",
    "B9959594549164N00614910EA0117001308",  # hours are not checked against 24
])
def test_regular_b_lines_round_trip(line):
    assert format_b(parse(line)) == line


def test_b_line_numbers():
    fix = parse("B1159203349164S07014910WV-00170130802507")
    assert (fix.time, fix.lat, fix.lng) == (11 * 3600 + 59 * 60 + 20, -(33 * 60000 + 49164), -(70 * 60000 + 14910))
    assert (fix.valid, fix.pressure_alt, fix.gnss_alt, fix.tail) == ("V", -17, 1308, "02507")


@pytest.mark.parametrize("line", [
    "B11592",
    "B1159204549164N00614910EA011700130",       # one character short
    "B1159214569999N00614909EA011680130602607",  # 69.999 minutes
    "B1160214549168N00614909EA011680130602607",  # 60 minutes of time
    "B1159224549168N00614909EX011680130602607",  # unknown validity
    "B1159224549168X00614909EA011680130602607",  # unknown hemisphere
    "B1159220000000S00614909EA011680130602607",  # south of zero
    "B11 9224549168N00614909EA011680130602607",
    "B1159224549168N00614909EA+11680130602607",
    "B1159224549168N00614909EA-0000130602607",
    "H1159224549168N00614909EA011680130602607",
])
def test_lines_that_would_not_come_back_identical_are_refused(line):
    assert parse(line) is None


def test_padding_keeps_the_sign_inside_the_width():
    assert [format_number(*a) for a in ((-34, 5), (7, 3), (-5, 2), (123456, 2))] == ["-0034", "007", "-5", "123456"]


# --------------------------------------------------------------------------- deflate


@pytest.mark.parametrize("text", [b"", b"HFDTM100GPSDATUM:WGS-1984\nHFFXA035", b"x" * 100_000])
def test_deflate_round_trip(text):
    assert _inflate(_deflate(text)) == text


def test_common_header_text_costs_almost_nothing():
    assert len(_deflate(b"HFDTM100GPSDATUM:WGS-1984\nHFFXA035\n")) < 12


def test_damaged_deflate():
    with pytest.raises(Corrupt):
        _inflate(b"\xff\xff\xff")
    packed = _deflate(bytes((i * i) % 251 for i in range(4000)))
    for n in range(len(packed)):
        with pytest.raises(Corrupt):
            _inflate(packed[:n])


# --------------------------------------------------------------------------- whole files

ROUND_TRIPS = {
    "basic flight": flight(HEADER, "B1159204549164N00614910EA011700130802507",
                           "B1159214549168N00614909EA011680130602607"),
    "crlf and no final newline": flight(HEADER, "B1159204549164N00614910EA011700130802507",
                                        eol="\r\n", final_eol=False),
    "south, west and invalid fix": flight(HEADER, "B1159203349164S07014910WV011700130802507",
                                          "B1159213349168S07014909WA011680130602607"),
    "lines between fixes stay in place": flight(
        HEADER, "B1159204549164N00614910EA011700130802507", "E115920PEV", "LXSRsome comment",
        "B1159214549168N00614909EA011680130602607", "GABCDEF"),
    "malformed B-lines are kept as text": flight(
        HEADER, "B1159204549164N00614910EA011700130802507", "B11592",
        "B1159214569999N00614909EA011680130602607", "B1159224549168N00614909EX011680130602607"),
    "non-digit extensions": flight(HEADER, "B1159204549164N00614910EA0117001308ab507",
                                   "B1159214549168N00614909EA011680130602607"),
    "signed extension field": flight("I023638VAT3940SIU", "B1159204549164N00614910EA0117001308-0207",
                                     "B1159214549168N00614909EA01168013060.2607"),
    "plus sign stays text": flight("I023638VAT3940SIU", "B1159204549164N00614910EA0117001308-0207",
                                   "B1159214549168N00614909EA0116801306+0207",
                                   "B1159224549168N00614909EA0116801306-1107"),
    "fixes missing their last fields": flight(
        HEADER, "B1159204549164N00614910EA011700130802507", "B1159214549168N00614909EA011680130602",
        "B1159224549168N00614909EA0116801306", "B1159234549168N00614909EA011680130602508"),
    "tail longer than the I-record": flight(
        "I023638FXA3940SIU", "B1045174501032N00104240EA002250022500500600200010813508801234",
        "B1045184501032N00104240EA002250022500500400320001081023744"),
    "tails that fit no field layout": flight(
        HEADER, "B1159204549164N00614910EA011700130802507", "B1159214549168N00614909EA0116801306025",
        "B1159224549168N00614909EA01168013060"),
    "extensions of different lengths": flight(HEADER, "B1159204549164N00614910EA011700130802507",
                                              "B1159214549168N00614909EA0116801306"),
    "no I-record": flight("B1159204549164N00614910EA011700130802507", "B1159214549168N00614909EA011680130602607"),
    "field wider than 12 stays text": flight("B1159204549164N00614910EA01170013081234567890123",
                                             "B1159214549168N00614909EA01168013061234567890124"),
    "no fixes": flight(HEADER),
    "empty file": b"",
    "only line endings": b"\n\n\n",
    "lone line feed inside a crlf file": flight(
        HEADER, "LXSRcomment with a lone\nline feed", "B1159204549164N00614910EA011700130802507", "", eol="\r\n"),
    "lone carriage returns": b"AXSR\rHFDTE130621\rB1159204549164N00614910EA0117001308\r",
    "non-ascii header": flight("HFPLTPILOT:J\xe9r\xf4me", "B1159204549164N00614910EA0117001308"),
    "every byte value": bytes(range(256)) * 3,
    "small step back in time is kept": flight(HEADER, "B1159204549164N00614910EA011700130802507",
                                              "B1159084549168N00614909EA011680130602607"),
    "negative altitudes": flight(HEADER, "B1159202109191S05516887EA-0001-000302507",
                                 "B1159212109191S05516884EA00002-000102607"),
}


@pytest.mark.parametrize("name", ROUND_TRIPS)
def test_round_trip(name):
    packed = round_trip(ROUND_TRIPS[name])
    assert packed[:5] == MAGIC + bytes([VERSION])


def test_accepts_bytearray_and_memoryview():
    raw = ROUND_TRIPS["basic flight"]
    assert decode(memoryview(encode(bytearray(raw)))) == raw


def test_many_blank_lines_are_cheap():
    fixes = [f"B11{m:02d}{s:02d}4549164N00614910EA0117001308" for m in range(10) for s in range(60)]
    raw = flight(*[line for fix in fixes for line in (fix, "", "", "")])
    assert len(round_trip(raw)) < 300  # 600 fixes and 1,800 blank lines


def test_common_headers_compress_well():
    headers = flight("HFDTM100GPSDATUM:WGS-1984", "HFFXA035", "HFPLTPILOTINCHARGE:", "HFGIDGLIDERID:")
    assert len(round_trip(headers)) < len(headers) // 2


def test_midnight_rollover_is_refused():
    with pytest.raises(MidnightRollover):
        encode(flight("B2359594549164N00614910EA0117001308", "B0000004549168N00614909EA0116801306"))


def test_not_an_igcz_file():
    for data in (b"", b"IGC", b"IGCZ", b"B115920", b"IGZF\x06"):
        with pytest.raises(NotIgcz):
            decode(data)
    with pytest.raises(UnsupportedVersion):
        decode(b"IGCZ\x05")


def test_damaged_files_are_errors_not_crashes():
    for name in ("basic flight", "tails that fit no field layout", "lone line feed inside a crlf file"):
        packed = encode(ROUND_TRIPS[name])
        candidates = [packed[:n] for n in range(5, len(packed))]
        for i in range(5, len(packed)):
            for b in (0x00, 0x01, 0x7F, 0x80, 0xFF):
                candidates.append(packed[:i] + bytes([b]) + packed[i + 1:])
        for damaged in candidates:
            try:
                assert isinstance(decode(damaged), bytes)
            except IgczError:
                pass


def test_huge_counts_are_refused_quickly():
    huge = encode_number(1 << 60)
    with pytest.raises(Corrupt):  # other line count
        decode(MAGIC + bytes([VERSION]) + b"\x00" + huge)
    with pytest.raises(Corrupt):  # fix count
        decode(MAGIC + bytes([VERSION]) + b"\x00\x00\x00" + encode_number(len(_deflate(b""))) + _deflate(b"") + huge)


# --------------------------------------------------------------------------- fixed vectors (FORMAT_IGCZ § 13)

VECTORS = {
    "two fixes": (
        "4947435a060008001a83f81b7ad0b99991219654040004000004060004000000bfff904c7fffca4b988cb77dfaacbb8ffbf483764a"
        "a8dd4997b3fdbe5e1978d3e83322e0766328868c2919281b47e26800",
        b"AXSR\nHFDTE130621\nI023638TAS3940SIU\nB1159204549164N00614910EA011700130802507\n"
        b"B1159214549168N00614909EA011680130602607\n"),
    "crlf, invalid fix, no final line ending": (
        "4947435a0602020010839d716e6664080004020000000000bfff904c7fffca4babcaff5c109de66feb6c7bbd87548e78f4d1e7fd1d"
        "5068d2cb1accb226cd02a4c2683d89fc00",
        b"HFDTE130621\r\nB1159203349164S07014910WV0117001308\r\nB1159213349168S07014909WA0116801306"),
    "mode 1": (
        "4947435a0600020004030006000210333032353007110000bfff904c7fffca4b7ac85bc1059434a7fe0a7231a72636d4c6abd8fdad"
        "749ab56c44bad8b172fd35da0324afc4ad5be000",
        b"B1159204549164N00614910EA011700130802507\nB1159214549168N00614909EA0116801306025\n"
        b"B1159224549168N00614909EA01168013060\n"),
    "negative altitudes, number and text fields": (
        "4947435a0600040008c3cc650004000004060004020c4b4c4a4e010000bfff904c7fffca4babcafeec7c1c422fddc69bea7fa3f2b5"
        "cc21ffef7b0cc656d44647dd571b0000",
        b"I023638FXA3940SIU\nB1159202109191S05516887EA-0001-0003025ab\nB1159212109191S05516884EA00002-0001026cd\n"),
    "no fix": ("4947435a060004000803fb1b0000000000000000000000", b"AXSR\n"),
    "empty file": ("4947435a0600020004030000000000000000000000", b""),
}


@pytest.mark.parametrize("name", VECTORS)
def test_documented_vectors(name):
    packed_hex, igc = VECTORS[name]
    assert decode(bytes.fromhex(packed_hex)) == igc
    assert encode(igc).hex() == packed_hex  # zlib level 9: same bytes as the reference implementation


# --------------------------------------------------------------------------- real tracks


@pytest.mark.skipif(not SAMPLES, reason="no sample tracks: run scripts/fetch_samples.sh")
@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_samples_round_trip(path):
    raw = path.read_bytes()
    try:
        packed = encode(raw)
    except MidnightRollover:
        pytest.skip("midnight rollover: refused by the format")
    assert decode(packed) == raw
    assert len(packed) < len(raw) / 5


# --------------------------------------------------------------------------- command line


def test_cli_lossless_round_trip(tmp_path, capsys):
    from flightcompact.cli import main

    raw = ROUND_TRIPS["lone line feed inside a crlf file"]
    src = tmp_path / "flight.igc"
    src.write_bytes(raw)
    assert main(["encode", "--lossless", "--check", str(src)]) == 0
    packed = tmp_path / "flight.igcz"
    assert packed.read_bytes() == encode(raw)
    assert main(["decode", str(packed), "-o", str(tmp_path / "back.igc")]) == 0
    assert (tmp_path / "back.igc").read_bytes() == raw
    assert "lossless" in capsys.readouterr().out


def test_cli_lossless_refusals(tmp_path):
    from flightcompact.cli import main

    src = tmp_path / "flight.igc"
    src.write_bytes(ROUND_TRIPS["basic flight"])
    with pytest.raises(SystemExit):  # tolerances make no sense without loss
        main(["encode", "--lossless", "--eps-xt", "50", str(src)])
    assert main(["encode", "--lossless", str(src)]) == 0
    for lossy_only in (["inspect"], ["kml"], ["near", "--lat", "45", "--lon", "6"]):
        with pytest.raises(SystemExit, match="lossless IGCZ"):
            main([*lossy_only, str(tmp_path / "flight.igcz")])
    (tmp_path / "damaged.igcz").write_bytes(encode(ROUND_TRIPS["basic flight"])[:12])
    with pytest.raises(SystemExit, match="damaged.igcz"):
        main(["decode", str(tmp_path / "damaged.igcz")])
    midnight = tmp_path / "midnight.igc"
    midnight.write_bytes(flight("B2359594549164N00614910EA0117001308", "B0000004549168N00614909EA0116801306"))
    with pytest.raises(SystemExit):
        main(["encode", "--lossless", str(midnight)])
    assert not (tmp_path / "midnight.igcz").exists()


# --------------------------------------------------------------------------- files written by other encoders

IGCZ_SAMPLES = sorted((Path(__file__).parent.parent / "data" / "samples").glob("**/*.igcz"))


@pytest.mark.skipif(not IGCZ_SAMPLES, reason="no .igcz sample in data/samples/")
@pytest.mark.parametrize("path", IGCZ_SAMPLES, ids=lambda p: p.name)
def test_foreign_igcz_samples_decode(path):
    """Files from another IGCZ encoder decode without error into something that is an IGC file."""
    packed = path.read_bytes()
    igc = decode(packed)
    lines = igc.splitlines()
    fixes = [ln for ln in lines if parse(ln.decode("latin-1")) is not None]
    assert lines[0][:1] == b"A" and len(fixes) > 100 and len(fixes) > len(lines) // 2
    assert len(igc) > 5 * len(packed)
    # Our own encoding of the result may differ in bytes (another deflate), not in content or much in size.
    again = encode(igc)
    assert decode(again) == igc
    assert abs(len(again) - len(packed)) < len(packed) // 50
