import random
import zlib

import pytest

from pycrc32 import Hasher, crc32


@pytest.mark.parametrize(
    "data, expected",
    [
        (b"123456789", 3421780262),
        (b"", 0),
        (b"a", 3904355907),
        (b"The quick brown fox jumps over the lazy dog", 1095738169),
    ],
)
def test_ieee_known_vectors(data, expected):
    assert crc32(data) == expected
    hasher = Hasher()
    hasher.update(data)
    assert hasher.finalize() == expected


@pytest.mark.parametrize("size", [0, 1, 15, 16, 17, 63, 64, 65, 255, 256, 257, 4096, 2**20])
def test_zlib_parity(size):
    # Exercise small inputs, SIMD block boundaries, and larger buffers.
    data = random.Random(size).randbytes(size)
    assert crc32(data) == zlib.crc32(data)

    for seed in (0, 0xDEADBEEF, 0xFFFFFFFF):
        hasher = Hasher.with_initial(seed)
        for i in range(0, size, 137):
            hasher.update(data[i : i + 137])
        assert hasher.finalize() == zlib.crc32(data, seed)


def test_finalize_is_repeatable_and_can_continue():
    hasher = Hasher()
    hasher.update(b"first")
    checkpoint = zlib.crc32(b"first")
    assert hasher.finalize() == checkpoint
    assert hasher.finalize() == checkpoint
    hasher.update(b"second")
    assert hasher.finalize() == zlib.crc32(b"second", checkpoint)


@pytest.mark.parametrize("seed", [0, 0xDEADBEEF])
def test_reset_clears_state_even_after_with_initial(seed):
    hasher = Hasher.with_initial(seed)
    hasher.update(b"discard this")
    hasher.reset()
    assert hasher.finalize() == 0
    hasher.update(b"new data")
    assert hasher.finalize() == zlib.crc32(b"new data")


def hasher_for(data):
    hasher = Hasher()
    hasher.update(data)
    return hasher


@pytest.mark.parametrize(
    "left, right",
    [
        (b"first", b"second"),
        (b"", b"second"),
        (b"first", b""),
        (b"", b""),
        (b"first" * 1234, b"second" * 5432),
    ],
)
def test_combine(left, right):
    first, second = hasher_for(left), hasher_for(right)
    first.combine(second)
    assert first.finalize() == zlib.crc32(left + right)
    assert second.finalize() == zlib.crc32(right)

    # Combining again exercises the accumulated length of a combined hasher.
    prefix = hasher_for(b"prefix")
    prefix.combine(first)
    assert prefix.finalize() == zlib.crc32(b"prefix" + left + right)
    first.update(b"tail")
    assert first.finalize() == zlib.crc32(left + right + b"tail")


@pytest.mark.parametrize("data", ["text", bytearray(b"bytes"), memoryview(b"bytes")])
def test_requires_bytes(data):
    with pytest.raises(TypeError):
        crc32(data)
    with pytest.raises(TypeError):
        Hasher().update(data)
