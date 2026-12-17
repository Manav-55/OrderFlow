# ADR 0005: Idempotency at every boundary

**Status:** accepted

## Context
Clients retry after timeouts, EventBridge delivers at least once, Step Functions retries failed tasks, and Lambda can run a
function twice. Without care, one order could be charged twice or take stock twice.

## Decision
Make each boundary safe to repeat:

| Boundary | Mechanism |
|---|---|
| Client to API | `Idempotency-Key` header, enforced with Powertools idempotency backed by DynamoDB. The key is scoped per user, so one customer's key can never collide with another's. A replay returns the original order. |
| Reserve stock | A `RESERVATION` marker is written in the same transaction as the stock decrements, conditional on it not existing. A second run finds the marker and does nothing. |
| Take payment | A `PAYMENT` marker is written conditionally. A second run returns the original charge. |
| Release stock | Deletes the marker and returns stock in one transaction. With no marker there is nothing to release. |
| Set status | Conditional on the order being `PENDING`; repeating the same target status is a no-op, and contradicting it (`CONFIRMED` then `FAILED`) is rejected. |

EventBridge could start two executions for one `OrderPlaced` event. That is harmless because every step is idempotent.

## Consequences
- Retries are always safe, so retry policies can be generous.
- Every state-changing step has a unit test that runs it twice.
- The cost is a few extra writes per order and the discipline of designing each step this way: a new step that is not idempotent is a bug.
