# FORMAT — IGZ, lossy compact representation of paragliding flights

For the lossless companion format (IGCZ), see [FORMAT_IGCZ.md](FORMAT_IGCZ.md); overview in [../FORMAT.md](../FORMAT.md).

Document version: v0 (before implementation). Numeric values marked *(to be calibrated)* are starting
points, to be tuned on real tracks before freezing v1.

## 1. Purpose

A flight recorded as IGC is a sequence of GPS points, typically one per second. This document defines:

1. a **flight model** made of legs (segments and spirals);
2. the **guarantees** the encoder must honour (bounded, configurable loss);
3. a **per-flight binary format**, **IGZ** ("IGC zip", extension `.igz`), and a **corpus archive** (`.igzpack`);
4. the **reconstruction** back to IGC and the **similarity metrics** that measure the loss.

The format is **lossy with bounded error**. It is not meant to replace IGC as proof of flight: the
signature (`G`) is lost and a reconstructed IGC cannot be validated.

### 1.1 What an IGC file contains

| Record | Content | Fate in the compact format |
|---|---|---|
| `A` | logger identifier | optional metadata |
| `H` | date, pilot, glider, datum… | date and time kept (header); pilot name and glider model kept (metadata); logger, site, glider class optional |
| `I` | declares the extensions of `B` fixes | read to decode extensions, not kept |
| `B` | a fix: UTC time (1 s), latitude and longitude (0.001′ ≈ 1.85 m), validity `A`/`V`, pressure altitude and GNSS altitude (1 m) | modelled as legs |
| `G` | signature | lost |
| others (`C`, `E`, `K`, `L`, `F`) | task, events, comments | ignored |

A standard `B` fix **carries no velocity vector**. Some loggers add extensions declared by the `I`
record (`GSP` ground speed, `TRT` true track, `TAS`, `VAR`, `FXA` accuracy), but they are not required
here: speed, heading and vario are derived from positions by finite differences.

Observed on the 38 sample tracks (`scripts/fetch_samples.sh`):

- `GSP` (ground speed) is present in only 5 tracks, `TRT` (track) in 4: unusable as a general source;
- `LAD`/`LOD` (extra latitude and longitude decimals, XCTrack logger) are present in 14 tracks: the
  parser must read them, the actual resolution is then finer than 1.85 m;
- pressure altitude is missing (zero throughout) in 6 tracks; GNSS altitude is always present, apart
  from a few invalid (`V`) fixes;
- the sampling period is 1 s in 33 tracks, otherwise 3, 5 or 8 s; one track has duplicate fixes (same second).

### 1.2 Vocabulary

- **Fix**: a timestamped GPS point of the original track.
- **Leg**: a portion of flight described by a constant-velocity displacement, a number of turns and
  measured performance figures. It is the only building block of the model. A leg is either a segment
  or a spiral.
- **Segment**: a leg with zero turns (straight flight). The leg describes the path of the glider.
- **Spiral**: a leg with a non-zero number of turns (thermalling). The leg describes the **axis** of the
  spiral (its drifting centre), not the path of the glider.
- **Deviation**: distance from the glider to the ideal leg — lateral distance to the line for a
  segment, distance to the centre for a spiral. Each leg carries the **mean** and the **standard
  deviation** of its deviation. For a spiral, the mean deviation **is the radius**.
- **Node**: a point `(x, y, z, t)` at the boundary between two legs.
- **Ballistic glide / active-air glide**: flying in inactive / active air. This distinction is **not
  stored**: it can be read from the leg's performance figures (speed and vertical-speed ranges, deviation).

## 2. Frame, units, quantisation

