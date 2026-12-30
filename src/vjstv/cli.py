"""Commands for the local VJs TV development workflow."""
import argparse
from dataclasses import asdict
from importlib.resources import files
import json
import sqlite3
import sys

from .contracts import EvidenceRef, ModelRequest
from .gateway import OfflineGateway
from .index import EvidenceIndex


def demo(*, include_trace: bool = False) -> dict:
    path = files("vjstv").joinpath("fixtures", "synthetic_status.json")
    fixture = json.loads(path.read_text(encoding="utf-8"))
    index = EvidenceIndex()
    try:
        ref = EvidenceRef.parse(fixture["evidence"])
        index.upsert(ref, fixture["content"])
        gateway = OfflineGateway(index)
        grounded, grounded_trace = gateway.answer_with_trace(
            ModelRequest("Which conditions prove stream playback?", "demo-001", (ref.evidence_id,))
        )
        unknown, unknown_trace = gateway.answer_with_trace(
            ModelRequest("Is the real production stream live?", "demo-002", ("unobserved-production",))
        )
        output = {
            "fixture_result": {"answer": grounded.answer, "citations": grounded.citations,
                               "abstained": grounded.abstained},
            "unobserved_result": {"answer": unknown.answer, "citations": unknown.citations,
                                  "abstained": unknown.abstained},
        }
        if include_trace:
            output["traces"] = [asdict(grounded_trace), asdict(unknown_trace)]
        return output
    finally:
        index.close()


def doctor() -> dict:
    checks = {
        "python": "ok" if (3, 12) <= sys.version_info[:2] < (3, 15) else "unsupported_version",
    }
    try:
        index = EvidenceIndex()
    except sqlite3.Error:
        checks["sqlite_fts5"] = "unavailable"
    else:
        index.close()
        checks["sqlite_fts5"] = "ok"

    checks["demo_fixture"] = (
        "ok" if files("vjstv").joinpath("fixtures", "synthetic_status.json").is_file() else "missing"
    )
    return {
        "ok": all(status == "ok" for status in checks.values()),
        "python_version": ".".join(map(str, sys.version_info[:3])),
        "sqlite_version": sqlite3.sqlite_version,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="VJs TV offline engineering intelligence")
    commands = parser.add_subparsers(dest="command", required=True)
    demo_parser = commands.add_parser("demo", help="run the synthetic evidence demo")
    demo_parser.add_argument("--trace", action="store_true", help="include versioned evidence traces")
    commands.add_parser("doctor", help="check the local Python, SQLite, and demo resources")
    args = parser.parse_args(argv)
    if args.command == "demo":
        print(json.dumps(demo(include_trace=args.trace), indent=2))
        return 0
    result = doctor()
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
