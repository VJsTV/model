"""Read-only handoff to the separately owned broadcast schedule contracts."""
from datetime import timedelta

from ..contracts import ContractError
from .curation import Kind, _time


def playlist_entries(programmer, scope, request, reviewed_draft, *, withdrawn=()):
    """Project a currently valid draft into unsigned programme entries."""
    from ..broadcast_schedule import Asset, Programme, ProgrammeRights

    programmer._authorize(scope, request)
    if (reviewed_draft.get("schema_version"), reviewed_draft.get("kind")) != ("1", "editorial_programming_draft"):
        raise ContractError("unsupported editorial draft")
    expected = {row["id"]: row for row in reviewed_draft["blocks"] if row["status"] == "proposed"}
    if len(expected) != sum(row["status"] == "proposed" for row in reviewed_draft["blocks"]):
        raise ContractError("duplicate editorial block")
    check = programmer.plan(scope, request, manual={key: row["edition"] for key, row in expected.items()},
                            withdrawn=withdrawn)
    current = {row["id"]: row for row in check["blocks"] if row["status"] == "proposed"}
    if current != expected:
        raise ContractError("editorial draft requires current review")
    catalogue = programmer._snapshot(scope)
    territory = {row.channel: row.territory for row in request.policy}
    rights = ProgrammeRights(programmer.rights, lambda asset, channel: any(
        item.asset == asset.id and item.asset_digest == asset.sha256
        and programmer.rendition_current(scope, item, channel) is True for item in catalogue.values()
    ))
    entries = []
    for row in current.values():
        candidate = catalogue.get(row["edition"])
        if (row["kind"] == Kind.SPONSORED or candidate is None or
                (candidate.revision, candidate.asset, candidate.asset_digest) !=
                (row["revision"], row["asset"], row["asset_digest"])):
            raise ContractError("editorial rendition changed")
        channel = row["channel"]
        use = next((item for item in candidate.rights if item.scope.route == f"/offline/broadcast/{channel}"
                    and item.territory == territory[channel]), None)
        if use is None:
            raise ContractError("broadcast rights unavailable")
        asset = Asset(candidate.asset, candidate.asset_digest, use)
        start = _time(row["starts_at"])
        end = start + timedelta(seconds=candidate.runtime_seconds)
        if not rights.permits(asset, channel, start, end):
            raise ContractError("programme no longer qualifies for offline broadcast")
        entries.append((channel, Programme(row["id"], asset, start, end)))
    programmer._authorize(scope, request)
    return tuple(entries)
