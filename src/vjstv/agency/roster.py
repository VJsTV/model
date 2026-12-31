"""Private, permission-filtered talent projections for offline matching."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
import re
from threading import RLock

from ..contracts import ContractError, Decision, EvidenceRef, opaque_id
from ..media import Segment
from ..rights import require_instant


class TalentKind(StrEnum):
    ARTIST = "artist"
    STUDIO = "studio"


class Basis(StrEnum):
    VERIFIED = "verified"
    SELF_DECLARED = "self_declared"
    INFERRED = "inferred"


class CapabilityKind(StrEnum):
    TECHNIQUE = "technique"
    TOOL = "tool"
    FORMAT = "format"
    CREW = "crew"
    TECHNICAL = "technical"


class ViewField(StrEnum):
    PORTFOLIO = "portfolio"
    FIT = "fit"
    AVAILABILITY = "availability"
    FEES = "fees"
    PREFERENCES = "preferences"


class Availability(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    NEEDS_CONFIRMATION = "needs_confirmation"


def utc(value: datetime) -> datetime:
    require_instant(value)
    return value.astimezone(timezone.utc)


def ids(*values: str) -> None:
    for value in values:
        opaque_id(value, "talent identifier")


def _countries(values):
    if values is not None and (
        not isinstance(values, frozenset) or len(values) > 250
        or any(not isinstance(value, str) or not re.fullmatch(r"[A-Z]{2}", value) for value in values)
    ):
        raise ContractError("invalid talent territories")


def _refs(items):
    if not isinstance(items, tuple) or not items or any(
        not isinstance(ref, EvidenceRef) or not ref.reviewed for ref in items
    ):
        raise ContractError("talent projection requires reviewed evidence")


def _wire_refs(items):
    return [{"evidence_id": evidence_id, "source_revision": revision}
            for evidence_id, revision in sorted({(ref.evidence_id, ref.source_revision) for ref in items})]


def allowed(callback, *args):
    try:
        return callback(*args) is True
    except Exception:
        return False


@dataclass(frozen=True, slots=True)
class CreditPin:
    credit_id: str
    subject_id: str
    role_id: str
    target_id: str
    evidence: EvidenceRef

    def __post_init__(self):
        ids(self.credit_id, self.subject_id, self.role_id, self.target_id)
        _refs((self.evidence,))


@dataclass(frozen=True, slots=True)
class Identity:
    subject_id: str
    kind: TalentKind
    evidence: tuple[EvidenceRef, ...]
    credits: tuple[CreditPin, ...]

    def __post_init__(self):
        ids(self.subject_id)
        _refs(self.evidence)
        if (
            not isinstance(self.kind, TalentKind) or not isinstance(self.credits, tuple)
            or any(not isinstance(row, CreditPin) or row.subject_id != self.subject_id for row in self.credits)
            or len({row.credit_id for row in self.credits}) != len(self.credits)
        ):
            raise ContractError("invalid canonical talent identity")


def production_identity(read_view):
    """Adapt Sessions 12/19's currently admitted explicit credits."""
    def read(subject_id):
        view = read_view()
        if view.identity.canonical(subject_id) != subject_id:
            return None
        row = view.identity.index.entities[subject_id]
        kind = {"person": TalentKind.ARTIST, "studio": TalentKind.STUDIO}.get(row.kind.value)
        evidence = tuple(dict.fromkeys(
            claim.proof.evidence for _, claim in view.identity.claims(subject_id)
        ))
        credits = tuple(sorted((
            CreditPin(item.claim_id, item.subject_id, item.role_id.value, item.target_id, item.evidence)
            for item in view.credits_for_entity(subject_id)
        ), key=lambda item: item.credit_id))
        return Identity(subject_id, kind, evidence, credits) if kind and evidence and view.identity.current() else None
    return read


@dataclass(frozen=True, slots=True)
class PortfolioClip:
    edition_id: str
    segment: Segment
    target_id: str
    credit_id: str
    evidence: EvidenceRef

    def __post_init__(self):
        ids(self.edition_id, self.target_id, self.credit_id)
        _refs((self.evidence,))
        if not isinstance(self.segment, Segment):
            raise ContractError("portfolio clips require a canonical media segment")


@dataclass(frozen=True, slots=True)
class Capability:
    capability_id: str
    kind: CapabilityKind
    basis: Basis
    evidence: EvidenceRef
    credit_id: str | None = None

    def __post_init__(self):
        ids(self.capability_id)
        if self.credit_id is not None:
            ids(self.credit_id)
        _refs((self.evidence,))
        if not isinstance(self.kind, CapabilityKind) or not isinstance(self.basis, Basis):
            raise ContractError("invalid talent capability")


