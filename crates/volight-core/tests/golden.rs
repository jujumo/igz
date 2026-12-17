//! Golden vectors of `testdata/`, written by the Python reference (`scripts/make_golden.py`).

use std::path::PathBuf;

use volight_core::model::Timeline;
use volight_core::pack::{append_pack, write_pack, PackReader};
use volight_core::query::{closest_approach, Verdict};
use volight_core::{check_guarantees, decode_flight, encode_flight, encode_track, parse_igc, to_igc, Params};

const CASES: [&str; 4] = ["clean", "noisy", "tight_right_drift", "wide_sink"];

fn testdata(name: &str) -> Vec<u8> {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../testdata").join(name);
    std::fs::read(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()))
}

#[test]
fn same_bytes_as_the_reference() {
    for case in CASES {
        let (flight, prep) = encode_track(&parse_igc(&testdata(&format!("{case}.igc"))), &Params::default()).unwrap();
        assert_eq!(check_guarantees(&flight, &prep, 1e-6), Vec::<String>::new(), "{case}");
        assert!(flight.stats().spirals > 0, "{case}: no spiral found");
        let data = encode_flight(&flight).unwrap();
        assert!(data == testdata(&format!("{case}.vlt")), "{case}: bytes differ from the Python reference");
    }
}

#[test]
fn decode_gives_back_the_model() {
    for case in CASES {
        let data = testdata(&format!("{case}.vlt"));
        let flight = decode_flight(&data).unwrap();
        assert_eq!(encode_flight(&flight).unwrap(), data, "{case}");
        assert_eq!(flight.meta.pilot.as_deref(), Some("A. Pilot"));
    }
}

#[test]
fn reconstructed_track_stays_close() {
    for case in CASES {
        let source = parse_igc(&testdata(&format!("{case}.igc")));
        let (flight, prep) = encode_track(&source, &Params::default()).unwrap();
        let rebuilt = parse_igc(to_igc(&flight, None).as_bytes());
        assert_eq!(rebuilt.date, source.date);
        // same duration, one fix per second
        assert_eq!(rebuilt.len() as i64, Timeline::new(&flight).t_end + 1, "{case}");
        // each original fix is near the rebuilt fix of the same time: the spiral is re-synthesised,
        // so the bound is the turn diameter plus the tolerances, not the tolerances alone
        let proj = volight_core::reconstruct::projection(&flight);
        for i in 0..prep.len() {
            let k = rebuilt.t.binary_search(&(prep.t[i] as i64 + flight.t0)).unwrap();
            let (x, y) = proj.forward(rebuilt.lat[k], rebuilt.lon[k]);
            let d = (x - prep.x[i]).hypot(y - prep.y[i]);
            assert!(d < 200.0, "{case}: fix {i} is {d:.0} m away");
            assert!((rebuilt.alt_gnss[k] as f64 - prep.z[i]).abs() <= 11.0, "{case}: altitude of fix {i}");
        }
    }
}

#[test]
fn damaged_files_are_rejected() {
    let data = testdata("noisy.vlt");
    for n in 0..data.len() {
        assert!(decode_flight(&data[..n]).is_err(), "truncated at {n}");
    }
    for i in 0..data.len() {
        let mut bad = data.clone();
        bad[i] ^= 0x40;
        assert!(decode_flight(&bad).is_err(), "bit flip at {i}");
    }
    // a valid CRC over damaged content must give an error, never a panic
    let body = data.len() - 4;
    for i in 4..body {
        for flip in [0x01, 0x80, 0xFF] {
            let mut bad = data.clone();
            bad[i] ^= flip;
            let crc = crc32fast::hash(&bad[..body]);
            bad[body..].copy_from_slice(&crc.to_le_bytes());
            if let Ok(f) = decode_flight(&bad) {
                let _ = to_igc(&f, None);
            }
        }
    }
}

#[test]
fn pack_round_trip_and_query() {
    let mut items: Vec<(String, Vec<u8>)> =
        CASES.iter().map(|c| (c.to_string(), testdata(&format!("{c}.vlt")))).collect();
    // enough flights for a dictionary to be trained
    for k in 0..8 {
        items.push((format!("copy{k}"), testdata("noisy.vlt")));
    }
    let pack = PackReader::new(write_pack(&items[..11], 4096, 3).unwrap()).unwrap();
    assert_eq!(pack.len(), 11);
    let pack = PackReader::new(append_pack(pack, &items[11..], 3).unwrap()).unwrap();
    assert_eq!(pack.len(), items.len());
    for (i, (name, blob)) in items.iter().enumerate() {
        assert_eq!(pack.find(name), Some(i));
        assert_eq!(&pack.blob(i).unwrap(), blob);
    }
    let e = &pack.entries[0];
    assert!(e.bbox[0] <= e.lat0 && e.lat0 <= e.bbox[1] && e.bbox[2] <= e.lon0 && e.lon0 <= e.bbox[3]);

    // the synthetic flight takes off at 45 N 6 E and glides east
    let flight = pack.flight(0).unwrap();
    assert_eq!(closest_approach(&flight, 45.0, 6.0).within(100.0), Verdict::Yes);
    assert_eq!(closest_approach(&flight, 45.0, 5.9).within(1000.0), Verdict::No);
}
