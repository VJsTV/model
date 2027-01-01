"""Reproduce the reviewed sourcing watchlist with no external source access."""

from datetime import datetime, timedelta
import json
from pathlib import Path

from vjstv.agency.briefs import Document
from vjstv.agency.opportunities import (
    MatchScope, Notice, NoticeState, RecordedSource, Source, SourceKind, Watchlist,
)
from vjstv.contracts import EvidenceRef, Visibility, require_version


FIXTURE = Path(__file__).with_name("opportunity-sources.v1.json")


def load(fixture):
    require_version(fixture["schema_version"])
    now = datetime.fromisoformat(fixture["clock"])
    tenant = fixture["tenant"]
    register, feeds = [], {}
    for name, listing in fixture["sources"].items():
        approval = EvidenceRef(f"authority-{name}", "approval-v1", "fixture/authorization", Visibility.PUBLIC, True)
        register.append(Source(tenant, name, SourceKind(listing["kind"]), approval, now + timedelta(days=30), 3))
        pages = []
        for page in listing["pages"]:
            items = []
            for item in page:
                record = item["record"]
                evidence = EvidenceRef(f"notice-{record}", "notice-v1", "fixture/notice",
                                       Visibility(item.get("visibility", "PUBLIC")), True)
                body = fixture["template"].format(**{key: item.get(key, value)
                                                     for key, value in fixture["defaults"].items()})
                items.append(Notice(name, record, 1, now, item["organizer"], item["edition"], item["brief"],
                                    item["title"], NoticeState.OPEN, Document(evidence, body)))
            pages.append(tuple(items))
        feeds[name] = tuple(pages)
    return now, tenant, tuple(register), feeds


def replay(fixture, *, query=None):
    now, tenant, sources, feeds = load(fixture)
    watch = Watchlist(
        sources, admit=lambda source, ref: ref.reviewed, reviewer_allowed=lambda actor, scope, _: actor == "fixture-reviewer" and scope == tenant,
        matching_allowed=lambda scope, _: scope.tenant_id == tenant and scope.principal == "fixture-manager",
        opted_in=lambda scope: scope.creator_id == "fixture-artist", clock=lambda: now,
    )
    try:
        inserted = sum(watch.refresh(tenant, key, RecordedSource(pages)) for key, pages in feeds.items())
        replayed = sum(watch.refresh(tenant, key, RecordedSource(pages)) for key, pages in feeds.items())
        projects = sorted({row.project_id for pages in feeds.values() for page in pages for row in page})
        for project in projects:
            view = watch.inspect("fixture-reviewer", tenant, project)
            watch.approve("fixture-reviewer", tenant, project, view.revision, "fixture-review", now + timedelta(days=7))
        result = watch.matching(MatchScope(tenant, "fixture-manager", "fixture-artist", "FR", "individual",
                                         frozenset({"mapping"})), query=query)
        return {"schema_version": "1", "fixture": FIXTURE.name, "new_source_records": inserted,
                "replayed_source_records": replayed, "distinct_projects": len(projects), "watchlist": result}
    finally:
        watch.close()


if __name__ == "__main__":
    print(json.dumps(replay(json.loads(FIXTURE.read_bytes())), indent=2))
