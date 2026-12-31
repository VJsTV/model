"""Private identity claims with explicit provenance and review states."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import MISSING, asdict, dataclass, fields, is_dataclass
from datetime import date
from enum import StrEnum
from hashlib import sha256
import json
import re
from unicodedata import category, normalize
from urllib.parse import urlsplit, urlunsplit

from ..contracts import ContractError, EvidenceRef, Visibility, opaque_id, require_version

MAX_IDENTITIES = 10000


def label(value, name, maximum=180):
    if (not isinstance(value,str) or not value.strip() or len(value) > maximum
            or any(category(char) in {"Cc","Cf","Cs"} and char not in "\u200c\u200d" for char in value)):
        raise ContractError(f"invalid {name}")
    return value


def name_key(value):
    return " ".join(normalize("NFKC", label(value,"identity name")).casefold().split())


def canonical_url(value):
    label(value,"identity profile URL",512)
    if any(char.isspace() or char == "\\" for char in value):
        raise ContractError("invalid public profile URL")
    try:
        url = urlsplit(value)
        if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
                or url.query or url.fragment or url.port not in (None,443) or ":" in url.hostname):
            raise ValueError()
        host = url.hostname.encode("idna").decode("ascii").lower().rstrip(".")
        if len(host) > 253 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+",host):
            raise ValueError()
        # Preserve provider path case, encoding and trailing slash semantics.
        return urlunsplit(("https",host,url.path or "/","",""))
    except (UnicodeError, ValueError):
        raise ContractError("invalid public profile URL") from None


def iso_date(value):
    if not isinstance(value,str):
        raise ContractError("ISO date required")
    candidate = date.fromisoformat(value)
    if candidate.isoformat() != value:
        raise ContractError("noncanonical ISO date")
    return candidate


def wire(value):
    if is_dataclass(value):
        return wire(asdict(value))
    if type(value) is date:
        return value.isoformat()
    if isinstance(value,dict):
        return {key:wire(item) for key,item in value.items()}
    if isinstance(value,tuple):
        return [wire(item) for item in value]
    return value


def fingerprint(value):
    return sha256(json.dumps(wire(value),sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()).hexdigest()


def parse_fields(cls, raw, **converters):
    columns = fields(cls)
    allowed = {item.name for item in columns if item.init}
    required = {item.name for item in columns if item.init and item.default is MISSING and item.default_factory is MISSING}
    if not isinstance(raw,Mapping) or raw.keys() - allowed or not required <= raw.keys():
        raise ContractError("invalid identity fields")
    try:
        return cls(**{key:converters[key](value) if value is not None and key in converters else value
                      for key,value in raw.items()})
    except (TypeError, ValueError, RecursionError) as exc:
        if isinstance(exc,ContractError):
            raise
        raise ContractError("invalid identity field value") from None


def array(value, converter, limit=128):
    if not isinstance(value,list) or len(value) > limit:
        raise ContractError("invalid identity array")
    return tuple(map(converter,value))


class EntityKind(StrEnum):
    PERSON = "person"
    STUDIO = "studio"
    COLLECTIVE = "collective"
    TEAM = "team"


class ClaimState(StrEnum):
    VERIFIED = "verified"
    PENDING = "pending"
    DISPUTED = "disputed"
    WITHDRAWN = "withdrawn"


class NameKind(StrEnum):
    PROFESSIONAL = "professional"
    STAGE = "stage"
    ALIAS = "alias"
    TRANSLITERATION = "transliteration"


class AnchorKind(StrEnum):
    SOURCE = "source"
    URL = "url"


class ProfileField(StrEnum):
    BIOGRAPHY = "biography"
    CITY = "city"
    COUNTRY = "country"
    DISCIPLINE = "discipline"
    TOOL = "tool"
    PORTFOLIO_URL = "portfolio_url"
    STUDIO_TYPE = "studio_type"
    EQUIPMENT = "equipment"


@dataclass(frozen=True, slots=True)
class Proof:
    claim_id: str
    evidence: EvidenceRef
    state: ClaimState

    def __post_init__(self):
        opaque_id(self.claim_id,"claim ID")
        if not isinstance(self.evidence,EvidenceRef) or not isinstance(self.state,ClaimState):
            raise ContractError("invalid claim provenance")
        if self.state is ClaimState.VERIFIED and not self.evidence.reviewed:
            raise ContractError("verified claim requires reviewed evidence")

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls,raw,evidence=EvidenceRef.parse,state=ClaimState)


@dataclass(frozen=True, slots=True)
class Period:
    from_date: date | None = None
    until_date: date | None = None

    def __post_init__(self):
        if any(value is not None and type(value) is not date for value in (self.from_date,self.until_date)):
            raise ContractError("invalid identity dates")
        if self.from_date is not None and self.until_date is not None and self.from_date >= self.until_date:
            raise ContractError("invalid half-open identity dates")

    def includes(self, day):
        return (self.from_date is None or self.from_date <= day) and (self.until_date is None or day < self.until_date)

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls,raw,from_date=iso_date,until_date=iso_date)


@dataclass(frozen=True, slots=True)
class Name:
    text: str
    kind: NameKind
    proof: Proof
    language: str | None = None
    period: Period = Period()

    def __post_init__(self):
        label(self.text,"identity name")
        if not isinstance(self.kind,NameKind) or not isinstance(self.proof,Proof) or not isinstance(self.period,Period):
            raise ContractError("invalid name claim")
        if self.language is not None and (not isinstance(self.language,str)
                or not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,4}",self.language)):
            raise ContractError("invalid language tag")

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls,raw,kind=NameKind,proof=Proof.parse,period=Period.parse)


@dataclass(frozen=True, slots=True)
class Anchor:
    kind: AnchorKind
    value: str
    proof: Proof
    namespace: str | None = None
    shared: bool = False
    period: Period = Period()

    def __post_init__(self):
        if (not isinstance(self.kind,AnchorKind) or not isinstance(self.proof,Proof) or type(self.shared) is not bool
                or not isinstance(self.period,Period)):
            raise ContractError("invalid identity anchor")
        if self.kind is AnchorKind.SOURCE:
            opaque_id(self.value,"source key")
            opaque_id(self.namespace,"source namespace")
            if self.shared or "://" in self.value or "://" in self.namespace:
                raise ContractError("source keys must be opaque and individual")
        elif self.namespace is not None:
            raise ContractError("profile URL has no source namespace")
        else:
            canonical_url(self.value)

    @property
    def key(self):
        return self.kind,self.namespace,self.value if self.kind is AnchorKind.SOURCE else canonical_url(self.value)

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls,raw,kind=AnchorKind,proof=Proof.parse,period=Period.parse)


@dataclass(frozen=True, slots=True)
class ProfileFact:
    field: ProfileField
    value: str
    proof: Proof
    period: Period = Period()

    def __post_init__(self):
        if not isinstance(self.field,ProfileField) or not isinstance(self.proof,Proof) or not isinstance(self.period,Period):
            raise ContractError("invalid profile claim")
        label(self.value,"profile value",1200 if self.field is ProfileField.BIOGRAPHY else 512)
        if self.field is ProfileField.PORTFOLIO_URL:
            canonical_url(self.value)
        if self.field is ProfileField.COUNTRY and not re.fullmatch(r"[A-Z]{2}",self.value):
            raise ContractError("expected a two-letter country code")

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls,raw,field=ProfileField,proof=Proof.parse,period=Period.parse)


def _rows(items, cls, *, limit=128):
    if not isinstance(items,tuple) or len(items) > limit or any(not isinstance(item,cls) for item in items):
        raise ContractError("invalid identity row collection")


@dataclass(frozen=True, slots=True)
class Entity:
    entity_id: str
    kind: EntityKind
    visibility: Visibility
    names: tuple[Name, ...]
    anchors: tuple[Anchor, ...] = ()
    facts: tuple[ProfileFact, ...] = ()
    withdrawn: bool = False

    def __post_init__(self):
        opaque_id(self.entity_id,"entity ID")
        if not isinstance(self.kind,EntityKind) or not isinstance(self.visibility,Visibility) or type(self.withdrawn) is not bool:
            raise ContractError("invalid entity state")
        _rows(self.names,Name)
        _rows(self.anchors,Anchor)
        _rows(self.facts,ProfileFact)
        if not self.names:
            raise ContractError("identity requires a name claim")

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls,raw,kind=EntityKind,visibility=Visibility,names=lambda rows:array(rows,Name.parse),
                            anchors=lambda rows:array(rows,Anchor.parse),facts=lambda rows:array(rows,ProfileFact.parse))


@dataclass(frozen=True, slots=True)
class Practitioner:
    practitioner_id: str
    entity_id: str
    proof: Proof
    period: Period = Period()

    def __post_init__(self):
        opaque_id(self.practitioner_id,"practitioner ID")
        opaque_id(self.entity_id,"entity ID")
        if not isinstance(self.proof,Proof) or not isinstance(self.period,Period):
            raise ContractError("invalid practitioner claim")

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls,raw,proof=Proof.parse,period=Period.parse)


@dataclass(frozen=True, slots=True)
class IdentitySnapshot:
    revision: str
    entities: tuple[Entity, ...]
    practitioners: tuple[Practitioner, ...] = ()

    def __post_init__(self):
        opaque_id(self.revision,"identity snapshot revision")
        _rows(self.entities,Entity,limit=MAX_IDENTITIES)
        _rows(self.practitioners,Practitioner,limit=MAX_IDENTITIES)
        people = {entity.entity_id for entity in self.entities if entity.kind is EntityKind.PERSON}
        claims = [claim.proof.claim_id for row in self.entities for claim in (*row.names,*row.anchors,*row.facts)]
        claims.extend(row.proof.claim_id for row in self.practitioners)
        if (len({item.entity_id for item in self.entities}) != len(self.entities)
                or len({item.practitioner_id for item in self.practitioners}) != len(self.practitioners)
                or len(set(claims)) != len(claims) or any(row.entity_id not in people for row in self.practitioners)):
            raise ContractError("duplicate identity or claim, or dangling practitioner person")

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw,Mapping) or set(raw) - {"schema_version","revision","entities","practitioners"}:
            raise ContractError("invalid identity manifest fields")
        require_version(raw.get("schema_version"))
        return parse_fields(cls,{key:value for key,value in raw.items() if key != "schema_version"},
                            entities=lambda rows:array(rows,Entity.parse,MAX_IDENTITIES),
                            practitioners=lambda rows:array(rows,Practitioner.parse,MAX_IDENTITIES))

    def to_wire(self):
        return {"schema_version":"1", **wire(self)}

    @property
    def digest(self):
        return fingerprint(self.to_wire())
