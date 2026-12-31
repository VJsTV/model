"""Read approved studio metadata into unreviewed relationship and profile suggestions."""

from collections.abc import Mapping
from dataclasses import dataclass

from ..contracts import ContractError, EvidenceRef, opaque_id
from ..identity.contracts import (
    ClaimState,
    ProfileFact,
    ProfileField,
    Proof,
    canonical_url,
    fingerprint,
    label,
)


@dataclass(frozen=True, slots=True)
class StudioDraft:
    entity_id: str
    profile_claims: tuple[ProfileFact, ...]
    unresolved_projects: tuple[str, ...]
    evidence: EvidenceRef


def studio_claims(entity_id: str, raw: Mapping, evidence: EvidenceRef) -> StudioDraft:
    opaque_id(entity_id, "studio ID")
    if (
        not isinstance(raw, Mapping)
        or raw.keys() - {"studio_type", "equipment", "projects", "social"}
        or not isinstance(evidence, EvidenceRef)
    ):
        raise ContractError("invalid studio intake fields")
    suggestions = []

    def add(kind, value):
        # A compact, source-revision-specific claim ID remains independent of display spelling.
        claim_id = "studio:" + fingerprint((entity_id, kind, value, evidence))
        suggestions.append(ProfileFact(kind, value, Proof(claim_id, evidence, ClaimState.PENDING)))

    if raw.get("studio_type") is not None:
        add(ProfileField.STUDIO_TYPE, label(raw["studio_type"], "studio type"))
    lists = {}
    for key in ("equipment", "projects", "social"):
        values = raw.get(key, [])
        if not isinstance(values, list) or len(values) > 32:
            raise ContractError("invalid studio claim list")
        checked = tuple(label(value, key, 512) for value in values)
        lists[key] = tuple(dict.fromkeys(checked))
    for value in lists["equipment"]:
        add(ProfileField.EQUIPMENT, value)
    for url in dict.fromkeys(map(canonical_url, lists["social"])):
        add(ProfileField.PORTFOLIO_URL, url)
    return StudioDraft(entity_id, tuple(suggestions), lists["projects"], evidence)
