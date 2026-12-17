//! Reconstruction of an IGC track from the model (FORMAT § 8).

use crate::geo::{from_igc_units, Projection};
use crate::igc::{write_igc, Track};
use crate::model::{Flight, Kind, Timeline};
use crate::num::rnd;

/// Projection of the local frame of a flight.
pub fn projection(flight: &Flight) -> Projection {
    Projection::new(from_igc_units(flight.lat0), from_igc_units(flight.lon0))
}

/// Regular times `k · period` (relative to t0), none strictly inside a gap.
pub fn sample_times(flight: &Flight, period: Option<i64>, tl: &Timeline) -> Vec<i64> {
    let period = period.filter(|&p| p > 0).unwrap_or(flight.period).max(1);
    let gaps = tl.gaps();
    let mut times: Vec<i64> = (0..=tl.t_end)
        .step_by(period as usize)
        .chain([tl.t_end])
        .filter(|&t| !gaps.iter().any(|&(ta, tb)| t > ta && t < tb))
        .chain(gaps.iter().map(|g| g.1))
        .collect();
    times.sort_unstable();
    times.dedup();
    times
}

/// Track rebuilt from the model at a regular rate (default: the period of the source).
pub fn to_track(flight: &Flight, period: Option<i64>) -> Track {
    let tl = Timeline::new(flight);
    let times = sample_times(flight, period, &tl);
    let tf: Vec<f64> = times.iter().map(|&t| t as f64).collect();
    let ev = tl.evaluate(&tf, false, true);
    let proj = projection(flight);
    let n = times.len();
    let mut tr = Track {
        date: flight.date,
        t: Vec::with_capacity(n),
        lat: Vec::with_capacity(n),
        lon: Vec::with_capacity(n),
        alt_baro: Vec::with_capacity(n),
        alt_gnss: Vec::with_capacity(n),
        valid: Vec::with_capacity(n),
        meta: flight.meta.clone(),
        src_hash: [0; 8],
    };
    for i in (0..n).filter(|&i| ev.kind[i] != Kind::None) {
        let (lat, lon) = proj.inverse(ev.x[i], ev.y[i]);
        let z = rnd(ev.z[i]);
        let z2 = flight.alt2.map_or(0, |(off, drift)| rnd(ev.z[i] + off as f64 + drift as f64 * tf[i] / 3600.0));
        let (baro, gnss) = if flight.alt_baro_ref { (z, z2) } else { (z2, z) };
        tr.t.push(times[i] + flight.t0);
        tr.lat.push(lat);
        tr.lon.push(lon);
        tr.alt_baro.push(baro);
        tr.alt_gnss.push(gnss);
        tr.valid.push(true);
    }
    tr
}

/// IGC text of the track rebuilt from the model.
pub fn to_igc(flight: &Flight, period: Option<i64>) -> String {
    let comment = format!(
        "Volight reconstructed track, format v{}, eps_xt={} m eps_at={} m eps_v={} m",
        flight.version, flight.eps_xt, flight.eps_at, flight.eps_v
    );
    write_igc(&to_track(flight, period), &[comment], "XXX")
}
