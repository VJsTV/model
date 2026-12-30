"""Measure broker work and isolated fixture cost on a synthetic input."""
from __future__ import annotations

import json
import platform
from statistics import median, quantiles
from time import perf_counter_ns

from vjstv.sandbox.runner import FixtureCase, FixturePlan, FixtureRunner
from vjstv.sandbox.snapshot import SourceFile, SourceSnapshot
from vjstv.sandbox.tools import Edit, ProposePatch, RepositoryBroker, SearchSources, Tool


def measure(operation, count: int) -> dict:
    operation()
    elapsed = []
    for _ in range(count):
        start = perf_counter_ns()
        operation()
        elapsed.append((perf_counter_ns() - start) / 1_000_000)
    return {"samples": count, "p50_ms": round(median(elapsed), 4),
            "p95_ms": round(quantiles(elapsed, n=20, method="inclusive")[-1], 4)}


def main() -> None:
    source = SourceFile("playback.py", b"def is_live(heartbeat, frames):\n    return heartbeat\n")
    replacement = "def is_live(heartbeat, frames):\n    return heartbeat and frames\n"
    snapshot = SourceSnapshot("a" * 40, (source,))
    broker = RepositoryBroker(snapshot, capabilities=frozenset({Tool.SEARCH, Tool.PROPOSE}),
                              editable_paths=frozenset({source.path}))
    request = ProposePatch((Edit(source.path, source.sha256, replacement),))
    fixture = FixturePlan("playback", source.path, "is_live", (
        FixtureCase((True, False), False), FixtureCase((True, True), True),
    ))
    runner = FixtureRunner((fixture,))

    def run():
        outcome = runner.execute(fixture, replacement.encode())
        if outcome["status"] != "passed":
            raise RuntimeError(f"isolated fixture could not pass: {outcome['cause']}")

    print(json.dumps({
        "python": platform.python_version(), "platform": f"{platform.system()} {platform.machine()}",
        "literal_search": measure(lambda: broker.dispatch(SearchSources("return heartbeat")), 1000),
        "patch_proposal": measure(lambda: broker.dispatch(request), 1000),
        "fixture_setup_execution_and_cleanup": measure(run, 25),
    }, indent=2))


if __name__ == "__main__":
    main()
