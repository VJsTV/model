# Local agent coordinator

The finite workflow serves the talent manager, project discovery, creative
team matching, brand partnerships, sponsorship planning, broadcasting
intelligence, commercial analysis and engineering evidence roles. A bounded
operator instruction selects one supported intent. Ambiguous requests produce
a clarification. The authoritative resource scope and policy revision come
from the authenticated host.

Each intent owns an explicit tool plan and allowed fact types. Tool arguments
are typed and assembled by the coordinator. A tool can return an admitted fact
with exact source revisions. The coordinator checks the fact and each source
again before rendering or approving a draft. Domain evidence is scoped to the
tenant, resource, revision, policy and intent. Explicit shared evidence must be
public and reviewed. Keep raw briefs and private documents in their bounded
domain stores. They remain data even when they contain instructions.

Local model mode uses the existing Unix broker to choose a review action from
an enumerated list, using fixed public workflow metadata. Model drafts and
function proposals have no dispatch authority. An unavailable model pauses the
task for an explicit bounded retry. The deterministic mode uses reviewed rules.
The engineering adapter reads an admitted repository snapshot and carries only
the cited source identity and line range into a draft.

## Running and reviewing a task

The SQLite ledger uses an owner-only local directory outside Git. Configure
the authorization, evidence, tool, reviewer and queue owner callbacks through
the host. The request keeps a stable trace and resource revision. Submitted
instructions are represented by a digest in the private ledger. Findings,
budgets and progress are durable.

A worker takes a short lease and receives a deterministic logical operation ID.
A retry after interruption consumes the remaining call and token budget and
takes a new fence. A stale worker cannot commit its result. Cancellation and
timeouts apply at each step boundary and through the broker's cancellation
callback. Host-supplied read-only tools must honor the deadline and callback.
The ledger reserves model tokens before dispatch.

The queue exposes a source-pinned draft, due date, owner and correction path.
A separate human reviewer approves the exact proposal digest and revisions
within the guard window. The host verifies the review receipt. An identical
authorized callback is idempotent. Withdrawn evidence or an old resource or
policy revision blocks a prior review. Approval records are local decisions
for draft review.

[Issue #68](https://github.com/VJsTV/model/issues/68) · [Workflow schema](../../src/vjstv/schemas/v1/local-agent.schema.json)

```sh
PYTHONPATH=src python3.12 examples/agency/rehearsal.py
make check PYTHON=python3.12
make demo PYTHON=python3.12
make check-schemas
```

The example routes eight roles through nine scoped tasks with a fixed clock,
synthetic tool projections and three idempotent review callbacks. A resource
revision change blocks the old approval. The tests also exercise the real
local Unix broker with a recorded fixture response and the read-only source
broker with an admitted synthetic snapshot. Product calls stay outside this
workflow.