- **Time**: whole seconds since `t0` (UTC time of the first encoded fix).
- **Horizontal position**: whole metres in a **local stereographic** projection: the fixes are
  projected onto the plane tangent at the origin `(lat0, lon0)` (first encoded fix), from the antipode
  of the origin, on a sphere of radius `R0`, the Gaussian radius of curvature of WGS84 at `lat0`
  (`a = 6 378 137 m`, `e² = 0.006 694 379 990 14`):

  ```
  R0 = a · sqrt(1 − e²) / (1 − e² · sin²(lat0))
  k  = 2 / (1 + sin(lat0)·sin(lat) + cos(lat0)·cos(lat)·cos(lon − lon0))
  x  = R0 · k · cos(lat) · sin(lon − lon0)                                  (eastward)
  y  = R0 · k · (cos(lat0)·sin(lat) − sin(lat0)·cos(lat)·cos(lon − lon0))   (northward)
  ```

  Inverse, with `ρ = sqrt(x² + y²)` and `c = 2·atan(ρ / 2R0)` (`ρ = 0` gives the origin):

  ```
  lat = asin(cos(c)·sin(lat0) + y·sin(c)·cos(lat0) / ρ)
  lon = lon0 + atan2(x·sin(c), ρ·cos(lat0)·cos(c) − y·sin(lat0)·sin(c))
  ```

  ![IGC and compact frames](frames.svg)

  The projection is exactly invertible and conformal: a circle stays a circle. The local scale is
  `k = 1 + ρ²/4R0²`, the same in every direction: 0.006 % off at 100 km from the origin, 0.06 % at
  300 km. Treating the geodetic latitude as a spherical one adds an anisotropy of at most ± 0.2 %.
  Both are far below GPS speed noise, so the plane is used as Euclidean: distances, speeds and the
  tolerances of § 5 are plain projected metres, with no correction.
- **Altitude**: whole metres. A single altitude is modelled, the **reference altitude**: GNSS by
  default, pressure altitude if GNSS is missing or invalid. The other altitude is reconstructed with an
  offset that is affine in time (§ 6.2).
- **Angles**: mathematical angle, zero towards east, counter-clockwise seen from above.

The 1 m / 1 s resolution is of the same order as IGC's and far below GPS noise.

## 3. Flight model

A flight is a header followed by a sequence of elements that are contiguous in time. The current state
is the integer node `(t, x, y, z)`; each element starts from the current state and advances it.
A flight with no element is the origin node alone: a track of a single fix, stored exactly by the
header.

**Closed-loop encoding**: the encoder fits each leg starting from the *reconstructed* (quantised) state
of the previous one, and always measures errors against the original track in absolute coordinates.
Quantisation errors therefore do not accumulate along the flight.

### 3.1 The leg

A leg joins the previous node `A` to node `B` and carries:

| Quantity | Meaning |
|---|---|
| `dt` | duration |
| `dx, dy` | horizontal displacement ⇒ ground velocity of the leg `(dx, dy)/dt` |
| `dz` | altitude gain ⇒ vertical speed `Vz = dz/dt` |
| `turns` | signed number of turns (positive = left turn, counter-clockwise); 0 = segment, otherwise spiral |
| performance | `v_min`, `v_max`, `vz_min`, `vz_max`, `dev_mean`, `dev_std` (§ 5.3) |

The model point is linearly interpolated in time:

```
u = (t − t_a) / dt          p̂(t) = A_xy + u · (dx, dy)          ẑ(t) = z_a + u · dz
```

**Segment (`turns = 0`)**: `p̂(t)` is the position of the glider.

**Spiral (`turns ≠ 0`)**: `p̂(t)` is the **centre** of the spiral. `(dx, dy)/dt` is therefore the
**drift** (a wind estimate) and `dz/dt` the **climb rate**. The position of the glider around the centre
is not modelled. The **radius** is not a separate parameter: it is the mean deviation of the glider from
the leg (`dev_mean`), and `dev_std` measures how irregular the centring is.
It can be cross-checked against `v · dt / (2π · |turns|)`, `v` being the mean speed of the glider.

A spiral and a segment therefore differ only by `turns`.

### 3.2 The link

When entering a spiral, the glider is on the circle, one radius away from the centre. A leg of **zero
duration** (`dt = 0`) moves the state from the glider's position to the centre of the spiral; another
one moves it back from the centre to the exit position. A link carries only `(dx, dy)`.

```
… segment → [link glider→centre] → spiral → spiral → [link centre→glider] → segment …
```

### 3.3 Element types

| Code | Type | Content |
|---|---|---|
| 0 | `GROUND` | stationary for `dt` |
| 1 | `PATH` | sequence of `n` legs (segments, spirals, links) |
| 2 | `RAW` | delta-coded fixes (fallback) |
| 3 | `GAP` | recording gap |

