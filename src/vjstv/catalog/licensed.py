"""Live asset release and rights gates for catalogue graph nodes."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime

from ..contracts import ContractError, opaque_id
from ..discovery.assets import Catalogue, Request, Use
from ..rights import RightsAction, RightsUse
from ..rights_policy import RightsEngine
from . import Access
from .contracts import Kind


@dataclass(frozen=True, slots=True)
class AssetPin:
    asset_id: str
    graph_claim: str
    pack_slug: str
    asset_revision: str

    def __post_init__(self):
        for value in (self.asset_id, self.graph_claim, self.pack_slug, self.asset_revision):
            opaque_id(value, "licensed graph binding")


def licensed_access(
    access: Access, catalogue: Catalogue, territory: str, pins: tuple[AssetPin, ...], *,
    commercial: RightsUse | None = None, rights: RightsEngine | None = None,
    clock: Callable[[], datetime] | None = None,
):
    """Require the current asset release and an optional independent commercial use."""
    if not isinstance(pins, tuple) or any(not isinstance(pin, AssetPin) for pin in pins):
        raise ContractError("graph asset pins must be reviewed bindings")
    by_asset = {pin.asset_id: pin for pin in pins}
    if len(by_asset) != len(pins):
        raise ContractError("ambiguous graph asset pin")
    if commercial is not None and (
        not isinstance(commercial, RightsUse) or commercial.territory != territory
        or commercial.scope.action not in {RightsAction.COMMERCIAL_CAMPAIGN, RightsAction.LICENSE}
        or not isinstance(rights, RightsEngine) or not callable(clock)
    ):
        raise ContractError("commercial graph access requires explicit scoped authority")

    def current(node):
        if access.node_allowed(node) is not True:
            return False
        if node.key.kind is not Kind.ASSET:
            return True
        pin = by_asset.get(node.key.id)
        if pin is None or pin.graph_claim != node.proof.claim_id:
            return False
        permit = catalogue.authorize(Request(pin.pack_slug, pin.asset_id, territory, Use.PREVIEW))
        if permit.asset_revision != pin.asset_revision:
            return False
        if commercial is None:
            return True
        # The approved preview is a concrete object. Commercial authority must
        # identify that same edition and rendition revision through its own grant.
        if commercial.scope.rendition != permit.rights.use.scope.rendition:
            return False
        authorization = rights.decide(commercial, clock()).authorization
        return (authorization is not None and rights.revalidate(authorization, clock())
                and catalogue.authorize(permit.request) == permit)

    return replace(access, node_allowed=current)
