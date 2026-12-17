"""Command-line interface: ``igz encode | decode | eval | inspect | plot | kml | pack | unpack | ls | near``.

``encode --lossless`` writes IGCZ (``flightcompact.lossless``) and ``decode`` reads both formats; every other
command works on the lossy IGZ model (``flightcompact.lossy``).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

from . import __version__
from .baseline import baseline_size
from .lossy.codec import decode_flight, encode_flight
from .lossy.fit import encode_track
from .igc import read_igc
from .lossless import MAGIC as IGCZ_MAGIC, IgczError, decode as igcz_decode, encode as igcz_encode
from .lossy.metrics import evaluate
from .lossy.model import Flight, check_guarantees
from .lossy.preprocess import Params, Prepared, prepare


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


def _read_igz(path: str | Path) -> bytes:
    """Bytes of a lossy ``.igz`` file; a clear error for a lossless IGCZ file given to a lossy-only command."""
    data = Path(path).read_bytes()
    if data.startswith(IGCZ_MAGIC):
        raise SystemExit(f"error: {path} is a lossless IGCZ file: this command needs a lossy IGZ file "
                         f"(decode it with `igz decode`, then `igz encode`)")
    return data


def _encode_lossless(a):
    d = Params()
    if (a.eps_xt, a.eps_at, a.eps_v) != (d.eps_xt, d.eps_at, d.eps_v) or a.no_pilot or a.keep_ground:
        raise SystemExit("error: --lossless keeps the file byte for byte: "
                         "--eps-xt, --eps-at, --eps-v, --no-pilot and --keep-ground do not apply")
    many = len(a.inputs) > 1
    failed = 0
    for name in a.inputs:
        inp = Path(name)
        t = time.time()
        raw = inp.read_bytes()
        try:
            data = igcz_encode(raw)
        except IgczError as exc:  # midnight rollover: refused by the format
            print(f"error: {inp}: {exc}", file=sys.stderr)
            failed += 1
            continue
        if a.check and igcz_decode(data) != raw:
            raise SystemExit(f"error: {inp}: the encoded file does not decode back to the input")
        out = _out(inp, a.output, a.out_dir, ".igcz", many)
        out.write_bytes(data)
        msg = f"{inp.name}: {len(raw)} -> {len(data)} bytes (x{len(raw) / max(len(data), 1):.0f}), lossless"
        print(f"{msg}{', round trip checked' if a.check else ''}, {time.time() - t:.1f} s -> {out}")
    if failed:
        raise SystemExit(1)


def cmd_encode(a):
    if a.lossless:
        return _encode_lossless(a)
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
    from .lossy.reconstruct import to_igc

    many = len(a.inputs) > 1
    for name in a.inputs:
        inp = Path(name)
        data = inp.read_bytes()
        out = _out(inp, a.output, a.out_dir, ".igc", many)
        if data.startswith(IGCZ_MAGIC):  # lossless: the exact bytes of the original file
            if a.period is not None:
                print(f"warning: {inp.name} is lossless, --period is ignored", file=sys.stderr)
            try:
                out.write_bytes(igcz_decode(data))
            except IgczError as exc:
                raise SystemExit(f"error: {inp}: {exc}")
            print(f"{inp.name} -> {out} (lossless)")
            continue
        flight = decode_flight(data)
        out.write_text(to_igc(flight, a.period), encoding="utf-8", newline="")
        print(f"{inp.name} -> {out}")


def cmd_eval(a):
    flight = decode_flight(_read_igz(a.igz))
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
    from .lossy.codec import leg_size
    from .lossy.model import Gap, Ground, Path as PathEl, Raw, Timeline

    data = _read_igz(a.igz)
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
    from .lossy.plot import plot
    from .lossy.segment import detect_spirals

    if a.igz:
        flight = decode_flight(_read_igz(a.igz))
        prep = prep_for(flight, a.igc) if a.igc else None
    else:
        flight, prep = encode_track(read_igc(a.igc), _params(a))
    spirals = detect_spirals(prep) if prep is not None else None
    out = a.output or str(Path(a.igc or a.igz).with_suffix(".png"))
    plot(out, flight, prep, spirals, title=Path(a.igc or a.igz).name)
    print(f"-> {out}")


def cmd_kml(a):
    from .lossy.kml import to_kml, to_kmz

    many = len(a.inputs) > 1
    if a.igc and many:
        raise SystemExit("--igc takes a single input")
    for name in a.inputs:
        inp = Path(name)
        flight = decode_flight(_read_igz(inp))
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
            items.append((p.stem, _read_igz(p)))
    return items


def cmd_pack(a):
    from .lossy.pack import append_pack, write_pack

    items = _igz_items(a.inputs, _params(a))
    if a.append and Path(a.output).exists():
        append_pack(a.output, items)
    else:
        write_pack(a.output, items, dict_size=a.dict_size)
    raw = sum(len(b) for _, b in items)
    print(f"{len(items)} flights, {raw} bytes of IGZ -> {a.output} ({Path(a.output).stat().st_size} bytes)")


def cmd_unpack(a):
    from .lossy.pack import PackReader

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

    from .lossy.codec import EPOCH
    from .lossy.pack import PackReader

    pr = PackReader(a.archive)
    print(f"{len(pr)} flights, dictionary {len(pr.dictionary)} bytes")
    for e in pr.entries:
        d = EPOCH + dt.timedelta(days=e.date)
        print(f"{e.name:32s} {d} {e.t0 // 3600:02d}:{e.t0 // 60 % 60:02d}  {e.duration / 3600:5.2f} h  "
              f"{e.lat0 / 60000:9.4f} {e.lon0 / 60000:9.4f}  {e.size:6d} B")


def cmd_near(a):
    from .lossy.pack import PackReader
    from .lossy.query import closest_approach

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
            handle(p.stem, decode_flight(_read_igz(p)))
    for name, ap, verdict in sorted(rows, key=lambda r: r[1].distance):
        print(f"{name:32s} {verdict:5s} {ap.distance:8.0f} m ± {ap.margin:.0f}  at t+{ap.t:.0f} s ({ap.kind})")


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="igz", description="Compact paragliding tracks: lossy IGZ, lossless IGCZ (encode --lossless).")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("encode", help="IGC -> IGZ (lossy), or IGC -> IGCZ with --lossless")
    p.add_argument("inputs", nargs="+")
    p.add_argument("-o", "--output", help="output file (single input)")
    p.add_argument("-d", "--out-dir", help="output directory")
    _tol_args(p)
    p.add_argument("--no-pilot", action="store_true", help="omit the pilot name")
    p.add_argument("--keep-ground", action="store_true", help="do not trim ground time")
    p.add_argument("--check", action="store_true",
                   help="assert the guarantees after encoding (--lossless: decode and compare with the input)")
    p.add_argument("--lossless", action="store_true",
                   help="write a byte-exact .igcz file (IGCZ format) instead of a lossy .igz")
    p.set_defaults(func=cmd_encode)

    p = sub.add_parser("decode", help="IGZ -> plausible IGC track; IGCZ -> the original IGC file")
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
