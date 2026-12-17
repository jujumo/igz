"""``.igz`` binary serialisation (FORMAT_IGZ § 6)."""

from __future__ import annotations

import datetime as _dt
import struct
import zlib

from .model import (GAP, GROUND, META_KEYS, META_TAGS, PATH, RAW, Flight, Gap, Ground, Leg, Path,
                    Raw)

MAGIC = b"IGZF"
VERSION = 1
EPOCH = _dt.date(2000, 1, 1)

F_ALT_BARO, F_ALT2, F_TRIMMED, F_META = 1, 2, 4, 8


class FormatError(ValueError):
    pass


# --------------------------------------------------------------------------- varints


def zigzag(v: int) -> int:
    return (v << 1) if v >= 0 else ((-v << 1) - 1)


def unzigzag(u: int) -> int:
    return (u >> 1) if not (u & 1) else -((u + 1) >> 1)


class Writer:
    def __init__(self):
        self.buf = bytearray()

    def uv(self, v: int):
        v = int(v)
        if v < 0:
            raise ValueError(f"negative value for uv: {v}")
        while True:
            b = v & 0x7F
            v >>= 7
            if v:
                self.buf.append(b | 0x80)
            else:
                self.buf.append(b)
                return

    def sv(self, v: int):
        self.uv(zigzag(int(v)))

    def u8(self, v: int):
        self.buf.append(int(v) & 0xFF)

    def i8(self, v: int):
        self.buf += struct.pack("<b", int(v))

    def raw(self, b: bytes):
        self.buf += b

    def bytes(self) -> bytes:
        return bytes(self.buf)


class Reader:
    def __init__(self, data: bytes, pos: int = 0, end: int | None = None):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end

    def _byte(self) -> int:
        if self.pos >= self.end:
            raise FormatError("truncated file")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def uv(self) -> int:
        v = 0
        shift = 0
        while True:
            b = self._byte()
            v |= (b & 0x7F) << shift
            if not b & 0x80:
                return v
            shift += 7
            if shift > 70:
                raise FormatError("varint too long")

    def sv(self) -> int:
        return unzigzag(self.uv())

    def u8(self) -> int:
        return self._byte()

    def i8(self) -> int:
        return struct.unpack("<b", bytes([self._byte()]))[0]

    def take(self, n: int) -> bytes:
        if self.pos + n > self.end:
            raise FormatError("truncated file")
        b = self.data[self.pos:self.pos + n]
        self.pos += n
        return b


# --------------------------------------------------------------------------- elements


def _write_leg(w: Writer, g: Leg):
    w.uv(g.dt)
    w.sv(g.dx)
    w.sv(g.dy)
    if g.dt == 0:
        return
    w.sv(g.dz)
    w.sv(g.turns)
    w.u8(g.v_min)
    w.u8(g.v_max)
    w.i8(g.vz_min)
    w.i8(g.vz_max)
    w.u8(g.dev_mean)
    w.u8(g.dev_std)


def _read_leg(r: Reader) -> Leg:
    dt = r.uv()
    dx, dy = r.sv(), r.sv()
    if dt == 0:
        return Leg(0, dx, dy)
    dz, turns = r.sv(), r.sv()
    return Leg(dt, dx, dy, dz, turns, r.u8(), r.u8(), r.i8(), r.i8(), r.u8(), r.u8())


def encode_flight(f: Flight) -> bytes:
    w = Writer()
    w.raw(MAGIC)
    w.u8(VERSION)
    meta = [(META_KEYS[k], v) for k, v in f.meta.items() if k in META_KEYS and v]
    flags = ((F_ALT_BARO if f.alt_baro_ref else 0) | (F_ALT2 if f.alt2 is not None else 0)
             | (F_TRIMMED if f.trimmed else 0) | (F_META if meta else 0))
    w.u8(flags)
    w.uv((f.date - EPOCH).days)
    w.uv(f.t0)
    w.sv(f.lat0)
    w.sv(f.lon0)
    w.sv(f.z0)
    w.uv(f.period)
    w.uv(f.eps_xt)
    w.uv(f.eps_at)
    w.uv(f.eps_v)
    if f.alt2 is not None:
        w.sv(f.alt2[0])
        w.sv(f.alt2[1])
    h = f.src_hash[:8].ljust(8, b"\0")
    w.raw(h)
    if meta:
        w.uv(len(meta))
        for tag, v in sorted(meta):
            b = v.encode("utf-8")
            w.u8(tag)
            w.uv(len(b))
            w.raw(b)
    w.uv(len(f.elements))
    state_t, state_x, state_y, state_z = 0, 0, 0, f.z0
    for el in f.elements:
        if isinstance(el, Path):
            w.u8(PATH)
            w.uv(len(el.legs))
            for g in el.legs:
                _write_leg(w, g)
                state_t += g.dt
                state_x += g.dx
                state_y += g.dy
                state_z += g.dz
        elif isinstance(el, Raw):
            w.u8(RAW)
            w.uv(len(el.t))
            pt, px, py, pz = state_t, state_x, state_y, state_z
            dx0 = dy0 = dz0 = 0
            for t, x, y, z in zip(el.t, el.x, el.y, el.z):
                dx, dy, dz = x - px, y - py, z - pz
                w.uv(t - pt)
                w.sv(dx - dx0)
                w.sv(dy - dy0)
                w.sv(dz - dz0)
                dx0, dy0, dz0 = dx, dy, dz
                pt, px, py, pz = t, x, y, z
            state_t, state_x, state_y, state_z = pt, px, py, pz
        elif isinstance(el, Gap):
            w.u8(GAP)
            w.uv(el.dt)
            w.sv(el.dx)
            w.sv(el.dy)
            w.sv(el.dz)
            state_t += el.dt
            state_x += el.dx
            state_y += el.dy
            state_z += el.dz
        elif isinstance(el, Ground):
            w.u8(GROUND)
            w.uv(el.dt)
            state_t += el.dt
        else:
            raise TypeError(el)
    w.raw(struct.pack("<I", zlib.crc32(w.buf) & 0xFFFFFFFF))
    return w.bytes()