- `RAW`: quantised fixes, coded as second-order deltas. Used when the model cannot honour the guarantees
  (wing-overs, steep spirals, GPS glitches) or would cost more bytes than the raw fixes.
- `GAP`: a hole in the original recording (longer than `GAP_MIN`). Carries the state jump
  `(dt, dx, dy, dz)`; no fix is reconstructed inside the gap.
- `GROUND`: by default the ground time before take-off and after landing is **trimmed**; `GROUND` is
  only used for intermediate landings.

### 3.4 Worked example

A basic six-minute flight: a glide eastward, a thermal climbed in 4¼ left turns while drifting to the
north-east, then a glide to the north. Origin 45°00.000′N 006°00.000′E, 1500 m, 12:00:00 UTC, one fix
per second.

![Example flight as IGC fixes and as compact legs](example_flight.svg)

**IGC version** — 361 `B` records of 37 bytes each, about 13 kB:

```
B1200004500000N00600000EA0148001500      start of the first glide
B1200014500000N00600008EA0147901499
…
B1202004500000N00600916EA0136001380      spiral entry
…
B1203304500040N00601007EA0154001560      spiral exit
…
B1206004500796N00601236EA0138001400      end of the second glide
```

**Compact version** — one `PATH` element holding 3 legs and 2 links:

| # | Kind | `dt` | `dx` | `dy` | `dz` | `turns` | `v` range | `vz` range | `dev_mean` ± `dev_std` | Bytes |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | segment | 120 s | +1200 m | 0 | −120 m | 0 | 9.5–10.5 m/s | −1.3 to −0.7 m/s | 3 ± 2 m | 13 |
| 2 | link | 0 | 0 | +30 m | | | | | | 3 |
| 3 | spiral | 90 s | +90 m | +45 m | +180 m | +4¼ | 7.5–10.5 m/s | +1.2 to +2.8 m/s | 30 ± 4 m | 13 |
| 4 | link | 0 | +30 m | 0 | | | | | | 3 |
| 5 | segment | 150 s | +300 m | +1400 m | −160 m | 0 | 9.0–10.0 m/s | −1.5 to −0.6 m/s | 4 ± 3 m | 15 |

Reading leg 3: the thermal drifts at `(90, 45)/90 s` ≈ 1.1 m/s towards the east-north-east, the climb
rate is `180/90` = +2.0 m/s, and the radius is 30 m. Cross-check: one turn takes `90/4.25` ≈ 21 s, so the
glider flies `2π · 30 / 21` ≈ 8.9 m/s around the circle, inside the measured speed range. Link 2 says
the centre is 30 m north of the entry point (left turn while heading east), link 4 that the glider
leaves the circle 30 m east of the centre, heading north.

Metadata: pilot `A. Pilot` and glider `Ozone Zeno`; date 2026-07-12, `t0` = 12:00:00 UTC.

Size: 49 bytes for the `PATH` element, 33 for the header (element count included), 4 for the CRC — **86 bytes** without metadata
(the two names above add 23), against about
13 kB. This idealised flight is far smoother than a real one; see § 6.5 for realistic expectations.

## 4. Segmentation

Derived quantities (smoothed over `W_s`): ground speed `v`, heading `ψ`, turn rate `ψ̇`, vertical speed `Vz`.

| Parameter | Role | Initial value *(to be calibrated)* |
|---|---|---|
| `W_s` | smoothing window for derivatives | 5 s |
| `V_OUT`, `VZ_OUT` | outlier rejection (implied speed) | 40 m/s, 25 m/s |
| `GAP_MIN` | recording gap | 3 sampling periods, at least 10 s |
| `V_TAKEOFF`, `T_TAKEOFF` | take-off / landing: ground speed held for a duration | 3 m/s, 10 s |
| `TR_IN` | spiral entry: `|ψ̇|` of constant sign | ≥ 12 °/s |
| `TR_OUT`, `T_OUT` | spiral exit: `|ψ̇|` below the threshold for a duration | < 6 °/s, 5 s |
| `TURNS_MIN` | minimum cumulative heading change to accept a spiral | 1.5 turns |

Algorithm:

1. Cleaning: `V` and outlier fixes dropped, gaps located, take-off and landing detected.
2. Spirals: intervals where the turn rate keeps its sign above `TR_IN` (hysteresis `TR_OUT`/`T_OUT`),
   accepted if the cumulative heading change exceeds `TURNS_MIN`.
