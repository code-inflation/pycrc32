"""Compare two installed release wheels using the same Python and hardware."""

import argparse
import json
import platform
import statistics
import subprocess
import sys
import tempfile
import timeit
from pathlib import Path


SIZES = (0, 64, 4096, 65536, 1 << 20, 32 << 20)


def time_case(timer, duration=0.05):
    # Tune the iteration count, then measure a fresh batch. Batch timing keeps
    # clock overhead out of the individual calls, particularly for tiny inputs.
    loops = 1
    while (elapsed := timer.timeit(loops)) < duration / 4:
        loops *= min(10, max(2, int(duration / max(elapsed, 1e-9))))
    loops = max(1, round(loops * duration / elapsed))
    return timer.timeit(loops) / loops


def worker(include_zlib):
    from importlib.metadata import version
    import random
    import zlib

    from pycrc32 import Hasher, crc32

    rng = random.Random(42)
    timings = {}
    reference = {}
    for size in SIZES:
        data = rng.randbytes(size)
        hasher = Hasher()
        update = hasher.update
        assert crc32(data) == zlib.crc32(data)
        update(data)
        assert hasher.finalize() == zlib.crc32(data)
        timings[str(size)] = {
            "crc32": time_case(timeit.Timer("crc32(data)", globals=locals())),
            "Hasher.update": time_case(timeit.Timer("update(data)", globals=locals())),
        }
        if include_zlib:
            reference[str(size)] = time_case(
                timeit.Timer("zlib.crc32(data)", globals=locals())
            )
    return {
        "version": version("pycrc32"),
        "python": sys.version,
        "timings": timings,
        "zlib": reference,
    }


def run_benchmark(baseline, candidate, rounds):
    script = str(Path(__file__).resolve())
    interpreters = [str(Path(p).absolute()) for p in (baseline, candidate)]
    results = [[], []]
    with tempfile.TemporaryDirectory(prefix="pycrc32-bench-") as cwd:
        for i in range(rounds):
            # Alternate order so warmup or CPU drift does not consistently
            # favor one build. Use separate processes for the native extensions.
            for index in ((0, 1) if i % 2 == 0 else (1, 0)):
                args = [interpreters[index], "-I", script, "--worker"]
                if index == 1:
                    args += ["--zlib"]
                results[index].append(
                    json.loads(subprocess.check_output(args, cwd=cwd, text=True))
                )
    if len({r["python"] for batch in results for r in batch}) != 1:
        raise SystemExit("Use the same Python build for baseline and candidate")
    return results


def report(results, max_regression):
    before, after = results
    print(f"Python {before[0]['python'].split()[0]}, {platform.system()} {platform.machine()}")
    print(f"Baseline pycrc32 {before[0]['version']} → candidate {after[0]['version']}")
    print(f"Median of {len(before)} batches per build; lower time is better.\n")
    print("| Method | Bytes | Baseline (ns) | Candidate (ns) | Change | Candidate GiB/s | zlib (ns) |")
    print("|:--|--:|--:|--:|--:|--:|--:|")
    regressions = []
    for size in SIZES:
        key = str(size)
        for method in ("crc32", "Hasher.update"):
            old, new = (
                statistics.median(r["timings"][key][method] for r in batch)
                for batch in results
            )
            change = (new / old - 1) * 100
            throughput = f"{size / new / (1 << 30):.2f}" if size else "—"
            zlib_ns = statistics.median(r["zlib"][key] for r in after) * 1e9
            reference = f"{zlib_ns:,.1f}" if method == "crc32" else "—"
            print(
                f"| {method} | {size:,} | {old * 1e9:,.1f} | {new * 1e9:,.1f} | "
                f"{change:+.1f}% | {throughput} | {reference} |"
            )
            # Ignore tiny absolute shifts where the relative change is misleading.
            if max_regression is not None and change > max_regression and new - old > 3e-9:
                regressions.append(f"{method} ({size:,} B): {change:+.1f}%")
    if regressions:
        print("\nRegression budget exceeded: " + "; ".join(regressions))
    return bool(regressions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", help="Python executable with the baseline wheel")
    parser.add_argument("--candidate", help="Python executable with the candidate wheel")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument(
        "--max-regression", type=float, metavar="PERCENT",
        help="Fail if the median slowdown exceeds this percentage and 3 ns per call",
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--zlib", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(args.zlib)))
        return 0
    if not (args.baseline and args.candidate) or args.rounds < 3:
        parser.error("specify --baseline, --candidate, and at least 3 rounds")
    results = run_benchmark(args.baseline, args.candidate, args.rounds)
    return report(results, args.max_regression)


if __name__ == "__main__":
    raise SystemExit(main())
