"""Commands for the local VJs TV development workflow."""
import argparse
from dataclasses import asdict
from importlib.resources import files
import json
from pathlib import Path
import sqlite3
import sys

from .contracts import ContractError, EvidenceRef, ModelRequest
from .gateway import OfflineGateway
from .index import EvidenceIndex
from .runtime import RuntimeConfig, capabilities, inspect_runtime, load_config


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
    runtime = commands.add_parser("runtime", help="list or inspect local runtime profiles")
    runtime_commands = runtime.add_subparsers(dest="runtime_command", required=True)
    runtime_commands.add_parser("list", help="list the supported profile configurations")
    runtime_check = runtime_commands.add_parser("check", help="check a profile on this host")
    runtime_check.add_argument("--config", type=Path, help="path to a local TOML configuration")
    args = parser.parse_args(argv)
    if args.command == "demo":
        print(json.dumps(demo(include_trace=args.trace), indent=2))
        return 0
    if args.command == "runtime":
        if args.runtime_command == "list":
            print(json.dumps([asdict(profile) for profile in capabilities()], indent=2))
            return 0
        try:
            config = load_config(args.config) if args.config is not None else RuntimeConfig()
        except ContractError as exc:
            print(json.dumps({"status": "invalid_configuration", "error": str(exc)}), file=sys.stderr)
            return 2
        report = inspect_runtime(config)
        print(json.dumps(report, indent=2))
        return 0 if report["status"] in {"fixture_available", "broker_socket_present"} else 1
    result = doctor()
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
