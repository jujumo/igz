import datetime as dt

import pytest

from flightcompact.lossy.codec import FormatError, Reader, Writer, decode_flight, encode_flight, unzigzag, zigzag
from flightcompact.lossy.model import Flight, Gap, Ground, Leg, Path, Raw


@pytest.mark.parametrize("v", [0, 1, -1, 63, -64, 64, 127, 128, 300, -300, 2**31, -(2**40)])
def test_zigzag_varint(v):
    assert unzigzag(zigzag(v)) == v
    w = Writer()
    w.sv(v)
    w.uv(abs(v))
    r = Reader(w.bytes())
    assert r.sv() == v
    assert r.uv() == abs(v)


def test_varint_sizes():
    for v, n in [(0, 1), (127, 1), (128, 2), (16383, 2), (16384, 3)]:
        w = Writer()
        w.uv(v)
        assert len(w.buf) == n


def _flight():
    legs = [Leg(120, 1200, 0, -120, 0, 19, 21, -13, -7, 3, 2), Leg(0, 0, 30),
            Leg(90, 90, 45, 180, 17, 15, 21, 12, 28, 30, 4), Leg(0, 30, 0),
            Leg(150, 300, 1400, -160, 0, 18, 20, -15, -6, 4, 3)]
    return Flight(date=dt.date(2026, 7, 12), t0=43200, lat0=2700000, lon0=360000, z0=1500, period=1,
                  alt2=(-20, 3), trimmed=True, src_hash=b"12345678",
                  meta={"pilot": "A. Pilot", "glider": "Ozone Zeno"},
                  elements=[Path(legs), Raw([361, 362, 365], [1500, 1510, 1525], [1445, 1450, 1460], [1400, 1398, 1395]),
                            Gap(100, 500, -200, 30), Ground(60), Path([Leg(20, 100, 0, -10, 0, 9, 11, -6, -4, 1, 1)])])


def test_round_trip_bit_exact():
    f = _flight()
    b = encode_flight(f)
    g = decode_flight(b)
    assert g == f
    assert encode_flight(g) == b


def test_worked_example_size():
    """FORMAT_IGZ § 3.4: 86 bytes without metadata, names add 23."""
    f = _flight()
    f.meta = {}
    f.alt2 = None
    f.elements = f.elements[:1]
    assert len(encode_flight(f)) == 86
    f.meta = {"pilot": "A. Pilot", "glider": "Ozone Zeno"}
    assert len(encode_flight(f)) == 86 + 23


def test_corrupt_rejected():
    b = bytearray(encode_flight(_flight()))
    b[20] ^= 0x01
    with pytest.raises(FormatError):
        decode_flight(bytes(b))
    with pytest.raises(FormatError):
        decode_flight(b"XXXX" + bytes(b[4:]))


def test_unknown_version_rejected():
    import struct
    import zlib

    b = bytearray(encode_flight(_flight()))
    b[4] = 9
    b[-4:] = struct.pack("<I", zlib.crc32(bytes(b[:-4])) & 0xFFFFFFFF)
    with pytest.raises(FormatError, match="version"):
        decode_flight(bytes(b))
