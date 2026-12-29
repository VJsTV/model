"""CLI with an entirely synthetic offline demonstration."""
import argparse
import json
from pathlib import Path
from .contracts import EvidenceRef, ModelRequest
from .gateway import OfflineGateway
from .index import EvidenceIndex


def demo() -> dict:
    path = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "synthetic_status.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    index = EvidenceIndex()
    try:
        ref = EvidenceRef.parse(fixture["evidence"])
        index.upsert(ref, fixture["content"])
        gateway = OfflineGateway(index)
        grounded = gateway.answer(ModelRequest("Which conditions prove stream playback?", "demo-001", (ref.evidence_id,)))
        unknown = gateway.answer(ModelRequest("Is the real production stream live?", "demo-002", ("unobserved-production",)))
        return {"fixture_result": {"answer": grounded.answer, "citations": grounded.citations, "abstained": grounded.abstained}, "unobserved_result": {"answer": unknown.answer, "citations": unknown.citations, "abstained": unknown.abstained}}
    finally:
        index.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="VJs TV offline engineering intelligence")
    parser.add_argument("command", choices=("demo",))
    args = parser.parse_args()
    if args.command == "demo":
        print(json.dumps(demo(), indent=2))


if __name__ == "__main__":
    main()