3. Segments (everything else): polyline fitted to the fixes.
4. Spirals: polyline fitted to the **sliding centre** (§ 5.2), enclosed by two links.
5. `RAW` fallback wherever the guarantees cannot be met.

The only segmentation decision is thus "turning / not turning". It does not affect the validity of the
guarantees, only compactness.

## 5. Guarantees and performance figures

Tolerances are chosen at encoding time and **written in the header**. A conforming `.igz` file satisfies
the inequalities below for every valid fix of the original track (after cleaning).

| Tolerance | Applies to | Default *(to be calibrated)* |
|---|---|---|
| `eps_xt` | cross-track deviation from the leg | 25 m |
| `eps_at` | time-synchronised along-track deviation | 50 m |
| `eps_v` | altitude | 10 m |

### 5.1 Segment (`turns = 0`)

For each fix `i` of segment `[A, B]`, at position `p_i` and time `t_i`, with `e = (B − A)/|B − A|`:

```
xt_i = distance from p_i to line (AB)              ≤ eps_xt
at_i = | (p_i − p̂(t_i)) · e |                      ≤ eps_at
     | z_i − ẑ(t_i) |                              ≤ eps_v
```

Degenerate segment (`A = B`): `|p_i − A| ≤ eps_xt`. The time-synchronised horizontal error is therefore
bounded by `√(eps_xt² + eps_at²)`. `eps_at` bounds how far ahead or behind the glider is along the leg,
hence the gap between the actual speed and the constant speed of the leg.

### 5.2 Spiral (`turns ≠ 0`)

The same inequalities apply, not to the fixes, but to the **sliding centre** `p̄(t_i)`: the
time-weighted mean of the original positions over **one full turn of heading** centred on the fix, i.e.
over `[t_lo, t_hi]` where the unwrapped heading of the original track equals `H_i − π` and `H_i + π`
(positions and heading linear between fixes, heading made monotonic in the direction of the run).
`p̄(t_i)` is defined only if that window fits inside the run of spirals. Synchronising the window on the
heading rather than on a fixed period removes the oscillation a non-integer number of turns would cause
when the turn rate varies.

```
cross-track and along-track deviation of p̄(t_i) from the leg   ≤ eps_xt, eps_at   (fixes where p̄ is defined)
| z_i − ẑ(t_i) |                                                ≤ eps_v            (all fixes)
| original cumulative heading − 2π · Σ turns |                  ≤ π                (per run of spirals, i.e. ½ turn)
```

The position of each fix is not bounded individually: it is described statistically by `dev_mean` (the
radius) and `dev_std`.

### 5.3 Performance figures per leg

Each leg (links excepted) carries its **measured performance** on the original fixes. Ranges are rounded
conservatively (minimum down, maximum up):

| Field | Definition |
|---|---|
| `v_min`, `v_max` | ground speed of the glider, over window `W_s` |
| `vz_min`, `vz_max` | vertical speed, over window `W_s` |
| `dev_mean`, `dev_std` | deviation from the leg, mean and standard deviation (rounded to nearest): unsigned lateral distance to line `(AB)` for a segment; distance to the model centre `p̂(t_i)` for a spiral, where `dev_mean` is the **radius** |

This is the "speed range + deviation from the ideal leg" formulation: the global tolerances drive the
splitting (and bound the maximum deviation of a segment by `eps_xt`), the performance figures tell what
actually happened within the leg. They show:

- **inactive air (ballistic glide)**: narrow `[v_min, v_max]` and `[vz_min, vz_max]` ranges, small deviation;
- **active air**: wide ranges, positive `vz_max` on a segment, larger deviation;
- **spiral**: `dev_mean` = radius, `dev_std` = centring irregularity, `v` range = effect of the wind around the circle.

### 5.4 Other elements

- `RAW`: exact up to quantisation (0.5 m in projected position and in altitude).
- `GROUND`: `|p_i − P| ≤ eps_xt` and `|z_i − z| ≤ eps_v`.
- `GAP`: no fix, no guarantee.

## 6. Per-flight binary format (`.igz`)

### 6.1 Conventions

