"""Errors of the IGCZ codec."""

from __future__ import annotations


class IgczError(ValueError):
    """Base class of every error raised by the codec."""


class NotIgcz(IgczError):
    """The data does not start with ``IGCZ``."""


class UnsupportedVersion(IgczError):
    """An IGCZ file of another format version."""


class Corrupt(IgczError):
    """Truncated or damaged file."""


class MidnightRollover(IgczError):
    """The clock jumps back by more than 12 hours: the format refuses those flights."""


class NumberTooLarge(IgczError):
    """A value too large for the coder (cannot come from a B-line in practice)."""
