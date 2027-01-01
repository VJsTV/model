"""Report coverage for a reviewed synthetic industry research selection."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json

from vjstv.drive import AdmissionRegister, DocumentFormat, FactState, FakeDrive, ResearchRecord, RightsState, TestState
from vjstv.research_ingestion import ResearchCorpus

NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)
SAMPLES = (
    ("studio-note", "artists-studios", "Le collectif fictif présente des projections géométriques."),
    ("mapping-note", "production-techniques", "架空のプロジェクションマッピング技法。"),
    ("playback-note", "broadcast", "Independently observed synthetic playback requires frame advancement."),
)


def report() -> dict:
    entries = [ResearchRecord(key, "r1", "Synthetic research", "fixture-root", "VJsTV",
                              access="PUBLIC", document_format=DocumentFormat.TEXT,
                              modified_at=NOW - timedelta(days=1), domain=domain)
               for key, domain, _ in SAMPLES]
    drive = FakeDrive([[], entries], documents={(key, "r1"): text.encode() for key, _, text in SAMPLES})
    register = AdmissionRegister()
    allowed = frozenset(entry.source_id for entry in entries)
    with closing(ResearchCorpus(register, purpose="industry-coverage", clock=lambda: NOW,
                                authorized=lambda row, purpose: row.source_id in allowed)) as corpus:
        corpus.refresh(drive)
        for row in entries:
            if not (register.review(row.source_id, row.revision, reviewer_verified=True,
                                    rights=RightsState.VERIFIED, facts=FactState.VERIFIED, tests=TestState.NOT_EXECUTED)
                    and register.admit(row.source_id, row.revision, True)):
                raise AssertionError("synthetic research review failed")
        if corpus.refresh(drive) != len(entries) or corpus.refresh(drive):
            raise AssertionError("incremental research replay failed")
        return corpus.industry_coverage()


if __name__ == "__main__":
    print(json.dumps(report(), indent=2, sort_keys=True))
