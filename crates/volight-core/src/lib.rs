//! Volight: compact, lossy format for paragliding flights recorded as IGC.
//!
//! The format is specified in `FORMAT.md` at the root of the repository; section numbers in the
//! comments (FORMAT § n) refer to it. This crate follows the Python reference implementation in
//! `python/` and is expected to write the same bytes.

// Numeric code that indexes several parallel arrays reads better with explicit indices.
#![allow(clippy::needless_range_loop)]

pub mod codec;
pub mod date;
pub mod error;
pub mod fit;
pub mod geo;
pub mod igc;
pub mod model;
pub mod num;
pub mod pack;
pub mod preprocess;
pub mod query;
pub mod reconstruct;
pub mod segment;

pub use codec::{decode_flight, encode_flight};
pub use error::{Error, Result};
pub use fit::{encode_prepared, encode_track};
pub use igc::{parse_igc, Track};
pub use model::{check_guarantees, Flight};
pub use preprocess::{prepare, Params, Prepared};
pub use reconstruct::to_igc;

/// IGC bytes to `.vlt` bytes, with the given encoder parameters.
pub fn igc_to_vlt(igc: &[u8], params: &Params) -> Result<Vec<u8>> {
    let (flight, _) = encode_track(&parse_igc(igc), params)?;
    encode_flight(&flight)
}
