"""Build the synthetic pilot's credited portfolios under current agency policy."""

from datetime import timedelta

from vjstv.agency.calendar import Resource, ResourceKind
from vjstv.agency.matching_adapters import artist_from_card
from vjstv.agency.policy import Action, Field
from vjstv.agency.roster import (
    AvailabilitySignal, Basis, Capability, CapabilityKind, CreditPin, Identity, PortfolioClip, Preferences,
    Profile, ProfileRegister, Representation, Roster, TalentKind, TalentRequest, ViewField, agency_access,
)
from vjstv.media import Segment


def shortlisted_portfolios(fixture, ledger, policy, context, people_roles, proof):
    registry = ProfileRegister()
    identities = {}
    evidence = {}
    end = fixture.now + timedelta(days=30)

    def pin(key):
        ref = proof(key)
        evidence[ref.evidence_id, ref.source_revision] = ref
        return ref

    for person, role, skill in people_roles:
        credit = CreditPin(f"credit-{person}", person, role, f"project-{person}", pin(f"credit-{person}"))
        identities[person] = Identity(person, TalentKind.ARTIST, (pin(f"identity-{person}"),), (credit,))
        segment = Segment(f"segment-{person}", f"recording-{person}", 0, 1000)
        clip = PortfolioClip(f"edition-{person}", segment, credit.target_id, credit.credit_id, pin(f"clip-{person}"))
        capability = Capability(skill, CapabilityKind.TECHNIQUE, Basis.VERIFIED, pin(f"technique-{person}"),
                                credit.credit_id)
        scope = Representation("manager", frozenset({"FR"}), frozenset({"festival"}), frozenset(),
                               fixture.now, end, pin(f"mandate-{person}"))
        preferences = Preferences("FR", scope.countries, False, scope.project_kinds, frozenset(),
                                  pin(f"preferences-{person}"))
        registry.record(Profile(fixture.tenant, person, "fixture-artist", end, pin(f"opt-in-{person}"),
                                (clip,), (capability,), (scope,), preferences), expected=None)

    def availability(request):
        resources = tuple(resource for resource in (*fixture.resources, *extra_resources)
                          if resource.resource_id == request.subject_id)
        value = ledger.availability(request.principal, fixture.plan(resources=resources))
        return AvailabilitySignal(value, fixture.now, fixture.now + timedelta(hours=2),
                                  (pin(f"availability-{request.subject_id}"),))

    existing = {resource.resource_id for resource in fixture.resources}
    extra_resources = tuple(Resource(ResourceKind.PERSON, person) for person, _, _ in people_roles
                            if person not in existing)
    roster = Roster(
        registry.read, identities.get,
        access=agency_access(policy, lambda request, field: context(
            request.principal, request.subject_id, Action.READ, frozenset({Field(field.value)})
        )),
        evidence_allowed=lambda _, ref: ref.reviewed, segment_allowed=lambda *_: True,
        availability=availability, clock=lambda: fixture.now,
    )
    work = fixture.plan().work
    cards = {}
    for person, _, _ in people_roles:
        request = TalentRequest(fixture.tenant, "manager", fixture.project, person, "manager", "FR", "festival",
                                work.start, work.end)
        cards[person] = roster.view(request, frozenset({ViewField.FIT, ViewField.PORTFOLIO}))
    if any(card is None for card in cards.values()):
        raise PermissionError("fixture talent portfolio unavailable")
    return cards, tuple(artist_from_card(
        fixture.tenant, card, lambda key, revision: evidence.get((key, revision)), group="synthetic",
        proof=(pin(f"portfolio-{person}"),),
    ) for person, card in cards.items())