- `u8`, `i8`, `u32le`: 1-byte integers (unsigned, signed) and 4-byte integers (little-endian).
- `uv`: unsigned integer in **LEB128** (7 bits per byte, high bit = continuation).
- `sv`: signed integer, **zigzag** encoding then LEB128.
- Every reserved field is 0; a decoder rejects a version or an element type it does not know.

### 6.2 Header

| Field | Type | Description |
|---|---|---|
| `magic` | 4 bytes | `IGZF` |
| `version` | `u8` | 1 |
| `flags` | `u8` | bit 0 `ALT_BARO`: the reference altitude is pressure altitude (otherwise GNSS); bit 1 `ALT2`: second altitude can be reconstructed; bit 2 `TRIMMED`: initial and final ground time trimmed; bit 3 `META`: metadata block present |
| `date` | `uv` | UTC date of the first encoded fix, days since 2000-01-01 |
| `t0` | `uv` | UTC time of the first encoded fix, seconds since 00:00 on `date` |
| `lat0`, `lon0` | `sv`, `sv` | origin, in 1/60000° (IGC unit), north and east positive |
| `z0` | `sv` | initial reference altitude, m |
| `period` | `uv` | nominal sampling period of the source, s |
| `eps_xt`, `eps_at`, `eps_v` | 3 × `uv` | tolerances, m |
| `alt2_off`, `alt2_drift` | `sv`, `sv` | if `ALT2`: `alt2(t) = alt_ref(t) + alt2_off + alt2_drift · (t − t0)/3600`, in m and m/h |
| `src_hash` | 8 bytes | first 8 bytes of the SHA-256 of the source IGC file |
| metadata | | if `META`: `n` (`uv`), then `n` × { `tag` (`u8`), `len` (`uv`), `len` UTF-8 bytes } |
| `n_elements` | `uv` | number of elements |

Metadata tags: 1 = pilot name, 2 = glider model, 3 = logger, 4 = take-off site, 5 = glider class.
Pilot name and glider model are copied from the IGC `HFPLT` and `HFGTY` records (strings as found, UTF-8,
trimmed; empty or placeholder values such as `None` or `not set` are omitted). An encoder option omits the
pilot name for anonymised corpora. A decoder ignores unknown tags.

**Date and time.** `date` and `t0` give the absolute UTC start of the encoded flight; every later instant
is `t0` plus the accumulated durations of the elements, so a flight crossing midnight needs no special
case (the reconstructed IGC wraps `B` times at 24 h, as IGC requires, and keeps `HFDTE` as the date of
the first fix). Trimming the ground time (`TRIMMED`) moves `t0` to the first encoded fix: absolute times
are never altered.

### 6.3 Elements

Each element starts with one byte: bits 0–2 = type (§ 3.3), bits 3–7 reserved.

**`PATH` (1)**: `n` (`uv`, ≥ 1), then `n` legs.

| Field | Type | Description |
|---|---|---|
| `dt` | `uv` | duration, s; **0 = link**, only `dx` and `dy` follow |
| `dx`, `dy` | 2 × `sv` | displacement of the end node relative to the previous node, m |
| `dz` | `sv` | altitude gain, m |
| `turns` | `sv` | signed number of turns, in steps of 1/4 turn; 0 = segment |
| `v_min`, `v_max` | `u8`, `u8` | ground speed, in steps of 0.5 m/s, saturating at 255 |
| `vz_min`, `vz_max` | `i8`, `i8` | vertical speed, in steps of 0.1 m/s, saturating at ±127 |
| `dev_mean`, `dev_std` | `u8`, `u8` | deviation from the leg, mean and standard deviation, m, saturating at 255 |

**`RAW` (2)**

| Field | Type | Description |
|---|---|---|
| `n` | `uv` | number of fixes, ≥ 1 |
| per fix: `dt` | `uv` | time since the previous fix (or since the current state for the first one), s |
| `ddx`, `ddy`, `ddz` | 3 × `sv` | second-order delta `d_i − d_{i−1}`, with `d_i = p_i − p_{i−1}`, `p_0` the current state before the element and `d_0 = 0` |

After a `RAW` element the current state is its last fix.

**`GAP` (3)**: `dt` (`uv`), `dx`, `dy`, `dz` (3 × `sv`). **`GROUND` (0)**: `dt` (`uv`).

### 6.4 End of file

