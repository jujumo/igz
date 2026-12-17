"""Volight -> KML export: segments as tubes, spirals as drifting cylinders, colour-coded speeds.

Optionally overlaid with the original IGC track and the track reconstructed from the model.
"""

from __future__ import annotations

import io
import zipfile
from xml.sax.saxutils import escape

import numpy as np

from .igc import Track
from .model import Flight, GroundPiece, RawPiece, SegmentPiece, SpiralPiece, Timeline
from .reconstruct import projection, to_track

# colour stops: (value, r, g, b)
VERTICAL = [(-3.0, 44, 123, 182), (-1.0, 171, 217, 233), (0.0, 247, 247, 247), (1.0, 254, 224, 144),
            (2.5, 253, 174, 97), (5.0, 215, 25, 28)]  # m/s
HORIZONTAL = [(0.0, 68, 1, 84), (20.0, 59, 82, 139), (35.0, 33, 145, 140), (50.0, 94, 201, 98),
              (60.0, 253, 231, 37)]  # km/h
RING = 20  # vertices per ring of a cylinder


def _colour(stops, v: float, alpha: int = 255) -> str:
    vs = [s[0] for s in stops]
    rgb = [int(round(np.interp(v, vs, [s[k] for s in stops]))) for k in (1, 2, 3)]
    return f"{alpha:02x}{rgb[2]:02x}{rgb[1]:02x}{rgb[0]:02x}"  # KML is aabbggrr


def _scaled(stops, lo: float, hi: float):
    a, b = stops[0][0], stops[-1][0]
    return [(lo + (s[0] - a) / (b - a) * (hi - lo), *s[1:]) for s in stops]


class _Geo:
    def __init__(self, flight: Flight):
        self.proj = projection(flight)

    def coords(self, x, y, z) -> str:
        lat, lon = self.proj.inverse(np.atleast_1d(x), np.atleast_1d(y))
        z = np.atleast_1d(z)
        return " ".join(f"{lo:.6f},{la:.6f},{h:.0f}" for la, lo, h in zip(lat, lon, z))


def _table(rows: list[tuple[str, str]]) -> str:
    body = "".join(f"<tr><td>{escape(k)}</td><td>{escape(v)}</td></tr>" for k, v in rows)
    return f"<![CDATA[<table>{body}</table>]]>"


def _leg_rows(g, kind: str) -> list[tuple[str, str]]:
    rows = [("kind", kind), ("duration", f"{g.dt} s"), ("altitude change", f"{g.dz:+d} m"),
            ("vertical speed", f"{g.dz / g.dt:+.1f} m/s (range {g.vz_min / 10:+.1f} to {g.vz_max / 10:+.1f})"),
            ("ground speed", f"{g.v_min * 1.8:.0f} to {g.v_max * 1.8:.0f} km/h"),
            ("deviation", f"{g.dev_mean} ± {g.dev_std} m")]
    if g.turns:
        rows.insert(1, ("turns", f"{g.turns / 4:+.2f}"))
        rows.append(("drift", f"{np.hypot(g.dx, g.dy) / g.dt:.1f} m/s"))
    return rows


def _line(geo, xyz, colour: str, width: float) -> str:
    xyz = np.asarray(xyz, dtype=np.float64)
    return (f"<Style><LineStyle><color>{colour}</color><width>{width:.1f}</width></LineStyle></Style>"
            f"<LineString><altitudeMode>absolute</altitudeMode><coordinates>"
            f"{geo.coords(xyz[:, 0], xyz[:, 1], xyz[:, 2])}</coordinates></LineString>")


def _tube(geo, a, b, r: float) -> str:
    """Segment ``a -> b`` as a tube of radius ``r`` around its axis (quads between two rings)."""
    a, b = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    d = b - a
    h = float(np.hypot(d[0], d[1]))
    axis = (f"<LineString><altitudeMode>absolute</altitudeMode><coordinates>"
            f"{geo.coords([a[0], b[0]], [a[1], b[1]], [a[2], b[2]])}</coordinates></LineString>")
    if h == 0:
        return "<MultiGeometry>" + axis + "</MultiGeometry>"
    e = d / np.linalg.norm(d)
    n1 = np.array([-d[1] / h, d[0] / h, 0.0])  # horizontal, across the leg
    n2 = np.cross(e, n1)  # upwards, across the leg
    ang = np.linspace(0, 2 * np.pi, RING + 1)
    off = r * (np.cos(ang)[:, None] * n1 + np.sin(ang)[:, None] * n2)
    rings = []
    for c in (a, b):
        pts = c + off
        lat, lon = geo.proj.inverse(pts[:, 0], pts[:, 1])
        rings.append([(lo, la, z) for la, lo, z in zip(lat, lon, pts[:, 2])])
    polys = []
    for j in range(RING):
        q = [rings[0][j], rings[0][j + 1], rings[1][j + 1], rings[1][j], rings[0][j]]
        c = " ".join(f"{x:.6f},{y:.6f},{z:.1f}" for x, y, z in q)
        polys.append(f"<Polygon><altitudeMode>absolute</altitudeMode><outerBoundaryIs><LinearRing>"
                     f"<coordinates>{c}</coordinates></LinearRing></outerBoundaryIs></Polygon>")
    return "<MultiGeometry>" + axis + "".join(polys) + "</MultiGeometry>"


