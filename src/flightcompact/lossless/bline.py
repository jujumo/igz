"""B-records (one GPS fix per line) to numbers and back (FORMAT_IGCZ § 5).

Layout: ``B HHMMSS DDMMmmm N|S DDDMMmmm E|W A|V PPPPP GGGGG <extensions>``. Coordinates are kept in
thousandths of a minute, exactly as written. Lines are latin-1 strings: one character per byte.
"""

from __future__ import annotations

from dataclasses import dataclass

TAIL_START = 35  # index in a B-line where the extension fields begin


@dataclass(slots=True)
class Fix:
    time: int  # seconds since midnight
    lat: int  # thousandths of a minute, negative = south
    lng: int  # thousandths of a minute, negative = west
    valid: str  # "A" (3D fix) or "V" (2D fix or no GPS)
    pressure_alt: int  # metres
    gnss_alt: int  # metres
    tail: str  # extension fields, as raw text


def format_number(value: int, width: int) -> str:
    """Zero-padded to ``width`` characters, sign included: -34 in 5 gives "-0034". Never truncated."""
    return f"{value:0{width}d}"


def format_head(fix: Fix) -> str:
    """Everything before the extensions: 35 characters for any fix read from a regular B-line."""
    h, rest = divmod(fix.time, 3600)
    m, s = divmod(rest, 60)
    lat_deg, lat_min = divmod(abs(fix.lat), 60000)
    lng_deg, lng_min = divmod(abs(fix.lng), 60000)
    return (
        f"B{h:02d}{m:02d}{s:02d}"
        f"{lat_deg:02d}{lat_min:05d}{'S' if fix.lat < 0 else 'N'}"
        f"{lng_deg:03d}{lng_min:05d}{'W' if fix.lng < 0 else 'E'}"
        f"{fix.valid}{fix.pressure_alt:05d}{fix.gnss_alt:05d}"
    )


def format_b(fix: Fix) -> str:
    return format_head(fix) + fix.tail


def _int(s: str) -> int | None:
    """Digits with an optional leading minus: the only shapes ``format_number`` produces."""
    digits = s[1:] if s[:1] == "-" else s
    if not digits or not (digits.isascii() and digits.isdigit()):
        return None
    return -int(digits) if len(digits) < len(s) else int(digits)


def parse(line: str) -> Fix | None:
    """The fix of a regular B-line, or None when the line must be kept as raw text: anything that
    would not come back identical once formatted again (odd validity, minutes >= 60...)."""
    if len(line) < TAIL_START or line[0] != "B":
        return None
    parts = [_int(line[a:b]) for a, b in ((1, 3), (3, 5), (5, 7), (7, 9), (9, 14), (15, 18), (18, 23), (25, 30), (30, 35))]
    if None in parts:
        return None
    hh, mm, ss, lat_deg, lat_min, lng_deg, lng_min, pressure_alt, gnss_alt = parts
    lat = lat_deg * 60000 + lat_min
    lng = lng_deg * 60000 + lng_min
    fix = Fix(
        time=hh * 3600 + mm * 60 + ss,
        lat=-lat if line[14] == "S" else lat,
        lng=-lng if line[23] == "W" else lng,
        valid=line[24],
        pressure_alt=pressure_alt,
        gnss_alt=gnss_alt,
        tail=line[TAIL_START:],
    )
    if fix.valid not in ("A", "V") or format_head(fix) != line[:TAIL_START]:
        return None
    return fix


def is_midnight_rollover(previous_time: int, time: int) -> bool:
    """Loggers sometimes step back a few seconds; only a jump back of half a day is midnight."""
    return time < previous_time - 12 * 3600
