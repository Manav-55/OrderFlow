# ADR 0004: Transactional outbox using DynamoDB Streams

**Status:** accepted

## Context
When an order is created the system must (1) store it and (2) announce it. Doing both in the API handler is a classic dual-write
problem: if the process dies between them, either an order exists that nobody hears about, or an event announces an order that was never stored.

## Decision
The API writes **only** the order row. DynamoDB Streams delivers every change to a publisher Lambda, which turns the interesting
changes into events on EventBridge:

- a new `PENDING` order becomes `OrderPlaced`
- a status change to `CONFIRMED` or `FAILED` becomes `OrderConfirmed` / `OrderFailed`

The saga then changes the order status like any other write, and the matching event is produced automatically by the same mechanism.

## Consequences
- The database and the event stream can never disagree: the stream is generated from the committed write.
- If EventBridge is unavailable, the stream simply retries (with partial batch responses), and records that exhaust their retries
  go to a dead-letter queue and raise an alarm. The `IteratorAge` alarm shows when the publisher is falling behind.
- Events can be duplicated (retries), so consumers are idempotent (ADR 0005).
- The event payload is built from the stored item, which lets the code guarantee that sensitive fields (the simulated payment token) are never published.
- Cost: a small publishing delay (typically under a second) and one more function to operate.