`crc32` (`u32le`): CRC-32 (IEEE polynomial) of all preceding bytes.

### 6.5 Size

A segment or spiral leg costs 11 to 15 bytes (6 of which are performance figures), a link 3 to 5.
Measured on the 38 sample tracks (`igz-bench sweep data/samples/*/*.igc --sweep 0.5,1,2,4`), no bound
violation at any setting:

| Tolerances (`eps_xt`/`eps_at`/`eps_v`, m) | Median bytes per flight hour | Total vs IGC | Total vs lossless baseline | Median RMS error, vertical / horizontal (segments) |
|---|---|---|---|---|
| 12 / 25 / 5 | 3 300 | × 47 | × 1.2 | 2.1 m / 7.3 m |
| **25 / 50 / 10** (default) | **1 800** | **× 81** | **× 2.1** | 4.1 m / 15.6 m |
| 50 / 100 / 20 | 1 160 | × 135 | × 3.5 | 7.6 m / 34 m |
| 100 / 200 / 40 | 690 | × 217 | × 5.9 | 14 m / 68 m |

The lossless baseline is the `B` fixes at IGC resolution, second-order deltas, varints and zstd
(`baseline.py`). Tracks sampled every 3 to 8 s (and sailplane tracks) gain the least: each leg covers
few fixes, and many fall back to `RAW`. In an archive (§ 7), zstd with a shared dictionary removes a
further 15–20 %.

## 7. Corpus archive (`.igzpack`)

`.igz` files are too small for a general-purpose compressor to gain much on its own; grouped together,
they share a lot of structure. The archive contains:

| Block | Content |
|---|---|
| Preamble | magic `IGZP`, version (`u8`) |
| Dictionary | length (`uv`) then a zstd dictionary trained on a sample of the corpus (length 0 = none) |
| Blobs | each `.igz` compressed individually with zstd and the dictionary |
| Index | per flight: `name` (`uv` length + UTF-8), `offset`, `size` (compressed), `raw_size`, `date`, `t0`, `duration` (6 × `uv`), `lat0`, `lon0`, bounding box `lat_min`, `lat_max`, `lon_min`, `lon_max` (6 × `sv`, 1/60000°), `src_hash` (8 bytes) |
| Footer | index offset (`u64le`), number of flights (`u32le`), `crc32` of the index (`u32le`) |

The dictionary is trained when the archive is created (at least 8 flights, otherwise none) and kept
when flights are appended. Each flight is compressed independently: **random access** through the index, one flight can be read
without decompressing the others. Appending rewrites only the index and the footer. The index allows
filtering by date, area or duration without decoding flights, and `src_hash` allows deduplication.

## 8. Reconstruction to IGC

The decoder evaluates the model at times `t0 + k · period` and produces:

- `AXXX` (manufacturer code reserved for non-approved recorders);
- `HFDTE` (date from `date`), `HFDTM100GPSDATUM:WGS-1984`, `HFPLTPILOTINCHARGE` and `HFGTYGLIDERTYPE`
  from the pilot and glider metadata, and the other `H` records matching the metadata present;
- an `L` record stating that the track is reconstructed, with the format version and the tolerances;
- one `B` per time step, validity `A`, altitudes according to the reference altitude and `ALT2` (0 if absent);
- no fix inside a `GAP`, no `G` record.

Irregular original timestamps are not kept: reconstruction is at a regular rate.

**Corners.** Two consecutive segments meet at a node with an abrupt change of heading. The decoder
rounds each such corner with a circular arc tangent to both segments, flown at constant speed:

- the radius is the largest one such that the arc starts and ends within the first and second halves
  of the segments (tangent length `r · tan(α/2) ≤ min(L₁, L₂)/2`, `α` the change of heading) and passes
  within `eps_xt` of the node (`r · (1/cos(α/2) − 1) ≤ eps_xt`, the original track passing close to
  the node);
- the arc replaces the end of the first segment and the start of the second over the time the model
  spends on them, so times and altitudes are unchanged.

**U-turns.** Beyond `α = 120°`, if that arc would be tighter than a realistic turn, the corner becomes a
**racket loop**: an arc turning away from the turn, a loop whose tip is the node, and an arc back onto
the second segment, all three of the same radius `r` and tangent to each other and to the segments
(for `α = 180°`: 60°, 300° and 60° of arc, starting `(1 + √3) · r` before the node). The loop is flown at
constant speed over the time the model spends on that part of the segments, which fixes that speed `v`
independently of `r`; then:

