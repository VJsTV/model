"""Read-only adapters for reviewed research, agency audiences, and normalized briefs."""
from datetime import timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..contracts import Decision, Visibility, opaque_id
from ..drive import AdmissionRegister
from .brands import Access, CampaignBrief, Scope, _yes


def public_research(register: AdmissionRegister, tenant: str):
    """Use the live research admission register for public organization evidence."""
    opaque_id(tenant, "research tenant")

    def admitted(scope, evidence):
        return (isinstance(scope, Scope) and scope.tenant == tenant and evidence.reviewed and evidence.classification is Visibility.PUBLIC
                and register.can_retrieve(evidence.evidence_id, evidence.source_revision, "PUBLIC"))
    return admitted


def agency_access(policy, context_for, coordinates_for):
    """Bind the owner-issued read context to explicit partnership project and subject coordinates."""
    from ..agency.policy import Action, AgencyContext, Field, Purpose

    def authorize(scope, access):
        context = context_for(scope, access)
        project, subject = coordinates_for(scope, access)
        fields = {Field.FIT, Field.BRIEF} if access is Access.CAMPAIGN else {Field.FIT}
        if (isinstance(access, Access) and isinstance(context, AgencyContext)
                and (context.tenant_id, context.actor_id, context.project_id, context.subject_id, context.purpose)
                == (scope.tenant, scope.principal, project, subject, Purpose.PARTNERSHIP)
                and fields <= context.field_scope
                and policy.authorize(scope.principal, context, Action.READ).result is Decision.ALLOW):
            return Decision.ALLOW
        return Decision.DENY
    return authorize


def normalized_intake(load_brief, verify_origin, minor_exponent):
    """Verify inbound origin separately, then check normalized scope and declared budget."""
    from ..agency.briefs import BriefRevision, Budget, DateRange, Field, Location

    def verify(scope, campaign):
        if not isinstance(campaign, CampaignBrief) or not _yes(verify_origin, scope, campaign):
            return False
        normalized = load_brief(scope, campaign)
        if (not isinstance(normalized, BriefRevision) or normalized.project_id != campaign.id
                or normalized.revision != campaign.intake.source_revision or not normalized.sources):
            return False
        expected_location = normalized.get(Field.LOCATION)
        expected_dates = normalized.get(Field.DATES)
        zone = normalized.get(Field.TIMEZONE)
        if (not isinstance(expected_location, Location) or expected_location.country != campaign.fit.territory
                or not isinstance(expected_dates, DateRange) or not isinstance(zone, str)):
            return False
        try:
            tz = ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError):
            return False
        if campaign.additional_formats:
            declared = normalized.get(Field.FORMAT)
            if not isinstance(declared, str) or set(map(str.strip, declared.split("|"))) != campaign.formats:
                return False
        last = (campaign.window.ends_at.astimezone(timezone.utc) - timedelta(microseconds=1)).astimezone(tz)
        if not expected_dates.start <= campaign.window.starts_at.astimezone(tz).date() <= last.date() <= expected_dates.end:
            return False
        expected_budget = normalized.get(Field.BUDGET)
        if expected_budget is None:
            return campaign.budget_minor is None
        if not isinstance(expected_budget, Budget) or campaign.currency != expected_budget.currency:
            return False
        scale = minor_exponent(campaign.currency)
        if type(scale) is not int or not 0 <= scale <= 3 or campaign.budget_minor is None:
            return False
        actual = Decimal(campaign.budget_minor).scaleb(-scale)
        return expected_budget.minimum <= actual <= expected_budget.maximum
    return verify
