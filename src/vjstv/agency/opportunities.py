"""Private, read-only source replay and a reviewed opportunity watchlist."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from typing import Protocol

from ..contracts import ContractError, Decision, EvidenceRef, _wire_object, opaque_id, require_version
from ..research_ingestion import _open_private_index
from ..rights import require_instant
from .briefs import BriefRevision, Citation, Document, Field, Priority, _normalized, extract


class SourceKind(StrEnum):
    FESTIVAL_FEED = "festival_feed"
    OPEN_CALL_REGISTER = "open_call_register"
    VENUE_COMMISSION = "venue_commission"
    PROCUREMENT_REGISTER = "procurement_register"
    AGENCY_BRIEF = "agency_brief"
    DIRECT_REFERRAL = "direct_referral"


class Category(StrEnum):
    FESTIVAL = "festival"
    OPEN_CALL = "open_call_residency"
    PROJECTION = "projection_immersive"
    INSTITUTION = "cultural_institution"
    BRAND = "corporate_brand"
    TOURING = "concert_touring"
    TENDER = "public_tender_technical"
    DIRECT = "direct_client"


class NoticeState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"
    DISPUTED = "disputed"
    WITHDRAWN = "withdrawn"


_PATTERNS = {
    Category.FESTIVAL: r"\bfestivals?\b|\baudiovisual events?\b",
    Category.OPEN_CALL: r"\bopen calls?\b|\bresidenc(?:y|ies)\b|\brésidence\b",
    Category.PROJECTION: r"\bprojection mapping\b|\bimmersive\b|\bfulldome\b",
    Category.INSTITUTION: r"\bmuseums?\b|\bgaller(?:y|ies)\b|\bcultural institutions?\b",
    Category.BRAND: r"\bcorporate\b|\bbrand(?:ed)?\b",
    Category.TOURING: r"\bconcerts?\b|\btouring\b|\blive entertainment\b",
    Category.TENDER: r"\btenders?\b|\btechnical production\b|\bpublic procurement\b",
    Category.DIRECT: r"\bdirect client\b",
}
_HARD = {
    Field.DEADLINE, Field.DATES, Field.BUDGET, Field.IP, Field.TECHNICAL,
    Field.ELIGIBLE_APPLICANTS, Field.ELIGIBLE_COUNTRIES, Field.ELIGIBLE_SKILLS,
}


def _instant(value: datetime) -> datetime:
    require_instant(value)
    return value.astimezone(timezone.utc)


def _ids(*values: str) -> None:
    for value in values:
        opaque_id(value, "opportunity identifier")


def _digest(raw) -> str:
    return sha256(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _allow(check, *args):
    try:
        return check(*args) is True
    except Exception:
        return False


@dataclass(frozen=True, slots=True)
class Source:
    tenant_id: str
    source_id: str
    kind: SourceKind
    evidence: EvidenceRef
    expires_at: datetime
    freshness_days: int

    def __post_init__(self):
        _ids(self.tenant_id, self.source_id)
        if (
            not isinstance(self.kind, SourceKind) or not isinstance(self.evidence, EvidenceRef)
            or not self.evidence.reviewed or type(self.freshness_days) is not int
            or not 1 <= self.freshness_days <= 60
        ):
            raise ContractError("invalid authorized opportunity source")
        _instant(self.expires_at)


@dataclass(frozen=True, slots=True)
class Notice:
    source_id: str
    record_id: str
    sequence: int
    observed_at: datetime
    organizer_id: str
    edition_id: str
    brief_id: str
    title: str
    status: NoticeState
    document: Document = field(repr=False)
    category_hint: Category | None = None

    def __post_init__(self):
        _ids(self.source_id, self.record_id, self.organizer_id, self.edition_id, self.brief_id)
        if (
            type(self.sequence) is not int or not 1 <= self.sequence < 2**53
            or not isinstance(self.title, str) or not self.title.strip() or len(self.title) > 160
            or any(ord(char) < 32 for char in self.title)
            or not isinstance(self.status, NoticeState) or not isinstance(self.document, Document)
            or self.category_hint is not None and not isinstance(self.category_hint, Category)
        ):
            raise ContractError("invalid opportunity notice")
        _instant(self.observed_at)

    @property
    def project_id(self):
        return "opportunity:" + _digest((self.organizer_id, self.edition_id, self.brief_id))

    def to_wire(self) -> dict:
        ref = self.document.evidence
        return {
            "schema_version": "1", "source_id": self.source_id, "record_id": self.record_id,
            "sequence": self.sequence, "observed_at": _instant(self.observed_at).isoformat(),
            "organizer_id": self.organizer_id, "edition_id": self.edition_id, "brief_id": self.brief_id,
            "title": self.title, "status": self.status.value,
            "body": self.document.body,
            "evidence": {"schema_version": "1", "evidence_id": ref.evidence_id,
                         "source_revision": ref.source_revision, "locator": ref.locator,
                         "classification": ref.classification.value, "reviewed": ref.reviewed},
            "category_hint": self.category_hint.value if self.category_hint else None,
        }

    @classmethod
    def parse(cls, raw: Mapping) -> Notice:
        _wire_object(raw, {"schema_version", "source_id", "record_id", "sequence", "observed_at",
                           "organizer_id", "edition_id", "brief_id", "title", "status", "body",
                           "evidence", "category_hint"})
        require_version(raw["schema_version"])
        fields = {key: value for key, value in raw.items()
                  if key not in {"schema_version", "body", "evidence", "status", "observed_at", "category_hint"}}
        try:
            return cls(**fields, observed_at=datetime.fromisoformat(raw["observed_at"]),
                       status=NoticeState(raw["status"]),
                       document=Document(EvidenceRef.parse(raw["evidence"]), raw["body"]),
                       category_hint=Category(raw["category_hint"]) if raw["category_hint"] is not None else None)
        except (ValueError, TypeError):
            raise ContractError("invalid opportunity notice") from None


@dataclass(frozen=True, slots=True)
class Page:
    rows: tuple[Notice, ...]
    next_cursor: str | None = None

    def __post_init__(self):
        if not isinstance(self.rows, tuple) or len(self.rows) > 100 or any(
            not isinstance(row, Notice) for row in self.rows
        ):
            raise ContractError("invalid opportunity page")
        if self.next_cursor is not None:
            _ids(self.next_cursor)


class Adapter(Protocol):
    def page(self, cursor: str | None) -> Page: ...


class RecordedSource:
    """Replay only the selected source's captured pages from memory."""

    def __init__(self, pages: tuple[tuple[Notice, ...], ...]):
        if not isinstance(pages, tuple) or not 1 <= len(pages) <= 64:
            raise ContractError("invalid recorded source")
        self._pages = tuple(Page(rows, str(i + 1) if i + 1 < len(pages) else None)
                            for i, rows in enumerate(pages))

    def page(self, cursor: str | None) -> Page:
        return self._pages[int(cursor) if cursor is not None else 0]


