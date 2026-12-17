"""Draws docs/example_flight.svg: the worked example of FORMAT_IGZ § 3.4 (schematic, not to scale)."""
import math
from pathlib import Path

W, H, PANEL = 760, 330, 380
R = 30.0                                   # drawn spiral radius
A0, A1 = (45.0, 262.0), (190.0, 262.0)     # segment 1 (eastward)
C0, C1 = (190.0, 232.0), (228.0, 212.0)    # spiral axis (centre drifts)
EXIT, END = (258.0, 212.0), (305.0, 78.0)  # exit point, end of segment 3
TURNS = 4.25

INK, MUTED, SEG, SPI, FIX = "#1f2933", "#6b7785", "#2563eb", "#d97706", "#374151"


def lerp(a, b, u):
    return (a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u)


def fixes():
    pts = []
    for i in range(41):                                   # segment 1, slight wobble
        x, y = lerp(A0, A1, i / 40)
        pts.append((x, y + 2.5 * math.sin(i * 0.9)))
    for i in range(1, 100):                               # spiral: starts south of the centre, turns left
        u = i / 100
        cx, cy = lerp(C0, C1, u)
        a = -math.pi / 2 + 2 * math.pi * TURNS * u
        r = R + 3 * math.sin(i * 0.7)
        pts.append((cx + r * math.cos(a), cy - r * math.sin(a)))
    for i in range(51):                                   # segment 3
        x, y = lerp(EXIT, END, i / 50)
        pts.append((x + 2.5 * math.sin(i * 0.8), y))
    return pts


def tag(n, x, y, colour):
    return (f'<circle cx="{x}" cy="{y}" r="9" fill="#fff" stroke="{colour}" stroke-width="1.5"/>'
            f'<text x="{x}" y="{y + 4}" text-anchor="middle" font-size="11" font-weight="600" fill="{colour}">{n}</text>')


def node(p):
    return f'<circle cx="{p[0]}" cy="{p[1]}" r="4" fill="{INK}"/>'


def line(a, b, colour, width=2.5, dash=""):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (f'<line x1="{a[0]}" y1="{a[1]}" x2="{b[0]}" y2="{b[1]}" stroke="{colour}" '
            f'stroke-width="{width}" stroke-linecap="round"{d}/>')


out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
       f'font-family="system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif">',
       f'<rect width="{W}" height="{H}" rx="8" fill="#ffffff"/>',
       f'<line x1="{PANEL}" y1="20" x2="{PANEL}" y2="{H - 20}" stroke="#d5dae0"/>']

# Left panel: IGC
out.append(f'<text x="20" y="30" font-size="15" font-weight="600" fill="{INK}">IGC — 361 fixes, ≈ 13 kB</text>')
out.append(f'<text x="20" y="48" font-size="11.5" fill="{MUTED}">one B record per second (thinned here)</text>')
out += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="1.5" fill="{FIX}"/>' for x, y in fixes()]
out.append(f'<text x="{A0[0] - 8}" y="{A0[1] + 22}" font-size="11.5" fill="{MUTED}">12:00:00  1500 m</text>')
out.append(f'<text x="{END[0] - 112}" y="{END[1] + 4}" font-size="11.5" fill="{MUTED}">12:06:00  1400 m</text>')

# Right panel: compact
ox = PANEL
sh = lambda p: (p[0] + ox, p[1])
a0, a1, c0, c1, ex, en = map(sh, (A0, A1, C0, C1, EXIT, END))
out.append(f'<text x="{ox + 20}" y="30" font-size="15" font-weight="600" fill="{INK}">Compact — 3 legs + 2 links, 88 bytes</text>')
out.append(f'<text x="{ox + 20}" y="48" font-size="11.5" fill="{MUTED}">nodes, constant-velocity legs, performance figures</text>')
for c in (c0, c1):                                        # spiral envelope: radius = dev_mean
    out.append(f'<circle cx="{c[0]}" cy="{c[1]}" r="{R}" fill="{SPI}" fill-opacity="0.08" stroke="{SPI}" '
               f'stroke-opacity="0.55" stroke-dasharray="3 3"/>')
out.append(line(a0, a1, SEG))
out.append(line(a1, c0, MUTED, 1.5, "4 3"))
out.append(line(c0, c1, SPI, 3.5))
out.append(line(c1, ex, MUTED, 1.5, "4 3"))
out.append(line(ex, en, SEG))
out += [node(p) for p in (a0, a1, c0, c1, ex, en)]
out.append(tag(1, (a0[0] + a1[0]) / 2, a0[1] - 16, SEG))
out.append(tag(2, a1[0] - 16, (a1[1] + c0[1]) / 2, MUTED))
out.append(tag(3, (c0[0] + c1[0]) / 2 - 4, (c0[1] + c1[1]) / 2 - 46, SPI))
out.append(tag(4, (c1[0] + ex[0]) / 2 + 2, c1[1] + 18, MUTED))
out.append(tag(5, (ex[0] + en[0]) / 2 + 20, (ex[1] + en[1]) / 2, SEG))
out.append(f'<text x="{c1[0] + 40}" y="{c1[1] + 38}" font-size="11.5" fill="{SPI}">radius = dev_mean</text>')

# Legend and north arrow
ly = H - 16
out.append(line((ox + 20, ly - 4), (ox + 44, ly - 4), SEG))
out.append(f'<text x="{ox + 50}" y="{ly}" font-size="11.5" fill="{INK}">segment</text>')
out.append(line((ox + 112, ly - 4), (ox + 136, ly - 4), SPI, 3.5))
out.append(f'<text x="{ox + 142}" y="{ly}" font-size="11.5" fill="{INK}">spiral (axis)</text>')
out.append(line((ox + 228, ly - 4), (ox + 252, ly - 4), MUTED, 1.5, "4 3"))
out.append(f'<text x="{ox + 258}" y="{ly}" font-size="11.5" fill="{INK}">link</text>')
out.append(f'<text x="20" y="{ly}" font-size="11.5" fill="{MUTED}">top view, north up — schematic, not to scale</text>')
out.append('</svg>')

Path(__file__).resolve().parent.parent.joinpath("docs", "example_flight.svg").write_text("\n".join(out) + "\n", encoding="utf-8")