def decode_flight(data: bytes) -> Flight:
    if len(data) < 4 + 1 + 1 + 4:
        raise FormatError("file too short")
    if data[:4] != MAGIC:
        raise FormatError("not an IGZ file (bad magic)")
    crc = struct.unpack("<I", data[-4:])[0]
    if zlib.crc32(data[:-4]) & 0xFFFFFFFF != crc:
        raise FormatError("CRC mismatch")
    r = Reader(data, 4, len(data) - 4)
    version = r.u8()
    if version != VERSION:
        raise FormatError(f"unsupported version {version}")
    flags = r.u8()
    if flags & ~0x0F:
        raise FormatError(f"unknown flags {flags:#x}")
    date = EPOCH + _dt.timedelta(days=r.uv())
    t0 = r.uv()
    lat0, lon0, z0 = r.sv(), r.sv(), r.sv()
    period = r.uv()
    eps_xt, eps_at, eps_v = r.uv(), r.uv(), r.uv()
    alt2 = (r.sv(), r.sv()) if flags & F_ALT2 else None
    src_hash = r.take(8)
    meta: dict[str, str] = {}
    if flags & F_META:
        for _ in range(r.uv()):
            tag = r.u8()
            n = r.uv()
            v = r.take(n).decode("utf-8", errors="replace")
            if tag in META_TAGS:
                meta[META_TAGS[tag]] = v
    n_el = r.uv()
    elements = []
    st, sx, sy, sz = 0, 0, 0, z0
    for _ in range(n_el):
        b = r.u8()
        if b & ~0x07:
            raise FormatError(f"reserved bits set in element byte {b:#x}")
        kind = b & 0x07
        if kind == PATH:
            legs = [_read_leg(r) for _ in range(r.uv())]
            for g in legs:
                st, sx, sy, sz = st + g.dt, sx + g.dx, sy + g.dy, sz + g.dz
            elements.append(Path(legs))
        elif kind == RAW:
            n = r.uv()
            ts, xs, ys, zs = [], [], [], []
            dx0 = dy0 = dz0 = 0
            for _ in range(n):
                dt = r.uv()
                dx, dy, dz = dx0 + r.sv(), dy0 + r.sv(), dz0 + r.sv()
                st, sx, sy, sz = st + dt, sx + dx, sy + dy, sz + dz
                ts.append(st)
                xs.append(sx)
                ys.append(sy)
                zs.append(sz)
                dx0, dy0, dz0 = dx, dy, dz
            elements.append(Raw(ts, xs, ys, zs))
        elif kind == GAP:
            g = Gap(r.uv(), r.sv(), r.sv(), r.sv())
            st, sx, sy, sz = st + g.dt, sx + g.dx, sy + g.dy, sz + g.dz
            elements.append(g)
        elif kind == GROUND:
            g = Ground(r.uv())
            st += g.dt
            elements.append(g)
        else:
            raise FormatError(f"unknown element type {kind}")
    if r.pos != r.end:
        raise FormatError("trailing bytes before CRC")
    return Flight(date=date, t0=t0, lat0=lat0, lon0=lon0, z0=z0, period=period, eps_xt=eps_xt,
                  eps_at=eps_at, eps_v=eps_v, alt_baro_ref=bool(flags & F_ALT_BARO), alt2=alt2,
                  trimmed=bool(flags & F_TRIMMED), src_hash=src_hash, meta=meta,
                  elements=elements, version=version)


def leg_size(g: Leg) -> int:
    w = Writer()
    _write_leg(w, g)
    return len(w.buf)
