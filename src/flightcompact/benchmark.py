"""Benchmarks, as the ``igz-bench`` command: ``sweep`` (size and metrics per flight, sweeping the
tolerances) and ``corpus`` (storage over a corpus).

Storage benchmark: IGZ against raw IGC and lossless alternatives over a corpus (FORMAT_IGZ § 6.5).

Per flight, the sizes of the IGC file, of its ``B`` records alone, of the file compressed on its own
(zstd, xz), of the lossless baseline, of the lossless IGCZ file and of the IGZ file. Over the corpus, the packed variants: IGC
files compressed with a shared zstd dictionary (random access, the lossless counterpart of
``.igzpack``), solid ``tar`` archives (zstd long-range, xz), the baseline as a solid stream, and the
``.igzpack`` archive, and that archive compressed again with xz. Every variant is compared with two
references: A, the raw IGC files, and B, the realistic standard pack (solid ``tar`` + xz, or + zstd
when xz is skipped). Ratios come with a bootstrap confidence interval over flights.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import lzma
import os
import sys
import tarfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import zstandard

from .baseline import baseline_raw, baseline_size
from .lossy.codec import encode_flight
from .lossy.fit import encode_track
from .igc import parse_igc, read_igc
from .lossless import MidnightRollover, encode as igcz_encode
from .lossy.metrics import evaluate
from .lossy.model import Raw
from .lossy.pack import write_pack
from .lossy.preprocess import Params

LEVEL = 19
IGC_DICT_SIZE = 112640  # zstd default dictionary size
DICT_TRAIN_MAX = 200  # flights used to train the IGC dictionary
PERIOD_BINS = ((1, 1, "1 s"), (2, 4, "2-4 s"), (5, 10**9, ">= 5 s"))
DURATION_BINS = ((0, 1, "< 1 h"), (1, 3, "1-3 h"), (3, 10**9, ">= 3 h"))
SIZE_COLS = ("igc", "igc_b", "igc_zstd", "igc_xz", "baseline", "igcz", "igz")


# --------------------------------------------------------------------------- per flight


def measure_flight(job: tuple[str, tuple[int, int, int]]) -> dict:
    """Sizes and metrics of one flight; ``{"file", "error"}`` when it cannot be processed."""
    name, (eps_xt, eps_at, eps_v) = job
    path = Path(name)
    try:
        t = time.time()
        data = path.read_bytes()
        par = Params(eps_xt=eps_xt, eps_at=eps_at, eps_v=eps_v)
        tr = parse_igc(data)
        flight, prep = encode_track(tr, par)
        igz = encode_flight(flight)
        base = baseline_raw(tr)
        try:
            igcz = len(igcz_encode(data))
        except MidnightRollover:  # refused by the IGCZ format: 0, and the corpus row is then left out
            igcz = 0
        m = evaluate(flight, prep, par)
        raw_fixes = sum(len(e.t) for e in flight.elements if isinstance(e, Raw))
        hours = max(float(prep.t[-1]), 1.0) / 3600
        return dict(
            file=path.name, date=str(tr.date), period=tr.period, fixes=len(tr), hours=round(hours, 3),
            igc=len(data),
            igc_b=sum(len(ln) for ln in data.splitlines(keepends=True) if ln[:1] == b"B"),
            igc_zstd=len(zstandard.ZstdCompressor(level=LEVEL).compress(data)),
            igc_xz=len(lzma.compress(data, preset=9)),
            baseline=len(zstandard.ZstdCompressor(level=LEVEL).compress(base)),
            igcz=igcz,
            igz=len(igz), bytes_per_hour=round(len(igz) / hours, 1),
            raw_share=round(raw_fixes / max(len(prep.t), 1), 4),
            S=round(m["S"], 4), vert_rms=round(m.get("vert_rms", 0.0), 2),
            horiz_rms=round(m.get("horiz_rms", 0.0), 2), violations=int(m["violations"]),
            seconds=round(time.time() - t, 2), _igz=igz, _base=base)
    except Exception as exc:  # a corpus always holds a few broken files: count them, carry on
        return dict(file=path.name, error=f"{type(exc).__name__}: {exc}")


# --------------------------------------------------------------------------- corpus-level sizes


class _Counter(io.RawIOBase):
    """Write-only sink that only counts bytes."""

    def __init__(self):
        self.n = 0

    def writable(self):
        return True

    def write(self, b):
        self.n += len(b)
        return len(b)


def _zstd_long():
    params = zstandard.ZstdCompressionParameters.from_level(LEVEL, window_log=27, enable_ldm=True)
    return zstandard.ZstdCompressor(compression_params=params)


def _tar_into(stream, paths: list[Path]):
    with tarfile.open(fileobj=stream, mode="w|") as tar:
        for p in paths:
            tar.add(p, arcname=p.name)


def solid_tar_zstd(paths: list[Path]) -> int:
    sink = _Counter()
    with _zstd_long().stream_writer(sink, closefd=False) as z:
        _tar_into(z, paths)
    return sink.n


def solid_tar_xz(paths: list[Path]) -> int:
    sink = _Counter()
    with lzma.LZMAFile(sink, "w", preset=9 | lzma.PRESET_EXTREME) as z:
        _tar_into(z, paths)
    return sink.n


def dict_zstd(paths: list[Path], seed: int = 0) -> int | None:
    """IGC files compressed one by one with a shared dictionary, dictionary included; None if untrainable."""
    if len(paths) < 8:
        return None
    rng = np.random.default_rng(seed)
    pick = rng.permutation(len(paths))[:DICT_TRAIN_MAX]
    try:
        d = zstandard.train_dictionary(IGC_DICT_SIZE, [paths[i].read_bytes() for i in pick])
    except zstandard.ZstdError:
        return None
    cctx = zstandard.ZstdCompressor(level=LEVEL, dict_data=d)
    return len(d.as_bytes()) + sum(len(cctx.compress(p.read_bytes())) for p in paths)


# --------------------------------------------------------------------------- statistics


def _ratio_ci(num: np.ndarray, den: np.ndarray, n_boot: int = 2000, seed: int = 0) -> tuple[float, float, float]:
    """Ratio of totals and its 95 % bootstrap interval, resampling flights."""
    r = float(num.sum() / den.sum())
    if len(num) < 2:
        return r, r, r
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(num), (n_boot, len(num)))
    b = num[idx].sum(axis=1) / den[idx].sum(axis=1)
    lo, hi = np.percentile(b, [2.5, 97.5])
    return r, float(lo), float(hi)


def _strata(rows: list[dict], key: str, bins) -> list[dict]:
    out = []
    for lo, hi, label in bins:
        sel = [r for r in rows if lo <= r[key] < hi + (1 if key == "period" else 0)]
        if not sel:
            continue
        igz = sum(r["igz"] for r in sel)
        out.append(dict(label=label, flights=len(sel), igc_vs_igz=sum(r["igc"] for r in sel) / igz,
                        baseline_vs_igz=sum(r["baseline"] for r in sel) / igz,
                        median_bytes_per_hour=float(np.median([r["bytes_per_hour"] for r in sel]))))
    return out


def _convergence(rows: list[dict], seed: int = 0) -> list[dict]:
    """IGC/IGZ ratio of totals over the first ``n`` flights of a random order: flat means ``n`` is enough."""
    order = np.random.default_rng(seed).permutation(len(rows))
    igc = np.cumsum([rows[i]["igc"] for i in order], dtype=float)
    igz = np.cumsum([rows[i]["igz"] for i in order], dtype=float)
    steps = [n for n in (10, 20, 50, 100, 200, 300, 500, 750, 1000, 2000, 5000) if n < len(rows)] + [len(rows)]
    return [dict(flights=n, igc_vs_igz=float(igc[n - 1] / igz[n - 1])) for n in steps]


# --------------------------------------------------------------------------- benchmark


def run_benchmark(inputs: list[str | Path], out_dir: str | Path, params: Params | None = None,
                 jobs: int | None = None, xz: bool = True, progress=None) -> dict:
    """Measure every IGC file of ``inputs`` (files or directories); write ``flights.csv``,
    ``summary.json``, ``summary.md`` and ``corpus.igzpack`` into ``out_dir``. Returns the summary."""
    par = params or Params()
    paths: list[Path] = []
    for item in inputs:
        p = Path(item)
        paths += sorted(q for q in p.rglob("*") if q.suffix.lower() == ".igc") if p.is_dir() else [p]
    if not paths:
        raise ValueError("no IGC file to measure")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    work = [(str(p), (par.eps_xt, par.eps_at, par.eps_v)) for p in paths]
    jobs = jobs or os.cpu_count() or 1
    results = []
    if jobs > 1 and len(work) > 1:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            it = pool.map(measure_flight, work, chunksize=max(1, len(work) // (jobs * 8)))
            for k, r in enumerate(it, 1):
                results.append(r)
                if progress:
                    progress(k, len(work), r)
    else:
        for k, w in enumerate(work, 1):
            results.append(measure_flight(w))
            if progress:
                progress(k, len(work), results[-1])

    failed = [dict(file=r["file"], error=r["error"]) for r in results if "error" in r]
    kept = [(p, r) for p, r in zip(paths, results) if "error" not in r]
    if not kept:
        raise ValueError("no IGC file could be processed")
    ok_paths = [p for p, _ in kept]
    rows = [r for _, r in kept]
    igz_blobs = [r.pop("_igz") for r in rows]
    base_raw = [r.pop("_base") for r in rows]

    with open(out / "flights.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    tot = {c: int(sum(r[c] for r in rows)) for c in SIZE_COLS}
    names, seen = [], set()
    for p in ok_paths:  # archive names must be unique
        n, k = p.stem, 1
        while n in seen:
            k += 1
            n = f"{p.stem}-{k}"
        seen.add(n)
        names.append(n)
    pack_path = out / "corpus.igzpack"
    write_pack(pack_path, list(zip(names, igz_blobs)))

    # IGCZ refuses flights across midnight: its total is only comparable when it took every flight.
    igcz_refused = sum(1 for r in rows if r["igcz"] == 0)

    # (key, label, lossless, random access, bytes)
    variants = [
        ("igc", "IGC files", True, True, tot["igc"]),
        ("igc_b", "IGC, B records only", True, True, tot["igc_b"]),
        ("igc_zstd", f"IGC, zstd -{LEVEL} per file", True, True, tot["igc_zstd"]),
        ("igc_xz", "IGC, xz -9 per file", True, True, tot["igc_xz"]),
        ("igc_dict", f"IGC, zstd -{LEVEL} per file + shared dictionary", True, True, dict_zstd(ok_paths)),
        ("igc_tar_zstd", f"IGC, solid tar + zstd -{LEVEL} --long=27", True, False, solid_tar_zstd(ok_paths)),
        ("igc_tar_xz", "IGC, solid tar + xz -9e", True, False, solid_tar_xz(ok_paths) if xz else None),
        ("baseline", "fixes only, deltas + zstd per flight (baseline)", True, True, tot["baseline"]),
        ("baseline_solid", "fixes only, deltas, solid zstd --long", True, False,
         len(_zstd_long().compress(b"".join(base_raw)))),
        ("igcz", "IGCZ files", True, True, tot["igcz"] if not igcz_refused else None),
        ("igz", "IGZ files", False, True, tot["igz"]),
        ("igzpack", ".igzpack (shared dictionary)", False, True, pack_path.stat().st_size),
        ("igzpack_xz", ".igzpack + xz -9e", False, False,
         len(lzma.compress(pack_path.read_bytes(), preset=9 | lzma.PRESET_EXTREME))),
    ]
    size = {k: b for k, _, _, _, b in variants if b}
    refs = dict(a="igc", b="igc_tar_xz" if "igc_tar_xz" in size else "igc_tar_zstd")
    variants = [dict(key=k, label=lab, lossless=ll, random_access=ra, bytes=int(b),
                     ref_a_ratio=size[refs["a"]] / b, ref_b_ratio=size[refs["b"]] / b)
                for k, lab, ll, ra, b in variants if b]

    col = {c: np.array([r[c] for r in rows], dtype=float) for c in SIZE_COLS}
    ci = {f"{a}_vs_{b}": dict(zip(("ratio", "lo", "hi"), _ratio_ci(col[a], col[b])))
          for a, b in (("igc", "igz"), ("igc_b", "igz"), ("igc_zstd", "igz"), ("igc_xz", "igz"),
                       ("baseline", "igz"), ("igc", "baseline"))}

    summary = dict(
        flights=len(rows), failed=failed, igcz_refused=igcz_refused, hours=round(sum(r["hours"] for r in rows), 1),
        tolerances=dict(eps_xt=par.eps_xt, eps_at=par.eps_at, eps_v=par.eps_v),
        violations=int(sum(r["violations"] for r in rows)),
        median_bytes_per_hour=float(np.median([r["bytes_per_hour"] for r in rows])),
        median_S=float(np.median([r["S"] for r in rows])),
        raw_share=float(sum(r["raw_share"] * r["fixes"] for r in rows) / max(sum(r["fixes"] for r in rows), 1)),
        refs=refs, variants=variants, ci95=ci,
        by_period=_strata(rows, "period", PERIOD_BINS), by_duration=_strata(rows, "hours", DURATION_BINS),
        convergence=_convergence(rows))
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    (out / "summary.md").write_text(format_summary(summary), encoding="utf-8")
    return summary


def _size(n: float) -> str:
    for unit in ("B", "kB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1000
    return ""


def format_summary(s: dict) -> str:
    t = s["tolerances"]
    out = [
        "# IGZ storage benchmark", "",
        f"{s['flights']} flights, {s['hours']} h, {len(s['failed'])} unreadable files; tolerances "
        f"{t['eps_xt']} / {t['eps_at']} / {t['eps_v']} m; {s['violations']} guarantee violations; "
        f"median {s['median_bytes_per_hour']:.0f} bytes per flight hour, median S {s['median_S']:.3f}, "
        f"{100 * s['raw_share']:.1f} % of fixes in RAW."
        + (f" IGCZ refused {s['igcz_refused']} flights (midnight rollover): its row is left out."
           if s.get("igcz_refused") else ""), "",
        "| Variant | Lossless | Random access | Size | refA / variant | refB / variant |",
        "|---|---|---|---|---|---|"]
    tag = {s["refs"]["a"]: " (refA)", s["refs"]["b"]: " (refB)"}
    for v in s["variants"]:
        out.append(f"| {v['label']}{tag.get(v['key'], '')} | {'yes' if v['lossless'] else 'no'} "
                   f"| {'yes' if v['random_access'] else 'no'} | {_size(v['bytes'])} "
                   f"| × {v['ref_a_ratio']:.1f} | × {v['ref_b_ratio']:.2f} |")
    out += ["", "95 % bootstrap intervals over flights (ratio of totals):", ""]
    for k, c in s["ci95"].items():
        a, b = k.split("_vs_")
        out.append(f"- {a} / {b}: × {c['ratio']:.2f} [{c['lo']:.2f} – {c['hi']:.2f}]")
    for title, key in (("sampling period", "by_period"), ("flight duration", "by_duration")):
        out += ["", f"| By {title} | Flights | IGC / IGZ | Baseline / IGZ | Median bytes per hour |", "|---|---|---|---|---|"]
        for r in s[key]:
            out.append(f"| {r['label']} | {r['flights']} | × {r['igc_vs_igz']:.0f} | × {r['baseline_vs_igz']:.2f} "
                       f"| {r['median_bytes_per_hour']:.0f} |")
    out += ["", "Convergence of IGC / IGZ with the number of flights (random order): "
            + ", ".join(f"{c['flights']}: × {c['igc_vs_igz']:.0f}" for c in s["convergence"]) + "."]
    if s["failed"]:
        out += ["", "Unreadable files:", ""] + [f"- {f['file']}: {f['error']}" for f in s["failed"]]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- command line


def cmd_sweep(a):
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


def cmd_corpus(a):
    def progress(k, n, r):
        if "error" in r:
            print(f"[{k}/{n}] {r['file']}: {r['error']}", file=sys.stderr, flush=True)
        elif not a.quiet:
            print(f"[{k}/{n}] {r['file'][:40]:40s} {r['igc']:9d} -> {r['igz']:6d} B  x{r['igc'] / r['igz']:4.0f}  "
                  f"viol {r['violations']}", flush=True)

    try:
        par = Params(eps_xt=a.eps_xt, eps_at=a.eps_at, eps_v=a.eps_v)
        s = run_benchmark(a.inputs, a.out_dir, par, jobs=a.jobs, xz=not a.no_xz, progress=progress)
    except ValueError as exc:
        raise SystemExit(f"error: {exc}")
    print()
    print(format_summary(s))
    print(f"written: {Path(a.out_dir) / 'summary.md'}, summary.json, flights.csv, corpus.igzpack")


def build_parser() -> argparse.ArgumentParser:
    from .cli import _tol_args

    ap = argparse.ArgumentParser(prog="igz-bench", description="IGZ benchmarks: rate-distortion sweep, corpus storage.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("sweep", help="size and metrics per flight, sweeping the tolerances")
    p.add_argument("inputs", nargs="+", help=".igc files")
    _tol_args(p)
    p.add_argument("--sweep", default="1", help="tolerance multipliers, e.g. 0.5,1,2,4")
    p.add_argument("--csv", help="write the per-flight table")
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("corpus", help="storage over a corpus: IGZ vs IGC vs lossless packs")
    p.add_argument("inputs", nargs="+", help=".igc files or directories (searched recursively)")
    p.add_argument("-o", "--out-dir", required=True, help="output directory (CSV, summary, archive)")
    _tol_args(p)
    p.add_argument("-j", "--jobs", type=int, help="worker processes (default: all cores)")
    p.add_argument("--no-xz", action="store_true", help="skip the solid tar + xz -9e variant (slow)")
    p.add_argument("-q", "--quiet", action="store_true", help="no per-flight line")
    p.set_defaults(func=cmd_corpus)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    a.func(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
