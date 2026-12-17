# ADR 0003: Orchestrated saga with Step Functions

**Status:** accepted

## Context
Placing an order spans inventory, payment and the order record. There is no transaction across them, so a failure half way
(card declined after stock was taken) must be undone explicitly. Two patterns exist: **choreography** (each service reacts to
the previous service's event) and **orchestration** (one coordinator drives the steps).

## Decision
Use **orchestration** with a Step Functions Standard workflow. The workflow reserves inventory, takes payment, and on
failure runs the compensation (release inventory) before marking the order failed.

## Why not choreography
With three or four steps and a compensation path, the control flow ends up scattered across services and is only visible by
reading all of them. A state machine puts the whole business flow in one definition that can be drawn, reviewed and unit tested
(`tests/unit/test_state_machine.py` checks that every error name matches a real exception and that every failure path compensates).

## Consequences
- Retry and backoff for transient errors, and the difference between "retry" (`TransientPaymentError`) and "compensate"
  (`PaymentDeclined`), are declared in the definition, not coded into each function.
- Every execution has a durable, browsable history: invaluable for support questions about one order.
- Business failures (declined card, no stock) end the execution as **Succeeded**: the saga did exactly what it is designed to do.
  Only a failure of the saga itself ends as **Failed** and triggers an alarm.
- The orchestrator is a single point of coupling: it knows the steps. That is the accepted cost of having the flow in one place.
- Known gap: if the payment succeeds and the final status update then fails after retries, the order stays `PENDING` while the money is taken.
  The execution fails and alarms, and `docs/runbook-ops.md` explains the manual fix. A refund compensation step is the next improvement.
