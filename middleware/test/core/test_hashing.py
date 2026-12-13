"""64-bit Hamming distance: signed BIGINT encoding must not under-count."""

from middleware.src.core.hashing import hamming64


def test_hamming64_zero_for_identical_values():
    assert hamming64(0, 0) == 0
    assert hamming64(-1, -1) == 0
    assert hamming64(1 << 63, -(1 << 63)) == 0  # unsigned vs signed same bits


def test_hamming64_signed_all_ones_versus_zero():
    # bin(-1).count("1") == 1; a 64-bit popcount must report 64.
    assert hamming64(-1, 0) == 64
    assert hamming64(-1, 1) == 63
    assert hamming64(-1, -2) == 1
