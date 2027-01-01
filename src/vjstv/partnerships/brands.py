"""Organization-level prospect discovery and independently verified campaign intake."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from hashlib import sha256
import json
import re

from ..contracts import ContractError, Decision, EvidenceRef, Visibility, _wire_object, opaque_id, require_version
from ..rights import require_instant


def _ids(values, limit=32):
    if not isinstance(values, tuple) or len(values) > limit:
        raise ContractError("invalid partnership identifiers")
    for value in values:
        opaque_id(value, "partnership identifier")
    if len(set(values)) != len(values):
        raise ContractError("duplicate partnership identifiers")


def _refs(refs, *, public=False):
    if (not isinstance(refs, tuple) or not 1 <= len(refs) <= 64
            or any(not isinstance(ref, EvidenceRef) or not ref.reviewed for ref in refs)
            or public and any(ref.classification is not Visibility.PUBLIC for ref in refs)):
        raise ContractError("reviewed partnership evidence is required")


def _yes(callback, *args):
    try:
        return callback(*args) is True
    except Exception:
        return False


def _stamp(value):
    require_instant(value)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _time(value):
    try:
        converted = datetime.fromisoformat(value)
        return datetime.fromisoformat(_stamp(converted))
    except (ValueError, TypeError):
        raise ContractError("invalid partnership timestamp") from None


def _date(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ContractError("invalid partnership date") from None


def _tuple(value, parser=lambda item: item, *, limit=64):
    if not isinstance(value, list) or len(value) > limit:
        raise ContractError("invalid partnership list")
    return tuple(map(parser, value))


def _enum(kind, value):
    try:
        return kind(value)
    except (TypeError, ValueError):
        raise ContractError("invalid partnership classification") from None


def digest(body):
    return sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def _sha(value):
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value) is None:
        raise ContractError("a partnership artifact needs a SHA-256 digest")


def citations(refs):
    return [{"evidence_id": key, "source_revision": revision}
            for key, revision in sorted({(ref.evidence_id, ref.source_revision) for ref in refs})]


def _country(value):
    if not isinstance(value, str) or re.fullmatch(r"[A-Z]{2}", value) is None:
        raise ContractError("territories require explicit country codes")


class OrganizationKind(StrEnum):
    COMPANY = "company"
    AGENCY = "agency"
    PRODUCTION_COMPANY = "production_company"


class Objective(StrEnum):
    AWARENESS = "awareness"
    EVENT_UNDERWRITING = "event_underwriting"
    COMMISSIONED_VISUALS = "commissioned_visuals"


class Format(StrEnum):
    CHANNEL_UNDERWRITING = "channel_underwriting"
    SPONSORED_PROJECT = "sponsored_project"
    SPONSORED_PERFORMANCE = "sponsored_performance"
    PLATFORM_CARD = "platform_card"
    COMMISSIONED_INSTALLATION = "commissioned_installation"
    FESTIVAL_PARTNERSHIP = "festival_partnership"
    VENUE_PARTNERSHIP = "venue_partnership"
    PROMOTED_EVENT = "promoted_event"


class Intent(StrEnum):
    SPECULATIVE = "speculative_fit"
    INBOUND = "verified_inbound"
    STALE = "stale_request"
    REVIEW = "request_requires_review"
    MANDATE_REVIEW = "unverified_agency_mandate"


class Access(StrEnum):
    PROSPECT = "prospect"
    CAMPAIGN = "campaign"


@dataclass(frozen=True, slots=True)
class Scope:
    tenant: str
    principal: str

    def __post_init__(self):
        opaque_id(self.tenant, "tenant")
        opaque_id(self.principal, "principal")


@dataclass(frozen=True, slots=True)
class Window:
    starts_at: datetime
    ends_at: datetime

    def __post_init__(self):
        if _stamp(self.starts_at) >= _stamp(self.ends_at):
            raise ContractError("partnership window must have a positive duration")

    def contains(self, at):
        when = _stamp(at)
        return _stamp(self.starts_at) <= when < _stamp(self.ends_at)

    def covers(self, other):
        return _stamp(self.starts_at) <= _stamp(other.starts_at) and _stamp(other.ends_at) <= _stamp(self.ends_at)

    def overlaps(self, other):
        return _stamp(self.starts_at) < _stamp(other.ends_at) and _stamp(other.starts_at) < _stamp(self.ends_at)

    def to_wire(self):
        return {"starts_at": _stamp(self.starts_at), "ends_at": _stamp(self.ends_at)}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"starts_at", "ends_at"})
        return cls(_time(raw["starts_at"]), _time(raw["ends_at"]))


@dataclass(frozen=True, slots=True)
class Company:
    id: str
    name: str
    kind: OrganizationKind
    evidence: tuple[EvidenceRef, ...]
    parent_id: str | None = None

    def __post_init__(self):
        opaque_id(self.id, "company identifier")
        if self.parent_id is not None:
            opaque_id(self.parent_id, "parent company identifier")
        if (not isinstance(self.name, str) or not 1 <= len(self.name.strip()) <= 160
                or len(self.name) > 160 or not self.name.isprintable()
                or not isinstance(self.kind, OrganizationKind) or self.parent_id == self.id):
            raise ContractError("invalid company")
        _refs(self.evidence, public=True)


@dataclass(frozen=True, slots=True)
class Brand:
    id: str
    company_id: str
    name: str
    category: str
    revision: str
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        for value in (self.id, self.company_id, self.category, self.revision):
            opaque_id(value, "brand identifier")
        if not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 160 or not self.name.isprintable():
            raise ContractError("invalid brand display name")
        _refs(self.evidence, public=True)


@dataclass(frozen=True, slots=True)
class Fit:
    objective: Objective
    format: Format
    territory: str
    audience: tuple[str, ...] = ()
    programming: tuple[str, ...] = ()

    def __post_init__(self):
        if not isinstance(self.objective, Objective) or not isinstance(self.format, Format):
            raise ContractError("invalid brand objective or format")
        _country(self.territory)
        _ids(self.audience)
        _ids(self.programming)

    def to_wire(self):
        return {**asdict(self), "audience": list(self.audience), "programming": list(self.programming)}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"objective", "format", "territory", "audience", "programming"})
        return cls(_enum(Objective, raw["objective"]), _enum(Format, raw["format"]), raw["territory"],
                   _tuple(raw["audience"]), _tuple(raw["programming"]))


@dataclass(frozen=True, slots=True)
class ProspectEvidence:
    """An observed public sponsorship or a reviewed statement of brand positioning."""
    id: str
    brand_id: str
    observed_on: date
    historical_sponsorship: bool
    fit: Fit
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        opaque_id(self.id, "prospect observation")
        opaque_id(self.brand_id, "brand identifier")
        if type(self.observed_on) is not date or type(self.historical_sponsorship) is not bool or not isinstance(self.fit, Fit):
            raise ContractError("invalid public prospect observation")
        _refs(self.evidence, public=True)


@dataclass(frozen=True, slots=True)
class AgencyMandate:
    agency_id: str
    brand_id: str
    campaign_id: str
    campaign_revision: int
    campaign_digest: str
    window: Window
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        _sha(self.campaign_digest)
        for value in (self.agency_id, self.brand_id, self.campaign_id):
            opaque_id(value, "agency mandate identifier")
        if (type(self.campaign_revision) is not int or not 1 <= self.campaign_revision < 10**6
                or not isinstance(self.window, Window)):
            raise ContractError("invalid agency mandate")
        _refs(self.evidence)


@dataclass(frozen=True, slots=True)
class CampaignBrief:
    tenant: str
    id: str
    revision: int
    brand_id: str
    requester_org: str
    received_at: datetime
    respond_by: datetime
    window: Window
    fit: Fit
    currency: str | None
    budget_minor: int | None
    exclusivity_categories: tuple[str, ...]
    creative_restrictions: tuple[str, ...]
    required_approvers: tuple[str, ...]
    intake: EvidenceRef
    additional_formats: tuple[Format, ...] = ()

    def __post_init__(self):
        for value in (self.tenant, self.id, self.brand_id, self.requester_org):
            opaque_id(value, "campaign identifier")
        if (type(self.revision) is not int or not 1 <= self.revision < 10**6
                or not isinstance(self.window, Window) or not isinstance(self.fit, Fit)
                or _stamp(self.received_at) >= _stamp(self.respond_by)
                or _stamp(self.received_at) >= _stamp(self.window.ends_at)):
            raise ContractError("invalid campaign brief")
        if self.currency is not None and (not isinstance(self.currency, str) or
                re.fullmatch(r"[A-Z]{3}", self.currency) is None or self.currency in {"XXX", "XTS"}):
            raise ContractError("invalid campaign currency")
        if self.budget_minor is not None and (
            self.currency is None or type(self.budget_minor) is not int or not 0 <= self.budget_minor <= 10**12
        ):
            raise ContractError("campaign budget requires integer minor units and an explicit currency")
        for values in (self.exclusivity_categories, self.creative_restrictions, self.required_approvers):
            _ids(values)
        _refs((self.intake,))
        if self.intake.classification is Visibility.PUBLIC:
            raise ContractError("current advertising intent requires separately verified intake")
        if (
            not isinstance(self.additional_formats, tuple) or len(self.additional_formats) >= len(Format)
            or any(not isinstance(item, Format) or item is self.fit.format for item in self.additional_formats)
            or len(set(self.additional_formats)) != len(self.additional_formats)
        ):
            raise ContractError("invalid additional campaign formats")
        object.__setattr__(self, "additional_formats", tuple(sorted(self.additional_formats)))

    @property
    def formats(self):
        return frozenset((self.fit.format, *self.additional_formats))

    def to_wire(self):
        wire = {
            "schema_version": "1", **asdict(self), "received_at": _stamp(self.received_at),
            "respond_by": _stamp(self.respond_by), "window": self.window.to_wire(), "fit": self.fit.to_wire(),
            "exclusivity_categories": list(self.exclusivity_categories),
            "creative_restrictions": list(self.creative_restrictions),
            "required_approvers": list(self.required_approvers),
        }
        if self.additional_formats:
            wire["additional_formats"] = list(self.additional_formats)
        else:
            wire.pop("additional_formats")
        return wire

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__} - {"additional_formats"},
                     {"additional_formats"})
        require_version(raw["schema_version"])
        return cls(raw["tenant"], raw["id"], raw["revision"], raw["brand_id"], raw["requester_org"],
                   _time(raw["received_at"]), _time(raw["respond_by"]), Window.parse(raw["window"]),
                   Fit.parse(raw["fit"]), raw["currency"], raw["budget_minor"],
                   _tuple(raw["exclusivity_categories"]), _tuple(raw["creative_restrictions"]),
                   _tuple(raw["required_approvers"]), EvidenceRef.parse(raw["intake"]),
                   _tuple(raw.get("additional_formats", []), lambda item: _enum(Format, item), limit=len(Format) - 1))

    @property
    def fingerprint(self):
        return digest(self.to_wire())


@dataclass(frozen=True, slots=True)
class Programme:
    id: str
    revision: str
    fit: Fit
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        opaque_id(self.id, "programme identifier")
        opaque_id(self.revision, "programme revision")
        if not isinstance(self.fit, Fit):
            raise ContractError("invalid programme fit")
        _refs(self.evidence)


def merge_observations(rows):
    """Deduplicate stable observations and merge independent evidence."""
    merged = {}
    for row in rows:
        prior = merged.get(row.id)
        if prior is not None:
            if replace(row, evidence=prior.evidence) != prior:
                raise ContractError("conflicting duplicate prospect observation")
            union = tuple(dict.fromkeys((*prior.evidence, *row.evidence)))
            row = replace(row, evidence=union)
        merged[row.id] = row
    return tuple(merged.values())


def _records(rows, kind, key):
    if (not isinstance(rows, tuple) or len(rows) > 10_000
            or any(not isinstance(row, kind) for row in rows)):
        raise ContractError("invalid partnership catalogue")
    result = {key(row): row for row in rows}
    if len(result) != len(rows):
        raise ContractError("duplicate partnership record")
    return result


@dataclass(frozen=True, slots=True)
class Catalogue:
    tenant: str
    companies: tuple[Company, ...]
    brands: tuple[Brand, ...]
    observations: tuple[ProspectEvidence, ...]
    campaigns: tuple[CampaignBrief, ...] = ()
    mandates: tuple[AgencyMandate, ...] = ()

    def __post_init__(self):
        opaque_id(self.tenant, "catalogue tenant")
        companies = _records(self.companies, Company, lambda row: row.id)
        brands = _records(self.brands, Brand, lambda row: row.id)
        _records(self.campaigns, CampaignBrief, lambda row: (row.id, row.revision))
        _records(self.mandates, AgencyMandate,
                 lambda row: (row.agency_id, row.brand_id, row.campaign_id, row.campaign_revision))
        if (not isinstance(self.observations, tuple) or len(self.observations) > 10_000
                or any(not isinstance(row, ProspectEvidence) or row.brand_id not in brands for row in self.observations)):
            raise ContractError("invalid partnership observations")
        object.__setattr__(self, "observations", merge_observations(self.observations))
        for company in companies.values():
            self.lineage(company.id, companies)
        if any(brand.company_id not in companies or companies[brand.company_id].kind is OrganizationKind.AGENCY
               for brand in brands.values()):
            raise ContractError("brand requires a reviewed owning company")
        if any(row.tenant != self.tenant or row.brand_id not in brands or row.requester_org not in companies
               for row in self.campaigns):
            raise ContractError("campaign requires a known tenant and organizations")
        if any(row.agency_id not in companies or companies[row.agency_id].kind is not OrganizationKind.AGENCY
               or row.brand_id not in brands for row in self.mandates):
            raise ContractError("mandate requires known agency and brand")
        campaign_brands = defaultdict(set)
        for row in self.campaigns:
            campaign_brands[row.id].add(row.brand_id)
        if any(len(brand_ids) != 1 for brand_ids in campaign_brands.values()):
            raise ContractError("campaign revisions cannot change the organization being represented")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", "tenant", "companies", "brands", "observations", "campaigns", "mandates"})
        require_version(raw["schema_version"])

        def company(row):
            _wire_object(row, {"id", "name", "kind", "evidence"}, {"parent_id"})
            return Company(row["id"], row["name"], _enum(OrganizationKind, row["kind"]),
                           _tuple(row["evidence"], EvidenceRef.parse), row.get("parent_id"))

        def brand(row):
            _wire_object(row, {"id", "name", "company_id", "category", "revision", "evidence"})
            return Brand(row["id"], row["company_id"], row["name"], row["category"], row["revision"],
                         _tuple(row["evidence"], EvidenceRef.parse))

        def observation(row):
            _wire_object(row, {"id", "brand_id", "observed_on", "historical_sponsorship", "fit", "evidence"})
            return ProspectEvidence(row["id"], row["brand_id"], _date(row["observed_on"]),
                                    row["historical_sponsorship"], Fit.parse(row["fit"]),
                                    _tuple(row["evidence"], EvidenceRef.parse))

        def mandate(row):
            _wire_object(row, {"agency_id", "brand_id", "campaign_id", "campaign_revision", "campaign_digest", "window", "evidence"})
            return AgencyMandate(row["agency_id"], row["brand_id"], row["campaign_id"], row["campaign_revision"],
                                 row["campaign_digest"], Window.parse(row["window"]),
                                 _tuple(row["evidence"], EvidenceRef.parse))

        return cls(raw["tenant"], _tuple(raw["companies"], company, limit=10_000),
                   _tuple(raw["brands"], brand, limit=10_000),
                   _tuple(raw["observations"], observation, limit=10_000),
                   _tuple(raw["campaigns"], CampaignBrief.parse, limit=10_000),
                   _tuple(raw["mandates"], mandate, limit=10_000))

    def lineage(self, company_id, companies=None):
        available = companies if companies is not None else {row.id: row for row in self.companies}
        chain, seen = [], set()
        while company_id is not None:
            if company_id in seen or company_id not in available or len(chain) >= 32:
                raise ContractError("invalid company ancestry")
            company = available[company_id]
            if chain and company.kind is OrganizationKind.AGENCY:
                raise ContractError("a parent organization must be a company")
            chain.append(company)
            seen.add(company_id)
            company_id = company.parent_id
        return tuple(chain)


def fit_reasons(offered: Fit, desired: Fit):
    result = []
    for condition, reason, points in (
        (offered.objective == desired.objective, "objective", 30),
        (offered.format == desired.format, "format", 25),
        (offered.territory == desired.territory, "territory", 20),
        (bool(set(offered.audience) & set(desired.audience)), "audience", 15),
        (bool(set(offered.programming) & set(desired.programming)), "programming", 10),
    ):
        if condition:
            result.append((reason, points))
    return result


class Prospects:
    """Read-only organization intelligence over host-authenticated, admitted data."""

    def __init__(self, *, load: Callable[[Scope, Access], Catalogue],
                 authorize: Callable[[Scope, Access], Decision],
                 current_evidence: Callable[[Scope, EvidenceRef], bool],
                 suppressed: Callable[[Scope, str], bool],
                 verified_intake: Callable[[Scope, CampaignBrief], bool],
                 verified_mandate: Callable[[Scope, AgencyMandate], bool],
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.load, self.authorize, self.current_evidence = load, authorize, current_evidence
        self.suppressed, self.verified_intake, self.verified_mandate = suppressed, verified_intake, verified_mandate
        self.clock = clock

    def permitted(self, scope, access):
        try:
            return isinstance(scope, Scope) and self.authorize(scope, access) is Decision.ALLOW
        except Exception:
            return False

    def current(self, scope, refs):
        return all(_yes(self.current_evidence, scope, ref) for ref in refs)

    def _catalogue(self, scope, access):
        if not self.permitted(scope, access):
            raise PermissionError("partnership scope unavailable")
        try:
            result = self.load(scope, access)
        except Exception:
            raise PermissionError("partnership scope unavailable") from None
        if not isinstance(result, Catalogue) or result.tenant != scope.tenant:
            raise PermissionError("partnership scope unavailable")
        return result

    def _identity(self, scope, catalogue, brand, companies=None):
        chain = catalogue.lineage(brand.company_id, companies)
        try:
            allowed = all(self.suppressed(scope, key) is False for key in (brand.id, *(item.id for item in chain)))
        except Exception:
            allowed = False
        refs = brand.evidence + tuple(ref for item in chain for ref in item.evidence)
        return (chain, refs) if allowed and self.current(scope, refs) else None

    def _intent(self, scope, campaign, brand, companies, mandates, now):
        if not self.current(scope, (campaign.intake,)):
            return Intent.SPECULATIVE
        requester = companies[campaign.requester_org]
        try:
            if self.suppressed(scope, requester.id) is not False:
                return Intent.SPECULATIVE
        except Exception:
            return Intent.SPECULATIVE
        if _stamp(campaign.received_at) > _stamp(now):
            return Intent.REVIEW
        if _stamp(now) >= min(_stamp(campaign.respond_by), _stamp(campaign.window.ends_at)):
            return Intent.STALE
        if not _yes(self.verified_intake, scope, campaign) or not self.current(scope, requester.evidence):
            return Intent.REVIEW
        if requester.id == brand.company_id:
            return Intent.INBOUND
        mandate = mandates.get((requester.id, brand.id, campaign.id, campaign.revision))
        if (
            requester.kind is OrganizationKind.AGENCY and mandate is not None
            and mandate.campaign_digest == campaign.fingerprint and mandate.window.contains(now)
            and mandate.window.covers(campaign.window) and self.current(scope, mandate.evidence)
            and _yes(self.verified_mandate, scope, mandate)
        ):
            return Intent.INBOUND
        return Intent.MANDATE_REVIEW

    def campaign(self, scope, campaign_id, revision):
        """Return the exact current verified campaign in an authorized private view."""
        opaque_id(campaign_id, "campaign identifier")
        if type(revision) is not int or not 1 <= revision < 10**6:
            raise ContractError("invalid campaign revision")
        catalogue = self._catalogue(scope, Access.CAMPAIGN)
        latest = max((row for row in catalogue.campaigns if row.id == campaign_id),
                     key=lambda row: row.revision, default=None)
        if latest is not None and latest.revision == revision:
            brand = next(row for row in catalogue.brands if row.id == latest.brand_id)
            companies = {item.id: item for item in catalogue.companies}
            mandates = {(item.agency_id, item.brand_id, item.campaign_id, item.campaign_revision): item
                        for item in catalogue.mandates}
            if (self._identity(scope, catalogue, brand, companies)
                    and self._intent(scope, latest, brand, companies, mandates, self.clock()) is Intent.INBOUND
                    and self.permitted(scope, Access.CAMPAIGN)):
                return latest, brand
        return None

    def rank(self, scope, desired: Fit, *, limit=10, history_days=1095):
        day, rows = self._rank(scope, desired, limit, history_days, by_organization=False)
        return {"schema_version": "1", "kind": "organization_prospects", "method": "partnership-fit-v1",
                "as_of": day.isoformat(), "prospects": rows}

    def prioritize_organizations(self, scope, desired: Fit, *, limit=10, history_days=1095):
        """Return at most one reviewed brand opportunity per ultimate corporate owner."""
        day, rows = self._rank(scope, desired, limit, history_days, by_organization=True)
        return {"schema_version": "1", "kind": "prioritized_organizations", "method": "organization-fit-v1",
                "as_of": day.isoformat(), "organizations": rows}

    def _rank(self, scope, desired: Fit, limit, history_days, *, by_organization):
        if not isinstance(desired, Fit) or type(limit) is not int or not 1 <= limit <= 50 or (
            type(history_days) is not int or not 1 <= history_days <= 3650
        ):
            raise ContractError("invalid prospect query")
        catalogue = self._catalogue(scope, Access.PROSPECT)
        now = self.clock()
        day = now.astimezone(timezone.utc).date()
        if day.toordinal() <= history_days:
            raise ContractError("invalid prospect valuation date")
        companies = {item.id: item for item in catalogue.companies}
        # Public prospect access alone must never expose an inbound request.
        private = None
        if self.permitted(scope, Access.CAMPAIGN):
            try:
                private = self._catalogue(scope, Access.CAMPAIGN)
            except PermissionError:
                pass
        by_brand = defaultdict(list)
        for row in catalogue.observations:
            if day - timedelta(days=history_days) <= row.observed_on <= day:
                by_brand[row.brand_id].append(row)
        campaigns = defaultdict(list)
        if private is not None:
            visible_brands = {row.id: row for row in catalogue.brands}
            current_brand_ids = {row.id for row in private.brands if visible_brands.get(row.id) == row}
            current_orgs = {row.id for row in private.companies if companies.get(row.id) == row}
            latest = {}
            for row in sorted(private.campaigns, key=lambda row: row.revision):
                latest[row.id] = row
            for row in latest.values():
                if row.brand_id in current_brand_ids and row.requester_org in current_orgs:
                    campaigns[row.brand_id].append(row)
        mandates = {(item.agency_id, item.brand_id, item.campaign_id, item.campaign_revision): item
                    for item in private.mandates} if private is not None else {}
        ranked = []
        for brand in catalogue.brands:
            identity = self._identity(scope, catalogue, brand, companies)
            if identity is None:
                continue
            chain, refs = identity
            fit_sources = []
            for row in by_brand[brand.id]:
                active = tuple(ref for ref in row.evidence if self.current(scope, (ref,)))
                if active and (matched := fit_reasons(row.fit, desired)):
                    fit_sources.append((sum(points for _, points in matched), row.id, row.historical_sponsorship,
                                        matched, active))
            state, intent_refs, verified, reported_campaign = Intent.SPECULATIVE, (), None, None
            if candidates := campaigns[brand.id]:
                ordered = sorted(candidates, key=lambda row: (_stamp(row.received_at), row.id), reverse=True)
                eligible = [row for row in ordered if self.current(scope, (row.intake,))]
                if eligible:
                    newest = eligible[0]
                    state = self._intent(scope, newest, brand, companies, mandates, now)
                    if state is not Intent.SPECULATIVE:
                        intent_refs = (newest.intake,)
                        if len(eligible) > 1 and _stamp(eligible[1].received_at) == _stamp(newest.received_at):
                            state = Intent.REVIEW
                    if state is Intent.INBOUND:
                        reported_campaign = newest
                        requester = companies[newest.requester_org]
                        authority = mandates.get((requester.id, brand.id, newest.id, newest.revision))
                        intent_refs += requester.evidence + (authority.evidence if authority is not None else ())
                        fit = replace(newest.fit, format=desired.format) if desired.format in newest.formats else newest.fit
                        if matched := fit_reasons(fit, desired):
                            verified = (sum(points for _, points in matched), newest.id, False, matched, intent_refs)
                            fit_sources.append(verified)
            fit_sources = [row for row in fit_sources if any(name != "territory" for name, _ in row[3])]
            if not fit_sources:
                continue
            best = max(fit_sources, key=lambda row: (row[0], row is verified, row[1]))
            historical_fit = any(row[2] for row in fit_sources)
            fit_refs = tuple(ref for source in fit_sources if source[2] or source is best for ref in source[4])
            confidence = "high" if best is verified and best[0] >= 75 else "medium" if best[0] >= 55 else "low"
            next_action = {
                Intent.INBOUND: "review_inbound_brief", Intent.STALE: "review_request_freshness",
                Intent.SPECULATIVE: "review_public_fit", Intent.MANDATE_REVIEW: "verify_agency_mandate",
                Intent.REVIEW: "verify_intake",
            }[state]
            evidence = refs + fit_refs + intent_refs
            ranked.append((brand, chain[-1], state, evidence, reported_campaign, {
                "company_id": chain[0].id, "company_name": chain[0].name, "parent_companies": [row.id for row in chain[1:]],
                "brand_id": brand.id, "brand_name": brand.name, "category": brand.category, "score": best[0],
                "signals": [name for name, _ in best[3]], "confidence": confidence, "intent": state.value,
                "relevant_sponsorship_history": historical_fit, "next_human_action": next_action,
                "citations": citations(evidence),
            }))
        def order(entry):
            brand, _, _, _, campaign, row = entry
            relevant_inbound = campaign is not None and (
                campaign.fit.objective, campaign.fit.format, campaign.fit.territory
            ) == (desired.objective, desired.format, desired.territory)
            return (-row["score"], by_organization and not relevant_inbound, brand.id)

        result = []
        seen = set()
        for brand, parent, state, evidence, campaign, row in sorted(ranked, key=order):
            if by_organization and parent.id in seen:
                continue
            if (self._identity(scope, catalogue, brand, companies) and self.current(scope, evidence)
                    and (state is Intent.SPECULATIVE or self.permitted(scope, Access.CAMPAIGN))
                    and (campaign is None or self.campaign(scope, campaign.id, campaign.revision) == (campaign, brand))):
                if by_organization:
                    row = {"organization_id": parent.id, "organization_name": parent.name,
                           "organization_kind": parent.kind.value, "representative_prospect": row}
                    seen.add(parent.id)
                result.append((state, row))
                if len(result) == limit:
                    break
        if not self.permitted(scope, Access.PROSPECT):
            raise PermissionError("partnership scope unavailable")
        private_allowed = self.permitted(scope, Access.CAMPAIGN)
        return day, [row for state, row in result if state is Intent.SPECULATIVE or private_allowed]

    def programming(self, scope, campaign_id, revision, programmes, *, limit=5):
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ContractError("invalid programming suggestion limit")
        verified = self.campaign(scope, campaign_id, revision)
        rows = []
        if verified:
            brief, brand = verified
            for item in _records(programmes, Programme, lambda row: row.id).values():
                if (item.fit.format not in brief.formats or item.fit.territory != brief.fit.territory
                        or not self.current(scope, item.evidence)):
                    continue
                signals = fit_reasons(item.fit, replace(brief.fit, format=item.fit.format))
                if any(key in {"audience", "programming", "objective"} for key, _ in signals):
                    rows.append((item, {"programme_id": item.id, "programme_revision": item.revision,
                                        "score": sum(points for _, points in signals),
                                        "signals": [key for key, _ in signals],
                                        "citations": citations(item.evidence + brand.evidence + (brief.intake,)),
                                        "status": "sponsored_concept_for_clearance"}))
            if self.campaign(scope, campaign_id, revision) != verified:
                rows = []
        return {"schema_version": "1", "kind": "sponsored_programme_concepts", "suggestions": [
            row for _, row in sorted((entry for entry in rows if self.current(scope, entry[0].evidence)),
                                      key=lambda entry: (-entry[1]["score"], entry[0].id))[:limit]
        ]}
