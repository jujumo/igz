"""Corpus fetcher (``scripts/fetch_corpus.py``) against a canned site: no network access."""

import csv
import importlib.util
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "fetch_corpus", Path(__file__).parent.parent.parent / "scripts" / "fetch_corpus.py")
fc = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = fc  # dataclasses look the module up
_spec.loader.exec_module(fc)

IGC = b"AXXX\nHFDTE010925\nB1200004500000N00600000EA0100001000\n"


class FakeSession:
    def __init__(self, refuse=False):
        self.urls, self.refuse = [], refuse

    def get(self, url):
        self.urls.append(url)
        if url.endswith(".igc"):
            if self.refuse:
                raise fc.Refused(f"HTTP 403 on {url}")
            return IGC
        if "/cfd/liste/vol/" in url:
            fid = url.rsplit("/", 1)[1]
            if fid.endswith("7"):  # some flights have no track
                return b"<html>no track</html>"
            return f'<a href="/sites/parapente.ffvl.fr/files/igcfiles/2025-09-01-igcfile-1-{fid}.igc">t</a>'.encode()
        page = int(url.split("page=")[1]) if "page=" in url else 0
        rows = "".join(f'<a href="https://parapente.ffvl.fr/cfd/liste/vol/{page * 100 + k}">v</a>' for k in range(100))
        return (rows + '<li class="pager-last"><a href="/cfd/liste/2025?page=4">last</a></li>').encode()

    def text(self, url):
        return self.get(url).decode()


def test_fetch_and_resume(tmp_path):
    p = fc.PROVIDERS["ffvl"]
    assert fc.fetch(p, tmp_path, 12, ["2025"], 0, 0, session=FakeSession()) == 12
    rows = list(csv.DictReader(open(tmp_path / "ffvl" / "manifest.csv")))
    assert len(rows) == 12 and len({r["flight_id"] for r in rows}) == 12
    assert all((tmp_path / "ffvl" / r["file"]).read_bytes() == IGC for r in rows)
    assert not any(r["flight_id"].endswith("7") for r in rows)

    assert fc.fetch(p, tmp_path, 5, ["2025"], 0, 0, session=FakeSession()) == 5  # resume: 5 more, no duplicate
    rows = list(csv.DictReader(open(tmp_path / "ffvl" / "manifest.csv")))
    assert len(rows) == 17 and len({r["flight_id"] for r in rows}) == 17


def test_dry_run_and_refusal(tmp_path):
    p = fc.PROVIDERS["ffvl"]
    s = FakeSession()
    assert fc.fetch(p, tmp_path, 4, ["2025"], 0, 0, dry_run=True, session=s) == 4
    assert not (tmp_path / "ffvl").exists() and not any(u.endswith(".igc") or "/vol/" in u for u in s.urls)
    with pytest.raises(fc.Refused):
        fc.fetch(p, tmp_path, 4, ["2025"], 0, 0, session=FakeSession(refuse=True))


def test_delay_floor():
    assert fc.Session(max(0.0, fc.PROVIDERS["ffvl"].min_delay)).delay >= 10
