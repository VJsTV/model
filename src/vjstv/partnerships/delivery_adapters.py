"""Read-only adapters for approved packages and independent broadcast QoS evidence."""
from dataclasses import asdict

from ..contracts import ContractError, Decision, EvidenceRef
from ..rights import RightsAction
from .delivery import (
    AccessWindow, Apply, Binding, Interval, Medium, Obligation, Playback, PlaybackState, Witness, _hash, _utc, _yes,
)


def obligations_from_package(option, receipt, evidence, *, asset_for, verify_approval):
    """Project exact locally approved package lines into reporting obligations."""
    from .inventory import State, Surface
    from .packages import Option

    if (not isinstance(option, Option) or not isinstance(receipt, dict)
            or receipt.get("schema_version") != "1" or receipt.get("state") != State.APPROVED
            or receipt.get("proposal_digest") != option.digest or receipt.get("generation") != option.generation
            or receipt.get("claims") != [asdict(claim) for claim in option.claims]
            or not _yes(verify_approval, option, receipt, evidence)):
        raise ContractError("delivery obligations require an independently reviewed package approval")
    campaign = option.request.campaign
    rows = []
    for line in option.lines:
        medium = Medium.CHANNEL if line.pool.surface is Surface.CHANNEL else Medium.WEBSITE
        rows.append(Obligation(
            Binding(campaign.tenant, campaign.id, campaign.revision, _hash({
                "package": option.digest, "reservation": receipt["bundle_id"], "slot": line.slot.id,
                "slot_revision": line.slot.revision,
            }), medium, line.pool.location, line.pool.territory, line.slot.schedule_revision, line.slot.id,
                    asset_for(line)),
            line.claim.creative_digest, Interval(line.slot.window.starts_at, line.slot.window.ends_at),
            line.claim.units * (line.slot.duration_seconds if medium is Medium.CHANNEL else 1), evidence,
        ))
    return tuple(rows)


def _matches(operation, obligation):
    bind = obligation.binding
    return (bind.medium is Medium.CHANNEL and
            (operation.channel, operation.revision, operation.slot_id, operation.asset_id)
            == (bind.outlet, bind.schedule_revision, bind.placement, bind.asset))


def applied_broadcast(obligation, receipt, status, evidence, received_at, *, verify_acceptance):
    """An authenticated accepted scheduler receipt is applied state only."""
    from ..broadcast import AckStatus, ApplyReceipt

    if (not isinstance(receipt, ApplyReceipt) or status is not AckStatus.APPLIED or not receipt.applied
            or not _matches(receipt.operation, obligation)
            or not receipt.operation.issued_at <= receipt.completed_at < receipt.operation.expires_at
            or not receipt.completed_at <= received_at < receipt.operation.expires_at
            or not _yes(verify_acceptance, obligation, receipt, status, evidence)):
        raise ContractError("matching accepted scheduler receipt required")
    return Apply(obligation.binding, receipt.operation.operation_id, receipt.applier_id, receipt.completed_at,
                 received_at, evidence)


def playback_probe(obligation, probe, actual_creative_digest, evidence, *, verify_creative_window):
    """Bind the QoS frame state to separately verified creative identity and timed coverage."""
    from ..broadcast_qos import FrameState, Probe

    if (not isinstance(probe, Probe) or not _matches(probe.receipt.operation, obligation)
            or probe.receipt.evidence_id != evidence.evidence_id
            or not _yes(verify_creative_window, obligation, probe, actual_creative_digest, evidence)):
        raise ContractError("independent timed creative verification required")
    state = {
        FrameState.PLAYABLE: PlaybackState.PROGRESSING, FrameState.FROZEN: PlaybackState.FROZEN,
        FrameState.UNPLAYABLE: PlaybackState.UNPLAYABLE, FrameState.BUFFERING: PlaybackState.UNPLAYABLE,
    }.get(probe.state)
    if state is None:
        raise ContractError("unknown QoS state cannot establish playback")
    witness = Witness(obligation.binding, probe.receipt.evidence_id, probe.receipt.reporter_id,
                      probe.receipt.received_at, evidence)
    return Playback(witness, probe.receipt.operation.operation_id, Interval(probe.interval.start, probe.interval.end),
                    actual_creative_digest, state)


def playback_observation(obligation, report, actual_creative_digest, evidence, received_at, *, verify_observation):
    """Convert an independently reviewed playback report, including frozen frames."""
    from ..broadcast import PlaybackReport

    received_at = _utc(received_at)
    if (not isinstance(evidence, EvidenceRef) or not evidence.reviewed
            or not isinstance(report, PlaybackReport) or not _matches(report.operation, obligation)
            or report.frames_after < report.frames_before or report.observed_at > received_at
            or not _yes(verify_observation, obligation, report, actual_creative_digest, evidence, received_at)):
        raise ContractError("independent timed creative verification required")
    if not report.playable:
        state = PlaybackState.UNPLAYABLE
    elif report.frames_before == report.frames_after:
        state = PlaybackState.FROZEN
    else:
        state = PlaybackState.PROGRESSING
    witness = Witness(obligation.binding, evidence.evidence_id, report.observer_id, received_at, evidence)
    return Playback(witness, report.operation.operation_id, Interval(report.started_at, report.observed_at),
                    actual_creative_digest, state)


def layered_access(engine, reviewed_uses):
    """Project the common grant window of exact reviewed historical rights uses."""
    def access(scope, obligation):
        from ..rights import RightsUse

        bundle = reviewed_uses(scope, obligation)
        if bundle is None:
            return None
        uses, evidence = bundle
        required = {RightsAction.COMMERCIAL_CAMPAIGN, RightsAction.BROADCAST
                    if obligation.binding.medium is Medium.CHANNEL else RightsAction.PUBLISH}
        if (not isinstance(uses, tuple) or any(not isinstance(item, RightsUse) for item in uses)
                or {item.scope.action for item in uses} != required or len(uses) != len(required)
                or len({item.scope.rendition for item in uses}) != 1
                or any(item.territory != obligation.binding.territory
                       or item.scope.purpose != obligation.creative_digest
                       or item.scope.route not in (obligation.binding.outlet,
                                                   f"/offline/broadcast/{obligation.binding.outlet}",
                                                   f"/offline/website/{obligation.binding.outlet}") for item in uses)):
            return None
        grants = tuple(engine.decide(item, obligation.window.start) for item in uses)
        decisions = tuple(row.authorization for row in grants if row.result is Decision.ALLOW and row.authorization)
        if len(decisions) != len(required) or len({row.head for row in decisions}) != 1:
            return None
        end = min(obligation.window.end, *(row.expires_at for row in decisions))
        window = (Interval(obligation.window.start, end),) if end > obligation.window.start else ()
        return AccessWindow(obligation.binding, obligation.creative_digest, window, evidence)
    return access