@dataclass(frozen=True, slots=True)
class FeeBand:
    currency: str
    minimum_minor: int
    maximum_minor: int
    unit: str
    evidence: EvidenceRef = field(repr=False)

    def __post_init__(self):
        ids(self.unit)
        _refs((self.evidence,))
        if (
            not isinstance(self.currency, str) or not re.fullmatch(r"[A-Z]{3}", self.currency)
            or self.currency in {"XXX", "XTS"}
            or any(type(value) is not int or not 0 <= value <= 10**12
                   for value in (self.minimum_minor, self.maximum_minor))
            or self.minimum_minor > self.maximum_minor
        ):
            raise ContractError("invalid private compensation range")


@dataclass(frozen=True, slots=True)
class Preferences:
    home_country: str
    service_countries: frozenset[str] | None
    international_travel: bool | None
    project_kinds: frozenset[str] | None
    brand_exclusions: frozenset[str] | None
    evidence: EvidenceRef = field(repr=False)

    def __post_init__(self):
        _countries(frozenset({self.home_country}))
        _countries(self.service_countries)
        _refs((self.evidence,))
        if self.international_travel is not None and type(self.international_travel) is not bool:
            raise ContractError("invalid travel preference")
        for values in (self.project_kinds, self.brand_exclusions):
            if values is not None:
                if not isinstance(values, frozenset):
                    raise ContractError("invalid project or brand preference")
                ids(*values)


@dataclass(frozen=True, slots=True)
class Representation:
    manager_id: str
    countries: frozenset[str]
    project_kinds: frozenset[str]
    brand_categories: frozenset[str]
    starts_at: datetime
    expires_at: datetime
    evidence: EvidenceRef

    def __post_init__(self):
        ids(self.manager_id)
        _countries(self.countries)
        _refs((self.evidence,))
        if (
            not isinstance(self.countries, frozenset) or not self.countries
            or not isinstance(self.project_kinds, frozenset) or not self.project_kinds
            or not isinstance(self.brand_categories, frozenset) or utc(self.starts_at) >= utc(self.expires_at)
        ):
            raise ContractError("invalid booking representation scope")
        ids(*self.project_kinds, *self.brand_categories)


@dataclass(frozen=True, slots=True)
class Profile:
    tenant_id: str
    subject_id: str
    revision: str
    opt_in_until: datetime
    opt_in: EvidenceRef
    portfolios: tuple[PortfolioClip, ...]
    capabilities: tuple[Capability, ...]
    mandates: tuple[Representation, ...]
    preferences: Preferences | None = field(default=None, repr=False)
    fee_bands: tuple[FeeBand, ...] = field(default=(), repr=False)

    def __post_init__(self):
        ids(self.tenant_id, self.subject_id, self.revision)
        _refs((self.opt_in,))
        utc(self.opt_in_until)
        for values, expected in ((self.portfolios, PortfolioClip), (self.capabilities, Capability),
                                 (self.mandates, Representation), (self.fee_bands, FeeBand)):
            if not isinstance(values, tuple) or len(values) > 200 or any(
                not isinstance(item, expected) for item in values
            ):
                raise ContractError("invalid talent profile records")
        if self.preferences is not None and not isinstance(self.preferences, Preferences):
            raise ContractError("invalid talent preferences")


@dataclass(frozen=True, slots=True)
class ProfileReceipt:
    tenant_id: str
    subject_id: str
    revision: str
    action: str


class ProfileRegister:
    """Trusted owner writer for local profile corrections and revision tombstones.

    This in-memory implementation is for offline use. The host can inject its
    current private projection through the same read interface.
    """

    def __init__(self):
        self._profiles = {}
        self._heads = {}
        self._history = set()
        self._withdrawn_consents = set()
        self._lock = RLock()

    def _change(self, key, revision, expected, profile):
        with self._lock:
            if self._heads.get(key) != expected or (*key, revision) in self._history:
                raise ContractError("stale or replayed talent profile revision")
            if profile is not None and (*key, profile.opt_in.evidence_id, profile.opt_in.source_revision) in self._withdrawn_consents:
                raise ContractError("withdrawn consent requires a new reviewed authorization")
            self._heads[key] = revision
            self._history.add((*key, revision))
            if profile is None:
                previous = self._profiles.pop(key, None)
                if previous is not None:
                    self._withdrawn_consents.add((*key, previous.opt_in.evidence_id, previous.opt_in.source_revision))
            else:
                self._profiles[key] = profile
            return ProfileReceipt(*key, revision, "withdrawn" if profile is None else "published_private")

    def record(self, profile: Profile, *, expected: str | None):
        return self._change((profile.tenant_id, profile.subject_id), profile.revision, expected, profile)

    def withdraw(self, tenant_id: str, subject_id: str, revision: str, *, expected: str):
        ids(tenant_id, subject_id, revision, expected)
        return self._change((tenant_id, subject_id), revision, expected, None)

    def read(self, tenant_id, subject_id):
        with self._lock:
            return self._profiles.get((tenant_id, subject_id))