def _style(col: str) -> str:
    """Opaque line and translucent wall in colour ``col`` (aabbggrr)."""
    return (f"<Style><LineStyle><color>ff{col[2:]}</color><width>2</width></LineStyle>"
            f"<PolyStyle><color>99{col[2:]}</color><outline>0</outline></PolyStyle></Style>")


def _cylinder(geo, sp: SpiralPiece, k: int) -> str:
    """Wall of the cylinder of spiral leg ``k`` as quads between rings, plus its axis."""
    g = sp.legs[k]
    ta, tb = sp.knots_t[k], sp.knots_t[k + 1]
    n_rings = max(2, int(np.ceil(abs(g.turns) / 4)) + 1)
    times = np.linspace(ta, tb, n_rings)
    cx, cy, cz = sp.centre(times)
    ang = np.linspace(0, 2 * np.pi, RING + 1)
    r = max(float(g.dev_mean), 1.0)
    rings = []
    for i in range(n_rings):
        lat, lon = geo.proj.inverse(cx[i] + r * np.cos(ang), cy[i] + r * np.sin(ang))
        rings.append([(lo, la, cz[i]) for la, lo in zip(lat, lon)])
    polys = []
    for i in range(n_rings - 1):
        lo_r, hi_r = rings[i], rings[i + 1]
        for j in range(RING):
            q = [lo_r[j], lo_r[j + 1], hi_r[j + 1], hi_r[j], lo_r[j]]
            c = " ".join(f"{a:.6f},{b:.6f},{h:.0f}" for a, b, h in q)
            polys.append(f"<Polygon><altitudeMode>absolute</altitudeMode><outerBoundaryIs><LinearRing>"
                         f"<coordinates>{c}</coordinates></LinearRing></outerBoundaryIs></Polygon>")
    axis = (f"<LineString><altitudeMode>absolute</altitudeMode><coordinates>"
            f"{geo.coords(cx[[0, -1]], cy[[0, -1]], cz[[0, -1]])}</coordinates></LineString>")
    return "<MultiGeometry>" + axis + "".join(polys) + "</MultiGeometry>"


def _folder(flight: Flight, geo: _Geo, tl: Timeline, name: str, visible: bool, colour_of,
            segments: bool = True) -> str:
    """One colouring of the model; with ``segments`` false, only the spiral cylinders are drawn."""
    out = [f"<Folder><name>{escape(name)}</name><visibility>{int(visible)}</visibility>"]
    vis = f"<visibility>{int(visible)}</visibility>"
    n = 0
    for p in tl.pieces:
        if not segments and not isinstance(p, SpiralPiece):
            continue
        if isinstance(p, SegmentPiece):
            g = p.leg
            n += 1
            col = colour_of(g, False)
            r = max(float(g.dev_mean), 1.0)
            out.append(f"<Placemark><name>segment {n}</name>{vis}<description>{_table(_leg_rows(g, 'segment'))}"
                       f"</description>{_style(col)}{_tube(geo, p.a, p.b, r)}</Placemark>")
        elif isinstance(p, SpiralPiece):
            k0 = p.knots_xyz[0]
            entry = np.array([[k0[0] - p.entry[0], k0[1] - p.entry[1], k0[2]], k0])
            if segments:
                out.append(f"<Placemark><name>link</name>{vis}{_line(geo, entry, 'ff9a9a9a', 1)}</Placemark>")
            for k, g in enumerate(p.legs):
                n += 1
                col = colour_of(g, True)
                style = _style(col)
                out.append(f"<Placemark><name>spiral {n}</name>{vis}<description>"
                           f"{_table(_leg_rows(g, 'spiral'))}</description>{style}{_cylinder(geo, p, k)}"
                           f"</Placemark>")
            k1 = p.knots_xyz[-1]
            ex = np.array([k1, [k1[0] + p.exit[0], k1[1] + p.exit[1], k1[2]]])
            if segments:
                out.append(f"<Placemark><name>link</name>{vis}{_line(geo, ex, 'ff9a9a9a', 1)}</Placemark>")
        elif isinstance(p, RawPiece):
            dt = max(p.tb - p.ta, 1)
            d = p.xyz[-1] - p.xyz[0]
            length = float(np.hypot(np.diff(p.xyz[:, 0]), np.diff(p.xyz[:, 1])).sum())
            col = colour_of(None, False, v=length / dt, vz=d[2] / dt)
            out.append(f"<Placemark><name>raw fixes</name>{vis}{_line(geo, p.xyz, col, 2)}</Placemark>")
        elif isinstance(p, GroundPiece):
            out.append(f"<Placemark><name>ground {p.tb - p.ta} s</name>{vis}<Point><altitudeMode>absolute"
                       f"</altitudeMode><coordinates>{geo.coords(*p.p)}</coordinates></Point></Placemark>")
    out.append("</Folder>")
    return "".join(out)


