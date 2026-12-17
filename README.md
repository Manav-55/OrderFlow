# OrderFlow

[![CI](https://github.com/Manav-55/OrderFlow/actions/workflows/ci.yml/badge.svg)](https://github.com/Manav-55/OrderFlow/actions/workflows/ci.yml)

OrderFlow is a serverless order-processing application built with Python, AWS Step Functions and Terraform.
Customers place an order and follow it from `PENDING` to `CONFIRMED` or `FAILED`. A DynamoDB transaction
reserves inventory and records a reservation together. A simulated payment provider supports successful
payments, transient failures and declines so you can reproduce the recovery paths.

**Local verification** · 72 tests passed with 95% statement coverage across the Python service modules.
The tests use simulated AWS services and include checks of the state machine definition.
The [operations runbook](docs/runbook-ops.md) covers the deployed system.

## Architecture

```mermaid
flowchart LR
  user([Customer]) --> cf[CloudFront + S3<br/>static web app]
  user -- sign in --> cognito[Cognito<br/>OAuth code + PKCE]
  cf --> apigw[API Gateway HTTP API<br/>JWT authorizer]
  apigw --> api[Lambda: orders API]
  api --> ddb[(DynamoDB<br/>single table)]
  api -. idempotency keys .-> idem[(DynamoDB<br/>idempotency)]

  ddb -- Streams --> pub[Lambda: outbox publisher]
  pub --> bus{{EventBridge bus}}

  bus -- OrderPlaced --> sfn[Step Functions<br/>order saga]
  sfn --> reserve[Lambda: reserve stock]
  sfn --> pay[Lambda: take payment]
  sfn --> release[Lambda: release stock<br/>compensation]
  sfn --> status[Lambda: set order status]
  reserve --> ddb
  pay --> ddb
  release --> ddb
  status --> ddb

  bus -- OrderConfirmed / OrderFailed --> q[SQS queue]
  q --> notif[Lambda: notifier]
  q -. 3 failures .-> dlq[(Dead-letter queue)]
  notif --> sns[SNS email]

  bus -- every event --> fh[Firehose] --> s3[(S3, partitioned)] --> athena[Athena]
  bus -. archive 7 days, replayable .-> arch[(Event archive)]
```

**The saga** (what the workflow does for every order):

```mermaid
stateDiagram-v2
  [*] --> ReserveInventory
  ReserveInventory --> ProcessPayment: stock taken
  ReserveInventory --> MarkFailed_NoStock: InsufficientStock
  ReserveInventory --> Release_Unexpected: any other error
  ProcessPayment --> MarkConfirmed: payment captured
  ProcessPayment --> ProcessPayment: transient error, retry with backoff
  ProcessPayment --> Release_Declined: PaymentDeclined
  ProcessPayment --> Release_Unexpected: retries exhausted
  Release_Declined --> MarkFailed_Declined
  Release_Unexpected --> MarkFailed_Unexpected
  MarkConfirmed --> [*]
  MarkFailed_NoStock --> [*]
  MarkFailed_Declined --> [*]
  MarkFailed_Unexpected --> [*]
```

## What this demonstrates

| Area | How |
|---|---|
| **Event-driven design** | Domain events on EventBridge; consumers (workflow, notifications, analytics) are independent and added without touching the producer |
| **Reliable messaging** | DynamoDB Streams captures committed order changes for a separate EventBridge publisher, avoiding an independent write from the API |
| **Distributed consistency** | The order saga tracks reservations by order ID and compensates when payment fails |
| **Failure handling** | Retry with exponential backoff and jitter for transient errors, never for permanent ones; DLQs on every async path; partial batch responses; alarms on all of it |
| **API correctness** | `Idempotency-Key` on order placement, server-side pricing (never trust the client), ownership checks that hide other users' orders, cursor pagination with a tamper-proof token |
| **Security** | Cognito + PKCE, JWT authorizer, a separate least-privilege IAM role per function, strict CSP and security headers, private S3 behind CloudFront OAC, CI deploys through OIDC with a deploy role that cannot attach managed policies |
| **Data modelling** | DynamoDB single-table design with one GSI serving three access patterns (user's orders, catalog, ...) |
| **IaC** | Terraform: a reusable Lambda module, per-environment state, remote state with native locking |
| **CI/CD** | Lint, mocked-AWS unit tests, dependency + secret scanning, Terraform fmt/validate/lint, deploy to dev, **end-to-end test against the real deployment**, then manual prod deploy behind an approval gate |
| **Observability** | Structured JSON logs and EMF business metrics (Powertools), X-Ray tracing, CloudWatch dashboard, alarms on DLQs, workflow failures, API latency and outbox lag |
| **Analytics** | Events to S3 via Firehose, queried with Athena using partition projection (no crawlers) |
| **Cost control** | Pay-per-request everywhere, ARM/Graviton Lambdas, log retention, Athena scan limit |

## Repository layout

```
services/orderflow/        Python 3.13 Lambda code (Powertools)
  common/                  data access, events, payments, errors
  handlers/                orders_api, stream_publisher, saga, notifier
tests/unit/                moto-mocked tests, including checks on the Step Functions definition
infra/
  bootstrap/               state bucket + GitHub OIDC deploy roles (run once)
  stacks/app/              the whole application, one state file per environment (dev, prod)
  modules/lambda_function/ Lambda + log group + least-privilege role
web/                       static single-page app (no build step)
scripts/                   package, seed_inventory, e2e, get_token
loadtest/                  k6 load test
docs/                      architecture decisions and the operations runbook
```

## Key design decisions

Short versions; the reasoning is in [docs/adr](docs/adr).

1. **DynamoDB single table** (ADR 0002): orders, stock, reservations and payments share a table so the inventory
   reservation can be one atomic transaction.
2. **Orchestration over choreography** (ADR 0003): the order flow is a visible, testable state machine instead of
   services reacting to each other's events.
3. **Outbox via DynamoDB Streams** (ADR 0004): the API never publishes an event directly.
4. **Retry safety** (ADR 0005): EventBridge and Step Functions deliver at least once, so every consumer must
   be safe to run twice.

## Run the tests

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest                                                 # AWS is mocked: no account needed
ruff check .
```

## Reproduce a payment failure

Run `python -m pytest tests/unit/test_saga.py tests/unit/test_inventory.py -v` to inspect the retry
and compensation cases. In the [payment simulator](services/orderflow/common/payments.py), the token
`tok_flaky` triggers a transient error on the first attempt and `tok_decline` triggers a permanent decline.
The [workflow definition](infra/stacks/app/order_workflow.asl.json.tftpl) specifies which errors to retry
and when reserved inventory is released.

## Deployment

GitHub Actions runs the checks on pushes to `main`. The dev deployment requires AWS setup and an explicit
`DEPLOY_ENABLED=true` repository variable. Production deployment is a separate manual workflow.
Configure GitHub environment reviewers before using it. Match the case of the repository name in
the [bootstrap configuration](infra/bootstrap/terraform.tfvars.example) to the GitHub OIDC subject.
