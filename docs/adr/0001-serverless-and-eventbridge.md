# ADR 0001: Serverless with EventBridge as the event backbone

**Status:** accepted

## Context
An order platform has spiky, unpredictable traffic and several things that must happen after an order is placed
(reserve stock, take payment, notify, record analytics). Running servers or a Kubernetes cluster for this would cost money
while idle and add operations work that has nothing to do with the business problem.

## Decision
Build on managed, pay-per-use services: API Gateway + Lambda for the API, DynamoDB for data, Step Functions for the workflow,
SQS/SNS for notifications and EventBridge as the event bus that connects them. EventBridge is chosen over SNS or Kafka because
it filters by event content (so each consumer subscribes only to what it needs), supports an archive with replay, and needs no capacity planning.

## Consequences
- Idle cost is close to zero and scaling is automatic.
- Delivery is **at least once**: consumers must be idempotent (see ADR 0005).
- Latency has a floor of a few hundred milliseconds between "order accepted" and "workflow started": acceptable for orders,
  wrong for anything that needs a synchronous answer. That is why the API returns `PENDING` and the client polls.
- Local development relies on mocks (moto) and a real dev environment instead of running the whole system on a laptop.
- Vendor lock-in is real and accepted: the domain logic is plain Python functions, and the events are plain JSON.