@dataclass(frozen=True, slots=True)
class TalentRequest:
    tenant_id: str
    principal: str
    project_id: str
    subject_id: str
    manager_id: str
    country: str
    project_kind: str
    starts_at: datetime
    ends_at: datetime
    brand_category: str | None = None

    def __post_init__(self):
        ids(self.tenant_id, self.principal, self.project_id, self.subject_id, self.manager_id, self.project_kind)
        _countries(frozenset({self.country}))
        if self.brand_category is not None:
            ids(self.brand_category)
        if utc(self.starts_at) >= utc(self.ends_at):
            raise ContractError("invalid talent project interval")


@dataclass(frozen=True, slots=True)
class AvailabilitySignal:
    value: Availability
    observed_at: datetime
    expires_at: datetime
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        if not isinstance(self.value, Availability) or utc(self.observed_at) >= utc(self.expires_at):
            raise ContractError("invalid availability signal")
        _refs(self.evidence)


def agency_access(policy, context_for):
    """Use the agency authority's live field-level READ grants."""
    from .policy import Action, AgencyContext, Field, Purpose

    def access(request, view_field):
        context = context_for(request, view_field)
        return (
            isinstance(context, AgencyContext) and context.purpose in {Purpose.MATCHING, Purpose.TALENT}
            and (context.tenant_id, context.actor_id, context.project_id, context.subject_id)
            == (request.tenant_id, request.principal, request.project_id, request.subject_id)
            and Field(view_field.value) in context.field_scope
            and policy.authorize(request.principal, context, Action.READ).result is Decision.ALLOW
        )
    return access