@dataclass(frozen=True, slots=True)
class MatchScope:
    tenant_id: str
    principal: str
    creator_id: str
    country: str
    applicant_type: str
    verified_skills: frozenset[str]

    def __post_init__(self):
        _ids(self.tenant_id, self.principal, self.creator_id)
        if (
            not isinstance(self.country, str) or not re.fullmatch(r"[A-Z]{2}", self.country)
            or self.applicant_type not in {"individual", "studio", "collective"}
            or not isinstance(self.verified_skills, frozenset) or len(self.verified_skills) > 100
        ):
            raise ContractError("invalid applicant profile")
        _ids(*self.verified_skills)


@dataclass(frozen=True, slots=True)
class BudgetRange:
    currency: str
    minimum: Decimal
    maximum: Decimal

    def __post_init__(self):
        if (
            not isinstance(self.currency, str) or not re.fullmatch(r"[A-Z]{3}", self.currency)
            or any(not isinstance(value, Decimal) or not value.is_finite()
                   for value in (self.minimum, self.maximum))
            or not 0 <= self.minimum <= self.maximum
        ):
            raise ContractError("invalid opportunity budget range")


@dataclass(frozen=True, slots=True)
class DiscoveryQuery:
    categories: frozenset[Category] = frozenset()
    venue_countries: frozenset[str] = frozenset()
    budget: BudgetRange | None = None
    artistic_terms: frozenset[str] = frozenset()

    def __post_init__(self):
        if (
            not isinstance(self.categories, frozenset)
            or any(not isinstance(value, Category) for value in self.categories)
            or not isinstance(self.venue_countries, frozenset) or len(self.venue_countries) > 24
            or any(not isinstance(code, str) or not re.fullmatch(r"[A-Z]{2}", code)
                   for code in self.venue_countries)
            or self.budget is not None and not isinstance(self.budget, BudgetRange)
            or not isinstance(self.artistic_terms, frozenset) or len(self.artistic_terms) > 24
            or any(not isinstance(term, str) or not 1 <= len(term.strip()) <= 160
                   or any(ord(char) < 32 for char in term) for term in self.artistic_terms)
        ):
            raise ContractError("invalid opportunity discovery query")

    def citations(self, candidate: Candidate) -> dict[str, tuple[Citation, ...]] | None:
        """Return source pins for every selected facet, or no match."""
        brief = candidate.brief
        if brief is None:
            return None
        selected = {}
        if self.categories:
            if self.categories.isdisjoint(candidate.categories):
                return None
            selected["categories"] = brief.sources
        if self.venue_countries:
            venue = brief.get(Field.LOCATION)
            if venue is None or venue.country not in self.venue_countries:
                return None
            selected["venue_countries"] = tuple(
                ref for fact in brief.facts if fact.field is Field.LOCATION and fact.priority is Priority.REQUIRED
                for ref in fact.citations
            )
        if self.budget:
            budget = brief.get(Field.BUDGET)
            if (
                budget is None or budget.currency != self.budget.currency
                or budget.maximum < self.budget.minimum or budget.minimum > self.budget.maximum
            ):
                return None
            selected["budget"] = tuple(
                ref for fact in brief.facts if fact.field is Field.BUDGET and fact.priority is Priority.REQUIRED
                for ref in fact.citations
            )
        if self.artistic_terms:
            remaining = {_normalized(term.strip()) for term in self.artistic_terms}
            artistic = set()
            for fact in brief.facts:
                if fact.field is Field.ARTISTIC and remaining.intersection(map(_normalized, fact.value)):
                    remaining.difference_update(map(_normalized, fact.value))
                    artistic.update(fact.citations)
            if remaining:
                return None
            selected["artistic_terms"] = tuple(sorted(artistic))
        return selected