def _legend(stops, unit: str) -> str:
    rows = "".join(f"<tr><td style='background:#{s[1]:02x}{s[2]:02x}{s[3]:02x};width:40px'>&nbsp;</td>"
                   f"<td>{s[0]:+g} {unit}</td></tr>" for s in stops)
    return f"<table>{rows}</table>"


def _track(track: Track, alt_baro_ref: bool, name: str, colour: str, width: float, visible: bool) -> str:
    """A track as a single line, in the reference altitude of the flight."""
    z = track.alt_baro if alt_baro_ref else track.alt_gnss
    ok = track.valid if track.valid is not None else np.ones(len(track.t), dtype=bool)
    coords = " ".join(f"{lo:.6f},{la:.6f},{h:.0f}" for la, lo, h in zip(track.lat[ok], track.lon[ok], z[ok]))
    return (f"<Placemark><name>{escape(name)}</name><visibility>{int(visible)}</visibility>"
            f"<Style><LineStyle><color>{colour}</color><width>{width:.1f}</width></LineStyle></Style>"
            f"<LineString><altitudeMode>absolute</altitudeMode><coordinates>{coords}</coordinates>"
            f"</LineString></Placemark>")


def to_kml(flight: Flight, vz_range=(-3.0, 5.0), v_range=(0.0, 60.0), name: str = "flight",
           original: Track | None = None, reconstructed: bool = False, segments: bool = True) -> str:
    """KML of the model; ``original`` (the source IGC track, red) and ``reconstructed`` (the track
    rebuilt from the model at 1 s, blue) are added as separate lines that can be toggled to compare
    them. With ``segments`` false, the model is drawn as its spiral cylinders only."""
    tl = Timeline(flight)
    geo = _Geo(flight)
    vstops = _scaled(VERTICAL, *vz_range)
    hstops = _scaled(HORIZONTAL, *v_range)

    def by_vz(g, spiral, v=None, vz=None):
        vz = g.dz / g.dt if g is not None else vz
        return _colour(vstops, vz)

    def by_v(g, spiral, v=None, vz=None):
        if g is not None:
            v = (g.v_min + g.v_max) / 2 * 0.5
        return _colour(hstops, v * 3.6)

    meta = flight.meta
    rows = [("date", flight.date.isoformat()),
            ("start", f"{flight.t0 // 3600:02d}:{flight.t0 // 60 % 60:02d}:{flight.t0 % 60:02d} UTC"),
            ("duration", f"{tl.t_end // 3600} h {tl.t_end // 60 % 60:02d} min")]
    rows += [(k, v) for k, v in meta.items()]
    desc = ("<![CDATA[" + "".join(f"{escape(k)}: {escape(v)}<br/>" for k, v in rows)
            + "<p>Vertical speed</p>" + _legend(vstops, "m/s")
            + "<p>Horizontal speed</p>" + _legend(hstops, "km/h") + "]]>")
    overlays = ""
    if original is not None:
        overlays += _track(original, flight.alt_baro_ref, "Original IGC track", "ff0000ff", 1.5, True)
    if reconstructed:
        overlays += _track(to_track(flight, period=1), flight.alt_baro_ref, "Reconstructed track",
                           "ffff0000", 1.5, True)
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
            "<kml xmlns=\"http://www.opengis.net/kml/2.2\"><Document>"
            f"<name>{escape(name)}</name><description>{desc}</description>"
            "<Style id=\"radio\"><ListStyle><listItemType>radioFolder</listItemType></ListStyle></Style>"
            + overlays
            + "<Folder><name>Volight model</name><styleUrl>#radio</styleUrl>"
            + _folder(flight, geo, tl, "Vertical speed", True, by_vz, segments)
            + _folder(flight, geo, tl, "Horizontal speed", False, by_v, segments)
            + "</Folder></Document></kml>\n")


def to_kmz(flight: Flight, **kw) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("doc.kml", to_kml(flight, **kw))
    return buf.getvalue()