class Roster:
    def __init__(
        self, read_profile: Callable, read_identity: Callable, *,
        access: Callable, evidence_allowed: Callable, segment_allowed: Callable,
        availability: Callable, clock: Callable[[], datetime],
    ):
        self._read_profile, self._read_identity = read_profile, read_identity
        self._access, self._evidence, self._segment = access, evidence_allowed, segment_allowed
        self._availability, self._clock = availability, clock

    def _refs_current(self, request, refs):
        return all(allowed(self._evidence, request, ref) for ref in refs)

    def _availability_view(self, request, now):
        try:
            signal = self._availability(request)
        except Exception:
            return None
        if isinstance(signal, AvailabilitySignal) and signal.observed_at <= now < signal.expires_at and self._refs_current(
            request, signal.evidence
        ):
            return signal
        return None

    def _fit(self, request, profile, signal, now):
        brand = request.brand_category
        scopes = tuple(row.evidence for row in profile.mandates if (
            row.manager_id == request.manager_id and row.starts_at <= now < row.expires_at
            and request.starts_at >= row.starts_at and request.ends_at <= row.expires_at
            and request.country in row.countries and request.project_kind in row.project_kinds
            and (brand is None or brand in row.brand_categories) and self._refs_current(request, (row.evidence,))
        ))
        prefs = profile.preferences
        refs = [profile.opt_in, *scopes]
        if prefs and self._refs_current(request, (prefs.evidence,)):
            refs.append(prefs.evidence)
        else:
            prefs = None
        if signal:
            refs.extend(signal.evidence)
        if not scopes or prefs and (
            (prefs.service_countries is not None and request.country not in prefs.service_countries)
            or (request.country != prefs.home_country and prefs.international_travel is False)
            or (prefs.project_kinds is not None and request.project_kind not in prefs.project_kinds)
            or (brand is not None and prefs.brand_exclusions is not None and brand in prefs.brand_exclusions)
        ) or signal is not None and signal.value is Availability.UNAVAILABLE:
            value = "not_suitable"
        elif not prefs or prefs.project_kinds is None or prefs.service_countries is None or (
            request.country != prefs.home_country and prefs.international_travel is None
        ) or (brand is not None and prefs.brand_exclusions is None) or (
            signal is None or signal.value is not Availability.AVAILABLE
        ):
            value = "needs_confirmation"
        else:
            value = "eligible_for_review"
        return {"result": value, "citations": _wire_refs(refs)}, refs

    def view(self, request: TalentRequest, fields: frozenset[ViewField]) -> dict | None:
        if not isinstance(request, TalentRequest) or not isinstance(fields, frozenset) or not fields or any(
            not isinstance(name, ViewField) for name in fields
        ):
            raise ContractError("invalid talent projection request")
        granted = {name for name in fields if allowed(self._access, request, name)}
        if not granted:
            return None
        now = utc(self._clock())
        profile = self._read_profile(request.tenant_id, request.subject_id)
        identity = self._read_identity(request.subject_id)
        if (
            not isinstance(profile, Profile) or (profile.tenant_id, profile.subject_id)
            != (request.tenant_id, request.subject_id) or now >= profile.opt_in_until
            or not isinstance(identity, Identity) or identity.subject_id != request.subject_id
            or not self._refs_current(request, (profile.opt_in, *identity.evidence))
        ):
            return None
        sections = {}
        selected_clips = []
        used = [profile.opt_in, *identity.evidence]
        if ViewField.PORTFOLIO in granted:
            credits = {row.credit_id: row for row in identity.credits if self._refs_current(request, (row.evidence,))}
            clips = []
            for clip in profile.portfolios:
                credit = credits.get(clip.credit_id)
                if (
                    credit is None or credit.target_id != clip.target_id
                    or not self._refs_current(request, (clip.evidence,)) or not allowed(self._segment, request, clip)
                ):
                    continue
                clips.append({
                    "edition_id": clip.edition_id, "segment_id": clip.segment.segment_id,
                    "recording_id": clip.segment.recording_id, "start_ms": clip.segment.start_ms, "end_ms": clip.segment.end_ms,
                    "target_id": clip.target_id, "credit_id": credit.credit_id, "role_id": credit.role_id,
                    "citations": _wire_refs((clip.evidence, credit.evidence)),
                })
                used.extend((clip.evidence, credit.evidence))
                selected_clips.append(clip)
            capabilities = []
            for row in profile.capabilities:
                if not self._refs_current(request, (row.evidence,)) or row.credit_id is not None and row.credit_id not in credits:
                    continue
                refs = (row.evidence, credits[row.credit_id].evidence) if row.credit_id else (row.evidence,)
                capabilities.append({"id": row.capability_id, "kind": row.kind.value,
                                     "basis": row.basis.value, "citations": _wire_refs(refs)})
                used.extend(refs)
            sections[ViewField.PORTFOLIO] = {"clips": clips, "capabilities": capabilities}
        availability = self._availability_view(request, now) if (
            {ViewField.FIT, ViewField.AVAILABILITY} & granted
        ) else None
        if ViewField.FIT in granted:
            sections[ViewField.FIT], refs = self._fit(request, profile, availability, now)
            used.extend(refs)
        if ViewField.AVAILABILITY in granted:
            sections[ViewField.AVAILABILITY] = {
                "status": availability.value.value if availability else Availability.NEEDS_CONFIRMATION.value,
                "observed_at": utc(availability.observed_at).isoformat() if availability else None,
                "citations": _wire_refs(availability.evidence) if availability else [],
            }
            if availability:
                used.extend(availability.evidence)
        if ViewField.FEES in granted:
            bands = [row for row in profile.fee_bands if self._refs_current(request, (row.evidence,))]
            sections[ViewField.FEES] = [
                {"currency": band.currency, "minimum_minor": band.minimum_minor, "maximum_minor": band.maximum_minor,
                 "unit": band.unit, "citations": _wire_refs((band.evidence,))} for band in bands
            ]
            used.extend(band.evidence for band in bands)
        if ViewField.PREFERENCES in granted:
            prefs = profile.preferences
            if prefs is not None and self._refs_current(request, (prefs.evidence,)):
                sections[ViewField.PREFERENCES] = {
                    "home_country": prefs.home_country, "international_travel": prefs.international_travel,
                    "service_countries": sorted(prefs.service_countries) if prefs.service_countries is not None else None,
                    "project_kinds": sorted(prefs.project_kinds) if prefs.project_kinds is not None else None,
                    "brand_exclusions": sorted(prefs.brand_exclusions) if prefs.brand_exclusions is not None else None,
                    "citations": _wire_refs((prefs.evidence,)),
                }
                used.append(prefs.evidence)
        end = utc(self._clock())
        if (
            end >= profile.opt_in_until or not self._refs_current(request, used)
            or self._read_profile(request.tenant_id, request.subject_id) != profile
            or self._read_identity(request.subject_id) != identity
            or {ViewField.FIT, ViewField.AVAILABILITY} & granted and self._availability_view(request, end) != availability
            or ViewField.FIT in granted and self._fit(request, profile, availability, end)[0] != sections[ViewField.FIT]
            or any(not allowed(self._segment, request, row) for row in selected_clips)
            or any(not allowed(self._access, request, name) for name in sections)
        ):
            return None
        return {"schema_version": "1", "subject_id": identity.subject_id, "kind": identity.kind.value,
                "profile_revision": profile.revision,
                "fields": {name.value: value for name, value in sections.items()}}