@dataclass(frozen=True, slots=True)
class Candidate:
    project_id: str
    revision: str | None
    status: str
    name: str | None = None
    categories: tuple[Category, ...] = ()
    brief: BriefRevision | None = None
    deadline: datetime | None = None
    next_review_at: datetime | None = None
    newest_observation: datetime | None = None
    review_ref: str | None = None
    review_expires_at: datetime | None = None
    organizer_id: str | None = None
    edition_id: str | None = None
    brief_id: str | None = None
    source_fresh_until: datetime | None = None

    def to_wire(self):
        return {
            "schema_version": "1", "project_id": self.project_id, "revision": self.revision,
            "status": self.status, "name": self.name, "categories": list(self.categories),
            "organizer_id": self.organizer_id, "edition_id": self.edition_id, "brief_id": self.brief_id,
            "brief": self.brief.to_wire() if self.brief else None,
            "deadline": self.deadline.isoformat() if self.deadline else None,
            "next_review_at": self.next_review_at.isoformat() if self.next_review_at else None,
            "newest_observation": self.newest_observation.isoformat() if self.newest_observation else None,
            "review": {"reference": self.review_ref, "expires_at": self.review_expires_at.isoformat()}
            if self.review_ref and self.review_expires_at else None,
        }


_SQL = """
CREATE TABLE IF NOT EXISTS agency_notice (
  tenant TEXT, source TEXT, record TEXT, project TEXT NOT NULL, seq INTEGER NOT NULL,
  fingerprint TEXT NOT NULL, observed TEXT NOT NULL, proof TEXT NOT NULL,
  wire TEXT NOT NULL, conflict INTEGER NOT NULL,
  PRIMARY KEY (tenant, source, record)
);
CREATE INDEX IF NOT EXISTS agency_notice_project ON agency_notice (tenant, project);
CREATE TABLE IF NOT EXISTS agency_opportunity_review (
  tenant TEXT, project TEXT, revision TEXT NOT NULL, reviewer TEXT NOT NULL,
  proof TEXT NOT NULL, expires TEXT NOT NULL, PRIMARY KEY (tenant, project)
);
"""


