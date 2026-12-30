from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from vjstv.broadcast_security import (
    Action, AuthenticatedPeer, CredentialInventory, CredentialKind, CredentialMetadata,
    CredentialState, MachinePolicy, MachineScope, ResidualDisposition, RotationAttestation, RotationRecord,
    RotationStatus, RotationStep, SecurityEvent, WorkloadBoundary, Zone, classify_event,
    isolation_violations, verify_rotation,
)
from vjstv.contracts import ContractError


NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)


def credential(credential_id, zone, *, state=CredentialState.ACTIVE, kind=CredentialKind.MACHINE,
               principal=None):
    return CredentialMetadata(credential_id, principal or credential_id, "fixture-owner", zone, kind,
                              state, NOW - timedelta(days=1), NOW + timedelta(days=1))


def peer(key, audience, *, principal=None, at=NOW):
    return AuthenticatedPeer(key, principal or key, audience, at - timedelta(seconds=20),
                             at + timedelta(minutes=2))


class BroadcastSecurityTests(unittest.TestCase):
    def test_inventory_and_incident_exports_omit_payloads_and_ids(self):
        wire = {"schema_version": "1", "credential_id": "fixture-key", "principal": "fixture-machine",
                "custodian": "fixture-owner", "zone": "scheduler", "kind": "machine", "state": "active",
                "issued_at": "2026-12-29T12:00:00Z", "expires_at": "2026-12-31T12:00:00Z"}
        parsed = CredentialMetadata.parse(wire)
        self.assertEqual(CredentialInventory([parsed]).summary(), {
            "schema_version": "1", "counts": {"machine.active": 1},
        })
        with self.assertRaisesRegex(ContractError, "invalid credential metadata fields") as failure:
            CredentialMetadata.parse({**wire, "credential_value": "synthetic-placeholder"})
        self.assertNotIn("synthetic-placeholder", str(failure.exception))
        for event in SecurityEvent:
            self.assertEqual(set(classify_event(event)),
                             {"schema_version", "event", "severity", "owner_role", "response"})
        self.assertEqual(classify_event(SecurityEvent.DEPLOYMENT_MISMATCH)["severity"], "critical")

    def test_rotation_distinguishes_cleanup_rotation_and_independent_clearance(self):
        old = credential("fixture-old", Zone.ENCODER, kind=CredentialKind.STREAM_INGEST,
                         state=CredentialState.REVOKED, principal="fixture-encoder")
        new = replace(old, credential_id="fixture-new", state=CredentialState.ACTIVE)
        inventory = CredentialInventory([old, new])
        record = RotationRecord(old.credential_id, new.credential_id, NOW - timedelta(minutes=60),
                                exposure_started_at=NOW - timedelta(days=1),
                                exposure_ended_at=NOW - timedelta(minutes=30), historical_text_removed=True)
        revocation = RotationAttestation(old.credential_id, new.credential_id, RotationStep.REVOKED,
                                        "fixture-owner", "e-revoked", NOW - timedelta(minutes=30))
        attestations = (
            revocation,
            replace(revocation, step=RotationStep.REPLACEMENT_INSTALLED, evidence_id="e-installed"),
            replace(revocation, step=RotationStep.CONFIGURATION_VERIFIED, evidence_id="e-configured",
                    actor="fixture-reviewer", observed_at=NOW - timedelta(minutes=10)),
            replace(revocation, step=RotationStep.RESIDUAL_COPIES_REVIEWED, evidence_id="e-reviewed",
                    actor="fixture-reviewer", observed_at=NOW - timedelta(minutes=5),
                    residual_disposition=ResidualDisposition.CONTAINED),
        )
        trusted = frozenset(attestations)

        def check(value, current_inventory=inventory):
            return verify_rotation(value, current_inventory, reviewers=frozenset({"fixture-reviewer"}),
                                   verify_attestation=trusted.__contains__, now=NOW)

        self.assertIs(check(record), RotationStatus.UNVERIFIED)
        self.assertIs(check(replace(record, attestations=attestations[:2])), RotationStatus.ROTATED)
        complete = replace(record, attestations=attestations)
        self.assertIs(check(complete), RotationStatus.CLEARED)
        self.assertEqual(RotationRecord.parse(complete.to_wire()), complete)
        with self.assertRaises(ContractError):
            RotationRecord.parse({**complete.to_wire(), "raw_log": "synthetic-placeholder"})
        self.assertIs(check(replace(complete, exposure_started_at=None)), RotationStatus.ROTATED)
        residual_open = attestations[:3] + (replace(attestations[3], residual_disposition=ResidualDisposition.OPEN),)
        self.assertIs(verify_rotation(replace(complete, attestations=residual_open), inventory,
                                      reviewers=frozenset({"fixture-reviewer"}),
                                      verify_attestation=frozenset(residual_open).__contains__, now=NOW),
                      RotationStatus.ROTATED)
        self.assertIs(check(replace(complete, attestations=attestations[:3] + (
            replace(attestations[3], actor="fixture-owner"),
        ))), RotationStatus.ROTATED)
        self.assertIs(check(complete, CredentialInventory([replace(old, state=CredentialState.ACTIVE), new])),
                      RotationStatus.UNVERIFIED)
        self.assertIs(check(complete, CredentialInventory([old, replace(new, zone=Zone.WEBSITE)])),
                      RotationStatus.UNVERIFIED)
        def unavailable(_):
            raise RuntimeError("synthetic verification outage")
        self.assertIs(verify_rotation(complete, inventory, reviewers=frozenset({"fixture-reviewer"}),
                                      verify_attestation=unavailable, now=NOW), RotationStatus.UNVERIFIED)

    def test_machine_access_is_role_audience_channel_principal_and_time_bound(self):
        scheduler = credential("scheduler-a", Zone.SCHEDULER)
        observer = credential("observer-a", Zone.PLAYBACK_OBSERVER)
        model = credential("model-a", Zone.MODEL)
        records = CredentialInventory([scheduler, observer, model])
        scopes = [MachineScope("scheduler-a", Action.REQUEST_CHANNEL_APPLY, "ch1"),
                  MachineScope("observer-a", Action.ATTEST_PLAYBACK, "ch1")]
        policy = MachinePolicy(records, scopes)
        request = peer("scheduler-a", Zone.HOST_SUPERVISOR)
        self.assertTrue(policy.permits(request, Action.REQUEST_CHANNEL_APPLY, "ch1", NOW))
        for identity, action, channel in (
            (request, Action.REQUEST_CHANNEL_APPLY, "ch2"),
            (replace(request, audience=Zone.WEBSITE), Action.REQUEST_CHANNEL_APPLY, "ch1"),
            (replace(request, principal="fixture-other"), Action.REQUEST_CHANNEL_APPLY, "ch1"),
            (peer("scheduler-a", Zone.HOST_SUPERVISOR, at=NOW - timedelta(minutes=5)),
             Action.REQUEST_CHANNEL_APPLY, "ch1"),
            (peer("scheduler-a", Zone.RELEASE_GATE), Action.STAGE_RELEASE, "ch1"),
            (peer("scheduler-a", Zone.RELEASE_GATE), Action.AUTHORIZE_ACTIVATION, "ch1"),
            (peer("observer-a", Zone.RELEASE_GATE), Action.ATTEST_INSTALLATION, "ch1"),
        ):
            with self.subTest(identity=identity, action=action, channel=channel):
                self.assertFalse(policy.permits(identity, action, channel, NOW))
        for zone in (Zone.MODEL, Zone.WEBSITE, Zone.MEDIA_WORKER, Zone.SCHEDULER):
            with self.subTest(zone=zone), self.assertRaises(ContractError):
                MachinePolicy(CredentialInventory([credential("blocked", zone)]),
                              [MachineScope("blocked", Action.STAGE_RELEASE, "ch1")])
        denied = MachinePolicy(CredentialInventory([replace(scheduler, state=CredentialState.REVOKED), observer]),
                               scopes)
        self.assertFalse(denied.permits(request, Action.REQUEST_CHANNEL_APPLY, "ch1", NOW))

    def test_proposed_workload_profiles_deny_host_admin_and_shared_boundaries(self):
        encoder = WorkloadBoundary(Zone.ENCODER, "encoder-domain", True, False, False, True, True,
                                   frozenset({Zone.STREAM_PROVIDER}), frozenset({CredentialKind.STREAM_INGEST}))
        worker = WorkloadBoundary(Zone.MEDIA_WORKER, "media-domain", True, False, False, True, True,
                                  frozenset(), frozenset())
        self.assertEqual(isolation_violations(encoder, worker), ())
        self.assertEqual(isolation_violations(
            replace(encoder, host_admin_access=True),
            replace(worker, isolation_domain="encoder-domain", egress=frozenset({Zone.WEBSITE})),
        ), ("shared_isolation_domain", "encoder_boundary_violation", "media_worker_boundary_violation"))
