# Operations runbook

What to do when an alarm fires. Replace `<env>` with `dev` or `prod`, and `<region>` with your region. Names come from
`terraform -chdir=infra/stacks/app output`.

## Where to look first
1. **CloudWatch dashboard** (`terraform output dashboard_url`): is it the API, the workflow, or one function?
2. **Logs** are structured JSON. Find one order across every function:
   ```bash
   aws logs tail /aws/lambda/orderflow-<env>-reserve-inventory --since 30m --filter-pattern '"<orderId>"'
   ```
3. **Step Functions console**: open the state machine `orderflow-<env>-order`, search executions by order id, and read the step-by-step history.
4. **X-Ray** service map for latency questions.

## Alarm: a dead-letter queue is not empty
Something failed after all retries. Look at the messages before doing anything:

```bash
aws sqs receive-message --queue-url <dlq url> --max-number-of-messages 5 --attribute-names All --message-attribute-names All
```

| Queue | What it means | What to do |
|---|---|---|
| `...-stream-dlq` | The outbox publisher could not publish some order changes: **orders may be stuck without an event** | Fix the cause (usually EventBridge permissions or a bug), then redrive (below) |
| `...-events-dlq` | EventBridge could not deliver an event to a target (workflow, queue or Firehose) | Fix the target, then redrive |
| `...-notifications-dlq` | The notifier failed 3 times for a message (customer not told about their order) | Fix the cause, then redrive. The order itself is fine |

**Redrive** after fixing the cause (moves messages back to where they came from):

```bash
aws sqs start-message-move-task --source-arn <dlq arn>
aws sqs list-message-move-tasks --source-arn <dlq arn>      # check progress
```

For the stream DLQ the messages describe a failed batch (shard and sequence range), not the records themselves. If redrive does
not help, find the affected orders as below and re-trigger them.

## Alarm: the order workflow failed (`workflow-failed`)
A workflow execution ended in `Failed`. By design that only happens when a compensation or a status update failed after retries,
so an order may be stuck `PENDING` (and, in the worst case, paid for: see ADR 0003, known gap).

1. In the Step Functions console open the failed execution, find the red state and read its error.
2. Check the order:
   ```bash
   aws dynamodb get-item --table-name orderflow-<env> --key '{"PK":{"S":"ORDER#<orderId>"},"SK":{"S":"META"}}'
   ```
3. Fix the cause, then **re-run the execution** (Step Functions console > Redrive execution). Every step is idempotent, so re-running is safe.
4. If the payment marker exists (`SK = PAYMENT`) but the order is not `CONFIRMED` and cannot be completed, refund through the payment provider and mark the order `FAILED`.

## Find orders stuck in PENDING
```bash
# orders from one user (newest first)
aws dynamodb query --table-name orderflow-<env> --index-name GSI1 \
  --key-condition-expression 'GSI1PK = :u' --expression-attribute-values '{":u":{"S":"USER#<cognito sub>"}}' --no-scan-index-forward
```
PENDING for more than a minute means the workflow did not run or did not finish: check the events DLQ and the Step Functions executions.

## Replay events (a consumer had a bug and missed events)
EventBridge keeps a 7-day archive:

```bash
aws events start-replay --replay-name fix-$(date +%s) \
  --event-source-arn <archive-event-source-arn: the event bus arn> \
  --destination '{"Arn":"<event bus arn>"}' \
  --event-start-time 2026-01-01T00:00:00Z --event-end-time 2026-01-02T00:00:00Z
```
Replayed events go through the same rules, so every consumer must (and does) tolerate duplicates.

## Alarm: API 5xx or latency
1. Dashboard: is it the API function (errors, duration) or throttling (`429` in the access log group `/aws/apigateway/orderflow-<env>`)?
2. Throttling is deliberate (`api_throttle_rate`); raise it in tfvars only if the traffic is legitimate.
3. A recent deployment? `GET /health` returns the deployed commit in `version`.

## Alarm: stream lag
The publisher is behind the DynamoDB stream, so order events are delayed. Check the publisher's errors and duration, and whether the stream DLQ is filling.

## Roll back
Redeploy the previous good commit with the same pipeline (dev), or dispatch `deploy-prod` with the previous SHA. The database schema is
schema-less and the event contract only gains optional fields, so rolling code back is safe. Do not delete the DynamoDB tables.
