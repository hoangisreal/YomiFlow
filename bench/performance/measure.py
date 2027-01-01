"""Linux process-tree benchmark. One JSON command vector per arm; no shell interpolation."""

from __future__ import annotations

import argparse
import json
import math
import os
import select
import sqlite3
import statistics
import subprocess
import tempfile
import time
from contextlib import closing, suppress
from pathlib import Path


def rss_kib(pid: int) -> int:
    # Traverse every thread: a provider can be started by a worker, not just the leader.
    root = Path("/proc") / str(pid)
    try:
        total = int((root / "statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
        children: set[int] = set()
        for file in (root / "task").glob("*/children"):
            with suppress(FileNotFoundError, ProcessLookupError):
                children.update(map(int, file.read_text().split()))
    except FileNotFoundError, ProcessLookupError:
        return 0
    return total + sum(rss_kib(child) for child in children)


def counters(folder: Path) -> tuple[int, ...]:
    db = folder / "yomiflow.db"
    if not db.exists():
        return (0,) * 6
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        return tuple(
            int(n or 0)
            for n in conn.execute(
                "SELECT sum(input_tokens), sum(cache_hit_tokens), sum(cache_miss_tokens), "
                "sum(output_tokens), sum(latency_ms), sum(attempts-1) FROM llm_call"
            ).fetchone()
        )


def sample(cmd: list[str], folder: Path) -> dict[str, float]:
    before = counters(folder)
    start = time.perf_counter()
    peak = 0
    with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as p:
        fd = os.pidfd_open(p.pid)
        try:
            poll = select.poll()
            poll.register(fd, select.POLLIN)
            while not poll.poll(5):
                peak = max(peak, rss_kib(p.pid))
            elapsed = time.perf_counter() - start
            _, status, usage = os.wait4(p.pid, 0)
            p.returncode = os.waitstatus_to_exitcode(status)
        finally:
            os.close(fd)
        if p.returncode:
            raise RuntimeError(f"arm exited {p.returncode}")
    result = {
        "elapsed_ms": elapsed * 1000,
        "cpu_ms": (usage.ru_utime + usage.ru_stime) * 1000,
        "peak_kib": float(max(peak, usage.ru_maxrss)),
        "input_blocks": float(usage.ru_inblock),
        "output_blocks": float(usage.ru_oublock),
    }
    keys = ("input_tokens", "hit_tokens", "miss_tokens", "output_tokens", "model_ms", "retries")
    for k, a, b in zip(keys, before, counters(folder), strict=True):
        result[k] = b - a
    return result


def summary(values: list[float]) -> dict[str, float]:
    return dict(
        median=statistics.median(values),
        p95=sorted(values)[math.ceil(len(values) * 0.95) - 1],
        stdev=statistics.pstdev(values),
    )


def measure(arms: dict[str, list[str]], rounds: int) -> dict[str, dict[str, dict[str, float]]]:
    samples: dict[str, dict[str, list[float]]] = {}
    for cmd in arms.values():
        flags = [i for i, arg in enumerate(cmd) if arg.split("=")[0] == "--data-dir"]
        if len(flags) != 1 or cmd[flags[0] : flags[0] + 2] != ["--data-dir", "{data}"]:
            raise ValueError("each offline command needs --data-dir {data}")
    names = list(arms)
    for _ in range(rounds):
        for name in names:
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp).resolve()
                cmd = [arg.replace("{data}", str(folder)) for arg in arms[name]]
                for state in ("cold", "warm"):
                    bucket = samples.setdefault(f"{name}/{state}", {})
                    for k, x in sample(cmd, folder).items():
                        bucket.setdefault(k, []).append(x)
        names = names[1:] + names[:1]
    return {arm: {k: summary(v) for k, v in row.items()} for arm, row in samples.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "arms", type=Path, help="JSON object of offline argv arrays; {data} is private"
    )
    parser.add_argument("--micro", action="store_true")
    parser.add_argument("--artifact", type=Path, action="append", default=[])
    args = parser.parse_args()
    rounds = 30 if args.micro else 10
    print(
        json.dumps(
            dict(
                rounds=rounds,
                artifacts_bytes=[file.stat().st_size for file in args.artifact],
                runs=measure(json.loads(args.arms.read_text()), rounds),
            ),
            indent=2,
        )
    )