class Watchlist:
    def __init__(
        self, sources: tuple[Source, ...], *,
        admit: Callable[[Source, EvidenceRef], bool],
        reviewer_allowed: Callable[[str, str, str], bool],
        matching_allowed: Callable[[MatchScope, str], bool],
        opted_in: Callable[[MatchScope], bool],
        clock: Callable[[], datetime], path: str | Path = ":memory:",
    ):
        if not isinstance(sources, tuple) or any(not isinstance(item, Source) for item in sources):
            raise ContractError("invalid opportunity source registry")
        self._sources = {(item.tenant_id, item.source_id): item for item in sources}
        if len(self._sources) != len(sources):
            raise ContractError("duplicate registered source")
        self._admit, self._review_allowed = admit, reviewer_allowed
        self._matching_allowed, self._opted_in = matching_allowed, opted_in
        self._clock = clock
        self._db = _open_private_index(path)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SQL)

    def close(self):
        self._db.close()

    def _time(self):
        return _instant(self._clock())

    def _admitted(self, source, ref, now):
        return (
            source is not None and now < source.expires_at and _allow(self._admit, source, source.evidence)
            and (ref is None or _allow(self._admit, source, ref))
        )

    def refresh(self, tenant_id: str, source_id: str, adapter: Adapter) -> int:
        """Read a complete authorized batch before writing any revisions."""
        _ids(tenant_id, source_id)
        source = self._sources.get((tenant_id, source_id))
        if not self._admitted(source, None, self._time()):
            raise PermissionError("opportunity source unavailable")
        cursor, seen, batch, chars = None, set(), [], 0
        for _ in range(64):
            if not self._admitted(source, None, self._time()):
                raise PermissionError("opportunity source unavailable")
            page = adapter.page(cursor)
            if not isinstance(page, Page):
                raise ContractError("source adapter returned an invalid page")
            for notice in page.rows:
                now = self._time()
                if (
                    notice.source_id != source_id or _instant(notice.observed_at) > now
                    or not self._admitted(source, notice.document.evidence, now)
                ):
                    raise PermissionError("opportunity observation unavailable")
                chars += len(notice.document.body)
                batch.append(notice)
                if len(batch) > 2000 or chars > 8_000_000:
                    raise ContractError("source replay exceeds batch limits")
            cursor = page.next_cursor
            if cursor is None:
                break
            if cursor in seen:
                raise ContractError("opportunity adapter repeated a cursor")
            seen.add(cursor)
        else:
            raise ContractError("source replay exceeds page limits")
        with self._db:
            now = self._time()
            if not self._admitted(source, None, now) or any(
                not self._admitted(source, item.document.evidence, now) for item in batch
            ):
                raise PermissionError("opportunity source unavailable")
            return sum(self._store(tenant_id, row) for row in batch)

    def _store(self, tenant, notice):
        key = tenant, notice.source_id, notice.record_id
        body = notice.to_wire()
        observed = body["observed_at"]
        fingerprint = _digest({name: value for name, value in body.items() if name != "observed_at"})
        current = self._db.execute(
            "SELECT seq, fingerprint, observed, project, proof, conflict FROM agency_notice "
            "WHERE tenant=? AND source=? AND record=?", key,
        ).fetchone()
        if current:
            if notice.sequence < current["seq"]:
                return False
            if notice.sequence == current["seq"] and current["fingerprint"] == fingerprint:
                if _instant(notice.observed_at) > datetime.fromisoformat(current["observed"]):
                    self._db.execute(
                        "UPDATE agency_notice SET observed=?, wire=? WHERE tenant=? AND source=? AND record=?",
                        (observed, json.dumps(body), *key),
                    )
                return False
            previous = EvidenceRef.parse(json.loads(current["proof"]))
            if (
                notice.sequence == current["seq"] or notice.project_id != current["project"]
                or notice.document.evidence.source_revision == previous.source_revision
                or _instant(notice.observed_at) < datetime.fromisoformat(current["observed"])
            ):
                self._db.execute(
                    "UPDATE agency_notice SET conflict=1 WHERE tenant=? AND source=? AND record=?", key,
                )
                return not current["conflict"]
        self._db.execute(
            "INSERT OR REPLACE INTO agency_notice VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            (*key, notice.project_id, notice.sequence, fingerprint, observed,
             json.dumps(body["evidence"]), json.dumps(body)),
        )
        return True

    def _classify(self, tenant, rows, brief):
        categories = set()
        format_label = brief.get(Field.FORMAT) or ""
        for row in rows:
            if row.category_hint is not None:
                categories.add(row.category_hint)
            if self._sources[tenant, row.source_id].kind is SourceKind.DIRECT_REFERRAL:
                categories.add(Category.DIRECT)
            for category, pattern in _PATTERNS.items():
                if re.search(pattern, f"{row.title} {format_label}", re.IGNORECASE):
                    categories.add(category)
        return tuple(sorted(categories))

    def _candidate(self, tenant, project, now):
        rows = self._db.execute(
            "SELECT source, record, observed, proof, fingerprint, conflict FROM agency_notice "
            "WHERE tenant=? AND project=? ORDER BY source, record", (tenant, project),
        ).fetchall()
        if not rows:
            return None
        notices, windows = [], {}
        for row in rows:
            source = self._sources.get((tenant, row["source"]))
            observed = datetime.fromisoformat(row["observed"])
            proof = EvidenceRef.parse(json.loads(row["proof"]))
            if not self._admitted(source, proof, now) or observed > now:
                return Candidate(project, None, "source_unavailable")
            body = self._db.execute(
                "SELECT wire FROM agency_notice WHERE tenant=? AND source=? AND record=? AND fingerprint=? "
                "AND observed=? AND conflict=?",
                (tenant, row["source"], row["record"], row["fingerprint"], row["observed"], row["conflict"]),
            ).fetchone()
            if body is None:
                return Candidate(project, None, "source_unavailable")
            notices.append(Notice.parse(json.loads(body["wire"])))
            windows[row["source"], row["record"]] = min(
                source.expires_at, observed + timedelta(days=source.freshness_days),
            )
        states = {item.status for item in notices}
        if any(row["conflict"] for row in rows) or len(states) > 1 or NoticeState.DISPUTED in states:
            status = "disputed"
        else:
            status = next(iter(states)).value
        if status != "open":
            return Candidate(project, None, status)
        fresh = tuple(item for item in notices if now < windows[item.source_id, item.record_id])
        if not fresh:
            return Candidate(project, None, "stale")
        docs = tuple(dict.fromkeys(item.document for item in fresh))
        if len(docs) > 16:
            return Candidate(project, None, "disputed")
        brief = extract(project, docs)
        categories = self._classify(tenant, fresh, brief)
        deadline = brief.get(Field.DEADLINE)
        renewal = min(windows[item.source_id, item.record_id] for item in fresh)
        newest = max(item.observed_at for item in fresh)
        revision = _digest([brief.revision, [(item.source_id, item.record_id, item.sequence,
                                             item.title, item.category_hint) for item in fresh]])
        exemplar = fresh[0]
        name = exemplar.title
        identity = {"organizer_id": exemplar.organizer_id, "edition_id": exemplar.edition_id,
                    "brief_id": exemplar.brief_id, "source_fresh_until": renewal}
        if deadline is not None and deadline <= now:
            return Candidate(project, revision, "expired", name, categories, brief, deadline, None, newest, **identity)
        hard_questions = [item for item in brief.questions
                          if item.priority is Priority.REQUIRED and item.field in _HARD]
        if hard_questions or not categories:
            status = "disputed" if any(item.code == "conflicting_sources" for item in hard_questions) else "needs_clarification"
            return Candidate(project, revision, status, name, categories, brief, deadline, renewal, newest, **identity)
        review = self._db.execute(
            "SELECT * FROM agency_opportunity_review WHERE tenant=? AND project=?", (tenant, project)
        ).fetchone()
        if review and review["revision"] == revision and datetime.fromisoformat(review["expires"]) > now and _allow(
            self._review_allowed, review["reviewer"], tenant, project
        ):
            review_expires = datetime.fromisoformat(review["expires"])
            renewal = min(renewal, deadline, review_expires)
            return Candidate(project, revision, "active", name, categories, brief, deadline, renewal, newest,
                             review["proof"], review_expires, **identity)
        return Candidate(project, revision, "review_required", name, categories, brief, deadline,
                         min(renewal, deadline), newest, **identity)

    def inspect(self, principal: str, tenant: str, project: str) -> Candidate | None:
        _ids(principal, tenant, project)
        if not _allow(self._review_allowed, principal, tenant, project):
            return None
        candidate = self._candidate(tenant, project, self._time())
        return candidate if _allow(self._review_allowed, principal, tenant, project) else None

    def approve(self, principal: str, tenant: str, project: str, revision: str, proof: str, expires: datetime) -> None:
        _ids(principal, tenant, project, revision, proof)
        with self._db:
            candidate = self.inspect(principal, tenant, project)
            if (
                candidate is None or candidate.revision != revision
                or candidate.status not in {"review_required", "active"}
                or not self._time() < _instant(expires) <= self._time() + timedelta(days=60)
                or not _allow(self._review_allowed, principal, tenant, project)
            ):
                raise PermissionError("opportunity review unavailable")
            self._db.execute("INSERT OR REPLACE INTO agency_opportunity_review VALUES (?, ?, ?, ?, ?, ?)",
                             (tenant, project, revision, principal, proof, _instant(expires).isoformat()))

    @staticmethod
    def _fits(scope, brief):
        countries = brief.get(Field.ELIGIBLE_COUNTRIES)
        applicants = brief.get(Field.ELIGIBLE_APPLICANTS)
        skills = brief.get(Field.ELIGIBLE_SKILLS)
        return (
            countries is not None and ("any" in countries or scope.country in countries)
            and applicants is not None and ("any" in applicants or scope.applicant_type in applicants)
            and skills is not None and (skills == ("none",) or set(skills) <= scope.verified_skills)
        )

    def brief_for_match(self, scope: MatchScope, project: str, revision: str) -> BriefRevision | None:
        """Resolve a saved opportunity to its current typed brief under matching authority."""
        _ids(project, revision)
        if not isinstance(scope, MatchScope):
            raise ContractError("invalid matching scope")
        if not _allow(self._opted_in, scope) or not _allow(self._matching_allowed, scope, project):
            return None
        candidate = self._candidate(scope.tenant_id, project, self._time())
        if (
            candidate is None or candidate.status != "active" or candidate.revision != revision
            or not self._fits(scope, candidate.brief)
            or not _allow(self._matching_allowed, scope, project) or not _allow(self._opted_in, scope)
        ):
            return None
        return candidate.brief

    def matching(
        self, scope: MatchScope, *, query: DiscoveryQuery | None = None,
        soon: timedelta = timedelta(days=2), limit: int = 20,
    ) -> dict:
        if (
            not isinstance(scope, MatchScope) or not isinstance(soon, timedelta)
            or not timedelta(0) <= soon <= timedelta(days=30) or type(limit) is not int or not 1 <= limit <= 100
            or query is not None and not isinstance(query, DiscoveryQuery)
        ):
            raise ContractError("invalid matching watchlist query")
        if not _allow(self._opted_in, scope):
            return {"schema_version": "1", "opportunities": []}
        candidates = []
        projects = self._db.execute(
            "SELECT DISTINCT project FROM agency_notice WHERE tenant=? ORDER BY project", (scope.tenant_id,),
        ).fetchall()
        for row in projects:
            project = row["project"]
            if not _allow(self._matching_allowed, scope, project):
                continue
            candidate = self._candidate(scope.tenant_id, project, self._time())
            if (candidate and candidate.status == "active" and self._fits(scope, candidate.brief)
                    and (query is None or query.citations(candidate) is not None)):
                candidates.append(candidate)
        results = []
        for prior in sorted(candidates, key=lambda val: (val.deadline, val.project_id)):
            if not _allow(self._opted_in, scope) or not _allow(self._matching_allowed, scope, prior.project_id):
                continue
            now = self._time()
            candidate = self._candidate(scope.tenant_id, prior.project_id, now)
            if candidate is None or candidate.status != "active" or candidate.revision != prior.revision:
                continue
            citations = {ref for fact in candidate.brief.facts for ref in fact.citations
                         if fact.field in {Field.ELIGIBLE_APPLICANTS, Field.ELIGIBLE_COUNTRIES, Field.ELIGIBLE_SKILLS}}
            if not _allow(self._matching_allowed, scope, prior.project_id):
                continue
            results.append({
                **candidate.to_wire(),
                "deadline_state": "closing_soon" if candidate.deadline - now <= soon else "open",
                "confidence": "reviewed_current_sources",
                "fit": {"code": "published_applicant_requirements_met",
                        "citations": [ref.to_wire() for ref in sorted(citations)]},
            })
            if len(results) == limit:
                break
        if not _allow(self._opted_in, scope):
            return {"schema_version": "1", "opportunities": []}
        current = []
        for result in results:
            project = result["project_id"]
            if not _allow(self._matching_allowed, scope, project):
                continue
            now = self._time()
            latest = self._candidate(scope.tenant_id, project, now)
            if latest is not None and latest.status == "active" and latest.revision == result["revision"]:
                projection = {**result, **latest.to_wire(),
                              "deadline_state": "closing_soon" if latest.deadline - now <= soon else "open"}
                if query is not None:
                    facets = query.citations(latest)
                    if facets is None:
                        continue
                    projection["discovery"] = {
                        "source_fresh_until": latest.source_fresh_until.isoformat(),
                        "freshness_state": "refresh_due" if latest.source_fresh_until - now <= soon else "current",
                        "facets": {name: [ref.to_wire() for ref in refs] for name, refs in facets.items()},
                    }
                current.append(projection)
        return {"schema_version": "1", "opportunities": current if _allow(self._opted_in, scope) else []}


def agency_authorizer(policy, context_for):
    """Bind the matching projection to the existing agency authority when available."""
    from .policy import Action, AgencyContext, Field as AgencyField, Purpose

    def allowed(scope, project):
        context = context_for(scope, project)
        return (
            isinstance(context, AgencyContext) and context.purpose is Purpose.MATCHING
            and (context.tenant_id, context.actor_id, context.subject_id, context.project_id)
            == (scope.tenant_id, scope.principal, scope.creator_id, project)
            and {AgencyField.BRIEF, AgencyField.FIT} <= context.field_scope
            and policy.authorize(scope.principal, context, Action.SHORTLIST).result is Decision.ALLOW
        )

    return allowed
