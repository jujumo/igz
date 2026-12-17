"""Storage benchmark on synthetic tracks."""

import csv
import json

import pytest
from synth import basic_flight

from flightcompact.benchmark import main, run_benchmark
from flightcompact.igc import write_igc
from flightcompact.lossy.pack import PackReader


def _corpus(tmp_path, n):
    d = tmp_path / "corpus"
    d.mkdir()
    for k in range(n):
        (d / f"f{k:02d}.igc").write_text(write_igc(basic_flight(noise=1.0, seed=k, radius=25.0 + k)))
    return d


def test_benchmark_outputs(tmp_path):
    d = _corpus(tmp_path, 9)
    (d / "broken.igc").write_text("not an IGC file\n")
    out = tmp_path / "out"
    s = run_benchmark([d], out, jobs=1)
    assert s["flights"] == 9 and [f["file"] for f in s["failed"]] == ["broken.igc"]
    assert s["violations"] == 0

    rows = list(csv.DictReader(open(out / "flights.csv")))
    assert len(rows) == 9 and "_igz" not in rows[0]
    v = {x["key"]: x for x in s["variants"]}
    for key in ("igc", "igc_b", "igc_zstd", "igc_xz", "baseline", "igcz", "igz"):
        assert v[key]["bytes"] == sum(int(r[key]) for r in rows)
    assert v["igcz"]["lossless"] and s["igcz_refused"] == 0
    assert v["igz"]["bytes"] < v["baseline"]["bytes"] < v["igc_tar_xz"]["bytes"] < v["igc"]["bytes"]
    assert v["igc_b"]["bytes"] <= v["igc"]["bytes"]
    assert v["igzpack"]["bytes"] == (out / "corpus.igzpack").stat().st_size
    assert len(PackReader(out / "corpus.igzpack")) == 9
    assert s["refs"] == dict(a="igc", b="igc_tar_xz") and v["igc_tar_xz"]["ref_b_ratio"] == 1
    assert v["igzpack_xz"]["bytes"] > 0 and v["igc"]["ref_a_ratio"] == 1

    c = s["ci95"]["igc_vs_igz"]
    assert c["lo"] <= c["ratio"] <= c["hi"]
    assert s["convergence"][-1]["flights"] == 9
    assert json.loads((out / "summary.json").read_text())["flights"] == 9
    assert "| IGZ files |" in (out / "summary.md").read_text()


def test_benchmark_small_corpus_and_options(tmp_path):
    d = _corpus(tmp_path, 3)
    s = run_benchmark(sorted(d.glob("*.igc")), tmp_path / "out", jobs=2, xz=False)
    keys = {x["key"] for x in s["variants"]}
    assert "igc_dict" not in keys and "igc_tar_xz" not in keys  # too few flights for a dictionary
    assert s["refs"]["b"] == "igc_tar_zstd"
    assert s["flights"] == 3


def test_benchmark_cli(tmp_path, capsys):
    d = _corpus(tmp_path, 2)
    assert main(["corpus", str(d), "-o", str(tmp_path / "out"), "-j", "1", "-q"]) == 0
    assert "IGZ storage benchmark" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["corpus", str(tmp_path / "out"), "-o", str(tmp_path / "out2")])


def test_sweep_cli(tmp_path, capsys):
    d = _corpus(tmp_path, 2)
    assert main(["sweep", *map(str, sorted(d.glob("*.igc"))), "--sweep", "1,2", "--csv", str(tmp_path / "b.csv")]) == 0
    rows = list(csv.DictReader(open(tmp_path / "b.csv")))
    assert len(rows) == 4 and all(int(r["violations"]) == 0 for r in rows)
    assert "factor" in capsys.readouterr().out
