"""Existing local inference, agency policy and read-only source broker adapters."""
from datetime import datetime, timezone

from ..contracts import ContractError, Decision, EvidenceRef, SourceRef
from ..inference.wire import Request as InferenceRequest, validate_result
from ..sandbox.tools import ReadSource, RepositoryBroker
from .agent import AgentDenied, ModelStop
from .agent_contracts import Access, Fact, FactKey, Finding, Intent, ModelReceipt, Next, Tool, instant, require_digest, stable


class LocalReviewModel:
    """Expose only fixed public workflow metadata to the owning Unix socket router."""

    def __init__(self, router, model_digest, *, purpose="workflow_review_action",
                 clock=lambda: datetime.now(timezone.utc)):
        if not isinstance(model_digest, str) or not model_digest.startswith("sha256:"):
            raise ContractError("local model route requires a manifest digest")
        require_digest(model_digest.removeprefix("sha256:"))
        self.router, self.model_digest, self.purpose, self.clock = router, model_digest, purpose, clock

    def __call__(self, operation_id, intent, allowed, tokens, deadline, cancelled):
        remaining = int((deadline - instant(self.clock())).total_seconds() * 1000)
        if remaining <= 0 or cancelled():
            raise ModelStop("model_cancelled")
        # No operator instruction, brief, evidence text, resource ID or private outcome enters this prompt.
        frame = InferenceRequest.parse({
            "schema_version": "2", "op": "infer", "classification": "PUBLIC",
            "trace_id": operation_id, "model_digest": self.model_digest, "capability": "text",
            "purpose": self.purpose, "prompt": stable({"workflow": intent.value,
                "allowed_review_actions": [choice.value for choice in allowed]}),
            "output_tokens": tokens, "timeout_ms": min(remaining, 60000), "media": None,
            "output_schema": {"next_action": "string"}, "functions": {},
        })
        try:
            response = self.router.infer(frame.to_wire(), cancelled=cancelled)
        except (OSError, TimeoutError):
            raise ModelStop("model_unavailable") from None
        if not isinstance(response, dict) or response.get("schema_version") != "2":
            raise ModelStop("invalid_model_output")
        if response.get("abstained") is True:
            status = response.get("status")
            raise ModelStop({
                "timeout": "model_timeout", "disabled": "model_unavailable", "cancelled": "model_cancelled",
                "invalid_output": "invalid_model_output", "purpose_denied": "model_denied",
            }.get(status, "model_unavailable"))
        if (response.get("status") != "completed" or response.get("trace_id") != operation_id
                or response.get("model_digest") != self.model_digest):
            raise ModelStop("invalid_model_output")
        try:
            parsed = validate_result(frame, stable(response.get("output")))
            action = Next(parsed["output"]["next_action"])
        except (ValueError, KeyError, TypeError):
            raise ModelStop("invalid_model_output") from None
        if action not in allowed or parsed["calls"]:
            raise ModelStop("invalid_model_output")
        return ModelReceipt(action, self.model_digest)


def engineering_reader(broker_for, target_for):
    """Project a verified read-only repository excerpt into a source citation."""
    def read(call, cancelled):
        if call.intent is not Intent.ENGINEERING or call.tool is not Tool.SOURCES or cancelled():
            raise AgentDenied()
        broker = broker_for(call.scope)
        target, ref = target_for(call.scope)
        if not isinstance(broker, RepositoryBroker) or not isinstance(target, ReadSource) or not isinstance(ref, EvidenceRef):
            raise ContractError("engineering tool requires a pinned source target")
        output = broker.dispatch(target)
        if not ref.reviewed or ref.source_revision != output["source_sha"]:
            raise AgentDenied()
        pin = (SourceRef(ref.evidence_id, ref.source_revision),)
        return (
            Finding(Fact(FactKey.SOURCE, ref.evidence_id), pin),
            Finding(Fact(FactKey.FIRST_LINE, output["first_line"]), pin),
            Finding(Fact(FactKey.LAST_LINE, output["last_line"]), pin),
        )
    return read


def agency_authorization(policy, context_for, subject_for, revision_current):
    """Require the exact owner-issued agency context for each authorized project and purpose."""
    from .policy import Action, AgencyContext, Field, Purpose

    roles = {
        Intent.TALENT: (Purpose.TALENT, {Field.FIT}),
        Intent.PROJECTS: (Purpose.MATCHING, {Field.FIT}),
        Intent.STAFF: (Purpose.MATCHING, {Field.FIT, Field.BRIEF}),
        Intent.BRANDS: (Purpose.PARTNERSHIP, {Field.FIT}),
        Intent.PACKAGES: (Purpose.PARTNERSHIP, {Field.FIT, Field.BRIEF}),
    }
    actions = {Access.DRAFT: Action.DRAFT, Access.TOOL: Action.READ, Access.READ: Action.READ,
               Access.CANCEL: Action.DRAFT, Access.REVIEW: Action.REVIEW}

    def authorize(actor, scope, intent, access):
        if intent not in roles or revision_current(scope) is not True:
            return False
        action = actions[access]
        purpose, fields = roles[intent]
        context = context_for(actor, scope, intent, action)
        return (
            isinstance(context, AgencyContext)
            and (context.tenant_id, context.actor_id, context.project_id, context.subject_id,
                 context.policy_revision, context.purpose)
            == (scope.tenant, actor, scope.resource, subject_for(scope, intent), scope.policy_revision, purpose)
            and fields <= context.field_scope and Field.CONTACT not in context.field_scope
            and policy.authorize(actor, context, action).result is Decision.ALLOW
            and revision_current(scope) is True
        )
    return authorize
