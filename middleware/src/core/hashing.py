"""64-bit perceptual-hash helpers.

DirPhashIndex already masked XOR to 64 bits so signed SQLite INTEGERs
compared correctly. The library store and the data-selection pipeline used
``bin(a ^ b).count("1")``, which under-counts whenever the XOR is negative
(the sign bit differs). One helper keeps every Hamming sweep on the same
64-bit popcount.
"""

from __future__ import annotations

from middleware.src.constants.core import _U64

__all__ = ["hamming64"]


def hamming64(a: int, b: int) -> int:
    """Hamming distance of two 64-bit hashes regardless of signed encoding."""
    return ((int(a) ^ int(b)) & _U64).bit_count()
