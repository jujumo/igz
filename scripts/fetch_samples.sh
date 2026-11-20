#!/usr/bin/env bash
# Fetches the sample tracks (not in git) into data/samples/.
# Sources: test files of two public repositories.
#   mmomtchev/igc-xc-score (LGPL-3.0)  — 32 paragliding flights
#   marcin-osowski/igc_lib (MIT)       — 6 tracks, including 2 sailplane tracks and 3 edge cases
set -euo pipefail
dest="$(cd "$(dirname "$0")/.." && pwd)/data/samples"

fetch() {  # fetch <subfolder> <base url> <names...>
  local dir="$dest/$1" base="$2"; shift 2
  mkdir -p "$dir"
  for name in "$@"; do
    [ -s "$dir/$name.igc" ] || curl -sfL -o "$dir/$name.igc" "$base/$name.igc" || echo "failed: $name" >&2
  done
}

fetch igc-xc-score https://raw.githubusercontent.com/mmomtchev/igc-xc-score/main/test \
  AshleyS-2022-07-16 ChuS-2022-08-13 MurphyJ-2022-03-26 SwansonlowD-2022-07-16 bigflat \
  curvature-of-earth-triangle d3p-anti-cache d3p discontinuity dup-fixes fai flat-ffvl-26.37 \
  flat-xcontest-100.59 flat-xcontest-106.82 flat-xcontest-8.01 freeflight-xcontest-465.33 \
  freeflight-xcontest-66.46 hiking-up-2 hiking-up line lunch-break marcourt \
  opentri-xcontest-428.31 out-and-return-record record_de_france tri trifai-xcontest-189.65 \
  trifai-xcontest-307.57 trifai-xcontest-362.70 trifai-xcontest-452.21 vincentys zigzag

fetch igc_lib https://raw.githubusercontent.com/marcin-osowski/igc_lib/master/testfiles \
  flight_with_middle_landing napret new_date_format new_zealand no_time_increment olsztyn

echo "$(find "$dest" -name '*.igc' | wc -l) tracks in $dest"
