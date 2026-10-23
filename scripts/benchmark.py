"""Reproducible offline retrieval benchmark; does not call any provider."""

import json
import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

from mace.store import Store


def percentile(values, percentile=95):
    return sorted(values)[int(len(values) * percentile / 100) - 1]


def main():
    with tempfile.TemporaryDirectory(prefix="mace-benchmark-") as tmp:
        store = Store(Path(tmp))
        pid = store.create_project("Benchmark")["id"]
        root = store.project_dir(pid) / "wiki/concepts"
        root.mkdir()
        total = 0
        for i in range(10000):
            body = (
                f"Topic {i}. Evidence for the project deployment process, operations, and service lifecycle.\n"
                * 110
            )
            md = f"---\ntype: Concept\ntitle: Topic {i}\ntags: [operations]\n---\n\n# Topic {i}\n\n" + body
            (root / f"topic-{i}.md").write_text(md)
            total += len(md.encode())
        print("Indexing 10,000 pages…", file=sys.stderr, flush=True)
        store.rescan(pid)
        print("Measuring retrieval…", file=sys.stderr, flush=True)
        for _ in range(5):
            store.read_page(pid, "concepts/topic-5000")
            store.search(pid, "deployment")
        reads, searches = [], []
        for i in range(50):
            start = time.perf_counter()
            store.read_page(pid, f"concepts/topic-{i * 100}")
            reads.append((time.perf_counter() - start) * 1000)
            start = time.perf_counter()
            store.search(pid, "deployment")
            searches.append((time.perf_counter() - start) * 1000)
        print(
            json.dumps(
                {
                    "platform": platform.platform(),
                    "cpu": platform.processor(),
                    "logical_cpus": os.cpu_count(),
                    "pages": 10000,
                    "text_bytes": total,
                    "iterations": 50,
                    "warm_read_p95_ms": round(percentile(reads), 2),
                    "warm_search_p95_ms": round(percentile(searches), 2),
                    "warm_read_median_ms": round(statistics.median(reads), 2),
                    "warm_search_median_ms": round(statistics.median(searches), 2),
                },
                indent=2,
            )
        )
        store.close()


if __name__ == "__main__":
    main()