- `r = v² / (g · tan BANK)`, the radius of a coordinated turn with a bank of `BANK = 30°`;
- reduced to `eps_xt`, so that the loop stays within the tolerance of the segments, and so that the
  tangency points lie within the first and second halves of the segments.

The arc test uses the same realistic radius, computed at the mean speed of the two segments.

Corners next to a link, a spiral, a `RAW`, `GROUND` or `GAP` element are not rounded.

**Spirals.** The format does not fix the position of the glider around the centre; the decoder
synthesises a plausible spiral, deterministically:

- centre and altitude follow the legs;
- the angle starts from that of the entry link, ends at that of the exit link, and varies linearly in
  time while making the number of turns closest to `Σ turns`, in the direction of `turns`;
- the turn radius of each leg is `dev_mean`, capped to a realistic value for the turn rate of the run:
  `r ≤ v_max / ω`, with `ω` the angular rate of the synthesised spiral (angle swept / duration of the run)
  and `v_max` the maximum ground speed of the leg, so that circling never needs a speed the leg did not reach (`dev_mean` absorbs the
  part of a run where the glider leaves the thermal, which would otherwise widen the circle);
- the radius is blended linearly between legs (at the middle of each leg);
- the entry and exit links fix the position at the start and the end of the run: the gap between
  that position and the circle is a radial offset, fading out linearly from the entry (fading in to the
  exit) over a quarter turn, or longer if needed so that the offset is covered at the mean ground speed
  of the leg, at most half the run.

The reconstructed track is continuous, but its angular position is arbitrary: inside a spiral it must
not be compared point by point with the original (§ 9).

## 9. Similarity metrics

Loss is measured between the original (cleaned) track and the reconstructed one, evaluated at the times
of the original fixes.

| Family | Metric | What it detects |
|---|---|---|
| Synchronised geometry | vertical error (whole flight) and horizontal error (**segments only**): RMS, p95, max | point-to-point deviation |
| Unsynchronised geometry | discrete Fréchet distance, segments only | shape deviation, insensitive to a shift along the track |
| Spirals | sliding-centre error (RMS, max), radius error, turn-count error | fidelity of axis and radius, independent of angular position |
| Dynamics | RMSE and correlation of the vario smoothed over 10 s; ground-speed and heading error (segments only) | what a model trained on derivatives "sees" |
| Structure | temporal IoU of spirals after re-segmenting the reconstructed track | stability of the segment / spiral split |
| Thermals | per run of spirals: error on gain, mean `Vz`, drift | fidelity of the physical parameters |
| Flight | distance flown, maximum altitude, cumulative gain, XC distance | summary quantities |

**Composite score**: each error `e_i` is divided by a scale `τ_i` (the error deemed "noticeable"), then

```
S = exp( − Σ w_i · e_i / τ_i )        S ∈ ]0, 1],   S = 1 for a perfect reconstruction
```

The weights `w_i` are equal; the scales `τ_i` *(to be calibrated)* are:

| Metric | `τ` | Metric | `τ` |
|---|---|---|---|
| vertical RMS | 5 m | vario RMSE (10 s) | 0.5 m/s |
| horizontal RMS (segments) | 10 m | ground-speed RMSE (segments) | 1 m/s |
| Fréchet (segments) | 25 m | heading RMS (segments) | 10° |
| sliding-centre RMS | 10 m | 1 − spiral IoU | 0.1 |
| radius error | 5 m | gain error per thermal | 10 m |
| turn-count error | 0.5 turn | drift error per thermal | 0.3 m/s |
| distance flown, relative | 2 % | maximum altitude | 10 m |

`S` is computed over the metrics available for the flight (no spiral metric for a flight without
spiral). `S` is for comparing settings; the decision tool remains the **rate–distortion
curve**: bytes per flight hour against each metric, sweeping the tolerances.

**Conformance checks** (binary, outside the score):

- all inequalities of § 5 hold with the tolerances from the header;
- idempotence: re-encoding a reconstructed track yields an equivalent model (same legs, parameters equal up to quantisation).
