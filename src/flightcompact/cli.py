"""Command-line interface: ``igz encode | decode | eval | inspect | plot | kml | pack | unpack | ls | near | bench``."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

from . import __version__
from .baseline import baseline_size
from .codec import decode_flight, encode_flight
from .fit import encode_track
from .igc import read_igc
from .metrics import evaluate
from .model import Flight, check_guarantees
from .preprocess import Params, Prepared, prepare


def _params(a) -> Params:
    return Params(eps_xt=a.eps_xt, eps_at=a.eps_at, eps_v=a.eps_v,
                  trim=not getattr(a, "keep_ground", False), anonymise=getattr(a, "no_pilot", False))


def _tol_args(p: argparse.ArgumentParser):
    d = Params()
    p.add_argument("--eps-xt", type=int, default=d.eps_xt, help="cross-track tolerance, m (default %(default)s)")
    p.add_argument("--eps-at", type=int, default=d.eps_at, help="along-track tolerance, m (default %(default)s)")
    p.add_argument("--eps-v", type=int, default=d.eps_v, help="altitude tolerance, m (default %(default)s)")


def _out(inp: Path, out: str | None, out_dir: str | None, suffix: str, many: bool) -> Path:
    if out and not many:
        return Path(out)
    base = Path(out_dir) if out_dir else inp.parent
    base.mkdir(parents=True, exist_ok=True)
    return base / (inp.stem + suffix)


def prep_for(flight: Flight, igc_path: str) -> Prepared:
    """Cleaned original track in the frame of ``flight`` (same preprocessing as the encoder)."""
    tr = read_igc(igc_path)
    if tr.src_hash != flight.src_hash:
        print(f"warning: {igc_path} is not the source of this IGZ file (hash differs)", file=sys.stderr)
    prep = prepare(tr, Params(trim=flight.trimmed))
    if (prep.lat0, prep.lon0, prep.t0, prep.date) != (flight.lat0, flight.lon0, flight.t0, flight.date):
        raise SystemExit("error: the IGC file does not match the IGZ header (origin or start time)")
    return prep


# --------------------------------------------------------------------------- commands


def cmd_encode(a):
    par = _params(a)
    many = len(a.inputs) > 1
    for name in a.inputs:
        inp = Path(name)
        t = time.time()
        tr = read_igc(inp)
        flight, prep = encode_track(tr, par)
        data = encode_flight(flight)
        out = _out(inp, a.output, a.out_dir, ".igz", many)
        out.write_bytes(data)
        msg = f"{inp.name}: {inp.stat().st_size} -> {len(data)} bytes (x{inp.stat().st_size / len(data):.0f})"
        if a.check:
            v = check_guarantees(flight, prep)
            msg += f", {len(v)} violations"
            for s in v[:5]:
                msg += f"\n  {s}"
        print(f"{msg}, {time.time() - t:.1f} s -> {out}")


def cmd_decode(a):
    from .reconstruct import to_igc

    many = len(a.inputs) > 1
    for name in a.inputs:
        inp = Path(name)
        flight = decode_flight(inp.read_bytes())
        out = _out(inp, a.output, a.out_dir, ".igc", many)
        out.write_text(to_igc(flight, a.period), encoding="utf-8", newline="")
        print(f"{inp.name} -> {out}")


def cmd_eval(a):
    flight = decode_flight(Path(a.igz).read_bytes())
    prep = prep_for(flight, a.igc)
    m = evaluate(flight, prep)
    m["igz_bytes"] = Path(a.igz).stat().st_size
    m["igc_bytes"] = Path(a.igc).stat().st_size
    m["baseline_bytes"] = baseline_size(read_igc(a.igc))
    if a.json:
        print(json.dumps(m, indent=2))
        return
    for k, v in m.items():
        print(f"{k:16s} {v:.4g}" if isinstance(v, float) else f"{k:16s} {v}")
    if a.violations:
        for s in check_guarantees(flight, prep):
            print("  ", s)


def cmd_inspect(a):
    from .codec import leg_size
    from .model import Gap, Ground, Path as PathEl, Raw, Timeline

    data = Path(a.igz).read_bytes()
    f = decode_flight(data)
    tl = Timeline(f)
    lat, lon = f.lat0 / 60000, f.lon0 / 60000
    print(f"IGZ v{f.version}, {len(data)} bytes")
    print(f"date {f.date}  start {f.t0 // 3600:02d}:{f.t0 // 60 % 60:02d}:{f.t0 % 60:02d} UTC  "
          f"duration {tl.t_end} s  origin {lat:.5f}, {lon:.5f}  z0 {f.z0} m")
    print(f"tolerances xt {f.eps_xt} m, at {f.eps_at} m, v {f.eps_v} m  period {f.period} s  "
          f"altitude {'baro' if f.alt_baro_ref else 'GNSS'}  alt2 {f.alt2}  trimmed {f.trimmed}")
    for k, v in f.meta.items():
        print(f"{k}: {v}")
    print(", ".join(f"{k} {v}" for k, v in f.stats().items()))
    if a.legs:
        t = 0
        for el in f.elements:
            if isinstance(el, PathEl):
                for g in el.legs:
                    kind = "link" if g.is_link else ("spiral" if g.is_spiral else "segment")
                    extra = "" if g.is_link else (
                        f" dz {g.dz:+5d} turns {g.turns / 4:+6.2f} v {g.v_min / 2:4.1f}-{g.v_max / 2:4.1f}"
                        f" vz {g.vz_min / 10:+4.1f}/{g.vz_max / 10:+4.1f} dev {g.dev_mean}±{g.dev_std}")
                    print(f"{t:6d} {kind:7s} dt {g.dt:4d} dx {g.dx:+6d} dy {g.dy:+6d}{extra}  [{leg_size(g)} B]")
                    t += g.dt
            elif isinstance(el, Raw):
                print(f"{t:6d} RAW     {len(el.t)} fixes")
                t = el.t[-1]
            elif isinstance(el, Gap):
                print(f"{t:6d} GAP     dt {el.dt} dx {el.dx:+d} dy {el.dy:+d} dz {el.dz:+d}")
                t += el.dt
            elif isinstance(el, Ground):
                print(f"{t:6d} GROUND  dt {el.dt}")
                t += el.dt


def cmd_plot(a):
    from .plot import plot
    from .segment import detect_spirals

    if a.igz:
        flight = decode_flight(Path(a.igz).read_bytes())
        prep = prep_for(flight, a.igc) if a.igc else None
    else:
        flight, prep = encode_track(read_igc(a.igc), _params(a))
    spirals = detect_spirals(prep) if prep is not None else None
    out = a.output or str(Path(a.igc or a.igz).with_suffix(".png"))
    plot(out, flight, prep, spirals, title=Path(a.igc or a.igz).name)
    print(f"-> {out}")


def cmd_kml(a):
    from .kml import to_kml, to_kmz

    many = len(a.inputs) > 1
    if a.igc and many:
        raise SystemExit("--igc takes a single input")
    for name in a.inputs:
        inp = Path(name)
        flight = decode_flight(inp.read_bytes())
        kw = dict(vz_range=tuple(a.vz_range), v_range=tuple(a.v_range), name=inp.stem,
                  original=read_igc(a.igc) if a.igc else None, reconstructed=a.reconstructed,
                  segments=not a.no_segments)
        out = _out(inp, a.output, a.out_dir, ".kmz" if a.kmz else ".kml", many)
        if a.kmz:
            out.write_bytes(to_kmz(flight, **kw))
        else:
            out.write_text(to_kml(flight, **kw), encoding="utf-8")
        print(f"{inp.name} -> {out}")


def _igz_items(inputs: list[str], par: Params) -> list[tuple[str, bytes]]:
    items = []
    for name in inputs:
        p = Path(name)
        if p.suffix.lower() == ".igc":
            flight, _ = encode_track(read_igc(p), par)
            items.append((p.stem, encode_flight(flight)))
        else:
            items.append((p.stem, p.read_bytes()))
    return items


def cmd_pack(a):
    from .pack import append_pack, write_pack

    items = _igz_items(a.inputs, _params(a))
    if a.append and Path(a.output).exists():
        append_pack(a.output, items)
    else:
        write_pack(a.output, items, dict_size=a.dict_size)
    raw = sum(len(b) for _, b in items)
    print(f"{len(items)} flights, {raw} bytes of IGZ -> {a.output} ({Path(a.output).stat().st_size} bytes)")


def cmd_unpack(a):
    from .pack import PackReader

    pr = PackReader(a.archive)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    idx = [pr.find(n) for n in a.name] if a.name else range(len(pr))
    for i in idx:
        e = pr.entries[i]
        (out / f"{e.name}.igz").write_bytes(pr.blob(i))
    print(f"{len(idx)} flights -> {out}")


def cmd_ls(a):
    import datetime as dt

    from .codec import EPOCH
    from .pack import PackReader

    pr = PackReader(a.archive)
    print(f"{len(pr)} flights, dictionary {len(pr.dictionary)} bytes")
    for e in pr.entries:
        d = EPOCH + dt.timedelta(days=e.date)
        print(f"{e.name:32s} {d} {e.t0 // 3600:02d}:{e.t0 // 60 % 60:02d}  {e.duration / 3600:5.2f} h  "
              f"{e.lat0 / 60000:9.4f} {e.lon0 / 60000:9.4f}  {e.size:6d} B")


def cmd_near(a):
    from .pack import PackReader
    from .query import closest_approach

    lat_u, lon_u, r_deg = a.lat * 60000, a.lon * 60000, a.radius / 111000 * 60000
    rows = []

    def handle(name, flight):
        ap = closest_approach(flight, a.lat, a.lon)
        verdict = ap.within(a.radius)
        if verdict != "no" or a.all:
            rows.append((name, ap, verdict))

    for name in a.inputs:
        p = Path(name)
        if p.suffix.lower() == ".igzpack":
            pr = PackReader(p)
            for i, e in enumerate(pr.entries):
                la0, la1, lo0, lo1 = e.bbox
                margin_lon = r_deg / max(0.05, abs(math.cos(math.radians(a.lat))))
                if not a.all and (lat_u < la0 - r_deg or lat_u > la1 + r_deg
                                  or lon_u < lo0 - margin_lon or lon_u > lo1 + margin_lon):
                    continue
                handle(e.name, pr.flight(i))
        else:
            handle(p.stem, decode_flight(p.read_bytes()))
    for name, ap, verdict in sorted(rows, key=lambda r: r[1].distance):
        print(f"{name:32s} {verdict:5s} {ap.distance:8.0f} m ± {ap.margin:.0f}  at t+{ap.t:.0f} s ({ap.kind})")


def cmd_bench(a):
    factors = [float(v) for v in a.sweep.split(",")]
    rows = []
    for name in a.inputs:
        p = Path(name)
        tr = read_igc(p)
        base = baseline_size(tr)
        for f in factors:
            par = Params(eps_xt=max(1, round(a.eps_xt * f)), eps_at=max(1, round(a.eps_at * f)),
                         eps_v=max(1, round(a.eps_v * f)))
            t = time.time()
            flight, prep = encode_track(tr, par)
            size = len(encode_flight(flight))
            m = evaluate(flight, prep, par)
            hours = max(prep.t[-1], 1) / 3600
            rows.append(dict(file=p.name, factor=f, eps_xt=par.eps_xt, eps_at=par.eps_at, eps_v=par.eps_v,
                             igc=p.stat().st_size, baseline=base, igz=size, bytes_per_hour=size / hours,
                             vs_igc=p.stat().st_size / size, vs_baseline=base / size,
                             S=m["S"], vert_rms=m.get("vert_rms", 0), horiz_rms=m.get("horiz_rms", 0),
                             frechet=m["frechet"], vario_rmse=m["vario_rmse"],
                             spiral_iou=m["spiral_iou"], violations=int(m["violations"]),
                             seconds=time.time() - t))
            r = rows[-1]
            print(f"{r['file'][:28]:28s} x{f:<4g} {size:7d} B {r['bytes_per_hour']:7.0f} B/h "
                  f"igc/{r['vs_igc']:5.0f} base/{r['vs_baseline']:5.2f} S {r['S']:.3f} "
                  f"vert {r['vert_rms']:5.1f} horiz {r['horiz_rms']:5.1f} viol {r['violations']}", flush=True)
    if a.csv:
        import csv

        with open(a.csv, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    print("\nfactor  igz_bytes  baseline/igz  igc/igz  mean S  violations")
    for f in factors:
        sel = [r for r in rows if r["factor"] == f]
        igz = sum(r["igz"] for r in sel)
        print(f"x{f:<6g} {igz:10d} {sum(r['baseline'] for r in sel) / igz:12.2f} "
              f"{sum(r['igc'] for r in sel) / igz:8.0f} {sum(r['S'] for r in sel) / len(sel):7.3f} "
              f"{sum(r['violations'] for r in sel):10d}")


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="igz", description="IGZ: compact, lossy paragliding tracks.")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("encode", help="IGC -> IGZ")
    p.add_argument("inputs", nargs="+")
    p.add_argument("-o", "--output", help="output file (single input)")
    p.add_argument("-d", "--out-dir", help="output directory")
    _tol_args(p)
    p.add_argument("--no-pilot", action="store_true", help="omit the pilot name")
    p.add_argument("--keep-ground", action="store_true", help="do not trim ground time")
    p.add_argument("--check", action="store_true", help="assert the guarantees after encoding")
    p.set_defaults(func=cmd_encode)

    p = sub.add_parser("decode", help="IGZ -> plausible IGC track")
    p.add_argument("inputs", nargs="+")
    p.add_argument("-o", "--output")
    p.add_argument("-d", "--out-dir")
    p.add_argument("--period", type=int, help="sampling period, s (default: the source's)")
    p.set_defaults(func=cmd_decode)

    p = sub.add_parser("eval", help="similarity metrics and guarantee check")
    p.add_argument("igc")
    p.add_argument("igz")
    p.add_argument("--json", action="store_true")
    p.add_argument("--violations", action="store_true", help="list guarantee violations")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("inspect", help="header, statistics and legs of an IGZ file")
    p.add_argument("igz")
    p.add_argument("--legs", action="store_true")
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("plot", help="PNG of the original track and its model (needs matplotlib)")
    p.add_argument("igc", nargs="?")
    p.add_argument("igz", nargs="?")
    p.add_argument("-o", "--output")
    _tol_args(p)
    p.set_defaults(func=cmd_plot)

    p = sub.add_parser("kml", help="IGZ -> KML (cylinders, colour-coded speeds)")
    p.add_argument("inputs", nargs="+")
    p.add_argument("-o", "--output")
    p.add_argument("-d", "--out-dir")
    p.add_argument("--kmz", action="store_true", help="write a zipped KMZ")
    p.add_argument("--igc", help="overlay the original IGC track (single input only)")
    p.add_argument("--reconstructed", action="store_true",
                   help="overlay the track reconstructed from the model")
    p.add_argument("--no-segments", action="store_true",
                   help="draw the model as its spiral cylinders only (segments, links and raw fixes omitted)")
    p.add_argument("--vz-range", nargs=2, type=float, default=(-3.0, 5.0), metavar=("MIN", "MAX"),
                   help="vertical speed scale, m/s (default -3 5)")
    p.add_argument("--v-range", nargs=2, type=float, default=(0.0, 60.0), metavar=("MIN", "MAX"),
                   help="horizontal speed scale, km/h (default 0 60)")
    p.set_defaults(func=cmd_kml)

    p = sub.add_parser("pack", help="build a .igzpack archive from .igz (or .igc) files")
    p.add_argument("inputs", nargs="+")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--append", action="store_true", help="add to an existing archive")
    p.add_argument("--dict-size", type=int, default=16384, help="zstd dictionary size, 0 = none")
    _tol_args(p)
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("unpack", help="extract .igz files from an archive")
    p.add_argument("archive")
    p.add_argument("-d", "--out-dir", default=".")
    p.add_argument("--name", nargs="*", help="only these flights")
    p.set_defaults(func=cmd_unpack)

    p = sub.add_parser("ls", help="list the flights of an archive")
    p.add_argument("archive")
    p.set_defaults(func=cmd_ls)

    p = sub.add_parser("near", help="flights passing within a radius of a point")
    p.add_argument("inputs", nargs="+", help=".igz or .igzpack files")
    p.add_argument("--lat", type=float, required=True)
    p.add_argument("--lon", type=float, required=True)
    p.add_argument("--radius", type=float, default=1000.0, help="m (default %(default)s)")
    p.add_argument("--all", action="store_true", help="also list flights that do not pass")
    p.set_defaults(func=cmd_near)

    p = sub.add_parser("bench", help="size and metrics per flight, sweeping the tolerances")
    p.add_argument("inputs", nargs="+", help=".igc files")
    _tol_args(p)
    p.add_argument("--sweep", default="1", help="tolerance multipliers, e.g. 0.5,1,2,4")
    p.add_argument("--csv", help="write the per-flight table")
    p.set_defaults(func=cmd_bench)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd == "plot" and not (a.igc or a.igz):
        raise SystemExit("error: plot needs an IGC and/or an IGZ file")
    if a.cmd == "plot" and a.igc and a.igc.lower().endswith(".igz") and not a.igz:
        a.igz, a.igc = a.igc, None
    a.func(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
