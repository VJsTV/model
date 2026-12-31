"""Evidence-gated creative identity lookup and resolution proposals."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from types import MappingProxyType
from unicodedata import combining, normalize

from ..contracts import ContractError, EvidenceRef, Visibility, opaque_id
from .contracts import Anchor, AnchorKind, ClaimState, Entity, EntityKind, IdentitySnapshot, Proof, name_key
from .review import ReviewJournal


@dataclass(frozen=True, slots=True)
class IdentityAccess:
    entity_allowed: Callable[[Entity],bool]
    evidence_allowed: Callable[[EvidenceRef],bool]
    public: bool = True
    anchor_verified: Callable[[Anchor],bool] = lambda _: False

    def admits_entity(self, entity):
        if entity.withdrawn or (self.public and entity.visibility is not Visibility.PUBLIC):
            return False
        try:
            return self.entity_allowed(entity) is True
        except Exception:
            return False

    def admits_evidence(self, ref):
        if not ref.reviewed or (self.public and ref.classification is not Visibility.PUBLIC):
            return False
        try:
            return self.evidence_allowed(ref) is True
        except Exception:
            return False

    def admits_proof(self, proof):
        return proof.state is ClaimState.VERIFIED and self.admits_evidence(proof.evidence)

    def admits_mention_anchor(self, anchor):
        try:
            return self.admits_proof(anchor.proof) and self.anchor_verified(anchor) is True
        except Exception:
            return False


@dataclass(frozen=True, slots=True)
class Mention:
    name: str | None = None
    kind: EntityKind | None = None
    anchors: tuple[Anchor,...] = ()

    def __post_init__(self):
        if self.name is not None:
            name_key(self.name)
        if ((self.kind is not None and not isinstance(self.kind,EntityKind)) or not isinstance(self.anchors,tuple)
                or len(self.anchors) > 16 or any(not isinstance(anchor,Anchor) for anchor in self.anchors)
                or (self.name is None and not self.anchors)):
            raise ContractError("invalid identity mention")


@dataclass(frozen=True, slots=True)
class Candidate:
    entity_id: str
    score: int
    signals: tuple[str,...]
    evidence: tuple[EvidenceRef,...]


@dataclass(frozen=True, slots=True)
class DuplicateGroup:
    signal: str
    entity_ids: tuple[str,...]


@dataclass(frozen=True, slots=True)
class Resolution:
    status: str
    reason: str
    candidates: tuple[Candidate,...] = ()
    resolved_id: str | None = None


def _soft(text):
    return "".join(char for char in normalize("NFKD",text) if not combining(char))


class IdentityIndex:
    """An immutable identity catalogue with current reviewed redirects."""

    def __init__(self, snapshot: IdentitySnapshot, journal: ReviewJournal):
        if snapshot.digest != journal.snapshot_digest:
            raise ContractError("identity journal belongs to a different snapshot")
        self.snapshot = snapshot
        self.journal = journal
        self.entities = MappingProxyType({entity.entity_id:entity for entity in snapshot.entities})

    def view(self, access: IdentityAccess, *, as_of: date):
        if type(as_of) is not date or not isinstance(access,IdentityAccess):
            raise ContractError("identity view requires a date and explicit access")
        return IdentityView(self,access,as_of)


class IdentityView:
    """A per-query generation view for roster and catalogue adapters."""

    def __init__(self, index, access, as_of):
        self.index = index
        self.access = access
        self.as_of = as_of
        self.generation,self._redirects = index.journal.state()
        self._used = {}

    def current(self):
        return (self.index.journal.generation() == self.generation
                and all(self._allows_redirect(change) for change in self._used.values()))

    def _allows_redirect(self, change):
        return (self.index.journal.accepted(change)
                and all(self.access.admits_evidence(ref) for ref in change.evidence))

    def canonical(self, entity_id: str) -> str | None:
        opaque_id(entity_id,"entity ID")
        visited = set()
        while entity_id not in visited:
            entity = self.index.entities.get(entity_id)
            if entity is None or not self.access.admits_entity(entity):
                return None
            change = self._redirects.get(entity_id)
            if change is None:
                return entity_id if self.index.journal.generation() == self.generation else None
            if not self._allows_redirect(change):
                return None
            self._used[change.change_id] = change
            visited.add(entity_id)
            entity_id = change.target_id
        return None

    def claims(self, entity_id):
        """Return admitted origin rows without rewriting their identity or claim IDs."""
        key = self.canonical(entity_id)
        if key is None:
            return ()
        values = []
        for row in self.index.entities.values():
            if self.canonical(row.entity_id) != key:
                continue
            for claim in (*row.names,*row.anchors,*row.facts):
                if claim.period.includes(self.as_of) and self.access.admits_proof(claim.proof):
                    values.append((row.entity_id,claim))
        return tuple(values) if self.current() else ()

    def practitioner(self, practitioner_id):
        opaque_id(practitioner_id,"practitioner ID")
        for item in self.index.snapshot.practitioners:
            if item.practitioner_id == practitioner_id and item.period.includes(self.as_of) and self.access.admits_proof(item.proof):
                key = self.canonical(item.entity_id)
                if key is not None and self.current():
                    return key,item.proof.evidence
        return None

    def duplicate_groups(self) -> tuple[DuplicateGroup,...]:
        """Find collisions among admitted exact aliases and anchors, without proposing merges."""
        groups = defaultdict(set)
        for row in self.index.entities.values():
            canonical = self.canonical(row.entity_id)
            if canonical is None:
                continue
            for name in row.names:
                if name.period.includes(self.as_of) and self.access.admits_proof(name.proof):
                    groups[("reviewed_name",name_key(name.text))].add(canonical)
            for anchor in row.anchors:
                if anchor.period.includes(self.as_of) and self.access.admits_proof(anchor.proof):
                    groups[(anchor.kind.value,anchor.key)].add(canonical)
        result = {DuplicateGroup(signal,tuple(sorted(ids))) for (signal,_),ids in groups.items() if len(ids) > 1}
        return tuple(sorted(result,key=lambda group:(group.signal,group.entity_ids))) if self.current() else ()

    def resolve(self, mention: Mention, *, limit=10) -> Resolution:
        if not isinstance(mention,Mention) or type(limit) is not int or not 1 <= limit <= 20:
            raise ContractError("invalid resolution request")
        if not self.current():
            return Resolution("unavailable","review_state_changed")
        input_name = name_key(mention.name) if mention.name is not None else None
        inputs = {anchor.key:anchor for anchor in mention.anchors if anchor.period.includes(self.as_of)
                  and self.access.admits_mention_anchor(anchor)}
        candidates = defaultdict(list)
        anchors = defaultdict(list)
        for row in self.index.entities.values():
            if mention.kind is not None and row.kind is not mention.kind:
                continue
            key = self.canonical(row.entity_id)
            if key is None:
                continue
            for anchor in row.anchors:
                if anchor.key in inputs and anchor.period.includes(self.as_of) and self.access.admits_proof(anchor.proof):
                    anchors[anchor.key].append((key,anchor))
            if input_name is not None:
                for name in row.names:
                    if not name.period.includes(self.as_of) or not self.access.admits_proof(name.proof):
                        continue
                    stored = name_key(name.text)
                    if input_name == stored:
                        candidates[key].append((72,"exact_reviewed_name",(name.proof.evidence,)))
                    elif min(len(input_name),len(stored)) >= 4:
                        similarity = SequenceMatcher(None,_soft(input_name),_soft(stored),autojunk=False).ratio()
                        if similarity >= .75:
                            candidates[key].append((int(similarity*69),"similar_reviewed_name",(name.proof.evidence,)))
        sources, exclusive_urls, collisions = set(),set(),set()
        for anchor_key,matches in anchors.items():
            claims = {key for key,_ in matches}
            incoming = inputs[anchor_key]
            shared = incoming.shared or len(claims) > 1 or any(anchor.shared for _,anchor in matches)
            for key,anchor in matches:
                proof = (incoming.proof.evidence,anchor.proof.evidence)
                if anchor.kind is AnchorKind.SOURCE:
                    sources.add(key)
                    signal,points = "verified_source_key",100
                elif shared:
                    signal,points = "shared_profile_url",55
                    if len(claims) > 1:
                        collisions.add(key)
                else:
                    exclusive_urls.add(key)
                    signal,points = "reviewed_profile_url",85
                candidates[key].append((points,signal,proof))
        ranked = sorted((Candidate(key,max(row[0] for row in rows),tuple(sorted({row[1] for row in rows})),
                                  tuple(dict.fromkeys(ref for row in rows for ref in row[2])))
                         for key,rows in candidates.items()),key=lambda row:(-row.score,row.entity_id))
        if not self.current() or any(not self.access.admits_evidence(ref) for row in ranked for ref in row.evidence):
            return Resolution("unavailable","review_state_changed")
        if not ranked:
            return Resolution("not_found","no_admitted_candidates")
        shown = tuple(ranked[:limit])
        if len(sources) == 1 and not exclusive_urls - sources:
            return Resolution("resolved","unique_reviewed_source_key",shown,next(iter(sources)))
        if (len(sources | exclusive_urls) > 1 or len(collisions) > 1
                or (len(ranked) > 1 and ranked[0].score - ranked[1].score <= 8)):
            return Resolution("ambiguous","competing_admitted_candidates",shown)
        return Resolution("review","review_required_for_name_or_url",shown)
