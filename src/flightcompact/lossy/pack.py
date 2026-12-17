"""``.igzpack`` corpus archive (FORMAT_IGZ § 7)."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import zstandard

from .codec import EPOCH, FormatError, Reader, Writer, decode_flight
from ..geo import to_igc_units
from .model import Timeline
from .reconstruct import projection

MAGIC = b"IGZP"
VERSION = 1
FOOTER = struct.Struct("<QII")  # index offset, number of flights, crc32 of the index


@dataclass
class Entry:
    name: str
    offset: int
    size: int
    raw_size: int
    date: int  # days since 2000-01-01
    t0: int
    duration: int
    lat0: int  # 1/60000 degree
    lon0: int
    bbox: tuple[int, int, int, int]  # lat_min, lat_max, lon_min, lon_max, 1/60000 degree
    src_hash: bytes

    def write(self, w: Writer):
        b = self.name.encode("utf-8")
        w.uv(len(b))
        w.raw(b)
        for v in (self.offset, self.size, self.raw_size, self.date, self.t0, self.duration):
            w.uv(v)
        for v in (self.lat0, self.lon0, *self.bbox):
            w.sv(v)
        w.raw(self.src_hash[:8].ljust(8, b"\0"))

    @classmethod
    def read(cls, r: Reader) -> "Entry":
        name = r.take(r.uv()).decode("utf-8")
        offset, size, raw_size, date, t0, duration = (r.uv() for _ in range(6))
        lat0, lon0, a, b, c, d = (r.sv() for _ in range(6))
        return cls(name, offset, size, raw_size, date, t0, duration, lat0, lon0, (a, b, c, d), r.take(8))


def _entry(name: str, blob: bytes, offset: int, size: int) -> Entry:
    f = decode_flight(blob)
    tl = Timeline(f)
    pts = []
    for p in tl.pieces:
        for attr in ("a", "b", "p", "end"):
            if hasattr(p, attr):
                pts.append(getattr(p, attr)[:2])
        if hasattr(p, "knots_xyz"):
            r = max((g.dev_mean for g in p.legs), default=0)
            for k in p.knots_xyz:
                pts += [(k[0] - r, k[1] - r), (k[0] + r, k[1] + r)]
        if hasattr(p, "xyz"):
            pts += [tuple(v[:2]) for v in p.xyz]
    pts.append((0, 0))
    a = np.asarray(pts, dtype=np.float64)
    lat, lon = projection(f).inverse(a[:, 0], a[:, 1])
    bbox = (to_igc_units(lat.min()), to_igc_units(lat.max()), to_igc_units(lon.min()), to_igc_units(lon.max()))
    return Entry(name, offset, size, len(blob), (f.date - EPOCH).days, f.t0, tl.t_end, f.lat0, f.lon0,
                 bbox, f.src_hash)


class PackReader:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        data = self.path.read_bytes()
        if data[:4] != MAGIC:
            raise FormatError("not an IGZ archive (bad magic)")
        r = Reader(data, 4)
        if r.u8() != VERSION:
            raise FormatError("unsupported archive version")
        n = r.uv()
        self.dictionary = r.take(n) if n else b""
        self.data_start = r.pos
        idx_off, count, crc = FOOTER.unpack(data[-FOOTER.size:])
        index = data[idx_off:len(data) - FOOTER.size]
        if zlib.crc32(index) & 0xFFFFFFFF != crc:
            raise FormatError("archive index CRC mismatch")
        ri = Reader(index)
        self.entries = [Entry.read(ri) for _ in range(count)]
        self.index_offset = idx_off
        self._data = data
        d = zstandard.ZstdCompressionDict(self.dictionary) if self.dictionary else None
        self._dctx = zstandard.ZstdDecompressor(dict_data=d) if d else zstandard.ZstdDecompressor()

    def __len__(self):
        return len(self.entries)

    def blob(self, i: int) -> bytes:
        e = self.entries[i]
        comp = self._data[e.offset:e.offset + e.size]
        return self._dctx.decompress(comp, max_output_size=e.raw_size)

    def flight(self, i: int):
        return decode_flight(self.blob(i))

    def find(self, name: str) -> int:
        for i, e in enumerate(self.entries):
            if e.name == name:
                return i
        raise KeyError(name)


def _train(blobs: list[bytes], size: int) -> bytes:
    if size <= 0 or len(blobs) < 8:
        return b""
    try:
        return zstandard.train_dictionary(size, blobs).as_bytes()
    except zstandard.ZstdError:
        return b""


def write_pack(path: str | Path, items: list[tuple[str, bytes]], dict_size: int = 16384,
               level: int = 19) -> None:
    """Create an archive from ``(name, igz bytes)`` items."""
    blobs = [b for _, b in items]
    for b in blobs:
        decode_flight(b)  # validate
    dictionary = _train(blobs, dict_size)
    w = Writer()
    w.raw(MAGIC)
    w.u8(VERSION)
    w.uv(len(dictionary))
    w.raw(dictionary)
    cctx = _cctx(dictionary, level)
    entries = []
    for name, b in items:
        comp = cctx.compress(b)
        entries.append(_entry(name, b, len(w.buf), len(comp)))
        w.raw(comp)
    _finish(w, entries)
    Path(path).write_bytes(w.bytes())


def append_pack(path: str | Path, items: list[tuple[str, bytes]], level: int = 19) -> None:
    """Add flights to an existing archive: blobs are appended, the index and footer rewritten."""
    pr = PackReader(path)
    data = pr._data[:pr.index_offset]
    w = Writer()
    w.raw(data)
    cctx = _cctx(pr.dictionary, level)
    entries = list(pr.entries)
    for name, b in items:
        decode_flight(b)
        comp = cctx.compress(b)
        entries.append(_entry(name, b, len(w.buf), len(comp)))
        w.raw(comp)
    _finish(w, entries)
    Path(path).write_bytes(w.bytes())


def _cctx(dictionary: bytes, level: int):
    if dictionary:
        return zstandard.ZstdCompressor(level=level, dict_data=zstandard.ZstdCompressionDict(dictionary))
    return zstandard.ZstdCompressor(level=level)


def _finish(w: Writer, entries: list[Entry]):
    iw = Writer()
    for e in entries:
        e.write(iw)
    index = iw.bytes()
    off = len(w.buf)
    w.raw(index)
    w.raw(FOOTER.pack(off, len(entries), zlib.crc32(index) & 0xFFFFFFFF))
