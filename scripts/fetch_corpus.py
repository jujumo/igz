#!/usr/bin/env python3
"""Fetches a random sample of IGC tracks from flight databases into ``data/corpus/<provider>/``.

Only for sites whose operator has agreed to it. Requests are sequential and spaced by the provider's
crawl delay; the run stops at the first refusal (HTTP 401, 403, 429). Runs can be resumed: flights
already in ``manifest.csv`` are skipped. Standard library only, Linux and Windows.

    python scripts/fetch_corpus.py ffvl --count 10 --seasons 2024,2025
    python scripts/fetch_corpus.py ffvl --count 10 --dry-run        # lists the flights, no IGC download

A new provider is a subclass of ``Provider`` registered in ``PROVIDERS``.
"""

from __future__ import annotations

import argparse
import csv
import math
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

USER_AGENT = "igc-research-client"
MANIFEST_FIELDS = ("provider", "flight_id", "season", "page_url", "igc_url", "file", "bytes")


class Refused(RuntimeError):
    """The site refused a request: stop, do not insist."""


class Session:
    """Sequential HTTP client with a minimum delay between requests."""

    def __init__(self, delay: float, timeout: float = 60.0):
        self.delay, self.timeout, self._last, self.requests = delay, timeout, 0.0, 0

    def get(self, url: str) -> bytes:
        for attempt in range(3):
            wait = self._last + self.delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.requests += 1
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403, 429):
                    raise Refused(f"HTTP {exc.code} on {url}") from exc
                if exc.code < 500 or attempt == 2:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == 2:
                    raise
            time.sleep(self.delay * (attempt + 1))  # server error or network hiccup: back off
        raise AssertionError("unreachable")

    def text(self, url: str) -> str:
        return self.get(url).decode("utf-8", errors="replace")


@dataclass(frozen=True)
class FlightRef:
    flight_id: str
    season: str
    page_url: str


class Provider:
    """A flight database. Subclasses list flights at random and resolve the IGC URL of one flight."""

    name = ""
    min_delay = 10.0  # seconds between requests; never go below what the site asks for
    default_seasons: tuple[str, ...] = ()

    def sample(self, session: Session, seasons: list[str], count: int, rng: random.Random) -> Iterator[FlightRef]:
        """Yield about ``count`` distinct flights drawn at random over ``seasons``."""
        raise NotImplementedError

    def igc_url(self, session: Session, ref: FlightRef) -> str | None:
        """URL of the IGC file of ``ref``, or None when the flight has no downloadable track."""
        raise NotImplementedError


class Ffvl(Provider):
    """Coupe Fédérale de Distance (FFVL). ``robots.txt`` asks for 10 s between requests.

    A season lists its flights by date, 100 per page: drawing pages at random spreads the sample over
    the season, and a few flights are drawn from each page.
    """

    name = "ffvl"
    min_delay = 10.0
    default_seasons = ("2023", "2024", "2025")
    base = "https://parapente.ffvl.fr"
    per_page = 10  # flights drawn from each listing page

    def sample(self, session, seasons, count, rng):
        per_season = math.ceil(count / len(seasons))
        for season in seasons:
            first = session.text(f"{self.base}/cfd/liste/{season}")
            pages = [int(n) for n in re.findall(r"/cfd/liste/%s\?page=(\d+)" % re.escape(season), first)]
            n_pages = max(pages, default=0) + 1
            order = rng.sample(range(n_pages), n_pages)
            got = 0
            for page in order:
                if got >= per_season:
                    break
                html = first if page == 0 else session.text(f"{self.base}/cfd/liste/{season}?page={page}")
                ids = sorted(set(re.findall(r"/cfd/liste/vol/(\d+)", html)))
                for fid in rng.sample(ids, min(self.per_page, per_season - got, len(ids))):
                    got += 1
                    yield FlightRef(fid, season, f"{self.base}/cfd/liste/vol/{fid}")

    def igc_url(self, session, ref):
        html = session.text(ref.page_url)
        m = re.search(r'href="([^"]*/files/igcfiles/[^"]+\.igc)"', html, re.I)
        return urllib.parse.urljoin(self.base, m.group(1)) if m else None


PROVIDERS: dict[str, Provider] = {p.name: p for p in (Ffvl(),)}


# --------------------------------------------------------------------------- driver


def _manifest(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def fetch(provider: Provider, out: Path, count: int, seasons: list[str], seed: int, delay: float,
          dry_run: bool = False, session: Session | None = None) -> int:
    """Download up to ``count`` new flights; returns the number written."""
    session = session or Session(max(delay, provider.min_delay))
    dest = out / provider.name
    manifest = dest / "manifest.csv"
    done = {r["flight_id"] for r in _manifest(manifest)}
    rng = random.Random(seed + len(done))  # a resumed run draws other pages
    written = 0
    if not dry_run:
        dest.mkdir(parents=True, exist_ok=True)
    new_file = not manifest.exists()
    fh = None if dry_run else open(manifest, "a", newline="", encoding="utf-8")
    try:
        w = None
        if fh:
            w = csv.DictWriter(fh, fieldnames=MANIFEST_FIELDS)
            if new_file:
                w.writeheader()
        # ask for a few more than needed: some flights have no track or are already there
        for ref in provider.sample(session, seasons, count + max(5, count // 10), rng):
            if written >= count:
                break
            if ref.flight_id in done:
                continue
            done.add(ref.flight_id)
            if dry_run:
                written += 1
                print(f"[{written}/{count}] {ref.page_url}")
                continue
            url = provider.igc_url(session, ref)
            if not url:
                print(f"no track: {ref.page_url}", file=sys.stderr)
                continue
            data = session.get(url)
            if b"\nB" not in data[:200000] and not data.startswith(b"B"):
                print(f"not an IGC file: {url}", file=sys.stderr)
                continue
            name = f"{provider.name}-{ref.season}-{ref.flight_id}.igc"
            (dest / name).write_bytes(data)
            w.writerow(dict(provider=provider.name, flight_id=ref.flight_id, season=ref.season,
                            page_url=ref.page_url, igc_url=url, file=name, bytes=len(data)))
            fh.flush()
            written += 1
            print(f"[{written}/{count}] {name} {len(data)} bytes", flush=True)
    finally:
        if fh:
            fh.close()
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("provider", choices=sorted(PROVIDERS))
    ap.add_argument("--count", type=int, default=10, help="flights to download (default %(default)s)")
    ap.add_argument("--seasons", help="comma-separated seasons (default: the provider's)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--delay", type=float, default=0.0,
                    help="seconds between requests; raised to the provider's minimum")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "data" / "corpus"))
    ap.add_argument("--dry-run", action="store_true", help="list the drawn flights, download no track")
    a = ap.parse_args(argv)
    provider = PROVIDERS[a.provider]
    seasons = a.seasons.split(",") if a.seasons else list(provider.default_seasons)
    try:
        n = fetch(provider, Path(a.out), a.count, seasons, a.seed, a.delay, a.dry_run)
    except Refused as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return 2
    print(f"{n} flights {'listed' if a.dry_run else 'written'} ({Path(a.out) / provider.name})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
