"""IGZ: the lossy, bounded-error flight model and its ``.igz`` / ``.igzpack`` files (docs/FORMAT_IGZ.md)."""

from .codec import FormatError, decode_flight, encode_flight
from .fit import encode_track
from .model import Flight, check_guarantees
from .preprocess import Params
from .reconstruct import to_igc, to_track

__all__ = ["FormatError", "Flight", "Params", "check_guarantees", "decode_flight", "encode_flight",
           "encode_track", "to_igc", "to_track"]
