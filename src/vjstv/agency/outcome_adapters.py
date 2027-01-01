"""Verify completion labels against a scoped final project acceptance."""

from .projects import Scope, Step


def project_completion(journal, principal_for):
    def verified(scope, exposure, feedback):
        project = Scope(scope.tenant, exposure.project or scope.resource)
        principal = principal_for(scope, exposure)
        try:
            state = journal.read(project, principal)
        except PermissionError:
            return False
        if (state.plan is None or state.plan.brief.source_revision != scope.revision
                or exposure.artist not in state.plan.artists or state.cancelled is not None):
            return False
        receipt = next((event for event in reversed(state.events)
                        if event.operation.step is Step.FINAL_ACCEPT and event.operation.revision == state.revision), None)
        return (receipt is not None and receipt.at <= feedback.reviewed_at
                and receipt.operation.evidence == feedback.completion_evidence
                and journal.current(project, principal, receipt.operation.evidence)
                and all(journal.current(project, principal, event.operation.evidence)
                        for event, _ in state.accepted.values()))

    return verified
