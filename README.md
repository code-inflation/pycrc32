# pycrc32
![PyPI - Version](https://img.shields.io/pypi/v/pycrc32)
![Python Version](https://img.shields.io/badge/CPython-3.11%E2%80%933.15-blue)
![PyPI - License](https://img.shields.io/pypi/l/pycrc32)
![PyPI - Downloads](https://img.shields.io/pypi/dm/pycrc32)


`pycrc32` is a Python module for SIMD-accelerated CRC32 checksum computation.  
It uses [crc32fast](https://github.com/srijs/rust-crc32fast) for its core CRC and has a parallel path for large ARM64 buffers.

## Installation
```sh
pip install pycrc32
```

`pycrc32` 0.4 supports standard (GIL-enabled) CPython 3.11–3.15. If you
need Python 3.8–3.10 or the previous PyPy wheels, use `pycrc32==0.3.0`.
The checksum API is unchanged. Linux wheels for ARMv7 with glibc now require
glibc 2.31; the other Linux wheel targets still include their previous architectures.

## Usage
```python
from pycrc32 import crc32

data = b"123456789"
print(f"crc32 for {data!r} is {crc32(data)}")
```

### Advanced Checksum Calculation with `Hasher`
For scenarios that require more flexibility, such as processing large amounts of data or computing the checksum in stages, you can use the `Hasher` class:
```python
from pycrc32 import Hasher

# Create a new Hasher instance
hasher = Hasher()

# Update the hasher with data chunks
hasher.update(b"123456")
hasher.update(b"789")

# Finalize the computation and get the checksum
checksum = hasher.finalize()
print(f"Checksum: {checksum}")

# Reset the hasher to compute another checksum
hasher.reset()
hasher.update(b"The quick brown fox jumps over the lazy dog")
new_checksum = hasher.finalize()
print(f"New checksum: {new_checksum}")
```

You can also initialize a `Hasher` with a specific initial CRC32 state:
```python
initial_crc = 12345678
hasher = Hasher.with_initial(initial_crc)

hasher.update(b"additional data")
final_checksum = hasher.finalize()
print(f"Final checksum with initial state: {final_checksum}")
```

To combine checksums from different data blocks without needing to concatenate the data, use the `combine` method:
```python
hasher1 = Hasher()
hasher1.update(b"Data block 1")
checksum1 = hasher1.finalize()

hasher2 = Hasher()
hasher2.update(b"Data block 2")
checksum2 = hasher2.finalize()

# Append the checksum state from the second block to the first.
hasher1.combine(hasher2)  # hasher2 is unchanged

# The final checksum after combination
combined_checksum = hasher1.finalize()
print(f"Combined checksum: {combined_checksum}")
```

## Development

With Python 3.11+ and Rust installed, run:

```sh
uv sync --locked
uv run --locked python -I -m pytest -q tests
cargo fmt --check
cargo clippy --locked -- -D warnings
```

CI also installs and tests the built wheel for each platform and Python version,
plus a source distribution, outside the source tree.

## Performance

Time to checksum the same 32 MiB buffer with IEEE CRC32 on an ARM64 Linux
(musl) VM with CPython 3.12.16. These are warm release-wheel measurements,
summarized across repeated nine-batch runs. Lower is better.

| Library | Median time (ms) |
|:--|--:|
| `pycrc32` with parallel ARM64 path | 0.417 |
| `pycrc32` before the parallel change | 0.733 |
| `zlib` 1.4 | 10.141 |
| `fastcrc` 0.5.0 | 0.598 |

For inputs of at least 16 MiB on ARM64 Linux or macOS, `pycrc32` can use the
calling thread and three workers. This needs at least four available CPU threads
and hardware CRC32, PMULL, and SHA-3 instructions. Smaller inputs and other
machines use `crc32fast` directly. The parallel path trades more CPU work for
lower elapsed time; the first call also has to start the workers. Results vary
with CPU, input size, and available memory bandwidth.

To run the comparison yourself:

```sh
uv run --locked --with fastcrc==0.5.0 python -I scripts/bench.py --libraries --rounds 9
```

### Checking for regressions

CI compares the PR against its base commit on native Linux x86-64 and ARM64.
It builds both release wheels using the same toolchain and CPython version, then
measures `crc32` and `Hasher.update` from empty input through 32 MiB. `zlib.crc32`
is shown for reference, not used as the regression baseline.

To reproduce locally, build the two release wheels and install them into separate
virtual environments created from the same Python executable. Then run:

```sh
python scripts/bench.py --baseline /path/to/base-env/bin/python \
  --candidate /path/to/new-env/bin/python --max-regression 5
```

The benchmark alternates baseline and candidate and reports median latency and
throughput. The CI budget flags median slowdowns above 5% and 3 ns per call, then
repeats the comparison with more samples before failing the check.
