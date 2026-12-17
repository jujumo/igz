"""IGC reading and writing.

Only the records needed by the compact format are interpreted: ``A`` (logger), ``H`` (date, pilot,
glider, ...), ``I`` (``B`` extensions, for ``LAD``/``LOD`` extra decimals) and ``B`` (fixes).
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# Placeholder values found in H records that mean "not set".
_PLACEHOLDERS = {"", "none", "not set", "notset", "n/a", "na", "unknown", "?", "-", "--"}


@dataclass
class Track:
    """A track as read from an IGC file.

    ``t`` is in seconds since 00:00 UTC on ``date`` and keeps increasing across midnight.
    ``lat`` and ``lon`` are in degrees (north and east positive), altitudes in metres.
    """

    date: _dt.date
    t: np.ndarray  # int64
    lat: np.ndarray  # float64
    lon: np.ndarray  # float64
    alt_baro: np.ndarray  # int64
    alt_gnss: np.ndarray  # int64
    valid: np.ndarray  # bool
    meta: dict[str, str] = field(default_factory=dict)
    src_hash: bytes = b"\0" * 8
    extensions: list[str] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.t)

    @property
    def period(self) -> int:
        """Nominal sampling period, s (median of positive time steps)."""
        if len(self.t) < 2:
            return 1
        d = np.diff(self.t)
        d = d[d > 0]
        return max(1, int(np.median(d))) if len(d) else 1


def _clean_value(v: str) -> str | None:
    v = v.strip()
    return None if v.lower() in _PLACEHOLDERS else v


def _h_value(line: str) -> str:
    """Value of an H record: text after the first ':' if any, else after the 5-char code."""
    if ":" in line:
        return line.split(":", 1)[1]
    return line[5:]


def _parse_date(line: str) -> _dt.date | None:
    m = re.search(r"(\d{2})(\d{2})(\d{2})", line[5:])
    if not m:
        return None
    d, mo, y = (int(g) for g in m.groups())
    y += 2000 if y < 80 else 1900
    try:
        return _dt.date(y, mo, d)
    except ValueError:
        return None


def _parse_coord(s: str, deg_digits: int, extra: str) -> float:
    """``DDMMmmmN`` / ``DDDMMmmmE`` (+ optional extra decimals of minutes) -> degrees."""
    deg = int(s[:deg_digits])
    minutes = s[deg_digits:deg_digits + 5]
    if extra:
        minutes += extra
    m = int(minutes) / 10 ** (3 + len(extra))
    val = deg + m / 60.0
    return -val if s[-1] in "SW" else val


def _parse_int(s: str) -> int:
    s = s.strip()
    try:
        return int(s)
    except ValueError:
        return 0


def parse_igc(data: bytes | str) -> Track:
    """Parse IGC content (bytes or text)."""
    raw = data.encode("latin-1") if isinstance(data, str) else data
    src_hash = hashlib.sha256(raw).digest()[:8]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")

    date: _dt.date | None = None
    meta: dict[str, str] = {}
    ext: dict[str, tuple[int, int]] = {}
    times, lats, lons, baro, gnss, valid = [], [], [], [], [], []
    for line in text.splitlines():
        line = line.rstrip("\r\n")
        if not line:
            continue
        rec = line[0]
        if rec == "B" and len(line) >= 35:
            try:
                hh, mm, ss = int(line[1:3]), int(line[3:5]), int(line[5:7])
                lad = line[ext["LAD"][0]:ext["LAD"][1]] if "LAD" in ext else ""
                lod = line[ext["LOD"][0]:ext["LOD"][1]] if "LOD" in ext else ""
                if not (lad.isdigit() or lad == ""):
                    lad = ""
                if not (lod.isdigit() or lod == ""):
                    lod = ""
                lat = _parse_coord(line[7:15], 2, lad)
                lon = _parse_coord(line[15:24], 3, lod)
            except (ValueError, IndexError):
                continue
            times.append(hh * 3600 + mm * 60 + ss)
            lats.append(lat)
            lons.append(lon)
            valid.append(line[24] == "A")
            baro.append(_parse_int(line[25:30]))
            gnss.append(_parse_int(line[30:35]))
        elif rec == "H" and len(line) >= 5:
            code = line[2:5].upper()
            if code == "DTE":
                date = _parse_date(line) or date
            elif code in ("PLT", "GTY", "SIT", "CCL", "FTY", "GID", "CID"):
                v = _clean_value(_h_value(line))
                if v is not None:
                    key = {"PLT": "pilot", "GTY": "glider", "SIT": "site", "CCL": "class",
                           "FTY": "logger", "GID": "glider_id", "CID": "competition_id"}[code]
                    meta.setdefault(key, v)
        elif rec == "I" and len(line) >= 3:
            try:
                n = int(line[1:3])
                for k in range(n):
                    s = line[3 + 7 * k:10 + 7 * k]
                    start, end, code = int(s[0:2]), int(s[2:4]), s[4:7]
                    ext[code] = (start - 1, end)
            except ValueError:
                pass
        elif rec == "A" and "logger_id" not in meta:
            meta["logger_id"] = line[1:].strip()

    t = np.asarray(times, dtype=np.int64)
    # Midnight wrap: IGC times restart at 0 after 23:59:59.
    if len(t) > 1:
        back = np.diff(t) < -12 * 3600
        t = t + 86400 * np.concatenate([[0], np.cumsum(back)])
    return Track(
        date=date or _dt.date(2000, 1, 1),
        t=t,
        lat=np.asarray(lats, dtype=np.float64),
        lon=np.asarray(lons, dtype=np.float64),
        alt_baro=np.asarray(baro, dtype=np.int64),
        alt_gnss=np.asarray(gnss, dtype=np.int64),
        valid=np.asarray(valid, dtype=bool),
        meta=meta,
        src_hash=src_hash,
        extensions=sorted(ext),
    )


def read_igc(path: str | Path) -> Track:
    return parse_igc(Path(path).read_bytes())


def _fmt_coord(v: float, deg_digits: int, pos: str, neg: str) -> str:
    hemi = pos if v >= 0 else neg
    v = abs(v)
    thousandths = int(round(v * 60000))  # 1/1000 minute
    deg, rem = divmod(thousandths, 60000)
    return f"{deg:0{deg_digits}d}{rem:05d}{hemi}"


def _fmt_alt(a: int) -> str:
    a = int(a)
    a = max(-9999, min(99999, a))
    return f"-{-a:04d}" if a < 0 else f"{a:05d}"


def format_b(t: int, lat: float, lon: float, baro: int, gnss: int, valid: bool = True) -> str:
    s = int(t) % 86400
    hh, rem = divmod(s, 3600)
    mm, ss = divmod(rem, 60)
    return (f"B{hh:02d}{mm:02d}{ss:02d}{_fmt_coord(lat, 2, 'N', 'S')}{_fmt_coord(lon, 3, 'E', 'W')}"
            f"{'A' if valid else 'V'}{_fmt_alt(baro)}{_fmt_alt(gnss)}")


def write_igc(track: Track, comments: list[str] | None = None, logger: str = "XXX") -> str:
    """IGC text for a track (``A``, ``H``, optional ``L`` comments, ``B``). No ``I`` record, no ``G``."""
    d = track.date
    lines = [f"A{logger}", f"HFDTEDATE:{d.day:02d}{d.month:02d}{d.year % 100:02d},01",
             "HFDTM100GPSDATUM:WGS-1984"]
    m = track.meta
    if "pilot" in m:
        lines.append(f"HFPLTPILOTINCHARGE:{m['pilot']}")
    if "glider" in m:
        lines.append(f"HFGTYGLIDERTYPE:{m['glider']}")
    if "class" in m:
        lines.append(f"HFCCLCOMPETITIONCLASS:{m['class']}")
    if "site" in m:
        lines.append(f"HFSITSITE:{m['site']}")
    if "logger" in m:
        lines.append(f"HFFTYFRTYPE:{m['logger']}")
    for c in comments or []:
        lines.append(f"L{logger}{c}")
    for i in range(len(track.t)):
        lines.append(format_b(track.t[i], track.lat[i], track.lon[i], track.alt_baro[i],
                              track.alt_gnss[i], bool(track.valid[i])))
    return "\r\n".join(lines) + "\r\n"
