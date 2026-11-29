import os
import platform
import random
import subprocess
import sys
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


@pytest.mark.parametrize("size", [(16 << 20) - 1, 16 << 20, (32 << 20) + 13])
def test_large_buffer(size):
    block = random.Random(42).randbytes(131071)
    data = (block * (size // len(block) + 1))[:size]
    prefix, suffix = b"prefix", b"suffix"
    seed = 0xDEADBEEF

    assert crc32(data) == zlib.crc32(data)
    hasher = Hasher.with_initial(seed)
    hasher.update(prefix)
    hasher.update(data)
    crc = zlib.crc32(data, zlib.crc32(prefix, seed))
    assert hasher.finalize() == crc
    hasher.combine(hasher_for(suffix))
    assert hasher.finalize() == zlib.crc32(suffix, crc)

    # The length of a hasher that used the large-buffer path must also be
    # correct when it is used on the right-hand side of combine().
    combined = hasher_for(prefix)
    combined.combine(hasher_for(data))
    assert combined.finalize() == zlib.crc32(data, zlib.crc32(prefix))


@pytest.mark.skipif(
    not hasattr(os, "fork") or platform.machine() not in {"aarch64", "arm64"},
    reason="only the ARM64 backend starts workers",
)
def test_large_crc_after_fork():
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-Wignore::DeprecationWarning",
            "-c",
            """
import os
import signal
import zlib
from pycrc32 import crc32

data = b"abcd" * (4 << 20)
expected = zlib.crc32(data)
assert crc32(data) == expected  # Initialize the worker pool in the parent.
pid = os.fork()
if pid == 0:
    signal.alarm(5)
    os._exit(0 if crc32(data) == expected else 1)
_, status = os.waitpid(pid, 0)
assert os.waitstatus_to_exitcode(status) == 0
""",
        ],
        check=True,
        timeout=15,
    )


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
